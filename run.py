from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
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


def _is_port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def _find_chromium_app_binary() -> str | None:
    if sys.platform != "win32":
        return None
    candidates = [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / r"Microsoft\Edge\Application\msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / r"Microsoft\Edge\Application\msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / r"Google\Chrome\Application\chrome.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / r"Google\Chrome\Application\chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / r"Google\Chrome\Application\chrome.exe",
    ]
    for p in candidates:
        if p.is_file():
            return str(p)
    return shutil.which("msedge") or shutil.which("chrome")


def _open_ui(url: str, browser_only: bool = False) -> None:
    if not browser_only:
        exe = _find_chromium_app_binary()
        if exe:
            try:
                subprocess.Popen(
                    [exe, f"--app={url}", "--window-size=1120,820"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return
            except OSError:
                pass
    webbrowser.open(url)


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


def _run_with_tray(server, url: str, browser_only: bool, auto_open: bool) -> None:
    import pystray

    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    if auto_open:
        threading.Timer(0.45, lambda: _open_ui(url, browser_only=browser_only)).start()

    def on_open_app(icon, item) -> None:
        _open_ui(url, browser_only=False)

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
        pystray.MenuItem("打开 澄影 窗口", on_open_app, default=True),
        pystray.MenuItem("在浏览器中打开", on_open_browser),
        pystray.MenuItem("打开下载目录", on_open_dir),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("退出程序", on_quit),
    )

    icon = pystray.Icon("PureDy", _load_tray_image(), "澄影 PureDy · 无损原画下载器", menu)
    icon.run()
    server.server_close()


def main() -> None:
    parser = argparse.ArgumentParser(description="澄影 PureDy · 抖音无损原画下载器")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8765, help="监听端口（默认 8765）")
    parser.add_argument("--no-browser", action="store_true", help="启动时不自动打开界面")
    parser.add_argument("--browser-only", action="store_true", help="使用默认浏览器标签页打开（而非独立窗口）")
    parser.add_argument("--no-tray", action="store_true", help="禁用系统托盘常驻模式")
    args = parser.parse_args()

    ensure_dirs()
    settings = load_settings()

    # Single-instance check: if PureDy is already running on preferred port, just bring up its UI.
    if _check_existing_instance(args.host, args.port):
        display_host = "127.0.0.1" if args.host in ("0.0.0.0", "::", "") else args.host
        url = f"http://{display_host}:{args.port}"
        _log(f"检测到已运行的澄影实例：{url}，直接唤起界面")
        if not args.no_browser:
            _open_ui(url, browser_only=args.browser_only)
        return

    chosen_port = args.port
    if not _is_port_free(args.host, chosen_port):
        found = None
        for cand in range(args.port + 1, args.port + 25):
            if _check_existing_instance(args.host, cand):
                display_host = "127.0.0.1" if args.host in ("0.0.0.0", "::", "") else args.host
                url = f"http://{display_host}:{cand}"
                if not args.no_browser:
                    _open_ui(url, browser_only=args.browser_only)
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
    if use_tray:
        try:
            _run_with_tray(server, url, browser_only=args.browser_only, auto_open=not args.no_browser)
            return
        except Exception as exc:
            _log(f"[警告] 系统托盘初始化失败，切换为后台直连模式：{exc}")

    if not args.no_browser:
        threading.Timer(0.55, lambda: _open_ui(url, browser_only=args.browser_only)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        _log("正在关闭服务…")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
