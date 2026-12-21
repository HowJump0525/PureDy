from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import httpx

from ..mp4_probe import probe_mp4_url
from .extractor import DESKTOP_UA, MOBILE_UA

XHS_HEADERS = {
    "User-Agent": DESKTOP_UA,
    "Referer": "https://www.xiaohongshu.com/",
    "Accept": "*/*",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

ORIGIN_VIDEO_HOSTS = (
    "https://sns-video-bd.xhscdn.com/",
    "https://sns-video-hw.xhscdn.com/",
    "https://sns-video-al.xhscdn.com/",
)

ORIGIN_IMG_HOSTS = (
    "https://sns-img-bd.xhscdn.com/",
    "https://sns-img-hw.xhscdn.com/",
    "https://sns-img-qc.xhscdn.com/",
)


def _normalize_https(url: str) -> str:
    if not url:
        return ""
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("http://"):
        return "https://" + url[7:]
    return url


def _parse_stat_count(val: Any) -> int:
    if isinstance(val, (int, float)):
        return int(val)
    text = str(val or "").strip().replace("+", "").replace(",", "")
    if not text:
        return 0
    try:
        if text.endswith("亿"):
            return int(float(text[:-1]) * 100_000_000)
        if text.endswith("万"):
            return int(float(text[:-1]) * 10_000)
        return int(float(text))
    except ValueError:
        return 0


def _extract_initial_state(html: str) -> dict[str, Any] | None:
    m = re.search(r"window\.__INITIAL_STATE__\s*=\s*(\{.*?\})\s*</script>", html, re.DOTALL)
    if not m:
        return None
    raw = m.group(1).strip().rstrip(";")
    # Replace JS `undefined` values carefully (matches `:undefined`, `,undefined`, `[undefined`)
    cleaned = re.sub(r"(?<=[:\[,])\s*undefined\b", "null", raw)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        return None


def _extract_note_object(state: dict[str, Any], note_id: str) -> dict[str, Any] | None:
    # Mobile H5 layout: noteData.data.noteData
    nd = ((state.get("noteData") or {}).get("data") or {}).get("noteData")
    if isinstance(nd, dict) and (nd.get("noteId") or nd.get("imageList") or nd.get("video")):
        return nd

    # Desktop layout: note.noteDetailMap[noteId].note
    ndm = (state.get("note") or {}).get("noteDetailMap") or {}
    if isinstance(ndm, dict) and ndm:
        entry = ndm.get(note_id)
        if not isinstance(entry, dict):
            entry = next(iter(ndm.values()), {})
        note = entry.get("note") if isinstance(entry, dict) else None
        if isinstance(note, dict) and (note.get("noteId") or note.get("imageList") or note.get("video")):
            return note
    return None


def _extract_image_token(img: dict[str, Any]) -> str:
    """Extract raw lossless storage path (e.g. spectrum/1040g34o... or 1040g2sg...)."""
    fid = str(img.get("fileId") or "").strip().lstrip("/")
    if fid:
        return fid
    tid = str(img.get("traceId") or "").strip().lstrip("/")
    if tid:
        return tid
    for raw in [img.get("urlDefault"), img.get("url")] + [
        (it or {}).get("url") for it in (img.get("infoList") or []) if isinstance(it, dict)
    ]:
        if not raw or not isinstance(raw, str):
            continue
        clean = raw.split("!", 1)[0].split("?", 1)[0]
        m = re.search(r"/(spectrum/[0-9a-zA-Z]+|[0-9a-zA-Z]{20,})$", clean)
        if m:
            return m.group(1)
    return ""


def _pick_live_video_url(img: dict[str, Any]) -> str:
    if not img.get("livePhoto"):
        return ""
    stream = img.get("stream") or {}
    if not isinstance(stream, dict):
        return ""
    for key in ("h264", "h265", "av1"):
        lst = stream.get(key) or []
        if isinstance(lst, list) and lst and isinstance(lst[0], dict):
            u = lst[0].get("masterUrl") or ""
            if u:
                return _normalize_https(u)
            backups = lst[0].get("backupUrls") or []
            if backups:
                return _normalize_https(backups[0])
    return ""


def _probe_accessible(client: httpx.Client, url: str) -> tuple[bool, int]:
    try:
        with client.stream(
            "GET", url, headers={**XHS_HEADERS, "Range": "bytes=0-15"}, follow_redirects=True, timeout=8.0
        ) as resp:
            if resp.status_code in (200, 206):
                cr = resp.headers.get("content-range", "")
                total = int(cr.rsplit("/", 1)[-1]) if "/" in cr and cr.rsplit("/", 1)[-1].isdigit() else 0
                if not total:
                    cl = resp.headers.get("content-length", "")
                    total = int(cl) if cl.isdigit() else 0
                return True, total
    except httpx.HTTPError:
        pass
    return False, 0


def _quality_tier_label(width: int, height: int, is_origin: bool) -> str:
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
    return f"无损原画 · {tier}" if is_origin else f"无水印 · {tier}"


def _build_xhs_video_streams(
    client: httpx.Client,
    video_raw: dict[str, Any],
    duration_sec: float,
) -> tuple[list[dict[str, Any]], str]:
    streams: list[dict[str, Any]] = []
    origin_key = str(((video_raw.get("consumer") or {}).get("originVideoKey")) or "").strip().lstrip("/")
    candidates: list[dict[str, Any]] = []

    if origin_key:
        primary_origin = f"{ORIGIN_VIDEO_HOSTS[0]}{origin_key}"
        backup_origins = [f"{h}{origin_key}" for h in ORIGIN_VIDEO_HOSTS[1:]]
        candidates.append(
            {
                "id": "xhs_origin",
                "url": primary_origin,
                "fallbackUrls": backup_origins,
                "isOrigin": True,
                "metaWidth": 0,
                "metaHeight": 0,
                "metaFps": 0.0,
                "metaCodec": "",
                "metaSize": 0,
                "metaBitrate": 0,
                "metaDur": duration_sec,
            }
        )

    st_map = ((video_raw.get("media") or {}).get("stream")) or {}
    for codec_key in ("h264", "h265", "av1"):
        for idx, entry in enumerate(st_map.get(codec_key) or []):
            if not isinstance(entry, dict):
                continue
            master = _normalize_https(str(entry.get("masterUrl") or ""))
            if not master:
                continue
            backups = [_normalize_https(str(u)) for u in (entry.get("backupUrls") or []) if u]
            c_raw = str(entry.get("videoCodec") or codec_key).lower()
            c_lbl = "H.265 / HEVC" if ("hevc" in c_raw or "h265" in c_raw or "hvc" in c_raw) else ("AV1" if "av1" in c_raw else "H.264")
            dur_s = float(entry.get("duration") or 0) / 1000.0 if entry.get("duration") else duration_sec
            br_kbps = int((entry.get("avgBitrate") or entry.get("videoBitrate") or 0) / 1000)
            candidates.append(
                {
                    "id": f"xhs_{codec_key}_{idx}",
                    "url": master,
                    "fallbackUrls": backups,
                    "isOrigin": False,
                    "metaWidth": int(entry.get("width") or 0),
                    "metaHeight": int(entry.get("height") or 0),
                    "metaFps": float(entry.get("fps") or 0),
                    "metaCodec": c_lbl,
                    "metaCodecRaw": "hvc1" if "HEVC" in c_lbl else ("av01" if c_lbl == "AV1" else "avc1"),
                    "metaSize": int(entry.get("size") or 0),
                    "metaBitrate": br_kbps,
                    "metaDur": dur_s,
                }
            )

    def probe_candidate(cand: dict[str, Any]) -> dict[str, Any] | None:
        urls_to_try = [cand["url"]] + [u for u in cand.get("fallbackUrls", []) if u]
        chosen_url = ""
        probe = None
        for u in urls_to_try:
            p = probe_mp4_url(client, u, XHS_HEADERS)
            if p.total_bytes > 0 or p.probed:
                chosen_url = u
                probe = p
                break
        if not chosen_url or probe is None:
            return None
        if cand["isOrigin"] and probe.content_type and probe.content_type.startswith("text/"):
            return None

        remaining = [u for u in urls_to_try if u != chosen_url]
        w = probe.width or cand["metaWidth"]
        h = probe.height or cand["metaHeight"]
        fps = probe.fps or cand["metaFps"]
        codec = probe.video_codec or cand["metaCodec"] or "MP4"
        codec_raw = probe.video_codec_raw or cand.get("metaCodecRaw", "")
        size = probe.total_bytes or cand["metaSize"]
        dur_s = probe.duration_sec or cand["metaDur"]
        br = probe.bitrate_kbps or cand["metaBitrate"]
        is_origin = bool(cand["isOrigin"])

        return {
            "id": cand["id"],
            "label": _quality_tier_label(w, h, is_origin),
            "badge": "原画母版" if is_origin else ("高兼容" if codec_raw in ("avc1", "avc3") else "高清"),
            "note": "小红书原始上传母版，无水印、零二次转码" if is_origin else "小红书无水印转码流",
            "url": chosen_url,
            "fallbackUrl": remaining[0] if remaining else "",
            "fallbackUrls": remaining,
            "isDash": False,
            "ext": "mp4",
            "width": w,
            "height": h,
            "resolution": f"{w}×{h}" if w and h else "",
            "fps": fps,
            "codec": codec,
            "codecRaw": codec_raw,
            "audioCodec": probe.audio_codec or ("AAC" if probe.has_audio else ""),
            "hasAudio": probe.has_audio if probe.probed else True,
            "bitrateKbps": br,
            "sizeBytes": size,
            "durationSec": round(dur_s, 2),
            "isLossless": is_origin,
            "isFaststart": probe.is_faststart,
            "browserCompatible": codec_raw in ("avc1", "avc3", ""),
            "gearName": "origin" if is_origin else cand["id"],
            "source": "xhs_origin" if is_origin else "xhs_stream",
            "headers": XHS_HEADERS,
            "probed": probe.probed,
        }

    with ThreadPoolExecutor(max_workers=min(5, max(1, len(candidates)))) as pool:
        futs = [pool.submit(probe_candidate, c) for c in candidates]
        for fut in as_completed(futs):
            try:
                res = fut.result()
                if res:
                    streams.append(res)
            except Exception:
                continue

    streams.sort(
        key=lambda s: (
            1 if s["isLossless"] else 0,
            s["width"] * s["height"],
            s["fps"],
            s["bitrateKbps"],
            s["sizeBytes"],
        ),
        reverse=True,
    )
    for idx, s in enumerate(streams):
        s["recommended"] = idx == 0

    preview_url = ""
    if streams:
        fast_h264 = [s for s in streams if s.get("browserCompatible") and s.get("isFaststart")]
        h264_any = [s for s in streams if s.get("browserCompatible")]
        preview_url = (fast_h264[0] if fast_h264 else (h264_any[0] if h264_any else streams[0]))["url"]

    return streams, preview_url


def fetch_xhs_item(
    client: httpx.Client,
    resolved_url: str,
    note_id: str,
    user_cookie: str = "",
) -> dict[str, Any]:
    note_obj: dict[str, Any] | None = None
    engine = "xhs_ssr"

    attempts = [
        ("xhs_h5_ssr", MOBILE_UA, resolved_url),
        ("xhs_web_ssr", DESKTOP_UA, resolved_url),
    ]
    if f"/discovery/item/{note_id}" not in resolved_url:
        attempts.append(("xhs_h5_ssr", MOBILE_UA, f"https://www.xiaohongshu.com/discovery/item/{note_id}"))

    for eng_name, ua, target_url in attempts:
        headers = {
            "User-Agent": ua,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Referer": "https://www.xiaohongshu.com/",
        }
        if (user_cookie or "").strip():
            headers["Cookie"] = user_cookie.strip()
        try:
            resp = client.get(target_url, headers=headers, follow_redirects=True, timeout=15.0)
        except httpx.HTTPError:
            continue
        if resp.status_code != 200:
            continue
        state = _extract_initial_state(resp.text)
        if not state:
            continue
        found = _extract_note_object(state, note_id)
        if found:
            note_obj = found
            engine = f"{eng_name}+cookie" if (user_cookie or "").strip() else eng_name
            break

    if not note_obj:
        raise RuntimeError("未能解析小红书笔记数据（链接可能已过期、需重新分享或需要填入小红书 Cookie）")

    raw_type = str(note_obj.get("type") or "normal").lower()
    has_video = raw_type == "video" or bool(note_obj.get("video"))
    media_type = "video" if has_video else "images"

    imgs_raw = note_obj.get("imageList") or []
    images: list[dict[str, Any]] = []
    cover_url = ""

    for idx, im in enumerate(imgs_raw):
        if not isinstance(im, dict):
            continue
        token = _extract_image_token(im)
        fallback_h5 = _normalize_https(str(im.get("urlDefault") or im.get("url") or ""))
        if not fallback_h5:
            info_list = im.get("infoList") or []
            if info_list and isinstance(info_list[0], dict):
                fallback_h5 = _normalize_https(str(info_list[0].get("url") or ""))

        if token:
            raw_url = f"{ORIGIN_IMG_HOSTS[0]}{token}"
            png_url = f"https://ci.xiaohongshu.com/{token}?imageView2/2/w/0/format/png"
            jpg_url = f"https://ci.xiaohongshu.com/{token}?imageView2/2/w/0/format/jpg"
            backups = [f"{h}{token}" for h in ORIGIN_IMG_HOSTS[1:]]
            if fallback_h5:
                backups.append(fallback_h5)
            # Use lossless original URL directly; PNG/JPG variants provided for user choice
            best_url = raw_url
            ext = "webp"
        else:
            best_url = fallback_h5
            png_url = ""
            jpg_url = fallback_h5
            backups = []
            ext = "jpg" if ".jpg" in fallback_h5.lower() or "jpg" in fallback_h5.lower() else "webp"

        if not best_url:
            continue
        if not cover_url:
            cover_url = jpg_url or best_url

        images.append(
            {
                "index": idx + 1,
                "url": best_url,
                "rawUrl": best_url,
                "pngUrl": png_url,
                "jpgUrl": jpg_url,
                "previewUrl": jpg_url or fallback_h5 or best_url,
                "fallbackUrls": backups,
                "width": int(im.get("width") or 0),
                "height": int(im.get("height") or 0),
                "ext": ext,
                "liveVideoUrl": _pick_live_video_url(im),
                "headers": XHS_HEADERS,
            }
        )

    cover_raw = note_obj.get("cover") or {}
    if not cover_url and isinstance(cover_raw, dict):
        ctoken = _extract_image_token(cover_raw)
        if ctoken:
            cover_url = f"https://ci.xiaohongshu.com/{ctoken}?imageView2/2/w/0/format/jpg"
        else:
            cover_url = _normalize_https(str(cover_raw.get("urlDefault") or cover_raw.get("url") or ""))

    streams: list[dict[str, Any]] = []
    preview_url = ""
    duration_ms = 0
    if has_video:
        vid_raw = note_obj.get("video") or {}
        capa_dur = int(((vid_raw.get("capa") or {}).get("duration")) or 0)
        duration_ms = capa_dur * 1000
        streams, preview_url = _build_xhs_video_streams(client, vid_raw, float(capa_dur))
        if not streams:
            raise RuntimeError("未获取到可用的小红书无水印视频流")
        if streams[0].get("durationSec"):
            duration_ms = int(float(streams[0]["durationSec"]) * 1000)

    user = note_obj.get("user") or {}
    interact = note_obj.get("interactInfo") or {}
    title = str(note_obj.get("title") or "").strip()
    desc = str(note_obj.get("desc") or "").strip()
    if title and desc and desc != title:
        display_title = title
    else:
        display_title = title or re.sub(r"\[话题\]#", "", desc).strip()[:80] or f"小红书笔记_{note_id}"

    best = streams[0] if streams else None
    real_id = str(note_obj.get("noteId") or note_id)
    share_url = resolved_url if "xiaohongshu.com" in resolved_url else f"https://www.xiaohongshu.com/explore/{real_id}"

    return {
        "awemeId": real_id,
        "platform": "xiaohongshu",
        "platformLabel": "小红书",
        "title": display_title,
        "shareUrl": share_url,
        "mediaType": media_type,
        "engine": engine,
        "createdAt": int((note_obj.get("time") or 0) / 1000) if note_obj.get("time") else 0,
        "durationMs": duration_ms,
        "coverUrl": cover_url,
        "previewUrl": preview_url,
        "author": {
            "nickname": str(user.get("nickName") or user.get("nickname") or "未知作者"),
            "uniqueId": str(user.get("userId") or ""),
            "uid": str(user.get("userId") or ""),
            "avatarUrl": _normalize_https(str(user.get("avatar") or "")),
        },
        "stats": {
            "diggCount": _parse_stat_count(interact.get("likedCount")),
            "commentCount": _parse_stat_count(interact.get("commentCount")),
            "collectCount": _parse_stat_count(interact.get("collectedCount")),
            "shareCount": _parse_stat_count(interact.get("shareCount")),
        },
        "streams": streams,
        "images": images,
        "audio": None,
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
        "hasOriginalMaster": any(s["isLossless"] for s in streams) if has_video else True,
        "watermarkFree": True,
    }
