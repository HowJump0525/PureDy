from __future__ import annotations

import re
from typing import Literal

from .bilibili.extractor import BILI_URL_PATTERN, BV_PATTERN, AV_PATTERN, extract_bili_urls
from .douyin.extractor import URL_PATTERN as DY_URL_PATTERN, RAW_ID_PATTERN as DY_RAW_ID_PATTERN, extract_urls as extract_dy_urls

Platform = Literal["douyin", "bilibili"]


def detect_platform(text: str) -> Platform | None:
    raw = (text or "").strip()
    if not raw:
        return None
    if BILI_URL_PATTERN.search(raw) or BV_PATTERN.search(raw) or AV_PATTERN.search(raw):
        return "bilibili"
    if DY_URL_PATTERN.search(raw) or DY_RAW_ID_PATTERN.match(raw):
        return "douyin"
    return None


def extract_mixed_links(text: str) -> list[tuple[Platform, str]]:
    """Extract unique (platform, target) entries from mixed Douyin + Bilibili text."""
    seen: set[str] = set()
    results: list[tuple[Platform, str]] = []

    raw = (text or "").strip()
    if not raw:
        return []

    # Preserve order by scanning line by line first
    for line in raw.splitlines():
        line_s = line.strip()
        if not line_s:
            continue
        for u in extract_bili_urls(line_s):
            if u not in seen:
                seen.add(u)
                results.append(("bilibili", u))
        for u in extract_dy_urls(line_s):
            if u not in seen:
                seen.add(u)
                results.append(("douyin", u))

    if not results:
        for u in extract_bili_urls(raw):
            if u not in seen:
                seen.add(u)
                results.append(("bilibili", u))
        for u in extract_dy_urls(raw):
            if u not in seen:
                seen.add(u)
                results.append(("douyin", u))

    return results
