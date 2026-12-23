from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx

from ..ffmpeg_util import find_ffmpeg
from ..mp4_probe import probe_mp4_url
from .extractor import DESKTOP_UA, MOBILE_UA, shortcode_to_pk

IG_HEADERS = {
    "User-Agent": DESKTOP_UA,
    "Referer": "https://www.instagram.com/",
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
}

_ISO_DUR_RE = re.compile(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?", re.IGNORECASE)
_JSON_SCRIPT_RE = re.compile(
    r'<script\b[^>]*type=["\']application/json["\'][^>]*>(.*?)</script>',
    re.DOTALL | re.IGNORECASE,
)


def _normalize_https(url: str) -> str:
    if not url:
        return ""
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("http://"):
        return "https://" + url[7:]
    return url


def _parse_iso_duration(val: str) -> float:
    m = _ISO_DUR_RE.search(val or "")
    if not m:
        return 0.0
    hours = float(m.group(1) or 0)
    minutes = float(m.group(2) or 0)
    secs = float(m.group(3) or 0)
    return round(hours * 3600 + minutes * 60 + secs, 3)


def _parse_frame_rate(val: str) -> float:
    text = str(val or "").strip()
    if not text:
        return 0.0
    if "/" in text:
        num_s, den_s = text.split("/", 1)
        try:
            num, den = float(num_s), float(den_s)
            return round(num / den, 2) if den > 0 else 0.0
        except ValueError:
            return 0.0
    try:
        return round(float(text), 2)
    except ValueError:
        return 0.0


def _codec_info(codecs_str: str) -> tuple[str, str]:
    low = (codecs_str or "").lower()
    if low.startswith(("avc1", "avc3")):
        return "H.264", "avc1"
    if low.startswith(("hvc1", "hev1")):
        return "H.265 / HEVC", "hvc1"
    if low.startswith("vp09") or low.startswith("vp9"):
        return "VP9", "vp09"
    if low.startswith("av01"):
        return "AV1", "av01"
    if low.startswith("mp4a.40.5"):
        return "HE-AAC", "mp4a"
    if low.startswith("mp4a"):
        return "AAC", "mp4a"
    raw = low.split(".")[0] or "mp4"
    return raw.upper(), raw


def _tier_label(width: int, height: int, fps: float = 0.0) -> str:
    short = min(width, height) if width and height else 0
    long_ = max(width, height) if width and height else 0
    if long_ >= 3800 or short >= 2100:
        tier = "4K"
    elif long_ >= 2500 or short >= 1400:
        tier = "2K"
    elif long_ >= 1900 or short >= 1000:
        tier = "1080P"
    elif long_ >= 1200 or short >= 700:
        tier = "720P"
    elif short > 0:
        tier = f"{short}P"
    else:
        tier = "原画"
    if fps >= 50:
        tier = f"{tier}{int(round(fps))}"
    return tier


def _infer_image_ext(url: str) -> str:
    try:
        parsed = urlparse(url)
        stp = (parse_qs(parsed.query).get("stp") or [""])[0].lower()
        if "dst-webp" in stp:
            return "webp"
        if "dst-png" in stp:
            return "png"
        if "dst-jpg" in stp or "dst-jpeg" in stp:
            return "jpg"
        path_low = parsed.path.lower()
        if path_low.endswith(".webp"):
            return "webp"
        if path_low.endswith(".png"):
            return "png"
    except ValueError:
        pass
    return "jpg"


def _pick_image_urls(
    image_versions2: dict[str, Any] | None,
    fallback_uri: str = "",
    orig_w: int = 0,
    orig_h: int = 0,
) -> tuple[str, str, int, int]:
    """Select the highest-resolution uncropped image candidate from Instagram image_versions2."""
    cands = (image_versions2 or {}).get("candidates") or []
    scored: list[tuple[tuple[int, int, int, int, int], str, int, int]] = []

    for idx, c in enumerate(cands):
        if not isinstance(c, dict):
            continue
        url = _normalize_https(str(c.get("url") or ""))
        if not url:
            continue
        w = int(c.get("width") or 0)
        h = int(c.get("height") or 0)
        stp = (parse_qs(urlparse(url).query).get("stp") or [""])[0].lower()
        is_cropped = 1 if re.search(r"(?:^|[_&])c\d+\.", stp) else 0
        resize_m = re.search(r"_[ps](\d+)x(\d+)", stp)
        if resize_m:
            is_full = 0
            stp_area = int(resize_m.group(1)) * int(resize_m.group(2))
        else:
            is_full = 1
            stp_area = (orig_w * orig_h) or 99_999_999
        area = w * h
        scored.append(((1 - is_cropped, is_full, area, stp_area, -idx), url, w, h))

    if scored:
        scored.sort(key=lambda x: x[0], reverse=True)
        _, best_url, bw, bh = scored[0]
        return best_url, best_url, bw or orig_w, bh or orig_h

    fb = _normalize_https(fallback_uri)
    return fb, fb, orig_w, orig_h


def _parse_dash_manifest(xml_text: str) -> tuple[list[dict[str, Any]], dict[str, Any] | None, float]:
    """Parse Instagram MPEG-DASH MPD XML into deduplicated video reps + best audio rep."""
    if not xml_text or "<MPD" not in xml_text:
        return [], None, 0.0
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return [], None, 0.0

    # Strip namespace uniformly so ElementTree finds tags cleanly across MPD variants
    for el in root.iter():
        if "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]

    dur_sec = _parse_iso_duration(root.attrib.get("mediaPresentationDuration", ""))
    if dur_sec <= 0:
        period = root.find(".//Period")
        if period is not None:
            dur_sec = _parse_iso_duration(period.attrib.get("duration", ""))

    raw_videos: list[dict[str, Any]] = []
    raw_audios: list[dict[str, Any]] = []

    for aset in root.findall(".//AdaptationSet"):
        ctype = (aset.attrib.get("contentType") or "").lower()
        mime_aset = (aset.attrib.get("mimeType") or "").lower()
        is_video = ctype == "video" or mime_aset.startswith("video/")
        is_audio = ctype == "audio" or mime_aset.startswith("audio/")

        for rep in aset.findall("Representation"):
            base_el = rep.find("BaseURL")
            if base_el is None or not (base_el.text or "").strip():
                continue
            url = _normalize_https(base_el.text.strip())
            mime_rep = (rep.attrib.get("mimeType") or mime_aset).lower()
            codecs_str = rep.attrib.get("codecs") or ""
            codec_lbl, codec_raw = _codec_info(codecs_str)
            bw = int(rep.attrib.get("bandwidth") or rep.attrib.get("FBAvgBitrate") or 0)
            size_bytes = int(rep.attrib.get("FBContentLength") or 0)
            if size_bytes <= 0 and bw > 0 and dur_sec > 0:
                size_bytes = int(bw * dur_sec / 8)

            if is_video or mime_rep.startswith("video/"):
                w = int(rep.attrib.get("width") or 0)
                h = int(rep.attrib.get("height") or 0)
                fps = _parse_frame_rate(rep.attrib.get("frameRate") or "")
                raw_videos.append(
                    {
                        "rep_id": str(rep.attrib.get("id") or len(raw_videos)),
                        "url": url,
                        "width": w,
                        "height": h,
                        "fps": fps,
                        "bandwidth": bw,
                        "bitrate_kbps": int(round(bw / 1000)) if bw else 0,
                        "size_bytes": size_bytes,
                        "codec": codec_lbl,
                        "codec_raw": codec_raw,
                        "quality_label": str(rep.attrib.get("FBQualityLabel") or ""),
                    }
                )
            elif is_audio or mime_rep.startswith("audio/"):
                raw_audios.append(
                    {
                        "rep_id": str(rep.attrib.get("id") or len(raw_audios)),
                        "url": url,
                        "bandwidth": bw,
                        "size_bytes": size_bytes,
                        "codec": codec_lbl,
                        "codec_raw": codec_raw,
                        "ext": "m4a",
                    }
                )

    raw_audios.sort(key=lambda a: (a["bandwidth"], a["size_bytes"]), reverse=True)
    best_audio = raw_audios[0] if raw_audios else None

    # Keep highest-bitrate representation per distinct (width, height, fps_bucket, codec_raw)
    grouped: dict[tuple[int, int, int, str], dict[str, Any]] = {}
    for v in raw_videos:
        fps_bucket = int(round(v["fps"])) if v["fps"] else 30
        key = (v["width"], v["height"], fps_bucket, v["codec_raw"])
        prev = grouped.get(key)
        if prev is None or (v["bandwidth"], v["size_bytes"]) > (prev["bandwidth"], prev["size_bytes"]):
            grouped[key] = v

    return list(grouped.values()), best_audio, dur_sec


def _build_ig_video_streams(
    client: httpx.Client,
    media_obj: dict[str, Any],
    id_prefix: str = "ig",
    probe_progressive: bool = True,
) -> tuple[list[dict[str, Any]], str, dict[str, Any] | None, float]:
    has_ffmpeg = bool(find_ffmpeg())
    dash_xml = str(media_obj.get("video_dash_manifest") or "")
    dash_videos, best_audio, mpd_dur = _parse_dash_manifest(dash_xml)
    meta_dur = float(media_obj.get("video_duration") or mpd_dur or 0.0)
    orig_w = int(media_obj.get("original_width") or 0)
    orig_h = int(media_obj.get("original_height") or 0)

    streams: list[dict[str, Any]] = []

    if dash_videos and best_audio and has_ffmpeg:
        audio_bw = int(best_audio.get("bandwidth") or 0)
        audio_size = int(best_audio.get("size_bytes") or 0)
        for dv in dash_videos:
            w = dv["width"] or orig_w
            h = dv["height"] or orig_h
            fps = dv["fps"]
            tier = _tier_label(w, h, fps)
            total_kbps = int(round((dv["bandwidth"] + audio_bw) / 1000)) if dv["bandwidth"] else dv["bitrate_kbps"]
            total_bytes = dv["size_bytes"] + audio_size if dv["size_bytes"] else 0
            streams.append(
                {
                    "id": f"{id_prefix}_dash_{dv['rep_id']}",
                    "label": f"{tier} · {dv['codec']}",
                    "badge": "无损合流",
                    "note": f"Instagram DASH 原流 ({dv['codec']} + {best_audio['codec']})，ffmpeg 流复制无损合并",
                    "url": dv["url"],
                    "fallbackUrl": "",
                    "fallbackUrls": [],
                    "audioUrl": best_audio["url"],
                    "audioFallbackUrl": "",
                    "audioExt": best_audio["ext"],
                    "isDash": True,
                    "ext": "mp4",
                    "width": w,
                    "height": h,
                    "resolution": f"{w}×{h}" if w and h else "",
                    "fps": fps,
                    "codec": dv["codec"],
                    "codecRaw": dv["codec_raw"],
                    "audioCodec": best_audio["codec"],
                    "hasAudio": True,
                    "bitrateKbps": total_kbps,
                    "sizeBytes": total_bytes,
                    "durationSec": round(meta_dur, 2),
                    "isLossless": False,
                    "isFaststart": True,
                    "browserCompatible": dv["codec_raw"] in ("avc1", "avc3"),
                    "gearName": f"dash_{dv['rep_id']}",
                    "source": "instagram_dash",
                    "headers": IG_HEADERS,
                    "probed": True,
                }
            )

    # Deduplicated progressive MP4 streams (video_versions or classic video_url)
    prog_candidates: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for idx, vv in enumerate(media_obj.get("video_versions") or []):
        if not isinstance(vv, dict):
            continue
        u = _normalize_https(str(vv.get("url") or ""))
        if not u or u in seen_urls:
            continue
        seen_urls.add(u)
        prog_candidates.append(
            {
                "id": f"{id_prefix}_prog_{vv.get('type') or idx}",
                "url": u,
                "width": int(vv.get("width") or 0),
                "height": int(vv.get("height") or 0),
            }
        )
    if not prog_candidates and media_obj.get("video_url"):
        u = _normalize_https(str(media_obj["video_url"]))
        if u:
            prog_candidates.append({"id": f"{id_prefix}_prog_0", "url": u, "width": orig_w, "height": orig_h})

    def _build_prog(cand: dict[str, Any]) -> dict[str, Any]:
        if probe_progressive:
            p = probe_mp4_url(client, cand["url"], IG_HEADERS)
        else:
            p = None
        w = (p.width if p and p.width else cand["width"]) or orig_w
        h = (p.height if p and p.height else cand["height"]) or orig_h
        fps = p.fps if p else 0.0
        codec = (p.video_codec if p and p.video_codec else "H.264")
        codec_raw = (p.video_codec_raw if p and p.video_codec_raw else "avc1")
        dur_s = (p.duration_sec if p and p.duration_sec else meta_dur)
        br = p.bitrate_kbps if p else 0
        size_b = p.total_bytes if p else 0
        tier = _tier_label(w, h, fps)
        return {
            "id": cand["id"],
            "label": f"{tier} · 直出 MP4",
            "badge": "单文件直出",
            "note": "含内嵌音轨，高兼容 MP4 无需合流即可直接播放",
            "url": cand["url"],
            "fallbackUrl": "",
            "fallbackUrls": [],
            "isDash": False,
            "ext": "mp4",
            "width": w,
            "height": h,
            "resolution": f"{w}×{h}" if w and h else "",
            "fps": fps,
            "codec": codec,
            "codecRaw": codec_raw,
            "audioCodec": (p.audio_codec if p and p.audio_codec else "AAC"),
            "hasAudio": p.has_audio if p and p.probed else bool(media_obj.get("has_audio", True)),
            "bitrateKbps": br,
            "sizeBytes": size_b,
            "durationSec": round(dur_s, 2),
            "isLossless": False,
            "isFaststart": p.is_faststart if p else True,
            "browserCompatible": codec_raw in ("avc1", "avc3", ""),
            "gearName": cand["id"],
            "source": "instagram_progressive",
            "headers": IG_HEADERS,
            "probed": bool(p and p.probed),
        }

    if prog_candidates:
        if probe_progressive and len(prog_candidates) > 1:
            with ThreadPoolExecutor(max_workers=min(4, len(prog_candidates))) as pool:
                futs = [pool.submit(_build_prog, c) for c in prog_candidates]
                for fut in as_completed(futs):
                    try:
                        streams.append(fut.result())
                    except Exception:
                        continue
        else:
            for c in prog_candidates:
                streams.append(_build_prog(c))

    streams.sort(
        key=lambda s: (
            s["width"] * s["height"],
            round(float(s.get("fps") or 0)),
            s["bitrateKbps"],
            1 if s.get("isDash") else 0,
            s["sizeBytes"],
        ),
        reverse=True,
    )

    if streams:
        top = streams[0]
        top["isLossless"] = True
        top_tier = _tier_label(top["width"], top["height"], float(top.get("fps") or 0))
        top["label"] = f"{'无损合流' if top.get('isDash') else '无水印原画'} · {top_tier}"
        top["badge"] = "最高原画"
        for idx, s in enumerate(streams):
            s["recommended"] = idx == 0

    # Inline browser <video> preview cannot play unmuxed DASH; prefer progressive H.264 MP4
    preview_url = ""
    if streams:
        prog_compat = [s for s in streams if not s.get("isDash") and s.get("browserCompatible")]
        prog_any = [s for s in streams if not s.get("isDash")]
        compat_any = [s for s in streams if s.get("browserCompatible")]
        chosen_prev = (prog_compat or prog_any or compat_any or streams)[0]
        preview_url = chosen_prev["url"]

    if meta_dur <= 0 and streams:
        meta_dur = max((float(s.get("durationSec") or 0) for s in streams), default=0.0)

    audio_info = None
    if best_audio and best_audio.get("url"):
        audio_info = {
            "id": f"{id_prefix}_audio",
            "title": "",
            "author": "",
            "url": best_audio["url"],
            "ext": best_audio["ext"],
            "durationSec": int(round(meta_dur)),
            "label": best_audio["codec"],
            "headers": IG_HEADERS,
        }

    return streams, preview_url, audio_info, meta_dur


def _find_media_in_json(obj: Any, shortcode: str) -> dict[str, Any] | None:
    """Recursively locate Instagram media dict matching shortcode inside Relay/SSR JSON."""
    if isinstance(obj, dict):
        if "xig_polaris_media" in obj and isinstance(obj["xig_polaris_media"], dict):
            cand = obj["xig_polaris_media"].get("if_not_gated_logged_out")
            if isinstance(cand, dict) and (cand.get("code") or cand.get("pk")):
                return cand
        if "xdt_api__v1__media__shortcode__web_info" in obj:
            items = (obj["xdt_api__v1__media__shortcode__web_info"] or {}).get("items") or []
            if items and isinstance(items[0], dict):
                return items[0]
        if "xdt_shortcode_media" in obj and isinstance(obj["xdt_shortcode_media"], dict):
            return obj["xdt_shortcode_media"]
        if "shortcode_media" in obj and isinstance(obj["shortcode_media"], dict):
            return obj["shortcode_media"]

        code_val = obj.get("code") or obj.get("shortcode")
        if code_val == shortcode and (
            "video_versions" in obj
            or "video_dash_manifest" in obj
            or "image_versions2" in obj
            or "carousel_media" in obj
            or "display_url" in obj
            or "video_url" in obj
        ):
            return obj

        for val in obj.values():
            found = _find_media_in_json(val, shortcode)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for item in obj:
            found = _find_media_in_json(item, shortcode)
            if found is not None:
                return found
    return None


def _extract_media_from_html(html: str, shortcode: str) -> dict[str, Any] | None:
    for m in _JSON_SCRIPT_RE.finditer(html):
        raw = m.group(1)
        if not any(
            marker in raw
            for marker in (
                "image_versions2",
                "video_versions",
                "carousel_media",
                "xig_polaris_media",
                "xdt_api__v1__media__shortcode__web_info",
                "xdt_shortcode_media",
                "shortcode_media",
            )
        ):
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        found = _find_media_in_json(data, shortcode)
        if found:
            return found
    return None


def _coerce_classic_media(raw: dict[str, Any]) -> dict[str, Any]:
    """Convert classic GraphQL shortcode_media structure into Polaris/v1 media dict if encountered."""
    if "image_versions2" in raw or "video_versions" in raw or "carousel_media" in raw:
        return raw
    owner = raw.get("owner") or {}
    edges_cap = ((raw.get("edge_media_to_caption") or {}).get("edges")) or []
    cap_text = ((edges_cap[0] or {}).get("node") or {}).get("text") if edges_cap else ""
    dims = raw.get("dimensions") or {}
    out: dict[str, Any] = {
        "code": raw.get("shortcode") or "",
        "pk": str(raw.get("id") or ""),
        "taken_at": raw.get("taken_at_timestamp") or 0,
        "original_width": int(dims.get("width") or 0),
        "original_height": int(dims.get("height") or 0),
        "like_count": ((raw.get("edge_media_preview_like") or raw.get("edge_liked_by") or {}).get("count")) or 0,
        "comment_count": ((raw.get("edge_media_to_parent_comment") or raw.get("edge_media_to_comment") or {}).get("count")) or 0,
        "caption": {"text": cap_text} if cap_text else None,
        "user": {
            "username": owner.get("username") or "",
            "full_name": owner.get("full_name") or "",
            "pk": str(owner.get("id") or ""),
            "profile_pic_url": owner.get("profile_pic_url") or "",
        },
        "video_duration": raw.get("video_duration") or 0,
    }
    sidecar = ((raw.get("edge_sidecar_to_children") or {}).get("edges")) or []
    if sidecar:
        out["media_type"] = 8
        out["carousel_media"] = [_coerce_classic_media(e["node"]) for e in sidecar if isinstance(e, dict) and isinstance(e.get("node"), dict)]
        return out
    if raw.get("is_video") or raw.get("video_url"):
        out["media_type"] = 2
        if raw.get("video_url"):
            out["video_versions"] = [{"type": 101, "url": raw["video_url"], "width": out["original_width"], "height": out["original_height"]}]
    else:
        out["media_type"] = 1
    if raw.get("display_url"):
        out["image_versions2"] = {"candidates": [{"url": raw["display_url"], "width": out["original_width"], "height": out["original_height"]}]}
    return out


def _normalize_ig_media(
    client: httpx.Client,
    media_raw: dict[str, Any],
    shortcode: str,
    resolved_url: str,
    engine: str,
) -> dict[str, Any]:
    media_obj = _coerce_classic_media(media_raw)
    real_code = str(media_obj.get("code") or shortcode)
    user = media_obj.get("user") or {}
    username = str(user.get("username") or "").strip()
    full_name = str(user.get("full_name") or "").strip()
    nickname = full_name or username or "Instagram 用户"

    caption_obj = media_obj.get("caption")
    caption_text = str(caption_obj.get("text") or "") if isinstance(caption_obj, dict) else ""
    clean_caption = re.sub(r"\s+", " ", caption_text).strip()

    carousel_raw = [c for c in (media_obj.get("carousel_media") or []) if isinstance(c, dict)]
    has_top_video = bool(media_obj.get("video_versions") or media_obj.get("video_dash_manifest"))

    # If a carousel has literally 1 video slide, expose full quality picker as video
    if len(carousel_raw) == 1 and (
        carousel_raw[0].get("media_type") == 2
        or carousel_raw[0].get("video_versions")
        or carousel_raw[0].get("video_dash_manifest")
    ):
        media_obj = {**media_obj, **carousel_raw[0], "user": user, "caption": caption_obj}
        carousel_raw = []
        has_top_video = True

    is_carousel = bool(carousel_raw) or int(media_obj.get("media_type") or 0) == 8
    media_type = "images" if (is_carousel or not has_top_video) else "video"

    if clean_caption:
        display_title = clean_caption[:90]
    else:
        kind_label = "Reels" if str(media_obj.get("product_type") or "") == "clips" else ("图集" if is_carousel else ("视频" if media_type == "video" else "照片"))
        display_title = f"{nickname} 的 Instagram {kind_label} ({real_code})"

    cover_url, _, _, _ = _pick_image_urls(
        media_obj.get("image_versions2"),
        fallback_uri=str(media_obj.get("display_uri") or ""),
        orig_w=int(media_obj.get("original_width") or 0),
        orig_h=int(media_obj.get("original_height") or 0),
    )

    images: list[dict[str, Any]] = []
    streams: list[dict[str, Any]] = []
    preview_url = ""
    audio_info: dict[str, Any] | None = None
    duration_ms = 0

    if media_type == "video":
        streams, preview_url, audio_info, dur_sec = _build_ig_video_streams(client, media_obj, id_prefix=f"ig_{real_code}")
        if not streams:
            raise RuntimeError("未获取到可用的 Instagram 无水印视频流")
        duration_ms = int(round(dur_sec * 1000))
        if audio_info:
            audio_info["title"] = display_title
            audio_info["author"] = nickname
    else:
        slides = carousel_raw if carousel_raw else [media_obj]
        for idx, slide in enumerate(slides, start=1):
            sw = int(slide.get("original_width") or 0)
            sh = int(slide.get("original_height") or 0)
            img_url, prev_img, rw, rh = _pick_image_urls(
                slide.get("image_versions2"),
                fallback_uri=str(slide.get("display_uri") or ""),
                orig_w=sw,
                orig_h=sh,
            )
            slide_has_vid = bool(
                slide.get("media_type") == 2 or slide.get("video_versions") or slide.get("video_dash_manifest")
            )
            best_slide_stream: dict[str, Any] | None = None
            live_video_url = ""
            if slide_has_vid:
                s_streams, s_prev, _, _ = _build_ig_video_streams(
                    client,
                    slide,
                    id_prefix=f"ig_{real_code}_{idx}",
                    probe_progressive=False,
                )
                if s_streams:
                    best_slide_stream = s_streams[0]
                    live_video_url = s_prev or best_slide_stream["url"]

            if not img_url and not live_video_url:
                continue
            if not cover_url and img_url:
                cover_url = img_url

            slide_entry: dict[str, Any] = {
                "index": idx,
                "url": img_url,
                "rawUrl": img_url,
                "previewUrl": prev_img or img_url,
                "fallbackUrls": [],
                "width": rw,
                "height": rh,
                "ext": _infer_image_ext(img_url) if img_url else "jpg",
                "isVideo": slide_has_vid and best_slide_stream is not None,
                "liveVideoUrl": live_video_url,
                "headers": IG_HEADERS,
            }
            if best_slide_stream is not None:
                slide_entry["videoStream"] = best_slide_stream
            images.append(slide_entry)

        if not images:
            raise RuntimeError("未获取到可用的 Instagram 图片或视频内容")

    best = streams[0] if streams else None
    share_url = resolved_url if "instagram.com" in resolved_url else f"https://www.instagram.com/p/{real_code}/"

    return {
        "awemeId": real_code,
        "platform": "instagram",
        "platformLabel": "Instagram",
        "title": display_title,
        "shareUrl": share_url,
        "mediaType": media_type,
        "engine": engine,
        "createdAt": int(media_obj.get("taken_at") or 0),
        "durationMs": duration_ms,
        "coverUrl": cover_url,
        "previewUrl": preview_url,
        "author": {
            "nickname": nickname,
            "uniqueId": username,
            "uid": str(user.get("pk") or user.get("id") or ""),
            "avatarUrl": _normalize_https(str(user.get("profile_pic_url") or user.get("profile_image_uri") or "")),
        },
        "stats": {
            "diggCount": max(0, int(media_obj.get("like_count") or 0)),
            "commentCount": max(0, int(media_obj.get("comment_count") or 0)),
            "collectCount": 0,
            "shareCount": 0,
        },
        "streams": streams,
        "images": images,
        "audio": audio_info,
        "bestQuality": (
            {
                "id": best["id"],
                "label": best["label"],
                "resolution": best["resolution"],
                "fps": best["fps"],
                "codec": best["codec"],
                "bitrateKbps": best["bitrateKbps"],
                "sizeBytes": best["sizeBytes"],
                "isLossless": best["isLossless"],
            }
            if best
            else None
        ),
        "hasOriginalMaster": any(s["isLossless"] for s in streams) if media_type == "video" else True,
        "watermarkFree": True,
    }


def _fetch_ruling_reason(client: httpx.Client, media_pk: str) -> str:
    if not media_pk:
        return ""
    try:
        r = client.get(
            "https://www.instagram.com/api/v1/web/get_ruling_for_content/",
            params={"content_type": "MEDIA", "target_id": media_pk},
            headers={
                **IG_HEADERS,
                "X-IG-App-ID": "936619743392459",
                "X-ASBD-ID": "359341",
                "X-IG-WWW-Claim": "0",
                "Origin": "https://www.instagram.com",
            },
            timeout=10.0,
        )
        if r.status_code == 200 and r.text.strip().startswith("{"):
            data = r.json()
            title = str(data.get("title") or "").strip()
            desc = str(data.get("description") or "").strip()
            return ": ".join(x for x in (title, desc) if x)
    except (httpx.HTTPError, ValueError):
        pass
    return ""


def fetch_ig_with_ytdlp(shortcode: str, proxy_url: str = "") -> dict[str, Any] | None:
    """Fallback video/reel parser using locally installed yt-dlp."""
    if not shutil.which("yt-dlp"):
        return None
    url = f"https://www.instagram.com/p/{shortcode}/"
    cmd = ["yt-dlp", "--dump-single-json", "--no-warnings", "--no-download", url]
    if proxy_url:
        cmd.extend(["--proxy", proxy_url])
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 35,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        proc = subprocess.run(cmd, **kwargs)
        if proc.returncode == 0 and proc.stdout.strip().startswith("{"):
            return json.loads(proc.stdout)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        pass
    return None


def normalize_ig_ytdlp(yt: dict[str, Any], shortcode: str, resolved_url: str) -> dict[str, Any]:
    """Normalize yt-dlp Instagram JSON into PureDy schema (videos/reels)."""
    has_ffmpeg = bool(find_ffmpeg())
    dur_sec = float(yt.get("duration") or 0)
    formats = [f for f in (yt.get("formats") or []) if isinstance(f, dict) and f.get("url")]

    audio_fmts = [f for f in formats if f.get("vcodec") == "none" and f.get("acodec") not in (None, "none")]
    audio_fmts.sort(key=lambda f: float(f.get("abr") or f.get("tbr") or 0), reverse=True)
    best_a = audio_fmts[0] if audio_fmts else None

    streams: list[dict[str, Any]] = []
    seen_prog: set[str] = set()
    for f in formats:
        url = _normalize_https(str(f["url"]))
        vcodec = str(f.get("vcodec") or "")
        acodec = str(f.get("acodec") or "")
        w = int(f.get("width") or 0)
        h = int(f.get("height") or 0)
        fps = float(f.get("fps") or 0)
        if vcodec == "none":
            continue
        is_dash = acodec == "none"
        if is_dash and not (has_ffmpeg and best_a):
            continue
        if not is_dash:
            if url in seen_prog:
                continue
            seen_prog.add(url)
        codec_lbl, codec_raw = _codec_info(vcodec) if vcodec else ("H.264", "avc1")
        tbr = float(f.get("tbr") or f.get("vbr") or 0)
        a_tbr = float(best_a.get("abr") or best_a.get("tbr") or 0) if (is_dash and best_a) else 0.0
        total_kbps = int(round(tbr + a_tbr)) if tbr else 0
        size_b = int(f.get("filesize") or f.get("filesize_approx") or 0)
        if not size_b and total_kbps and dur_sec:
            size_b = int(total_kbps * 1000 * dur_sec / 8)
        tier = _tier_label(w, h, fps)
        streams.append(
            {
                "id": f"ig_ytdlp_{f.get('format_id') or len(streams)}",
                "label": f"{tier} · {codec_lbl if is_dash else '直出 MP4'}",
                "badge": "无损合流" if is_dash else "单文件直出",
                "note": "yt-dlp 兜底解析无水印直链",
                "url": url,
                "fallbackUrl": "",
                "fallbackUrls": [],
                "audioUrl": _normalize_https(str(best_a["url"])) if (is_dash and best_a) else "",
                "audioFallbackUrl": "",
                "audioExt": "m4a",
                "isDash": is_dash,
                "ext": "mp4",
                "width": w,
                "height": h,
                "resolution": f"{w}×{h}" if w and h else "",
                "fps": fps,
                "codec": codec_lbl,
                "codecRaw": codec_raw,
                "audioCodec": "AAC",
                "hasAudio": True,
                "bitrateKbps": total_kbps,
                "sizeBytes": size_b,
                "durationSec": round(dur_sec, 2),
                "isLossless": False,
                "isFaststart": True,
                "browserCompatible": (not is_dash) and codec_raw in ("avc1", "avc3", ""),
                "gearName": str(f.get("format_id") or ""),
                "source": "instagram_ytdlp",
                "headers": IG_HEADERS,
                "probed": False,
            }
        )

    streams.sort(
        key=lambda s: (s["width"] * s["height"], round(float(s.get("fps") or 0)), s["bitrateKbps"], s["sizeBytes"]),
        reverse=True,
    )
    if not streams:
        raise RuntimeError("yt-dlp 未获取到可用的 Instagram 视频流")

    streams[0]["isLossless"] = True
    streams[0]["badge"] = "最高原画"
    for i, s in enumerate(streams):
        s["recommended"] = i == 0

    prog = [s for s in streams if not s.get("isDash")]
    preview_url = (prog[0] if prog else streams[0])["url"]
    nick = str(yt.get("uploader") or yt.get("channel") or "Instagram 用户")
    handle = str(yt.get("channel") or "")
    title = str(yt.get("description") or yt.get("title") or f"{nick} ({shortcode})").strip()[:90]
    cover = _normalize_https(str(yt.get("thumbnail") or ""))
    best = streams[0]

    return {
        "awemeId": shortcode,
        "platform": "instagram",
        "platformLabel": "Instagram",
        "title": title,
        "shareUrl": resolved_url,
        "mediaType": "video",
        "engine": "ig_ytdlp",
        "createdAt": int(yt.get("timestamp") or 0),
        "durationMs": int(round(dur_sec * 1000)),
        "coverUrl": cover,
        "previewUrl": preview_url,
        "author": {"nickname": nick, "uniqueId": handle, "uid": str(yt.get("uploader_id") or ""), "avatarUrl": ""},
        "stats": {
            "diggCount": max(0, int(yt.get("like_count") or 0)),
            "commentCount": max(0, int(yt.get("comment_count") or 0)),
            "collectCount": 0,
            "shareCount": 0,
        },
        "streams": streams,
        "images": [],
        "audio": None,
        "bestQuality": {
            "id": best["id"],
            "label": best["label"],
            "resolution": best["resolution"],
            "fps": best["fps"],
            "codec": best["codec"],
            "bitrateKbps": best["bitrateKbps"],
            "sizeBytes": best["sizeBytes"],
            "isLossless": best["isLossless"],
        },
        "hasOriginalMaster": True,
        "watermarkFree": True,
    }


def fetch_ig_item(
    client: httpx.Client,
    shortcode: str,
    resolved_url: str,
    user_cookie: str = "",
    use_ytdlp_fallback: bool = True,
    proxy_url: str = "",
) -> dict[str, Any]:
    cookie_clean = (user_cookie or "").strip()
    media_pk = shortcode_to_pk(shortcode)

    # 1. Authenticated REST API v1 when user supplies Instagram Cookie (sessionid)
    if cookie_clean and "sessionid=" in cookie_clean and media_pk:
        try:
            r_api = client.get(
                f"https://www.instagram.com/api/v1/media/{media_pk}/info/",
                headers={
                    "User-Agent": DESKTOP_UA,
                    "X-IG-App-ID": "936619743392459",
                    "X-ASBD-ID": "359341",
                    "X-IG-WWW-Claim": "0",
                    "Origin": "https://www.instagram.com",
                    "Referer": f"https://www.instagram.com/p/{shortcode}/",
                    "Cookie": cookie_clean,
                },
                timeout=15.0,
            )
            if r_api.status_code == 200 and r_api.text.strip().startswith("{"):
                items = r_api.json().get("items") or []
                if items and isinstance(items[0], dict):
                    return _normalize_ig_media(client, items[0], shortcode, resolved_url, "ig_api_v1+cookie")
        except (httpx.HTTPError, ValueError):
            pass

    # 2. Direct SSR page fetch (no login required for public posts / reels / carousels)
    login_walled = False
    attempts = [
        ("ig_web_ssr", DESKTOP_UA, f"https://www.instagram.com/p/{shortcode}/"),
        ("ig_reel_ssr", DESKTOP_UA, f"https://www.instagram.com/reel/{shortcode}/"),
        ("ig_mobile_ssr", MOBILE_UA, f"https://www.instagram.com/p/{shortcode}/"),
    ]
    for eng_name, ua, target_url in attempts:
        headers = {
            "User-Agent": ua,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Sec-Fetch-Site": "none",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Dest": "document",
        }
        if cookie_clean:
            headers["Cookie"] = cookie_clean
        try:
            resp = client.get(target_url, headers=headers, follow_redirects=True, timeout=18.0)
        except httpx.HTTPError:
            continue
        if "/accounts/login" in str(resp.url):
            login_walled = True
            continue
        if resp.status_code != 200:
            continue
        found = _extract_media_from_html(resp.text, shortcode)
        if found:
            eng = f"{eng_name}+cookie" if cookie_clean else eng_name
            return _normalize_ig_media(client, found, shortcode, resolved_url, eng)

    # 3. yt-dlp fallback (useful for videos/reels if SSR structure shifts)
    if use_ytdlp_fallback:
        yt_info = fetch_ig_with_ytdlp(shortcode, proxy_url=proxy_url)
        if yt_info:
            return normalize_ig_ytdlp(yt_info, shortcode, resolved_url)

    ruling_reason = _fetch_ruling_reason(client, media_pk)
    if ruling_reason:
        raise RuntimeError(f"Instagram 限制访问该内容（{ruling_reason}，可在设置中填入 Instagram Cookie 解锁）")
    if login_walled:
        raise RuntimeError("Instagram 触发登录墙或临时限流（可在设置中填入 Instagram Cookie 后重试）")
    raise RuntimeError("未能解析 Instagram 作品数据（请检查代理网络连通性、确认作品为公开可见或填入 Instagram Cookie）")
