from __future__ import annotations

import hashlib
import threading
import time
import urllib.parse
from functools import reduce
from typing import Any

import httpx

from ..ffmpeg_util import find_ffmpeg
from .extractor import DESKTOP_UA

BILI_HEADERS = {
    "User-Agent": DESKTOP_UA,
    "Referer": "https://www.bilibili.com/",
    "Accept": "*/*",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49,
    33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40,
    61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11,
    36, 20, 34, 44, 52,
]

QN_LABELS = {
    127: "8K 超高清",
    126: "杜比视界",
    125: "HDR 真彩",
    120: "4K 超清",
    116: "1080P60",
    112: "1080P+ 高码率",
    80: "1080P 高清",
    74: "720P60",
    64: "720P 高清",
    32: "480P 清晰",
    16: "360P 流畅",
}

AUDIO_LABELS = {
    30251: ("Hi-Res 无损", "FLAC"),
    30250: ("杜比全景声", "E-AC-3"),
    30280: ("192K 高音质", "AAC"),
    30232: ("132K 标准", "AAC"),
    30216: ("64K 流畅", "AAC"),
}

_cache_lock = threading.Lock()
_guest_cache: dict[str, Any] = {
    "buvid3": "",
    "buvid4": "",
    "img_key": "",
    "sub_key": "",
    "expires_at": 0.0,
}


def _normalize_https(url: str) -> str:
    if not url:
        return ""
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("http://"):
        return "https://" + url[7:]
    return url


def _codec_label(codecs_str: str) -> tuple[str, str]:
    low = (codecs_str or "").lower()
    if low.startswith("avc"):
        return "H.264", "avc1"
    if low.startswith(("hev", "hvc")):
        return "H.265 / HEVC", "hvc1"
    if low.startswith("av01"):
        return "AV1", "av01"
    return (codecs_str or "MP4").upper(), low.split(".")[0] or "mp4"


def _ensure_guest_tokens(client: httpx.Client) -> dict[str, str]:
    now = time.time()
    with _cache_lock:
        if _guest_cache["img_key"] and _guest_cache["sub_key"] and now < _guest_cache["expires_at"]:
            return dict(_guest_cache)

    buvid3 = ""
    buvid4 = ""
    img_key = ""
    sub_key = ""

    try:
        r_spi = client.get("https://api.bilibili.com/x/frontend/finger/spi", headers=BILI_HEADERS, timeout=10.0)
        if r_spi.status_code == 200:
            spi = (r_spi.json().get("data") or {})
            buvid3 = spi.get("b_3") or ""
            buvid4 = spi.get("b_4") or ""
    except (httpx.HTTPError, ValueError):
        pass

    try:
        r_nav = client.get("https://api.bilibili.com/x/web-interface/nav", headers=BILI_HEADERS, timeout=10.0)
        if r_nav.status_code == 200:
            wbi = ((r_nav.json().get("data") or {}).get("wbi_img") or {})
            img_url = wbi.get("img_url") or ""
            sub_url = wbi.get("sub_url") or ""
            if img_url and sub_url:
                img_key = img_url.rsplit("/", 1)[-1].split(".")[0]
                sub_key = sub_url.rsplit("/", 1)[-1].split(".")[0]
    except (httpx.HTTPError, ValueError):
        pass

    with _cache_lock:
        _guest_cache.update(
            {
                "buvid3": buvid3,
                "buvid4": buvid4,
                "img_key": img_key,
                "sub_key": sub_key,
                "expires_at": now + 3600 * 3,
            }
        )
        return dict(_guest_cache)


def _build_cookie_header(user_cookie: str, tokens: dict[str, str]) -> str:
    parts = [p.strip() for p in (user_cookie or "").split(";") if p.strip()]
    existing_keys = {p.split("=", 1)[0].strip() for p in parts if "=" in p}
    if tokens.get("buvid3") and "buvid3" not in existing_keys:
        parts.append(f"buvid3={tokens['buvid3']}")
    if tokens.get("buvid4") and "buvid4" not in existing_keys:
        parts.append(f"buvid4={tokens['buvid4']}")
    return "; ".join(parts)


def _sign_wbi(params: dict[str, Any], img_key: str, sub_key: str) -> dict[str, Any]:
    if not img_key or not sub_key:
        return params
    orig = img_key + sub_key
    mixin = reduce(lambda s, i: s + orig[i], MIXIN_KEY_ENC_TAB, "")[:32]
    signed = dict(params)
    signed["wts"] = round(time.time())
    signed = dict(sorted(signed.items()))
    signed = {
        k: "".join(ch for ch in str(v) if ch not in "!'()*")
        for k, v in signed.items()
    }
    query = urllib.parse.urlencode(signed)
    signed["w_rid"] = hashlib.md5((query + mixin).encode("utf-8")).hexdigest()
    return signed


def _pick_best_audio(dash: dict[str, Any]) -> dict[str, Any] | None:
    """Select highest-quality Bilibili audio track (Hi-Res FLAC -> Dolby -> 192K AAC -> standard)."""
    flac_audio = (dash.get("flac") or {}).get("audio")
    if isinstance(flac_audio, dict) and (flac_audio.get("baseUrl") or flac_audio.get("base_url")):
        return {
            "id": int(flac_audio.get("id") or 30251),
            "label": "Hi-Res 无损",
            "codec": "FLAC",
            "ext": "flac",
            "bandwidth": int(flac_audio.get("bandwidth") or 0),
            "url": flac_audio.get("baseUrl") or flac_audio.get("base_url"),
            "backupUrls": flac_audio.get("backupUrl") or flac_audio.get("backup_url") or [],
        }

    dolby_list = (dash.get("dolby") or {}).get("audio") or []
    if isinstance(dolby_list, list) and dolby_list:
        da = dolby_list[0]
        if isinstance(da, dict) and (da.get("baseUrl") or da.get("base_url")):
            return {
                "id": int(da.get("id") or 30250),
                "label": "杜比全景声",
                "codec": "E-AC-3",
                "ext": "m4a",
                "bandwidth": int(da.get("bandwidth") or 0),
                "url": da.get("baseUrl") or da.get("base_url"),
                "backupUrls": da.get("backupUrl") or da.get("backup_url") or [],
            }

    audios = [a for a in (dash.get("audio") or []) if isinstance(a, dict)]
    if not audios:
        return None
    audios.sort(key=lambda a: (int(a.get("id") or 0), int(a.get("bandwidth") or 0)), reverse=True)
    best = audios[0]
    aid = int(best.get("id") or 30216)
    label, codec = AUDIO_LABELS.get(aid, ("原声音频", "AAC"))
    return {
        "id": aid,
        "label": label,
        "codec": codec,
        "ext": "m4a",
        "bandwidth": int(best.get("bandwidth") or 0),
        "url": best.get("baseUrl") or best.get("base_url") or "",
        "backupUrls": best.get("backupUrl") or best.get("backup_url") or [],
    }


def _parse_fps(val: Any) -> float:
    text = str(val or "").strip()
    if not text:
        return 0.0
    if "/" in text:
        parts = text.split("/", 1)
        try:
            num, den = float(parts[0]), float(parts[1])
            return round(num / den, 2) if den > 0 else 0.0
        except ValueError:
            return 0.0
    try:
        return round(float(text), 2)
    except ValueError:
        return 0.0


def fetch_bilibili_item(
    client: httpx.Client,
    bvid: str = "",
    aid: int = 0,
    page: int = 1,
    user_cookie: str = "",
) -> dict[str, Any]:
    tokens = _ensure_guest_tokens(client)
    cookie_header = _build_cookie_header(user_cookie, tokens)
    req_headers = dict(BILI_HEADERS)
    if cookie_header:
        req_headers["Cookie"] = cookie_header

    view_params: dict[str, Any] = {}
    if bvid:
        view_params["bvid"] = bvid
    else:
        view_params["aid"] = aid

    r_view = client.get(
        "https://api.bilibili.com/x/web-interface/view",
        params=view_params,
        headers=req_headers,
        timeout=15.0,
    )
    if r_view.status_code != 200:
        raise RuntimeError(f"B 站视频信息接口返回 HTTP {r_view.status_code}")
    v_json = r_view.json()
    if v_json.get("code") != 0 or not isinstance(v_json.get("data"), dict):
        raise RuntimeError(v_json.get("message") or "获取 B 站视频信息失败（可能已删除、私密或需登录）")

    data = v_json["data"]
    real_bvid = str(data.get("bvid") or bvid)
    real_aid = int(data.get("aid") or aid or 0)
    pages_raw = data.get("pages") or []
    pages: list[dict[str, Any]] = []
    for p_item in pages_raw:
        if not isinstance(p_item, dict):
            continue
        pages.append(
            {
                "page": int(p_item.get("page") or len(pages) + 1),
                "cid": int(p_item.get("cid") or 0),
                "part": str(p_item.get("part") or f"P{len(pages) + 1}"),
                "durationSec": int(p_item.get("duration") or 0),
            }
        )

    if not pages:
        pages.append({"page": 1, "cid": int(data.get("cid") or 0), "part": str(data.get("title") or "P1"), "durationSec": int(data.get("duration") or 0)})

    selected_idx = min(max(1, page), len(pages)) - 1
    current_page = pages[selected_idx]
    cid = current_page["cid"]
    duration_sec = float(current_page["durationSec"] or data.get("duration") or 0)

    has_ffmpeg = bool(find_ffmpeg())
    has_cookie = bool((user_cookie or "").strip())

    # 1. Progressive MP4 (durl) — great for instant <video> preview and zero-ffmpeg fallback
    durl_data: dict[str, Any] = {}
    try:
        r_durl = client.get(
            "https://api.bilibili.com/x/player/playurl",
            params={
                "bvid": real_bvid,
                "cid": cid,
                "qn": 127,
                "fnval": 1,
                "platform": "html5",
                "high_quality": 1,
            },
            headers=req_headers,
            timeout=12.0,
        )
        if r_durl.status_code == 200:
            dj = r_durl.json()
            if dj.get("code") == 0 and isinstance(dj.get("data"), dict):
                durl_data = dj["data"]
    except (httpx.HTTPError, ValueError):
        pass

    # 2. DASH streams (fnval=4048):
    # - With user Cookie: call WBI signed endpoint first (unlocks 1080P+ / 1080P60 / 4K / 8K / HDR / Hi-Res!)
    # - Always also try non-WBI try_look=1 endpoint (empirically unlocks 1080P DASH even without login!)
    dash_candidates: list[dict[str, Any]] = []
    best_audio: dict[str, Any] | None = None
    accept_desc_map: dict[int, str] = {}
    locked_qualities: list[str] = []

    def absorb_playurl(pdata: dict[str, Any]) -> None:
        nonlocal best_audio
        aq = pdata.get("accept_quality") or []
        ad = pdata.get("accept_description") or []
        for q_id, q_label in zip(aq, ad):
            accept_desc_map[int(q_id)] = str(q_label)
        dash = pdata.get("dash")
        if isinstance(dash, dict):
            picked = _pick_best_audio(dash)
            if picked and (best_audio is None or picked["bandwidth"] > best_audio["bandwidth"] or picked["id"] > best_audio["id"]):
                best_audio = picked
            for v in (dash.get("video") or []):
                if isinstance(v, dict) and (v.get("baseUrl") or v.get("base_url")):
                    dash_candidates.append(v)

    if has_cookie and tokens.get("img_key") and tokens.get("sub_key"):
        try:
            wp = _sign_wbi(
                {"bvid": real_bvid, "cid": cid, "qn": 127, "fnval": 4048, "fnver": 0, "fourk": 1},
                tokens["img_key"],
                tokens["sub_key"],
            )
            r_wbi = client.get(
                "https://api.bilibili.com/x/player/wbi/playurl",
                params=wp,
                headers=req_headers,
                timeout=12.0,
            )
            if r_wbi.status_code == 200:
                wj = r_wbi.json()
                if wj.get("code") == 0 and isinstance(wj.get("data"), dict):
                    absorb_playurl(wj["data"])
        except (httpx.HTTPError, ValueError):
            pass

    # Always query try_look=1 non-WBI endpoint (unlocks 1080P guest DASH reliably)
    try:
        r_dash = client.get(
            "https://api.bilibili.com/x/player/playurl",
            params={"bvid": real_bvid, "cid": cid, "qn": 127, "fnval": 4048, "fourk": 1, "try_look": 1},
            headers=req_headers,
            timeout=12.0,
        )
        if r_dash.status_code == 200:
            pj = r_dash.json()
            if pj.get("code") == 0 and isinstance(pj.get("data"), dict):
                absorb_playurl(pj["data"])
    except (httpx.HTTPError, ValueError):
        pass

    streams: list[dict[str, Any]] = []
    media_headers = dict(BILI_HEADERS)
    if cookie_header:
        media_headers["Cookie"] = cookie_header

    # Build clean DASH stream entries (only if ffmpeg is available for lossless mux)
    available_qns: set[int] = set()
    if dash_candidates and best_audio and has_ffmpeg:
        # Group by (qn_id, codec_raw) picking highest bandwidth per codec
        grouped: dict[tuple[int, str], dict[str, Any]] = {}
        for v in dash_candidates:
            qid = int(v.get("id") or 0)
            available_qns.add(qid)
            _, codec_raw = _codec_label(v.get("codecs") or "")
            key = (qid, codec_raw)
            if key not in grouped or int(v.get("bandwidth") or 0) > int(grouped[key].get("bandwidth") or 0):
                grouped[key] = v

        # Determine top quality ID
        max_qn = max(available_qns) if available_qns else 0
        audio_bw = int(best_audio.get("bandwidth") or 0)
        for (qid, codec_raw), v in grouped.items():
            # Keep H.264 + HEVC/AV1 for top tier; keep H.264 (or best available) for lower tiers to avoid clutter
            if qid < max_qn and codec_raw != "avc1":
                has_avc_for_q = (qid, "avc1") in grouped
                if has_avc_for_q:
                    continue

            codec_lbl, _ = _codec_label(v.get("codecs") or "")
            w = int(v.get("width") or 0)
            h = int(v.get("height") or 0)
            fps = _parse_fps(v.get("frameRate") or v.get("frame_rate"))
            v_bw = int(v.get("bandwidth") or 0)
            total_bw = v_bw + audio_bw
            est_size = int(total_bw * duration_sec / 8) if duration_sec > 0 else 0
            q_name = QN_LABELS.get(qid) or accept_desc_map.get(qid) or f"{max(w, h)}P"
            is_top = qid == max_qn
            v_url = v.get("baseUrl") or v.get("base_url") or ""
            v_backups = v.get("backupUrl") or v.get("backup_url") or []
            fallback_url = v_backups[0] if v_backups else ""
            a_backups = best_audio.get("backupUrls") or []

            label = f"{'无损合流 · ' if is_top else ''}{q_name}"
            if sum(1 for (qq, _) in grouped if qq == qid and (qq == max_qn or _ == "avc1")) > 1:
                label = f"{label} ({codec_lbl})"

            streams.append(
                {
                    "id": f"bili_{qid}_{codec_raw}",
                    "label": label,
                    "badge": "最高画质" if is_top and codec_raw == "avc1" else ("无损合流" if is_top else ("高兼容" if codec_raw == "avc1" else codec_lbl)),
                    "note": f"DASH 视频流 + {best_audio['label']} 音轨，ffmpeg 流复制无损合并",
                    "url": v_url,
                    "fallbackUrl": fallback_url,
                    "audioUrl": best_audio["url"],
                    "audioFallbackUrl": a_backups[0] if a_backups else "",
                    "audioExt": best_audio["ext"],
                    "isDash": True,
                    "ext": "mp4",
                    "width": w,
                    "height": h,
                    "resolution": f"{w}×{h}" if w and h else "",
                    "fps": fps,
                    "codec": codec_lbl,
                    "codecRaw": codec_raw,
                    "audioCodec": best_audio["codec"],
                    "hasAudio": True,
                    "bitrateKbps": int(total_bw / 1000),
                    "sizeBytes": est_size,
                    "durationSec": duration_sec,
                    "isLossless": is_top,
                    "isFaststart": True,
                    "browserCompatible": codec_raw == "avc1",
                    "gearName": f"qn_{qid}_{codec_raw}",
                    "source": "bilibili_dash",
                    "headers": media_headers,
                    "probed": True,
                    "_qn": qid,
                }
            )

    # Sort DASH streams: quality tier desc -> resolution desc -> codec (H.264 first for lossless editing compat, or highest bitrate)
    streams.sort(
        key=lambda s: (
            s.get("_qn", 0),
            s["width"] * s["height"],
            1 if s["codecRaw"] == "avc1" else 0,
            s["bitrateKbps"],
        ),
        reverse=True,
    )
    for s in streams:
        s.pop("_qn", None)

    # Track qualities advertised by B站 that need Cookie / 大会员
    if accept_desc_map and available_qns:
        max_avail = max(available_qns)
        for q_id, q_label in sorted(accept_desc_map.items(), reverse=True):
            if q_id > max_avail:
                locked_qualities.append(q_label)

    # Add progressive MP4 (durl) — instant preview & single-file fallback
    preview_url = ""
    durl_list = durl_data.get("durl") or []
    if durl_list and isinstance(durl_list[0], dict):
        d0 = durl_list[0]
        d_url = d0.get("url") or ""
        if d_url:
            preview_url = d_url
            d_qn = int(durl_data.get("quality") or 64)
            d_size = int(d0.get("size") or 0)
            d_dur = float(d0.get("length") or duration_sec * 1000) / 1000.0
            d_bps = int((d_size * 8) / d_dur / 1000) if (d_size > 0 and d_dur > 0) else 0
            d_label = QN_LABELS.get(d_qn) or f"MP4 直出"
            streams.append(
                {
                    "id": f"bili_durl_{d_qn}",
                    "label": f"{d_label} · 直出 MP4",
                    "badge": "单文件直出",
                    "note": "含内嵌音轨，无需合流即可直接播放下载",
                    "url": d_url,
                    "fallbackUrl": (d0.get("backup_url") or [""])[0] if d0.get("backup_url") else "",
                    "isDash": False,
                    "ext": "mp4",
                    "width": 1280 if d_qn == 64 else (1920 if d_qn == 80 else (640 if d_qn == 16 else 0)),
                    "height": 720 if d_qn == 64 else (1080 if d_qn == 80 else (360 if d_qn == 16 else 0)),
                    "resolution": "1280×720" if d_qn == 64 else ("1920×1080" if d_qn == 80 else ("640×360" if d_qn == 16 else "")),
                    "fps": 30.0,
                    "codec": "H.264",
                    "codecRaw": "avc1",
                    "audioCodec": "AAC",
                    "hasAudio": True,
                    "bitrateKbps": d_bps,
                    "sizeBytes": d_size,
                    "durationSec": round(d_dur, 2),
                    "isLossless": not streams,
                    "isFaststart": True,
                    "browserCompatible": True,
                    "gearName": f"durl_{d_qn}",
                    "source": "bilibili_durl",
                    "headers": media_headers,
                    "probed": False,
                }
            )

    if not streams:
        raise RuntimeError("未获取到可用的 B 站视频流地址（可能为大会员专属或地区限制内容）")

    for idx, s in enumerate(streams):
        s["recommended"] = idx == 0

    if not preview_url:
        h264_list = [s for s in streams if s.get("browserCompatible")]
        preview_url = (h264_list[0] if h264_list else streams[0])["url"]

    best = streams[0]
    owner = data.get("owner") or {}
    stat = data.get("stat") or {}
    base_title = str(data.get("title") or real_bvid).strip()
    display_title = (
        f"{base_title} [P{current_page['page']} {current_page['part']}]"
        if len(pages) > 1
        else base_title
    )
    share_url = f"https://www.bilibili.com/video/{real_bvid}/" + (
        f"?p={current_page['page']}" if len(pages) > 1 else ""
    )

    audio_info = None
    if best_audio and best_audio.get("url"):
        audio_info = {
            "id": f"bili_audio_{best_audio['id']}",
            "title": display_title,
            "author": owner.get("name") or "",
            "url": best_audio["url"],
            "ext": best_audio["ext"],
            "durationSec": int(duration_sec),
            "label": best_audio["label"],
            "headers": media_headers,
        }

    engine_tag = "bili_wbi+cookie" if has_cookie else ("bili_dash+ffmpeg" if has_ffmpeg else "bili_durl")
    item_id = f"{real_bvid}_p{current_page['page']}" if len(pages) > 1 else real_bvid

    return {
        "awemeId": item_id,
        "bvid": real_bvid,
        "platform": "bilibili",
        "platformLabel": "B 站",
        "title": display_title,
        "shareUrl": share_url,
        "mediaType": "video",
        "engine": engine_tag,
        "createdAt": int(data.get("pubdate") or 0),
        "durationMs": int(duration_sec * 1000),
        "coverUrl": _normalize_https(str(data.get("pic") or "")),
        "previewUrl": preview_url,
        "author": {
            "nickname": owner.get("name") or "未知 UP 主",
            "uniqueId": f"UID {owner.get('mid')}" if owner.get("mid") else "",
            "uid": str(owner.get("mid") or ""),
            "avatarUrl": _normalize_https(str(owner.get("face") or "")),
        },
        "stats": {
            "diggCount": int(stat.get("like") or 0),
            "commentCount": int(stat.get("reply") or 0),
            "collectCount": int(stat.get("favorite") or 0),
            "shareCount": int(stat.get("share") or 0),
        },
        "pages": pages,
        "currentPage": current_page["page"],
        "streams": streams,
        "images": [],
        "audio": audio_info,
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
        "hasOriginalMaster": any(s["isLossless"] for s in streams),
        "lockedQualities": locked_qualities,
        "watermarkFree": True,
    }
