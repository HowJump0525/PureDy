from __future__ import annotations

import re
from dataclasses import dataclass

import httpx

MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Mobile/15E148 Safari/604.1"
)
DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

XHS_URL_PATTERN = re.compile(
    r"https?://(?:[a-zA-Z0-9\-]+\.)*(?:xiaohongshu\.com|xhslink\.com)/[^\s\"'<>\]\[()，。！？；：、（）【】《》~]+",
    re.IGNORECASE,
)
NOTE_ID_PATTERN = re.compile(r"/(?:discovery/item|explore|item|user/profile/[^/?#]+)/([0-9a-fA-F]{24})")


@dataclass
class ResolvedXhsLink:
    raw_input: str
    resolved_url: str
    note_id: str


def extract_xhs_urls(text: str) -> list[str]:
    seen: set[str] = set()
    results: list[str] = []
    raw = (text or "").strip()
    if not raw:
        return []
    for m in XHS_URL_PATTERN.finditer(raw):
        cleaned = m.group(0).rstrip(").,;!?'\"~")
        if cleaned not in seen:
            seen.add(cleaned)
            results.append(cleaned)
    return results


def _extract_note_id(url: str) -> str:
    m = NOTE_ID_PATTERN.search(url)
    return m.group(1) if m else ""


def resolve_xhs_link(raw: str, client: httpx.Client) -> ResolvedXhsLink:
    candidates = extract_xhs_urls(raw)
    if not candidates:
        raise ValueError("未在输入内容中识别到有效的小红书链接")

    target = candidates[0]
    note_id = _extract_note_id(target)
    resolved_url = target

    if not note_id or "xhslink.com" in target.lower():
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
                found = _extract_note_id(current)
                if found:
                    note_id = found
                    break
            else:
                resolved_url = str(resp.url)
                found = _extract_note_id(resolved_url)
                if found:
                    note_id = found
                break

    if not note_id:
        raise ValueError(f"无法从小红书链接中提取笔记 ID：{resolved_url[:120]}")

    return ResolvedXhsLink(
        raw_input=target,
        resolved_url=resolved_url,
        note_id=note_id,
    )
