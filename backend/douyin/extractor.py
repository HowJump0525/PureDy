from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

import httpx

MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Mobile/15E148 Safari/604.1"
)
DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

URL_PATTERN = re.compile(
    r"https?://(?:[a-zA-Z0-9\-]+\.)*(?:douyin\.com|iesdouyin\.com)/[^\s\"'<>\]\[()，。！？；：、（）【】《》]+",
    re.IGNORECASE,
)
RAW_ID_PATTERN = re.compile(r"^\s*(7\d{18}|\d{18,20})\s*$")
VIDEO_ID_PATTERNS = [
    re.compile(r"/(?:video|note|slides|share/video|share/note)/(\d{15,22})"),
    re.compile(r"[?&](?:modal_id|aweme_id|item_ids?)=(\d{15,22})"),
    re.compile(r"/(\d{18,20})(?:[/?#]|$)"),
]


@dataclass
class ResolvedLink:
    raw_input: str
    resolved_url: str
    aweme_id: str
    hint_type: Literal["video", "note"] = "video"


def extract_urls(text: str) -> list[str]:
    """Extract unique Douyin URLs or raw aweme IDs from arbitrary share text."""
    seen: set[str] = set()
    results: list[str] = []

    raw_stripped = (text or "").strip()
    if not raw_stripped:
        return []

    if RAW_ID_PATTERN.match(raw_stripped):
        return [raw_stripped]

    for m in URL_PATTERN.finditer(raw_stripped):
        cleaned = m.group(0).rstrip(").,;!?'\"")
        if cleaned not in seen:
            seen.add(cleaned)
            results.append(cleaned)

    if not results:
        # Also detect bare 18-20 digit IDs embedded in lines
        for line in raw_stripped.splitlines():
            m = RAW_ID_PATTERN.match(line)
            if m and m.group(1) not in seen:
                seen.add(m.group(1))
                results.append(m.group(1))

    return results


def _extract_id_and_type(url: str) -> tuple[str | None, Literal["video", "note"]]:
    lower = url.lower()
    hint: Literal["video", "note"] = "note" if ("/note/" in lower or "/slides/" in lower) else "video"
    for pat in VIDEO_ID_PATTERNS:
        m = pat.search(url)
        if m:
            return m.group(1), hint
    return None, hint


def resolve_link(raw: str, client: httpx.Client) -> ResolvedLink:
    """Resolve short links (v.douyin.com) and extract numeric aweme_id."""
    text = raw.strip()
    if RAW_ID_PATTERN.match(text):
        return ResolvedLink(
            raw_input=text,
            resolved_url=f"https://www.douyin.com/video/{text}",
            aweme_id=text,
            hint_type="video",
        )

    candidates = extract_urls(text)
    if not candidates:
        raise ValueError("未在输入内容中识别到有效的抖音链接或作品 ID")

    target = candidates[0]
    aweme_id, hint = _extract_id_and_type(target)
    resolved_url = target

    if not aweme_id or "v.douyin.com" in target.lower() or "vm.douyin.com" in target.lower():
        current = target
        for _ in range(5):
            resp = client.get(
                current,
                headers={"User-Agent": MOBILE_UA, "Accept-Language": "zh-CN,zh;q=0.9"},
                follow_redirects=False,
            )
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = resp.headers.get("location", "")
                if not loc:
                    break
                if loc.startswith("/"):
                    loc = str(httpx.URL(current).join(loc))
                current = loc
                resolved_url = current
                found_id, found_hint = _extract_id_and_type(current)
                if found_id:
                    aweme_id = found_id
                    hint = found_hint
                    break
            else:
                resolved_url = str(resp.url)
                found_id, found_hint = _extract_id_and_type(resolved_url)
                if found_id:
                    aweme_id = found_id
                    hint = found_hint
                break

    if not aweme_id:
        raise ValueError(f"无法从链接中提取作品 ID：{resolved_url[:120]}")

    return ResolvedLink(
        raw_input=target,
        resolved_url=resolved_url,
        aweme_id=aweme_id,
        hint_type=hint,
    )
