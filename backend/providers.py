from __future__ import annotations

from typing import Literal

from .bilibili.extractor import AV_PATTERN, BILI_URL_PATTERN, BV_PATTERN, extract_bili_urls
from .douyin.extractor import RAW_ID_PATTERN as DY_RAW_ID_PATTERN, URL_PATTERN as DY_URL_PATTERN, extract_urls as extract_dy_urls
from .instagram.extractor import IG_URL_PATTERN, extract_ig_urls
from .xiaohongshu.extractor import XHS_URL_PATTERN, extract_xhs_urls

Platform = Literal["douyin", "bilibili", "xiaohongshu", "instagram"]


def detect_platform(text: str) -> Platform | None:
    raw = (text or "").strip()
    if not raw:
        return None
    if IG_URL_PATTERN.search(raw):
        return "instagram"
    if XHS_URL_PATTERN.search(raw):
        return "xiaohongshu"
    if BILI_URL_PATTERN.search(raw) or BV_PATTERN.search(raw) or AV_PATTERN.search(raw):
        return "bilibili"
    if DY_URL_PATTERN.search(raw) or DY_RAW_ID_PATTERN.match(raw):
        return "douyin"
    return None


def extract_mixed_links(text: str) -> list[tuple[Platform, str]]:
    """Extract unique (platform, target) entries from mixed Douyin + Bilibili + XHS + Instagram text."""
    seen: set[str] = set()
    results: list[tuple[Platform, str]] = []

    raw = (text or "").strip()
    if not raw:
        return []

    def scan(chunk: str) -> None:
        for u in extract_ig_urls(chunk):
            if u not in seen:
                seen.add(u)
                results.append(("instagram", u))
        for u in extract_xhs_urls(chunk):
            if u not in seen:
                seen.add(u)
                results.append(("xiaohongshu", u))
        for u in extract_bili_urls(chunk):
            if u not in seen:
                seen.add(u)
                results.append(("bilibili", u))
        for u in extract_dy_urls(chunk):
            if u not in seen:
                seen.add(u)
                results.append(("douyin", u))

    for line in raw.splitlines():
        line_s = line.strip()
        if line_s:
            scan(line_s)
    if not results:
        scan(raw)

    return results
