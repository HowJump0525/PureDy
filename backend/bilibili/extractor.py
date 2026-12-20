from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse

import httpx

DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

BILI_URL_PATTERN = re.compile(
    r"https?://(?:[a-zA-Z0-9\-]+\.)*(?:bilibili\.com|b23\.tv)/[^\s\"'<>\]\[()，。！？；：、（）【】《》]+",
    re.IGNORECASE,
)
BV_PATTERN = re.compile(r"\b(BV1[0-9A-Za-z]{9})\b")
AV_PATTERN = re.compile(r"\bav(\d{4,15})\b", re.IGNORECASE)


@dataclass
class ResolvedBiliLink:
    raw_input: str
    resolved_url: str
    bvid: str = ""
    aid: int = 0
    page: int = 1


def extract_bili_urls(text: str) -> list[str]:
    seen: set[str] = set()
    results: list[str] = []
    raw = (text or "").strip()
    if not raw:
        return []

    for m in BILI_URL_PATTERN.finditer(raw):
        cleaned = m.group(0).rstrip(").,;!?'\"")
        if cleaned not in seen:
            seen.add(cleaned)
            results.append(cleaned)

    if not results:
        for m in BV_PATTERN.finditer(raw):
            bv = m.group(1)
            if bv not in seen:
                seen.add(bv)
                results.append(bv)
        for m in AV_PATTERN.finditer(raw):
            av = f"av{m.group(1)}"
            if av not in seen:
                seen.add(av)
                results.append(av)

    return results


def _parse_id_and_page(text: str) -> tuple[str, int, int]:
    bvid = ""
    aid = 0
    page = 1

    m_bv = BV_PATTERN.search(text)
    if m_bv:
        bvid = m_bv.group(1)
    else:
        m_av = AV_PATTERN.search(text)
        if m_av:
            aid = int(m_av.group(1))

    if text.startswith(("http://", "https://")):
        try:
            qs = parse_qs(urlparse(text).query)
            p_raw = (qs.get("p") or ["1"])[0]
            if str(p_raw).isdigit():
                page = max(1, int(p_raw))
        except ValueError:
            pass

    return bvid, aid, page


def resolve_bili_link(raw: str, client: httpx.Client) -> ResolvedBiliLink:
    text = (raw or "").strip()
    candidates = extract_bili_urls(text)
    if not candidates:
        raise ValueError("未在输入内容中识别到有效的 B 站链接、BV 号或 av 号")

    target = candidates[0]
    bvid, aid, page = _parse_id_and_page(target)
    resolved_url = target

    if (not bvid and not aid) or "b23.tv" in target.lower():
        current = target
        for _ in range(5):
            resp = client.get(
                current,
                headers={"User-Agent": DESKTOP_UA, "Referer": "https://www.bilibili.com/"},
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
                fb, fa, fp = _parse_id_and_page(current)
                if fp > 1:
                    page = fp
                if fb or fa:
                    bvid, aid = fb, fa
                    break
            else:
                resolved_url = str(resp.url)
                fb, fa, fp = _parse_id_and_page(resolved_url)
                if fp > 1:
                    page = fp
                if fb or fa:
                    bvid, aid = fb, fa
                break

    if not bvid and not aid:
        raise ValueError(f"无法从 B 站链接中提取 BV/av 号：{resolved_url[:120]}")

    return ResolvedBiliLink(
        raw_input=target,
        resolved_url=resolved_url,
        bvid=bvid,
        aid=aid,
        page=page,
    )
