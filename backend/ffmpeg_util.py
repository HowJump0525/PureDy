from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from .config import APP_ROOT, BUNDLE_ROOT


def find_ffmpeg() -> str | None:
    """Locate ffmpeg binary (system PATH -> bundled next to EXE / _MEIPASS -> imageio-ffmpeg)."""
    found = shutil.which("ffmpeg")
    if found:
        return found

    for base in (APP_ROOT, BUNDLE_ROOT):
        for rel in ("ffmpeg.exe", "bin/ffmpeg.exe", "tools/ffmpeg.exe"):
            cand = base / rel
            if cand.is_file():
                return str(cand)

    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).is_file():
            return exe
    except Exception:
        pass

    return None


def mux_lossless_mp4(video_path: Path, audio_path: Path, output_path: Path) -> None:
    """Losslessly remux separate video & audio streams into MP4 via stream copy (-c copy)."""
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("未检测到 ffmpeg，无法无损合并 B 站音视频流（请使用直出 MP4 档位或安装 ffmpeg）")

    tmp_out = output_path.with_name(f"{output_path.stem}.muxing.tmp.mp4")
    cmd = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(video_path),
        "-i",
        str(audio_path),
        "-c",
        "copy",
        "-movflags",
        "+faststart",
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        str(tmp_out),
    ]

    kwargs: dict = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 600,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

    proc = subprocess.run(cmd, **kwargs)
    if proc.returncode != 0 or not tmp_out.is_file() or tmp_out.stat().st_size < 1024:
        err = (proc.stderr or proc.stdout or "").strip()
        if tmp_out.exists():
            try:
                tmp_out.unlink()
            except OSError:
                pass
        raise RuntimeError(f"无损合流失败：{err[:240] or '未知 ffmpeg 错误'}")

    os.replace(tmp_out, output_path)
