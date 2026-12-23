from __future__ import annotations

import re
from dataclasses import dataclass

import httpx

DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Mobile/15E148 Safari/604.1"
)

_SHORTCODE_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"

IG_URL_PATTERN = re.compile(
    r"https?://(?:[a-zA-Z0-9\-]+\.)*(?:instagram\.com|instagr\.am)/[^\s\"'<>\]\[()，。！？；：、（）【】《》~]+",
    re.IGNORECASE,
)

SHORTCODE_PATTERN = re.compile(
    r"instagram\.com(?:/(?!share/)[^/?#]+)?/(?:p|reels?|tv)/(?P<code>[A-Za-z0-9_-]{5,64})",
    re.IGNORECASE,
)
SHARE_PATTERN = re.compile(
    r"instagram\.com/share/(?:(?:p|reels?|tv)/)?(?P<token>[A-Za-z0-9_-]{5,64})",
    re.IGNORECASE,
)


@dataclass
class ResolvedIgLink:
    raw_input: str
    resolved_url: str
    shortcode: str
    kind_hint: str = "p"


def shortcode_to_pk(shortcode: str) -> str:
    """Convert Instagram base64-url shortcode to numeric media pk."""
    sc = shortcode[:-28] if len(shortcode) > 28 else shortcode
    pk = 0
    for ch in sc:
        idx = _SHORTCODE_CHARS.find(ch)
        if idx < 0:
            return ""
        pk = pk * 64 + idx
    return str(pk) if pk > 0 else ""


def extract_ig_urls(text: str) -> list[str]:
    seen: set[str] = set()
    results: list[str] = []
    raw = (text or "").strip()
    if not raw:
        return []
    for m in IG_URL_PATTERN.finditer(raw):
        cleaned = m.group(0).rstrip(").,;!?'\"~")
        if cleaned not in seen:
            seen.add(cleaned)
            results.append(cleaned)
    return results


def _parse_shortcode(url: str) -> tuple[str, str]:
    m = SHORTCODE_PATTERN.search(url)
    if m:
        low = url.lower()
        kind = "reel" if "/reel" in low else ("tv" if "/tv/" in low else "p")
        return m.group("code"), kind
    return "", "p"


def resolve_ig_link(raw: str, client: httpx.Client) -> ResolvedIgLink:
    candidates = extract_ig_urls(raw)
    if not candidates:
        raise ValueError("未在输入内容中识别到有效的 Instagram 链接")

    target = candidates[0]
    shortcode, kind = _parse_shortcode(target)
    resolved_url = target

    if not shortcode or "instagr.am" in target.lower() or SHARE_PATTERN.search(target):
        current = target
        for _ in range(5):
            try:
                resp = client.get(
                    current,
                    headers={
                        "User-Agent": DESKTOP_UA,
                        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                        "Accept-Language": "en-US,en;q=0.9",
                    },
                    follow_redirects=False,
                    timeout=15.0,
                )
            except httpx.HTTPError:
                break
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = resp.headers.get("location", "")
                if not loc:
                    break
                if loc.startswith("/"):
                    loc = str(httpx.URL(current).join(loc))
                current = loc
                resolved_url = current
                sc, k = _parse_shortcode(current)
                if sc:
                    shortcode, kind = sc, k
                    break
            else:
                resolved_url = str(resp.url)
                sc, k = _parse_shortcode(resolved_url)
                if sc:
                    shortcode, kind = sc, k
                break

    if not shortcode:
        raise ValueError(f"无法从 Instagram 链接中提取作品短码：{resolved_url[:120]}")

    canonical = f"https://www.instagram.com/{'reel' if kind == 'reel' else 'p'}/{shortcode}/"
    return ResolvedIgLink(
        raw_input=target,
        resolved_url=canonical,
        shortcode=shortcode,
        kind_hint=kind,
    )
