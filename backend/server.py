from __future__ import annotations

import json
import mimetypes
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse

import httpx

from .bilibili.client import BILI_HEADERS, fetch_bilibili_item
from .bilibili.extractor import resolve_bili_link
from .config import BUNDLE_ROOT, load_settings, public_settings, resolve_effective_proxy, save_settings
from .douyin.client import (
    CDN_HEADERS,
    fetch_share_item,
    fetch_web_detail_with_cookie,
    fetch_with_ytdlp,
    normalize_item,
    normalize_ytdlp,
)
from .douyin.extractor import resolve_link
from .downloader import DownloadManager, EventHub
from .ffmpeg_util import find_ffmpeg
from .instagram.client import IG_HEADERS, fetch_ig_item
from .instagram.extractor import resolve_ig_link
from .providers import detect_platform, extract_mixed_links
from .storage import Storage
from .xiaohongshu.client import XHS_HEADERS, fetch_xhs_item
from .xiaohongshu.extractor import resolve_xhs_link

FRONTEND_DIR = BUNDLE_ROOT / "frontend"
APP_VERSION = "2.0.0"
MAX_BATCH_LINKS = 50

# Strict allowlist for media preview proxy to prevent SSRF
ALLOWED_PROXY_SUFFIXES = (
    # Douyin / ByteDance
    ".douyinvod.com",
    ".douyinpic.com",
    ".bytedance.com",
    ".bytecdn.cn",
    ".byteimg.com",
    ".snssdk.com",
    ".ixigua.com",
    ".ixiguavideo.com",
    ".pstatp.com",
    ".douyin.com",
    ".iesdouyin.com",
    ".amemv.com",
    # Bilibili
    ".bilivideo.com",
    ".bilivideo.cn",
    ".bilibili.com",
    ".hdslb.com",
    ".biliapi.net",
    ".akamaized.net",
    # Xiaohongshu
    ".xhscdn.com",
    ".xiaohongshu.com",
    ".xhslink.com",
    # Instagram / Meta CDN
    ".cdninstagram.com",
    ".fbcdn.net",
    ".instagram.com",
    ".instagr.am",
)

BILI_HOST_SUFFIXES = (".bilivideo.com", ".bilivideo.cn", ".bilibili.com", ".hdslb.com", ".biliapi.net", ".akamaized.net")
XHS_HOST_SUFFIXES = (".xhscdn.com", ".xiaohongshu.com", ".xhslink.com")
IG_HOST_SUFFIXES = (".cdninstagram.com", ".fbcdn.net", ".instagram.com", ".instagr.am")


def _proxy_headers_for_url(url: str) -> dict[str, str]:
    host = (urlparse(url).hostname or "").lower()
    if any(host == suf.lstrip(".") or host.endswith(suf) for suf in IG_HOST_SUFFIXES):
        return dict(IG_HEADERS)
    if any(host == suf.lstrip(".") or host.endswith(suf) for suf in XHS_HOST_SUFFIXES):
        return dict(XHS_HEADERS)
    if any(host == suf.lstrip(".") or host.endswith(suf) for suf in BILI_HOST_SUFFIXES):
        return dict(BILI_HEADERS)
    return dict(CDN_HEADERS)

mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("application/javascript", ".mjs")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("image/webp", ".webp")


def _is_allowed_media_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    return any(host == suf.lstrip(".") or host.endswith(suf) for suf in ALLOWED_PROXY_SUFFIXES)


def _win32_select_in_explorer(resolved: Path) -> bool:
    """Open Explorer and select a file reliably even with spaces, #, commas, or Unicode."""
    result = [False]

    def _run_sta() -> None:
        import ctypes
        from ctypes import wintypes

        ole32 = ctypes.windll.ole32
        shell32 = ctypes.windll.shell32

        ole32.CoInitializeEx.argtypes = [wintypes.LPVOID, wintypes.DWORD]
        ole32.CoInitializeEx.restype = ctypes.c_long
        ole32.CoUninitialize.argtypes = []
        ole32.CoUninitialize.restype = None

        shell32.ILCreateFromPathW.argtypes = [wintypes.LPCWSTR]
        shell32.ILCreateFromPathW.restype = ctypes.c_void_p
        shell32.ILFree.argtypes = [ctypes.c_void_p]
        shell32.ILFree.restype = None
        shell32.SHOpenFolderAndSelectItems.argtypes = [
            ctypes.c_void_p,
            wintypes.UINT,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        shell32.SHOpenFolderAndSelectItems.restype = ctypes.c_long

        hr_init = ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
        co_inited = hr_init in (0, 1)
        pidl = None
        try:
            pidl = shell32.ILCreateFromPathW(str(resolved))
            if not pidl:
                return
            hr = shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0)
            result[0] = hr == 0
        except Exception:
            result[0] = False
        finally:
            if pidl:
                shell32.ILFree(pidl)
            if co_inited:
                ole32.CoUninitialize()

    t = threading.Thread(target=_run_sta, daemon=True)
    t.start()
    t.join(timeout=4.0)
    return result[0]


def _reveal_in_explorer(path: Path) -> bool:
    try:
        resolved = path.resolve()
        if sys.platform == "win32":
            if resolved.is_file():
                if _win32_select_in_explorer(resolved):
                    return True
                # Fallback: raw command string so /select, stays unquoted while path is quoted
                subprocess.Popen(f'explorer.exe /select,"{resolved}"')
            elif resolved.exists():
                os.startfile(str(resolved))
            elif resolved.parent.exists():
                os.startfile(str(resolved.parent))
            else:
                return False
            return True
        if sys.platform == "darwin":
            if resolved.is_file():
                subprocess.Popen(["open", "-R", str(resolved)])
            else:
                subprocess.Popen(["open", str(resolved if resolved.exists() else resolved.parent)])
            return True
        target = resolved.parent if resolved.is_file() else resolved
        if target.exists():
            subprocess.Popen(["xdg-open", str(target)])
            return True
    except OSError:
        pass
    return False


class AppContext:
    def __init__(self) -> None:
        self.storage = Storage()
        self.hub = EventHub()
        self.downloader = DownloadManager(self.storage, self.hub)
        self.on_show_window: Any = None
        self._cache_lock = threading.Lock()
        self._parse_cache: dict[str, tuple[float, dict[str, Any]]] = {}

    def get_http_client(self, timeout: float = 15.0, prefer_system_proxy: bool = False) -> httpx.Client:
        settings = load_settings()
        proxy = resolve_effective_proxy(settings, prefer_system_proxy=prefer_system_proxy)
        return httpx.Client(
            timeout=httpx.Timeout(timeout, connect=10.0),
            proxy=proxy,
            follow_redirects=True,
        )

    def parse_single(self, raw_input: str, page: int | None = None) -> dict[str, Any]:
        settings = load_settings()
        platform = detect_platform(raw_input)
        if not platform:
            raise ValueError("未识别到有效的抖音、B 站、小红书或 Instagram 链接 / 作品 ID / BV 号")

        if platform == "instagram":
            ig_cookie = settings.get("instagramCookie") or ""
            explicit_proxy = bool((settings.get("proxyUrl") or "").strip())
            ig_proxy = resolve_effective_proxy(settings, prefer_system_proxy=True) or ""
            use_ytdlp = bool(settings.get("useYtDlpFallback", True))

            def _run_ig(use_sys_proxy: bool) -> dict[str, Any]:
                eff_proxy = ig_proxy if use_sys_proxy else ""
                with self.get_http_client(timeout=20.0, prefer_system_proxy=use_sys_proxy) as client:
                    resolved = resolve_ig_link(raw_input, client)
                    return fetch_ig_item(
                        client,
                        shortcode=resolved.shortcode,
                        resolved_url=resolved.resolved_url,
                        user_cookie=ig_cookie,
                        use_ytdlp_fallback=use_ytdlp,
                        proxy_url=eff_proxy,
                    )

            try:
                item_dict = _run_ig(True)
            except (httpx.ProxyError, httpx.ConnectError):
                if explicit_proxy or not ig_proxy:
                    raise
                item_dict = _run_ig(False)

            with self._cache_lock:
                self._parse_cache[item_dict["awemeId"]] = (time.time(), item_dict)
            self.storage.save_history(item_dict)
            return item_dict

        with self.get_http_client(timeout=18.0) as client:
            if platform == "xiaohongshu":
                xhs_cookie = settings.get("xiaohongshuCookie") or ""
                resolved = resolve_xhs_link(raw_input, client)
                item_dict = fetch_xhs_item(
                    client,
                    resolved_url=resolved.resolved_url,
                    note_id=resolved.note_id,
                    user_cookie=xhs_cookie,
                )
            elif platform == "bilibili":
                bili_cookie = settings.get("bilibiliCookie") or ""
                resolved = resolve_bili_link(raw_input, client)
                target_page = page if (page and page >= 1) else resolved.page
                item_dict = fetch_bilibili_item(
                    client,
                    bvid=resolved.bvid,
                    aid=resolved.aid,
                    page=target_page,
                    user_cookie=bili_cookie,
                )
            else:
                user_cookie = settings.get("douyinCookie") or ""
                proxy_url = settings.get("proxyUrl") or ""
                resolved = resolve_link(raw_input, client)

                item_dict = None
                raw_item, kind, err_msg = fetch_share_item(
                    client,
                    resolved.aweme_id,
                    hint_type=resolved.hint_type,
                    user_cookie=user_cookie,
                )

                web_detail: dict[str, Any] | None = None
                if user_cookie.strip():
                    web_detail = fetch_web_detail_with_cookie(client, resolved.aweme_id, user_cookie)
                    if not raw_item and web_detail:
                        raw_item = web_detail

                if raw_item:
                    engine = "iesdouyin_ssr+cookie" if web_detail else "iesdouyin_ssr"
                    share_url = f"https://www.douyin.com/{'note' if kind == 'note' else 'video'}/{resolved.aweme_id}"
                    item_dict = normalize_item(
                        client,
                        raw_item,
                        share_url=share_url,
                        web_detail=web_detail,
                        engine=engine,
                    )
                elif settings.get("useYtDlpFallback", True):
                    yt_info = fetch_with_ytdlp(resolved.aweme_id, proxy_url=proxy_url)
                    if yt_info:
                        share_url = f"https://www.douyin.com/video/{resolved.aweme_id}"
                        item_dict = normalize_ytdlp(yt_info, share_url, resolved.aweme_id)

                if not item_dict:
                    detail = err_msg or "解析失败，请确认链接有效且作品未被删除或设为私密"
                    raise RuntimeError(f"{detail}（可在设置中填入抖音 Cookie 增强解析成功率）")

            with self._cache_lock:
                self._parse_cache[item_dict["awemeId"]] = (time.time(), item_dict)
            self.storage.save_history(item_dict)
            return item_dict

    def get_cached_item(self, aweme_id: str) -> dict[str, Any] | None:
        with self._cache_lock:
            entry = self._parse_cache.get(aweme_id)
            if entry and (time.time() - entry[0]) < 3600:
                return entry[1]
        return self.storage.get_history_item(aweme_id)


def make_handler(ctx: AppContext):
    class ApiHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            # Quiet clean stdout logging
            if os.environ.get("DY_DEBUG") == "1":
                super().log_message(fmt, *args)

        def _send_cors_headers(self) -> None:
            origin = self.headers.get("Origin") or "*"
            self.send_header("Access-Control-Allow-Origin", origin if origin != "null" else "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Range, X-Requested-With")
            self.send_header("Access-Control-Expose-Headers", "Content-Range, Content-Length, Accept-Ranges")
            self.send_header("Vary", "Origin")

        def _send_json(self, payload: Any, status: int = 200) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self._send_cors_headers()
            self.end_headers()
            self.wfile.write(body)

        def _send_ok(self, data: Any, status: int = 200) -> None:
            self._send_json({"ok": True, "data": data}, status=status)

        def _send_error_json(self, message: str, status: int = 400, code: str = "ERROR") -> None:
            self._send_json({"ok": False, "error": {"code": code, "message": message}}, status=status)

        def _read_json(self) -> dict[str, Any]:
            length_raw = self.headers.get("Content-Length", "0")
            try:
                length = int(length_raw)
            except ValueError:
                length = 0
            if length <= 0:
                return {}
            if length > 5 * 1024 * 1024:
                raise ValueError("请求体过大")
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8"))

        def do_OPTIONS(self) -> None:
            self.send_response(HTTPStatus.NO_CONTENT)
            self._send_cors_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path == "/api/v1/health":
                settings = load_settings()
                self._send_ok(
                    {
                        "appName": "PureDy",
                        "status": "ready",
                        "version": APP_VERSION,
                        "platforms": ["douyin", "bilibili", "xiaohongshu", "instagram"],
                        "engines": {
                            "iesdouyinSsr": True,
                            "bilibiliApi": True,
                            "xiaohongshuSsr": True,
                            "instagramSsr": True,
                            "mp4HeaderProbe": True,
                            "ffmpeg": bool(find_ffmpeg()),
                            "ytDlp": bool(shutil.which("yt-dlp")),
                            "cookieConfigured": bool((settings.get("douyinCookie") or "").strip()),
                            "bilibiliCookieConfigured": bool((settings.get("bilibiliCookie") or "").strip()),
                            "xiaohongshuCookieConfigured": bool((settings.get("xiaohongshuCookie") or "").strip()),
                            "instagramCookieConfigured": bool((settings.get("instagramCookie") or "").strip()),
                        },
                        "downloadDir": settings["downloadDir"],
                    }
                )
                return

            if path == "/api/v1/settings":
                self._send_ok(public_settings())
                return

            if path == "/api/v1/tasks":
                status_filter = (qs.get("status") or [None])[0]
                self._send_ok(ctx.storage.list_tasks(status=status_filter))
                return

            m_file = re.fullmatch(r"/api/v1/tasks/([a-zA-Z0-9_-]+)/file", path)
            if m_file:
                self._handle_task_file(m_file.group(1))
                return

            if path == "/api/v1/history":
                q = (qs.get("q") or [""])[0]
                self._send_ok(ctx.storage.list_history(query=q))
                return

            m_hist = re.fullmatch(r"/api/v1/history/([A-Za-z0-9_-]+)", path)
            if m_hist:
                item = ctx.storage.get_history_item(m_hist.group(1))
                if not item:
                    self._send_error_json("未找到历史记录", 404, "NOT_FOUND")
                    return
                self._send_ok(item)
                return

            if path == "/api/v1/events":
                self._handle_sse()
                return

            if path == "/api/v1/proxy/media":
                media_url = (qs.get("url") or [""])[0]
                self._handle_media_proxy(media_url)
                return

            # Static frontend
            self._serve_static(path)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            try:
                body = self._read_json()
            except Exception as exc:
                self._send_error_json(f"无效的 JSON 请求：{exc}", 400, "INVALID_JSON")
                return

            if path == "/api/v1/parse":
                raw_input = str(body.get("input") or body.get("url") or "").strip()
                if not raw_input:
                    self._send_error_json("请输入抖音、B 站、小红书或 Instagram 链接、分享口令或 BV 号", 400, "EMPTY_INPUT")
                    return
                page_raw = body.get("page")
                page_num = int(page_raw) if str(page_raw or "").isdigit() and int(page_raw) >= 1 else None
                try:
                    data = ctx.parse_single(raw_input, page=page_num)
                    self._send_ok(data)
                except ValueError as exc:
                    self._send_error_json(str(exc), 400, "INVALID_URL")
                except Exception as exc:
                    self._send_error_json(str(exc), 502, "PARSE_FAILED")
                return

            if path == "/api/v1/links/extract":
                raw_text = str(body.get("input") or "")
                extracted = extract_mixed_links(raw_text)
                truncated = len(extracted) > MAX_BATCH_LINKS
                limited = extracted[:MAX_BATCH_LINKS]
                self._send_ok(
                    {
                        "items": [{"platform": plat, "url": url} for plat, url in limited],
                        "total": len(extracted),
                        "truncated": truncated,
                        "limit": MAX_BATCH_LINKS,
                    }
                )
                return

            if path == "/api/v1/parse/batch":
                raw_urls = body.get("urls")
                if isinstance(raw_urls, list) and raw_urls:
                    targets = [str(u).strip() for u in raw_urls if str(u).strip()]
                else:
                    targets = [u for _, u in extract_mixed_links(str(body.get("input") or ""))]
                if not targets:
                    self._send_error_json("未在输入内容中识别到任何抖音、B 站、小红书或 Instagram 链接", 400, "EMPTY_INPUT")
                    return
                if len(targets) > MAX_BATCH_LINKS:
                    targets = targets[:MAX_BATCH_LINKS]
                results: list[dict[str, Any]] = []
                for idx, t in enumerate(targets):
                    if idx > 0:
                        time.sleep(0.3)
                    try:
                        parsed_item = ctx.parse_single(t)
                        results.append({"input": t, "ok": True, "data": parsed_item})
                    except Exception as exc:
                        results.append({"input": t, "ok": False, "error": str(exc)})
                self._send_ok(results)
                return

            if path == "/api/v1/downloads":
                self._handle_create_downloads(body)
                return

            if path == "/api/v1/tasks/pause-all":
                paused = ctx.downloader.pause_all()
                self._send_ok({"paused": paused})
                return

            if path == "/api/v1/tasks/resume-all":
                resumed = ctx.downloader.resume_all()
                self._send_ok({"resumed": resumed})
                return

            if path == "/api/v1/tasks/clear":
                removed = ctx.storage.clear_completed_tasks()
                ctx.hub.publish("tasks_cleared", {"removed": removed})
                self._send_ok({"removed": removed})
                return

            m_act = re.fullmatch(r"/api/v1/tasks/([a-zA-Z0-9_-]+)/(pause|resume|cancel|open-folder)", path)
            if m_act:
                task_id, action = m_act.group(1), m_act.group(2)
                if action == "pause":
                    t = ctx.downloader.pause_task(task_id)
                elif action == "resume":
                    t = ctx.downloader.resume_task(task_id)
                elif action == "cancel":
                    t = ctx.downloader.cancel_task(task_id)
                else:
                    t = ctx.storage.get_task_internal(task_id)
                    if not t:
                        self._send_error_json("任务不存在", 404, "NOT_FOUND")
                        return
                    ok = _reveal_in_explorer(Path(t["savePath"]))
                    if not ok:
                        self._send_error_json("无法打开文件所在目录", 500, "OPEN_FAILED")
                        return
                    self._send_ok({"opened": True, "savePath": t["savePath"]})
                    return
                if not t:
                    self._send_error_json("任务不存在", 404, "NOT_FOUND")
                    return
                self._send_ok(t)
                return

            if path == "/api/v1/system/open-download-dir":
                settings = load_settings()
                dl_dir = Path(settings["downloadDir"])
                dl_dir.mkdir(parents=True, exist_ok=True)
                ok = _reveal_in_explorer(dl_dir)
                self._send_ok({"opened": ok, "downloadDir": str(dl_dir)})
                return

            if path == "/api/v1/system/show-window":
                cb = ctx.on_show_window
                if callable(cb):
                    try:
                        cb()
                        self._send_ok({"shown": True, "mode": "native"})
                    except Exception as exc:
                        self._send_error_json(f"唤起窗口失败：{exc}", 500, "SHOW_FAILED")
                    return
                self._send_ok({"shown": False, "mode": "headless"})
                return

            self._send_error_json("接口不存在", 404, "NOT_FOUND")

        def do_PUT(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/api/v1/settings":
                try:
                    body = self._read_json()
                    patch = dict(body)
                    # Preserve existing cookies if user did not explicitly edit/clear them
                    if patch.get("clearCookie"):
                        patch["douyinCookie"] = ""
                    elif "douyinCookie" in patch and not str(patch.get("douyinCookie") or "").strip():
                        patch.pop("douyinCookie", None)
                    if patch.get("clearBilibiliCookie"):
                        patch["bilibiliCookie"] = ""
                    elif "bilibiliCookie" in patch and not str(patch.get("bilibiliCookie") or "").strip():
                        patch.pop("bilibiliCookie", None)
                    if patch.get("clearXhsCookie"):
                        patch["xiaohongshuCookie"] = ""
                    elif "xiaohongshuCookie" in patch and not str(patch.get("xiaohongshuCookie") or "").strip():
                        patch.pop("xiaohongshuCookie", None)
                    if patch.get("clearInstagramCookie"):
                        patch["instagramCookie"] = ""
                    elif "instagramCookie" in patch and not str(patch.get("instagramCookie") or "").strip():
                        patch.pop("instagramCookie", None)
                    saved = save_settings(patch)
                    self._send_ok(public_settings(saved))
                except Exception as exc:
                    self._send_error_json(f"保存设置失败：{exc}", 400, "SETTINGS_ERROR")
                return
            self._send_error_json("接口不存在", 404, "NOT_FOUND")

        def do_DELETE(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            m_task = re.fullmatch(r"/api/v1/tasks/([a-zA-Z0-9_-]+)", path)
            if m_task:
                task_id = m_task.group(1)
                delete_file = (qs.get("deleteFile") or ["false"])[0].lower() == "true"
                ctx.downloader.cancel_task(task_id)
                deleted = ctx.storage.delete_task(task_id)
                if not deleted:
                    self._send_error_json("任务不存在", 404, "NOT_FOUND")
                    return
                if delete_file and deleted.get("savePath"):
                    p = Path(deleted["savePath"])
                    for cand in (p, p.with_name(p.name + ".part")):
                        if cand.exists():
                            try:
                                cand.unlink()
                            except OSError:
                                pass
                ctx.hub.publish("task_deleted", {"id": task_id})
                self._send_ok({"deleted": True, "id": task_id})
                return

            if path == "/api/v1/history":
                count = ctx.storage.clear_history()
                self._send_ok({"removed": count})
                return

            m_hist = re.fullmatch(r"/api/v1/history/([A-Za-z0-9_-]+)", path)
            if m_hist:
                ok = ctx.storage.delete_history(m_hist.group(1))
                self._send_ok({"deleted": ok})
                return

            self._send_error_json("接口不存在", 404, "NOT_FOUND")

        def _handle_create_downloads(self, body: dict[str, Any]) -> None:
            aweme_id = str(body.get("awemeId") or "").strip()
            item = body.get("item") if isinstance(body.get("item"), dict) else None
            if not item and aweme_id:
                item = ctx.get_cached_item(aweme_id)
            if not item:
                self._send_error_json("未找到对应的解析结果，请先解析链接", 400, "ITEM_NOT_FOUND")
                return

            custom_dir = str(body.get("customDir") or "")
            subfolder = bool(body.get("subfolderByAuthor", False))
            stream_id = str(body.get("streamId") or "").strip()
            want_images = bool(body.get("downloadImages", item.get("mediaType") == "images"))
            want_live = bool(body.get("downloadLiveVideos", False))
            want_cover = bool(body.get("downloadCover", False))
            want_audio = bool(body.get("downloadAudio", False))

            created: list[dict[str, Any]] = []

            if item.get("mediaType") == "video":
                streams = item.get("streams") or []
                if stream_id != "none" and streams:
                    selected = next((s for s in streams if s["id"] == stream_id), None) if stream_id else None
                    if not selected:
                        # Always prefer the highest lossless master stream by default
                        selected = next((s for s in streams if s.get("isLossless")), None) or streams[0]
                    created.append(
                        ctx.downloader.enqueue_stream(
                            item, selected, custom_dir=custom_dir, subfolder_by_author=subfolder
                        )
                    )
            elif want_images:
                images = item.get("images") or []
                indices = body.get("imageIndices")
                image_format = str(body.get("imageFormat") or "raw").lower()
                allowed = set(int(i) for i in indices) if isinstance(indices, list) and indices else None
                for img in images:
                    if allowed is not None and img.get("index") not in allowed:
                        continue
                    if img.get("isVideo") and isinstance(img.get("videoStream"), dict):
                        created.append(
                            ctx.downloader.enqueue_stream(
                                item,
                                img["videoStream"],
                                custom_dir=custom_dir,
                                subfolder_by_author=subfolder,
                                index=int(img.get("index") or 1),
                            )
                        )
                        continue
                    chosen_url = img["url"]
                    chosen_ext = img.get("ext") or "jpg"
                    chosen_label = "图集原图"
                    chosen_backups = list(img.get("fallbackUrls") or [])
                    if image_format == "png" and img.get("pngUrl"):
                        chosen_url = img["pngUrl"]
                        chosen_ext = "png"
                        chosen_label = "图集无损PNG"
                        chosen_backups = [img["url"]] + chosen_backups
                    elif image_format == "jpg" and img.get("jpgUrl"):
                        chosen_url = img["jpgUrl"]
                        chosen_ext = "jpg"
                        chosen_label = "图集JPG"
                        chosen_backups = [img["url"]] + chosen_backups
                    created.append(
                        ctx.downloader.enqueue_asset(
                            item=item,
                            url=chosen_url,
                            label=chosen_label,
                            media_type="images",
                            ext=chosen_ext,
                            index=int(img.get("index") or 1),
                            headers=img.get("headers") or _proxy_headers_for_url(chosen_url),
                            fallback_urls=chosen_backups,
                            custom_dir=custom_dir,
                            subfolder_by_author=subfolder,
                        )
                    )
                    if want_live and img.get("liveVideoUrl"):
                        created.append(
                            ctx.downloader.enqueue_asset(
                                item=item,
                                url=img["liveVideoUrl"],
                                label="实况视频",
                                media_type="video",
                                ext="mp4",
                                index=int(img.get("index") or 1),
                                headers=img.get("headers") or CDN_HEADERS,
                                custom_dir=custom_dir,
                                subfolder_by_author=subfolder,
                            )
                        )

            if want_cover and item.get("coverUrl"):
                cover_url = item["coverUrl"]
                ext = "webp" if ".webp" in cover_url else ("png" if ".png" in cover_url else "jpg")
                created.append(
                    ctx.downloader.enqueue_asset(
                        item=item,
                        url=cover_url,
                        label="无水印封面",
                        media_type="cover",
                        ext=ext,
                        headers=_proxy_headers_for_url(cover_url),
                        custom_dir=custom_dir,
                        subfolder_by_author=subfolder,
                    )
                )

            if want_audio and isinstance(item.get("audio"), dict) and item["audio"].get("url"):
                audio = item["audio"]
                created.append(
                    ctx.downloader.enqueue_asset(
                        item=item,
                        url=audio["url"],
                        label="原声音频",
                        media_type="audio",
                        ext=audio.get("ext") or "mp3",
                        headers=audio.get("headers") or CDN_HEADERS,
                        custom_dir=custom_dir,
                        subfolder_by_author=subfolder,
                    )
                )

            if not created:
                self._send_error_json("没有可加入队列的下载内容", 400, "NOTHING_TO_DOWNLOAD")
                return

            self._send_ok(created, status=201)

        def _handle_task_file(self, task_id: str) -> None:
            t = ctx.storage.get_task_internal(task_id)
            if not t or not t.get("savePath"):
                self._send_error_json("文件不存在", 404, "NOT_FOUND")
                return
            p = Path(t["savePath"])
            if not p.is_file():
                self._send_error_json("磁盘文件已被移动或删除", 404, "FILE_MISSING")
                return
            ctype, _ = mimetypes.guess_type(str(p))
            ctype = ctype or "application/octet-stream"
            size = p.stat().st_size
            encoded_name = quote(p.name)
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{encoded_name}")
            self._send_cors_headers()
            self.end_headers()
            with p.open("rb") as f:
                while True:
                    chunk = f.read(262144)
                    if not chunk:
                        break
                    self.wfile.write(chunk)

        def _handle_sse(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self._send_cors_headers()
            self.end_headers()

            sub = ctx.hub.subscribe()
            try:
                # Initial snapshot so reconnecting clients sync cleanly
                snapshot = json.dumps(ctx.storage.list_tasks(), ensure_ascii=False)
                self.wfile.write(f"event: snapshot\ndata: {snapshot}\n\n".encode("utf-8"))
                self.wfile.flush()

                while True:
                    try:
                        msg = sub.get(timeout=15.0)
                        payload = json.dumps(msg["data"], ensure_ascii=False)
                        self.wfile.write(f"event: {msg['event']}\ndata: {payload}\n\n".encode("utf-8"))
                        self.wfile.flush()
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                ctx.hub.unsubscribe(sub)

        def _handle_media_proxy(self, url: str) -> None:
            if not url or not _is_allowed_media_url(url):
                self._send_error_json("不支持的预览地址", 403, "FORBIDDEN_PROXY")
                return
            req_headers = _proxy_headers_for_url(url)
            rng = self.headers.get("Range")
            if rng:
                req_headers["Range"] = rng

            settings = load_settings()
            host = (urlparse(url).hostname or "").lower()
            is_ig_host = any(host == suf.lstrip(".") or host.endswith(suf) for suf in IG_HOST_SUFFIXES)
            proxy = resolve_effective_proxy(settings, prefer_system_proxy=is_ig_host)
            try:
                with httpx.Client(
                    timeout=httpx.Timeout(30.0, connect=10.0),
                    proxy=proxy,
                    follow_redirects=True,
                ) as client:
                    with client.stream("GET", url, headers=req_headers) as resp:
                        if resp.status_code not in (200, 206):
                            self._send_error_json(f"媒体源返回 HTTP {resp.status_code}", resp.status_code, "UPSTREAM_ERROR")
                            return
                        self.send_response(resp.status_code)
                        for h in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
                            val = resp.headers.get(h)
                            if val:
                                self.send_header(h, val)
                        if not resp.headers.get("Accept-Ranges"):
                            self.send_header("Accept-Ranges", "bytes")
                        self.send_header("Cache-Control", "public, max-age=1800")
                        self._send_cors_headers()
                        self.end_headers()
                        for chunk in resp.iter_bytes(chunk_size=131072):
                            if chunk:
                                self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError):
                return
            except httpx.HTTPError as exc:
                try:
                    self._send_error_json(f"预览代理失败：{exc}", 502, "PROXY_FAILED")
                except OSError:
                    pass

        def _serve_static(self, req_path: str) -> None:
            rel = unquote(req_path).lstrip("/")
            if not rel:
                rel = "index.html"
            target = (FRONTEND_DIR / rel).resolve()
            frontend_root = FRONTEND_DIR.resolve()
            if not target.is_relative_to(frontend_root):
                self._send_error_json("拒绝访问", 403, "FORBIDDEN")
                return
            if not target.is_file():
                # SPA fallback for extension-less routes
                if "." not in Path(rel).name:
                    target = frontend_root / "index.html"
                if not target.is_file():
                    self._send_error_json("资源不存在", 404, "NOT_FOUND")
                    return
            data = target.read_bytes()
            ctype, _ = mimetypes.guess_type(str(target))
            ctype = ctype or "application/octet-stream"
            if ctype.startswith("text/") or ctype == "application/javascript":
                ctype += "; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self._send_cors_headers()
            self.end_headers()
            self.wfile.write(data)

    return ApiHandler


def create_server(host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    ctx = AppContext()
    handler_cls = make_handler(ctx)
    server = ThreadingHTTPServer((host, port), handler_cls)
    server.daemon_threads = True
    server.app_ctx = ctx  # type: ignore[attr-defined]
    return server
