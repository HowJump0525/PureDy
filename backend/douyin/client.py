from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import httpx

from ..mp4_probe import probe_mp4_url
from .extractor import DESKTOP_UA, MOBILE_UA

_ttwid_lock = threading.Lock()
_ttwid_cache: dict[str, Any] = {"value": "", "expires_at": 0.0}

CDN_HEADERS = {
    "User-Agent": DESKTOP_UA,
    "Referer": "https://www.douyin.com/",
    "Accept": "*/*",
}


def get_ttwid(client: httpx.Client) -> str:
    """Register and cache a guest ttwid token from ByteDance union endpoint."""
    now = time.time()
    with _ttwid_lock:
        if _ttwid_cache["value"] and now < _ttwid_cache["expires_at"]:
            return _ttwid_cache["value"]
    try:
        resp = client.post(
            "https://ttwid.bytedance.com/ttwid/union/register/",
            json={
                "region": "cn",
                "aid": 1768,
                "needFid": False,
                "service": "www.ixigua.com",
                "migrate_info": {"ticket": "", "source": "node"},
                "cbUrlProtocol": "https",
                "union": True,
            },
            headers={"User-Agent": DESKTOP_UA, "Content-Type": "application/json"},
            timeout=10.0,
        )
        ttwid = resp.cookies.get("ttwid", "")
        if ttwid:
            with _ttwid_lock:
                _ttwid_cache["value"] = ttwid
                _ttwid_cache["expires_at"] = now + 3600 * 6
            return ttwid
    except httpx.HTTPError:
        pass
    return ""


def _build_cookie_header(user_cookie: str, ttwid: str) -> str:
    parts = [p.strip() for p in (user_cookie or "").split(";") if p.strip()]
    has_ttwid = any(p.startswith("ttwid=") for p in parts)
    if ttwid and not has_ttwid:
        parts.append(f"ttwid={ttwid}")
    return "; ".join(parts)


def _extract_router_data(html: str) -> dict[str, Any] | None:
    patterns = [
        r"window\._ROUTER_DATA\s*=\s*(\{.*?\})\s*</script>",
        r"window\._ROUTER_DATA\s*=\s*(\{.+?\})\s*;\s*</script>",
    ]
    for pat in patterns:
        m = re.search(pat, html, re.DOTALL)
        if m:
            raw = m.group(1).strip().rstrip(";")
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                continue
    return None


def _find_aweme_in_router_data(data: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    loader = data.get("loaderData")
    if not isinstance(loader, dict):
        return None, "无 loaderData"
    for key, val in loader.items():
        if not isinstance(val, dict):
            continue
        if "video" in key or "note" in key or "slides" in key:
            res = val.get("videoInfoRes") or val.get("itemInfoRes") or {}
            if not isinstance(res, dict):
                continue
            item_list = res.get("item_list") or []
            if isinstance(item_list, list) and item_list:
                return item_list[0], ""
            filter_list = res.get("filter_list") or []
            if filter_list:
                reason = ""
                if isinstance(filter_list[0], dict):
                    reason = filter_list[0].get("notice") or filter_list[0].get("detail_msg") or str(filter_list[0].get("reason", ""))
                return None, reason or "作品可能已被删除、设为私密或需要登录查看"
    return None, "页面中未找到作品数据（可能触发风控验证或作品不可见）"


def fetch_share_item(
    client: httpx.Client,
    aweme_id: str,
    hint_type: str = "video",
    user_cookie: str = "",
) -> tuple[dict[str, Any] | None, str, str]:
    """Fetch aweme item via mobile iesdouyin share SSR page (_ROUTER_DATA)."""
    ttwid = get_ttwid(client)
    cookie_header = _build_cookie_header(user_cookie, ttwid)
    headers = {
        "User-Agent": MOBILE_UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Referer": "https://www.iesdouyin.com/",
    }
    if cookie_header:
        headers["Cookie"] = cookie_header

    order = ["note", "video"] if hint_type == "note" else ["video", "note"]
    last_err = ""
    for kind in order:
        url = f"https://www.iesdouyin.com/share/{kind}/{aweme_id}/"
        try:
            resp = client.get(url, headers=headers, follow_redirects=True, timeout=15.0)
        except httpx.HTTPError as exc:
            last_err = f"请求分享页失败：{exc}"
            continue
        if resp.status_code != 200:
            last_err = f"分享页返回 HTTP {resp.status_code}"
            continue
        router_data = _extract_router_data(resp.text)
        if not router_data:
            last_err = "分享页未包含 _ROUTER_DATA（可能触发临时风控验证）"
            continue
        item, err = _find_aweme_in_router_data(router_data)
        if item:
            return item, kind, ""
        last_err = err
    return None, "", last_err


def fetch_web_detail_with_cookie(
    client: httpx.Client,
    aweme_id: str,
    user_cookie: str,
) -> dict[str, Any] | None:
    """Optional enhanced fetch using user-supplied Douyin web Cookie to unlock full bit_rate table."""
    if not (user_cookie or "").strip():
        return None
    ttwid = get_ttwid(client)
    cookie_header = _build_cookie_header(user_cookie, ttwid)
    params = {
        "device_platform": "webapp",
        "aid": "6383",
        "channel": "channel_pc_web",
        "aweme_id": aweme_id,
        "pc_client_type": "1",
        "version_code": "290100",
        "version_name": "29.1.0",
        "cookie_enabled": "true",
        "platform": "PC",
        "downlink": "10",
    }
    headers = {
        "User-Agent": DESKTOP_UA,
        "Referer": f"https://www.douyin.com/video/{aweme_id}",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Cookie": cookie_header,
    }
    try:
        resp = client.get(
            "https://www.douyin.com/aweme/v1/web/aweme/detail/",
            params=params,
            headers=headers,
            timeout=12.0,
        )
        if resp.status_code == 200 and resp.text.strip().startswith("{"):
            payload = resp.json()
            detail = payload.get("aweme_detail")
            if isinstance(detail, dict) and detail.get("aweme_id"):
                return detail
    except (httpx.HTTPError, ValueError):
        pass
    return None


def fetch_with_ytdlp(aweme_id: str, proxy_url: str = "") -> dict[str, Any] | None:
    """Fallback parser using locally installed yt-dlp if Douyin SSR is blocked."""
    if not shutil.which("yt-dlp"):
        return None
    url = f"https://www.douyin.com/video/{aweme_id}"
    cmd = ["yt-dlp", "--dump-single-json", "--no-warnings", "--no-download", url]
    if proxy_url:
        cmd.extend(["--proxy", proxy_url])
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        if proc.returncode == 0 and proc.stdout.strip().startswith("{"):
            return json.loads(proc.stdout)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        pass
    return None


def _pick_best_image_url(img_obj: dict[str, Any] | None) -> str:
    if not isinstance(img_obj, dict):
        return ""
    urls = img_obj.get("url_list") or []
    # Prefer jpeg/png/webp direct high-res URL
    for u in urls:
        if isinstance(u, str) and (".jpeg" in u or ".jpg" in u or ".png" in u):
            return u
    return urls[0] if urls and isinstance(urls[0], str) else ""


def _douyin_play_mirrors(url: str) -> list[str]:
    """Build alternate Douyin play endpoints/lines for resilient redirect resolution."""
    if "/aweme/v1/play/" not in url:
        return [url]
    mirrors = [url]
    if "line=0" in url:
        mirrors.append(url.replace("line=0", "line=1"))
    elif "line=1" in url:
        mirrors.append(url.replace("line=1", "line=0"))
    for host in ("www.iesdouyin.com", "www.douyin.com", "aweme.snssdk.com"):
        swapped = re.sub(r"https?://[^/]+/aweme/v1/play/", f"https://{host}/aweme/v1/play/", url)
        if swapped not in mirrors:
            mirrors.append(swapped)
    return mirrors


def _resolve_redirect_location(client: httpx.Client, url: str) -> str:
    candidates = _douyin_play_mirrors(url)
    for round_idx in range(2):
        for cand in candidates:
            for ua in (MOBILE_UA, DESKTOP_UA):
                try:
                    resp = client.get(cand, headers={"User-Agent": ua}, follow_redirects=False, timeout=10.0)
                    if resp.status_code in (301, 302, 303, 307, 308):
                        loc = resp.headers.get("location", "")
                        if loc and loc.startswith("http") and "/aweme/v1/play/" not in loc:
                            return loc
                except httpx.HTTPError:
                    continue
        if round_idx == 0:
            time.sleep(0.45)
    return url


def _is_raw_master_cdn(url: str) -> bool:
    return (
        "/tos-cn-v-" in url
        or "/tos-alisg-v-" in url
        or ("/tos-useast" in url and "-ve-" not in url)
    )


def _quality_rank_label(width: int, height: int, is_raw: bool) -> str:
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
    return f"无损原画 · {tier}" if is_raw else f"无水印 · {tier}"


def _build_video_streams(
    client: httpx.Client,
    video: dict[str, Any],
    web_detail: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    play_addr = video.get("play_addr") or {}
    uri = play_addr.get("uri") or ""
    raw_urls = play_addr.get("url_list") or []
    meta_w = int(video.get("width") or 0)
    meta_h = int(video.get("height") or 0)
    meta_dur_ms = int(video.get("duration") or 0)

    candidates: list[dict[str, Any]] = []

    if uri:
        # Critical discovery verified against live Douyin CDN:
        # ratio=default returns the un-transcoded raw master file (tos-cn-v-*)
        # with original frame rate (e.g. 60fps HEVC) & ~3x higher bitrate than ratio=1080p (tos-cn-ve-*).
        candidates.extend(
            [
                {
                    "id": "master_default",
                    "hintLabel": "原画母版",
                    "ratio": "default",
                    "url": f"https://aweme.snssdk.com/aweme/v1/play/?video_id={uri}&ratio=default&line=0",
                    "metaCodec": "",
                    "metaBitrate": 0,
                    "gearName": "original_master",
                    "source": "iesdouyin_master",
                },
                {
                    "id": "hd_1080p",
                    "hintLabel": "1080P",
                    "ratio": "1080p",
                    "url": f"https://aweme.snssdk.com/aweme/v1/play/?video_id={uri}&ratio=1080p&line=0",
                    "metaCodec": "",
                    "metaBitrate": 0,
                    "gearName": "1080p",
                    "source": "iesdouyin_play",
                },
                {
                    "id": "sd_720p",
                    "hintLabel": "720P",
                    "ratio": "720p",
                    "url": f"https://aweme.snssdk.com/aweme/v1/play/?video_id={uri}&ratio=720p&line=0",
                    "metaCodec": "",
                    "metaBitrate": 0,
                    "gearName": "720p",
                    "source": "iesdouyin_play",
                },
            ]
        )
    elif raw_urls:
        clean = raw_urls[0].replace("/playwm/", "/play/")
        candidates.append(
            {
                "id": "play_default",
                "hintLabel": "无水印",
                "ratio": "default",
                "url": clean,
                "metaCodec": "",
                "metaBitrate": 0,
                "gearName": "play_addr",
                "source": "iesdouyin_fallback",
            }
        )

    # Merge any extra streams unlocked via Cookie Web Detail bit_rate table
    for source_item in (video, (web_detail or {}).get("video") or {}):
        bit_rates = source_item.get("bit_rate") or []
        for idx, br in enumerate(bit_rates):
            if not isinstance(br, dict):
                continue
            b_play = br.get("play_addr") or {}
            b_urls = b_play.get("url_list") or []
            if not b_urls:
                continue
            u = b_urls[0].replace("/playwm/", "/play/")
            gear = str(br.get("gear_name") or f"gear_{idx}")
            is_h265 = int(br.get("is_bytevc1") or 0) == 1
            candidates.append(
                {
                    "id": f"br_{gear}_{'hevc' if is_h265 else 'h264'}_{idx}",
                    "hintLabel": gear,
                    "ratio": gear,
                    "url": u,
                    "metaCodec": "H.265 / HEVC" if is_h265 else "H.264",
                    "metaBitrate": int((br.get("bit_rate") or 0) / 1000),
                    "gearName": gear,
                    "source": "web_bit_rate",
                    "metaWidth": int(b_play.get("width") or 0),
                    "metaHeight": int(b_play.get("height") or 0),
                }
            )

    def resolve_and_probe(cand: dict[str, Any]) -> dict[str, Any] | None:
        direct_url = cand["url"]
        if "aweme.snssdk.com/aweme/v1/play/" in direct_url:
            direct_url = _resolve_redirect_location(client, direct_url)
        probe = probe_mp4_url(client, direct_url, CDN_HEADERS)
        if probe.total_bytes == 0 and "douyinvod.com" not in direct_url and "snssdk.com" not in direct_url:
            return None

        is_raw = _is_raw_master_cdn(direct_url)
        width = probe.width or cand.get("metaWidth") or meta_w
        height = probe.height or cand.get("metaHeight") or meta_h
        codec = probe.video_codec or cand.get("metaCodec") or "MP4"
        duration_sec = probe.duration_sec or (meta_dur_ms / 1000.0 if meta_dur_ms else 0.0)
        bitrate_kbps = probe.bitrate_kbps or cand.get("metaBitrate") or 0
        fps = probe.fps
        if is_raw:
            note = "字节 TOS 未转码原始母版，无水印直出"
            badge = "原画母版"
        elif "H.264" in codec:
            note = "无水印转码流，浏览器与剪辑软件通用兼容"
            badge = "高兼容"
        else:
            note = "无水印高清流"
            badge = "高清"

        return {
            "id": cand["id"],
            "label": _quality_rank_label(width, height, is_raw),
            "badge": badge,
            "note": note,
            "url": direct_url,
            "fallbackUrl": cand["url"],
            "fallbackUrls": _douyin_play_mirrors(cand["url"]),
            "ext": "mp4",
            "width": width,
            "height": height,
            "resolution": f"{width}×{height}" if width and height else "",
            "fps": fps,
            "codec": codec,
            "codecRaw": probe.video_codec_raw,
            "audioCodec": probe.audio_codec or ("AAC" if probe.has_audio else ""),
            "hasAudio": probe.has_audio if probe.probed else True,
            "bitrateKbps": bitrate_kbps,
            "sizeBytes": probe.total_bytes,
            "durationSec": round(duration_sec, 2),
            "isLossless": is_raw,
            "isFaststart": probe.is_faststart,
            "browserCompatible": probe.video_codec_raw in ("avc1", "avc3", ""),
            "gearName": cand["gearName"],
            "source": cand["source"],
            "headers": CDN_HEADERS,
            "probed": probe.probed,
        }

    # Resolve & probe concurrently (keep parse latency low ~0.8-1.5s)
    # Cap web_bit_rate extra candidates to top 6 so we don't spam CDN.
    if len(candidates) > 9:
        base = candidates[:3]
        extras = sorted(candidates[3:], key=lambda c: c.get("metaBitrate", 0), reverse=True)[:6]
        candidates = base + extras

    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=min(6, max(1, len(candidates)))) as pool:
        futures = [pool.submit(resolve_and_probe, c) for c in candidates]
        for fut in as_completed(futures):
            try:
                item = fut.result()
                if item:
                    results.append(item)
            except Exception:
                continue

    # Deduplicate by (sizeBytes, width, height, codecRaw) keeping raw/preferred first
    seen: set[tuple[Any, ...]] = set()
    deduped: list[dict[str, Any]] = []
    results.sort(
        key=lambda s: (
            1 if s["isLossless"] else 0,
            s["width"] * s["height"],
            s["fps"],
            s["bitrateKbps"],
            s["sizeBytes"],
        ),
        reverse=True,
    )
    for s in results:
        if s["sizeBytes"] > 0:
            sig = (s["sizeBytes"], s["width"], s["height"], s["codecRaw"])
            if sig in seen:
                continue
            seen.add(sig)
        deduped.append(s)

    # Disambiguate labels if multiple entries share the same base label
    counts: dict[str, int] = {}
    for s in deduped:
        counts[s["label"]] = counts.get(s["label"], 0) + 1
    for s in deduped:
        if counts[s["label"]] > 1:
            fps_tag = f" {round(s['fps'])}fps" if s["fps"] else ""
            s["label"] = f"{s['label']} ({s['codec']}{fps_tag})"

    # Ensure top item is marked recommended; if no tos-cn-v- detected, still mark highest stream clearly
    for idx, s in enumerate(deduped):
        s["recommended"] = idx == 0

    return deduped


def normalize_item(
    client: httpx.Client,
    item: dict[str, Any],
    share_url: str,
    web_detail: dict[str, Any] | None = None,
    engine: str = "iesdouyin_ssr",
) -> dict[str, Any]:
    aweme_id = str(item.get("aweme_id") or "")
    author_raw = item.get("author") or {}
    stats_raw = item.get("statistics") or {}
    video_raw = item.get("video") or {}
    music_raw = item.get("music") or {}
    images_raw = item.get("images") or []

    media_type = "images" if (isinstance(images_raw, list) and len(images_raw) > 0) else "video"

    cover_url = (
        _pick_best_image_url(video_raw.get("origin_cover"))
        or _pick_best_image_url(video_raw.get("cover"))
        or _pick_best_image_url(video_raw.get("dynamic_cover"))
    )

    streams: list[dict[str, Any]] = []
    images: list[dict[str, Any]] = []

    if media_type == "images":
        for idx, img in enumerate(images_raw):
            if not isinstance(img, dict):
                continue
            img_url = _pick_best_image_url(img)
            if not cover_url and img_url:
                cover_url = img_url
            live_video = img.get("video") or {}
            live_url = ""
            if isinstance(live_video, dict):
                lp = live_video.get("play_addr") or {}
                l_uri = lp.get("uri") or ""
                if l_uri:
                    live_url = f"https://aweme.snssdk.com/aweme/v1/play/?video_id={l_uri}&ratio=default&line=0"
                elif lp.get("url_list"):
                    live_url = lp["url_list"][0].replace("/playwm/", "/play/")
            images.append(
                {
                    "index": idx + 1,
                    "url": img_url,
                    "width": int(img.get("width") or 0),
                    "height": int(img.get("height") or 0),
                    "ext": "webp" if ".webp" in img_url else ("png" if ".png" in img_url else "jpg"),
                    "liveVideoUrl": live_url,
                    "headers": CDN_HEADERS,
                }
            )
    else:
        streams = _build_video_streams(client, video_raw, web_detail=web_detail)

    # Audio stream (music)
    audio_info: dict[str, Any] | None = None
    music_play = music_raw.get("play_url") or {}
    music_urls = music_play.get("url_list") or []
    if music_urls:
        audio_url = music_urls[0]
        ext = "m4a" if ".m4a" in audio_url.lower() else "mp3"
        audio_info = {
            "id": f"audio_{music_raw.get('mid') or aweme_id}",
            "title": music_raw.get("title") or "视频原声",
            "author": music_raw.get("author") or author_raw.get("nickname") or "",
            "url": audio_url,
            "ext": ext,
            "durationSec": int(music_raw.get("duration") or 0),
            "headers": CDN_HEADERS,
        }

    # Choose preview stream: prefer browser-compatible H.264 + faststart (moov at head)
    # for instant inline playback, while keeping lossless raw master as default download.
    preview_url = ""
    if streams:
        fast_h264 = [s for s in streams if s.get("browserCompatible") and s.get("isFaststart")]
        h264_streams = [s for s in streams if s.get("browserCompatible")]
        preview_target = fast_h264[0] if fast_h264 else (h264_streams[0] if h264_streams else streams[0])
        preview_url = preview_target["url"]

    best = streams[0] if streams else None
    desc = (item.get("desc") or "").strip() or f"抖音作品_{aweme_id}"
    create_ts = int(item.get("create_time") or 0)

    return {
        "awemeId": aweme_id,
        "platform": "douyin",
        "platformLabel": "抖音",
        "title": desc,
        "shareUrl": share_url,
        "mediaType": media_type,
        "engine": engine,
        "createdAt": create_ts,
        "durationMs": int(video_raw.get("duration") or 0),
        "coverUrl": cover_url,
        "previewUrl": preview_url,
        "author": {
            "nickname": author_raw.get("nickname") or "未知作者",
            "uniqueId": author_raw.get("unique_id") or author_raw.get("short_id") or "",
            "uid": str(author_raw.get("uid") or ""),
            "avatarUrl": _pick_best_image_url(author_raw.get("avatar_thumb"))
            or _pick_best_image_url(author_raw.get("avatar_medium")),
        },
        "stats": {
            "diggCount": int(stats_raw.get("digg_count") or 0),
            "commentCount": int(stats_raw.get("comment_count") or 0),
            "shareCount": int(stats_raw.get("share_count") or 0),
            "collectCount": int(stats_raw.get("collect_count") or 0),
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
        "hasOriginalMaster": any(s["isLossless"] for s in streams),
        "watermarkFree": True,
    }


def normalize_ytdlp(info: dict[str, Any], share_url: str, aweme_id: str) -> dict[str, Any]:
    formats = info.get("formats") or []
    streams: list[dict[str, Any]] = []
    for idx, fmt in enumerate(formats):
        u = fmt.get("url") or ""
        if not u:
            continue
        vcodec = fmt.get("vcodec") or ""
        if vcodec == "none":
            continue
        w = int(fmt.get("width") or 0)
        h = int(fmt.get("height") or 0)
        tbr = int(fmt.get("tbr") or 0)
        is_raw = _is_raw_master_cdn(u)
        codec_label = "H.265 / HEVC" if ("hvc" in vcodec or "hev" in vcodec or "bytevc1" in str(fmt.get("format_note", "")).lower()) else ("H.264" if "avc" in vcodec else vcodec.upper())
        streams.append(
            {
                "id": f"ytdlp_{fmt.get('format_id') or idx}",
                "label": _quality_rank_label(w, h, is_raw),
                "badge": "原画母版" if is_raw else "无水印",
                "note": "通过 yt-dlp 兜底引擎解析",
                "url": u,
                "fallbackUrl": u,
                "ext": fmt.get("ext") or "mp4",
                "width": w,
                "height": h,
                "resolution": f"{w}×{h}" if w and h else "",
                "fps": float(fmt.get("fps") or 0),
                "codec": codec_label,
                "codecRaw": vcodec,
                "audioCodec": fmt.get("acodec") or "",
                "hasAudio": (fmt.get("acodec") or "") != "none",
                "bitrateKbps": tbr,
                "sizeBytes": int(fmt.get("filesize") or fmt.get("filesize_approx") or 0),
                "durationSec": float(info.get("duration") or 0),
                "isLossless": is_raw,
                "isFaststart": False,
                "browserCompatible": "avc" in vcodec,
                "gearName": str(fmt.get("format_id") or idx),
                "source": "yt_dlp",
                "headers": fmt.get("http_headers") or CDN_HEADERS,
                "probed": False,
            }
        )
    streams.sort(key=lambda s: (1 if s["isLossless"] else 0, s["width"] * s["height"], s["bitrateKbps"]), reverse=True)
    for idx, s in enumerate(streams):
        s["recommended"] = idx == 0
    best = streams[0] if streams else None
    return {
        "awemeId": str(info.get("id") or aweme_id),
        "platform": "douyin",
        "platformLabel": "抖音",
        "title": info.get("title") or info.get("description") or f"抖音作品_{aweme_id}",
        "shareUrl": share_url,
        "mediaType": "video",
        "engine": "yt_dlp",
        "createdAt": int(info.get("timestamp") or 0),
        "durationMs": int((info.get("duration") or 0) * 1000),
        "coverUrl": info.get("thumbnail") or "",
        "previewUrl": best["url"] if best else "",
        "author": {
            "nickname": info.get("uploader") or "未知作者",
            "uniqueId": info.get("uploader_id") or "",
            "uid": "",
            "avatarUrl": "",
        },
        "stats": {
            "diggCount": int(info.get("like_count") or 0),
            "commentCount": int(info.get("comment_count") or 0),
            "shareCount": int(info.get("repost_count") or 0),
            "collectCount": 0,
        },
        "streams": streams,
        "images": [],
        "audio": None,
        "bestQuality": best,
        "hasOriginalMaster": any(s["isLossless"] for s in streams),
        "watermarkFree": True,
    }
