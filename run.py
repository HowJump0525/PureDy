from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

from backend.config import BUNDLE_ROOT, DATA_DIR, IS_FROZEN, ensure_dirs, load_settings
from backend.server import _reveal_in_explorer, create_server

# Ensure HTTPS certificate bundle works inside frozen PyInstaller binaries
try:
    import certifi

    os.environ.setdefault("SSL_CERT_FILE", certifi.where())
    os.environ.setdefault("REQUESTS_CA_BUNDLE", certifi.where())
except Exception:
    pass

APP_TITLE = "澄影 PureDy · 多平台无损原画批量下载器"
APP_USER_MODEL_ID = "PureDy.Desktop.App"
DEFAULT_WINDOW_W = 1232
DEFAULT_WINDOW_H = 848
MIN_WINDOW_W = 880
MIN_WINDOW_H = 620


def _log(msg: str) -> None:
    try:
        if sys.stdout is not None:
            print(msg, flush=True)
    except Exception:
        pass
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        log_path = DATA_DIR / "app.log"
        if log_path.exists() and log_path.stat().st_size > 512 * 1024:
            log_path.write_text("", encoding="utf-8")
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with log_path.open("a", encoding="utf-8") as f:
            f.write(f"[{stamp}] {msg}\n")
    except Exception:
        pass


def _set_win32_app_identity() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


def _is_windows_dark_theme() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return int(val) == 0
    except Exception:
        return False


def _compute_initial_logical_rect() -> tuple[int, int, int | None, int | None]:
    """Return (log_w, log_h, log_x, log_y) centered inside the primary monitor work area."""
    if sys.platform != "win32":
        return DEFAULT_WINDOW_W, DEFAULT_WINDOW_H, None, None
    try:
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass

        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        work = RECT()
        if user32.SystemParametersInfoW(48, 0, ctypes.byref(work), 0):  # SPI_GETWORKAREA
            work_left, work_top = work.left, work.top
            work_w = max(800, work.right - work.left)
            work_h = max(600, work.bottom - work.top)
        else:
            work_left, work_top = 0, 0
            work_w = max(800, user32.GetSystemMetrics(0))
            work_h = max(600, user32.GetSystemMetrics(1))

        dc = user32.GetDC(0)
        dpi = gdi32.GetDeviceCaps(dc, 88) if dc else 96  # LOGPIXELSX
        if dc:
            user32.ReleaseDC(0, dc)
        scale = max(1.0, (dpi or 96) / 96.0)

        max_w = max(MIN_WINDOW_W, int((work_w - 40) / scale))
        max_h = max(MIN_WINDOW_H, int((work_h - 40) / scale))
        log_w = min(DEFAULT_WINDOW_W, max_w)
        log_h = min(DEFAULT_WINDOW_H, max_h)

        phys_w = int(round(log_w * scale))
        phys_h = int(round(log_h * scale))
        phys_x = work_left + max(0, (work_w - phys_w) // 2)
        phys_y = work_top + max(0, (work_h - phys_h) // 2)
        return log_w, log_h, int(round(phys_x / scale)), int(round(phys_y / scale))
    except Exception:
        return DEFAULT_WINDOW_W, DEFAULT_WINDOW_H, None, None


def _check_existing_instance(host: str, port: int) -> bool:
    import httpx

    probe_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    try:
        with httpx.Client(timeout=1.2) as client:
            r = client.get(f"http://{probe_host}:{port}/api/v1/health")
            if r.status_code == 200:
                data = r.json()
                return bool(data.get("ok") and data.get("data", {}).get("appName") == "PureDy")
    except Exception:
        return False
    return False


def _wake_existing_instance(url: str, browser_only: bool = False) -> None:
    if browser_only:
        webbrowser.open(url)
        return
    try:
        import httpx

        with httpx.Client(timeout=2.0) as client:
            r = client.post(f"{url}/api/v1/system/show-window", json={})
            if r.status_code == 200:
                payload = r.json()
                if payload.get("ok") and payload.get("data", {}).get("shown"):
                    return
    except Exception:
        pass
    webbrowser.open(url)


def _is_port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def _load_tray_image():
    from PIL import Image, ImageDraw

    ico_path = BUNDLE_ROOT / "assets" / "puredy.ico"
    if ico_path.is_file():
        return Image.open(ico_path).convert("RGBA")

    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([2, 2, 62, 62], radius=16, fill=(9, 9, 11, 255))
    d.line([(32, 16), (32, 40)], fill=(250, 250, 250, 255), width=6)
    d.line([(21, 30), (32, 41), (43, 30)], fill=(250, 250, 250, 255), width=6, joint="curve")
    d.line([(18, 48), (46, 48)], fill=(250, 250, 250, 255), width=6)
    return img


def _run_native_desktop(server, url: str, *, use_tray: bool) -> bool:
    """Launch a true standalone native desktop window via pywebview + Windows WebView2."""
    try:
        import webview
    except Exception as exc:
        _log(f"[警告] pywebview 不可用，将回退到浏览器模式：{exc}")
        return False

    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    webview.settings["ALLOW_DOWNLOADS"] = True
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True

    storage_dir = DATA_DIR / "webview_storage"
    storage_dir.mkdir(parents=True, exist_ok=True)
    ico_path = BUNDLE_ROOT / "assets" / "puredy.ico"
    icon_arg = str(ico_path) if ico_path.is_file() else None

    log_w, log_h, log_x, log_y = _compute_initial_logical_rect()
    bg_color = "#09090B" if _is_windows_dark_theme() else "#FAFAFA"

    window = webview.create_window(
        APP_TITLE,
        url=url,
        width=log_w,
        height=log_h,
        x=log_x,
        y=log_y,
        min_size=(MIN_WINDOW_W, MIN_WINDOW_H),
        resizable=True,
        text_select=True,
        background_color=bg_color,
    )
    if window is None:
        return False

    quitting = threading.Event()
    tray_icon_ref: list = []

    def show_window() -> None:
        try:
            window.show()
            window.restore()
            if sys.platform == "win32":
                try:
                    import ctypes

                    native = getattr(window, "native", None)
                    if native is not None and hasattr(native, "Handle"):
                        hwnd = int(native.Handle.ToInt64())
                        ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                        ctypes.windll.user32.SetForegroundWindow(hwnd)
                except Exception:
                    pass
        except Exception:
            pass

    app_ctx = getattr(server, "app_ctx", None)
    if app_ctx is not None:
        app_ctx.on_show_window = show_window

    def request_quit() -> None:
        quitting.set()
        if tray_icon_ref:
            try:
                tray_icon_ref[0].stop()
            except Exception:
                pass
        try:
            window.destroy()
        except Exception:
            pass

    if use_tray:
        def on_closing():
            if not quitting.is_set():
                try:
                    window.hide()
                except Exception:
                    pass
                return False
            return True

        window.events.closing += on_closing

        def _start_tray() -> None:
            try:
                import pystray

                def on_open_app(icon, item) -> None:
                    show_window()

                def on_open_browser(icon, item) -> None:
                    webbrowser.open(url)

                def on_open_dir(icon, item) -> None:
                    dl = Path(load_settings()["downloadDir"])
                    dl.mkdir(parents=True, exist_ok=True)
                    _reveal_in_explorer(dl)

                def on_quit(icon, item) -> None:
                    _log("用户从系统托盘退出澄影 PureDy")
                    request_quit()

                menu = pystray.Menu(
                    pystray.MenuItem("打开 澄影 窗口", on_open_app, default=True),
                    pystray.MenuItem("在浏览器中打开", on_open_browser),
                    pystray.MenuItem("打开下载目录", on_open_dir),
                    pystray.Menu.SEPARATOR,
                    pystray.MenuItem("退出程序", on_quit),
                )
                icon = pystray.Icon("PureDy", _load_tray_image(), "澄影 PureDy · 无损原画下载器", menu)
                tray_icon_ref.append(icon)
                icon.run()
            except Exception as exc:
                _log(f"[警告] 系统托盘启动失败，切换为关闭窗口即退出模式：{exc}")
                quitting.set()

        threading.Thread(target=_start_tray, daemon=True).start()

    try:
        start_kwargs = {
            "private_mode": False,
            "storage_path": str(storage_dir),
            "icon": icon_arg,
        }
        if sys.platform == "win32":
            start_kwargs["gui"] = "edgechromium"
        webview.start(**start_kwargs)
    except Exception as exc:
        _log(f"[错误] 原生窗口运行异常：{exc}")
        return False
    finally:
        quitting.set()
        if tray_icon_ref:
            try:
                tray_icon_ref[0].stop()
            except Exception:
                pass
        try:
            threading.Thread(target=server.shutdown, daemon=True).start()
            server.server_close()
        except Exception:
            pass
    return True


def _run_with_tray_browser(server, url: str, auto_open: bool) -> None:
    import pystray

    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    if auto_open:
        threading.Timer(0.45, lambda: webbrowser.open(url)).start()

    def on_open_browser(icon, item) -> None:
        webbrowser.open(url)

    def on_open_dir(icon, item) -> None:
        dl = Path(load_settings()["downloadDir"])
        dl.mkdir(parents=True, exist_ok=True)
        _reveal_in_explorer(dl)

    def on_quit(icon, item) -> None:
        _log("用户从系统托盘退出澄影 PureDy")
        icon.stop()
        threading.Thread(target=server.shutdown, daemon=True).start()

    menu = pystray.Menu(
        pystray.MenuItem("在浏览器中打开", on_open_browser, default=True),
        pystray.MenuItem("打开下载目录", on_open_dir),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("退出程序", on_quit),
    )

    icon = pystray.Icon("PureDy", _load_tray_image(), "澄影 PureDy · 无损原画下载器", menu)
    icon.run()
    server.server_close()


def main() -> None:
    _set_win32_app_identity()

    parser = argparse.ArgumentParser(description="澄影 PureDy · 多平台无损原画批量下载器")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8765, help="监听端口（默认 8765）")
    parser.add_argument("--no-browser", action="store_true", help="启动时不自动打开界面（仅运行后端服务）")
    parser.add_argument("--browser-only", action="store_true", help="使用默认浏览器标签页打开（而非原生独立窗口）")
    parser.add_argument("--no-tray", action="store_true", help="禁用系统托盘常驻模式（关闭窗口即退出）")
    args = parser.parse_args()

    ensure_dirs()
    settings = load_settings()

    # Single-instance check: if PureDy is already running, bring up its existing window.
    if _check_existing_instance(args.host, args.port):
        display_host = "127.0.0.1" if args.host in ("0.0.0.0", "::", "") else args.host
        url = f"http://{display_host}:{args.port}"
        _log(f"检测到已运行的澄影实例：{url}，直接唤起界面")
        if not args.no_browser:
            _wake_existing_instance(url, browser_only=args.browser_only)
        return

    chosen_port = args.port
    if not _is_port_free(args.host, chosen_port):
        found = None
        for cand in range(args.port + 1, args.port + 25):
            if _check_existing_instance(args.host, cand):
                display_host = "127.0.0.1" if args.host in ("0.0.0.0", "::", "") else args.host
                url = f"http://{display_host}:{cand}"
                if not args.no_browser:
                    _wake_existing_instance(url, browser_only=args.browser_only)
                return
            if _is_port_free(args.host, cand):
                found = cand
                break
        if found is None:
            _log(f"[错误] 端口 {args.port}-{args.port + 24} 均不可用")
            sys.exit(1)
        chosen_port = found

    try:
        server = create_server(host=args.host, port=chosen_port)
    except OSError as exc:
        _log(f"[错误] 无法启动服务 ({args.host}:{chosen_port})：{exc}")
        sys.exit(1)

    display_host = "127.0.0.1" if args.host in ("0.0.0.0", "::", "") else args.host
    url = f"http://{display_host}:{chosen_port}"
    _log(f"澄影 PureDy 已启动 | 地址: {url} | 保存目录: {settings['downloadDir']} | 独立EXE: {IS_FROZEN}")

    use_tray = (not args.no_tray) and (IS_FROZEN or sys.stdout is None)

    if (not args.no_browser) and (not args.browser_only):
        if _run_native_desktop(server, url, use_tray=use_tray):
            return

    if use_tray:
        try:
            _run_with_tray_browser(server, url, auto_open=not args.no_browser)
            return
        except Exception as exc:
            _log(f"[警告] 系统托盘初始化失败，切换为后台直连模式：{exc}")

    if not args.no_browser:
        threading.Timer(0.55, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        _log("正在关闭服务…")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
