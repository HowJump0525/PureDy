from __future__ import annotations

import json
import os
import sys
import threading
import urllib.request
from pathlib import Path
from typing import Any

IS_FROZEN = bool(getattr(sys, "frozen", False))
BUNDLE_ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
APP_ROOT = Path(sys.executable).resolve().parent if IS_FROZEN else Path(__file__).resolve().parent.parent
PROJECT_ROOT = APP_ROOT
DATA_DIR = APP_ROOT / "data"
SETTINGS_FILE = DATA_DIR / "settings.json"
DEFAULT_DOWNLOAD_DIR = APP_ROOT / "downloads"

DEFAULT_SETTINGS: dict[str, Any] = {
    "downloadDir": str(DEFAULT_DOWNLOAD_DIR),
    "maxConcurrent": 3,
    "filenameTemplate": "{author}_{title}_{id}_{quality}",
    "preferLossless": True,
    "downloadCover": False,
    "downloadAudio": False,
    "douyinCookie": "",
    "bilibiliCookie": "",
    "xiaohongshuCookie": "",
    "instagramCookie": "",
    "useYtDlpFallback": True,
    "verifySha256": False,
    "proxyUrl": "",
}

_lock = threading.Lock()


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    DEFAULT_DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)


def load_settings() -> dict[str, Any]:
    ensure_dirs()
    with _lock:
        data = dict(DEFAULT_SETTINGS)
        if SETTINGS_FILE.exists():
            try:
                saved = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    for key in DEFAULT_SETTINGS:
                        if key in saved:
                            data[key] = saved[key]
            except (OSError, json.JSONDecodeError):
                pass
        # Ensure configured downloadDir is valid
        dl_dir = str(data.get("downloadDir") or "").strip()
        if not dl_dir:
            data["downloadDir"] = str(DEFAULT_DOWNLOAD_DIR)
        try:
            data["maxConcurrent"] = max(1, min(8, int(data.get("maxConcurrent", 3))))
        except (TypeError, ValueError):
            data["maxConcurrent"] = 3
        return data


def save_settings(patch: dict[str, Any]) -> dict[str, Any]:
    ensure_dirs()
    current = load_settings()
    with _lock:
        for key, default_val in DEFAULT_SETTINGS.items():
            if key not in patch:
                continue
            val = patch[key]
            if isinstance(default_val, bool):
                current[key] = bool(val)
            elif isinstance(default_val, int):
                try:
                    num = int(val)
                except (TypeError, ValueError):
                    continue
                if key == "maxConcurrent":
                    num = max(1, min(8, num))
                current[key] = num
            else:
                text = str(val or "").strip()
                if key == "downloadDir" and not text:
                    text = str(DEFAULT_DOWNLOAD_DIR)
                if key == "filenameTemplate" and not text:
                    text = DEFAULT_SETTINGS["filenameTemplate"]
                current[key] = text

        # Validate/create download directory if possible
        dl_path = Path(current["downloadDir"]).expanduser()
        dl_path.mkdir(parents=True, exist_ok=True)
        current["downloadDir"] = str(dl_path.resolve())

        tmp = SETTINGS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, SETTINGS_FILE)
        return current


def _mask_cookie(raw_cookie: str) -> tuple[bool, str]:
    cleaned = (raw_cookie or "").strip()
    if not cleaned:
        return False, ""
    preview = (
        cleaned[:18] + "…" + cleaned[-8:]
        if len(cleaned) > 32
        else f"已配置（长度 {len(cleaned)}）"
    )
    return True, preview


def public_settings(settings: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return settings safe for frontend display (mask sensitive cookies)."""
    s = dict(settings or load_settings())
    s["hasCookie"], s["douyinCookiePreview"] = _mask_cookie(s.get("douyinCookie") or "")
    s["hasBilibiliCookie"], s["bilibiliCookiePreview"] = _mask_cookie(s.get("bilibiliCookie") or "")
    s["hasXhsCookie"], s["xhsCookiePreview"] = _mask_cookie(s.get("xiaohongshuCookie") or "")
    s["hasInstagramCookie"], s["instagramCookiePreview"] = _mask_cookie(s.get("instagramCookie") or "")
    # Never echo raw cookies back; frontend tracks *CookieConfigured flags.
    s["douyinCookie"] = ""
    s["bilibiliCookie"] = ""
    s["xiaohongshuCookie"] = ""
    s["instagramCookie"] = ""
    return s


def _normalize_proxy_url(raw: str) -> str:
    val = (raw or "").strip()
    if not val:
        return ""
    if "://" not in val:
        return f"http://{val}"
    return val


def resolve_effective_proxy(
    settings: dict[str, Any] | None = None,
    *,
    prefer_system_proxy: bool = False,
) -> str | None:
    """Resolve explicit proxyUrl, falling back to env/Windows system proxy when requested."""
    s = settings if settings is not None else load_settings()
    explicit = _normalize_proxy_url(str(s.get("proxyUrl") or ""))
    if explicit:
        return explicit
    if not prefer_system_proxy:
        return None
    for env_key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        env_val = _normalize_proxy_url(os.environ.get(env_key) or "")
        if env_val:
            return env_val
    if sys.platform == "win32" and hasattr(urllib.request, "getproxies_registry"):
        try:
            reg = urllib.request.getproxies_registry()
            reg_val = _normalize_proxy_url(str(reg.get("https") or reg.get("http") or ""))
            if reg_val:
                return reg_val
        except Exception:
            pass
    return None
