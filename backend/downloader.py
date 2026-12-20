from __future__ import annotations

import hashlib
import os
import queue
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx

from .config import load_settings
from .douyin.client import CDN_HEADERS
from .storage import Storage

INVALID_CHARS = re.compile(r'[\\/:*?"<>|\r\n\t]+')
MULTISPACE = re.compile(r"\s+")


def sanitize_filename(name: str, max_len: int = 80) -> str:
    cleaned = INVALID_CHARS.sub("_", (name or "").strip())
    cleaned = MULTISPACE.sub(" ", cleaned).strip(" ._")
    if not cleaned:
        return "douyin_media"
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(" ._")
    return cleaned


def render_filename(
    template: str,
    author: str,
    title: str,
    aweme_id: str,
    quality: str,
    ext: str,
    index: int | None = None,
) -> str:
    safe_tpl = template or "{author}_{title}_{id}_{quality}"
    rendered = (
        safe_tpl.replace("{author}", sanitize_filename(author, 24))
        .replace("{title}", sanitize_filename(title, 52))
        .replace("{id}", sanitize_filename(aweme_id, 24))
        .replace("{quality}", sanitize_filename(quality, 24))
    )
    rendered = sanitize_filename(rendered, 140)
    if index is not None:
        rendered = f"{rendered}_{index:02d}"
    ext_clean = ext.lstrip(".").lower() or "mp4"
    return f"{rendered}.{ext_clean}"


def unique_target_path(directory: Path, filename: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / filename
    if not target.exists():
        return target
    stem = target.stem
    suffix = target.suffix
    counter = 1
    while counter < 9999:
        cand = directory / f"{stem} ({counter}){suffix}"
        if not cand.exists():
            return cand
        counter += 1
    return directory / f"{stem}_{int(time.time())}{suffix}"


def _verify_file_signature(path: Path, media_type: str, ext: str) -> tuple[bool, str]:
    try:
        size = path.stat().st_size
        if size < 64:
            return False, "下载文件过小，可能不是有效媒体文件"
        with path.open("rb") as f:
            head = f.read(32)
        if media_type == "video" or ext.lower() == "mp4":
            if b"ftyp" in head[:16]:
                return True, ""
            if head.lstrip().startswith((b"<", b"{")):
                return False, "CDN 返回了错误页面或 JSON 而非 MP4 视频流"
        elif media_type == "images" or ext.lower() in ("jpg", "jpeg", "png", "webp"):
            if head.startswith(b"\xff\xd8\xff") or head.startswith(b"\x89PNG") or (head[:4] == b"RIFF" and head[8:12] == b"WEBP"):
                return True, ""
        return True, ""
    except OSError as exc:
        return False, f"校验文件失败：{exc}"


class EventHub:
    """Broadcast real-time task events to SSE subscribers."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: list[queue.Queue[dict[str, Any]]] = []

    def subscribe(self) -> queue.Queue[dict[str, Any]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=200)
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def publish(self, event: str, data: dict[str, Any]) -> None:
        msg = {"event": event, "data": data, "ts": int(time.time() * 1000)}
        with self._lock:
            targets = list(self._subscribers)
        for q in targets:
            try:
                q.put_nowait(msg)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(msg)
                except queue.Empty:
                    pass


class DownloadManager:
    """Concurrent lossless stream downloader with pause/resume (.part) & SSE events."""

    def __init__(self, storage: Storage, hub: EventHub) -> None:
        self.storage = storage
        self.hub = hub
        self._lock = threading.Lock()
        self._signals: dict[str, str] = {}  # task_id -> 'pause' | 'cancel'
        self._active: set[str] = set()
        self._pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="dl-worker")
        self._sem_limit = int(load_settings().get("maxConcurrent", 3))
        self._queue_cond = threading.Condition(self._lock)

    def _emit_task(self, task: dict[str, Any] | None) -> None:
        if task:
            self.hub.publish("task", task)

    def enqueue_stream(
        self,
        item: dict[str, Any],
        stream: dict[str, Any],
        custom_dir: str = "",
        subfolder_by_author: bool = False,
    ) -> dict[str, Any]:
        settings = load_settings()
        base_dir = Path(custom_dir.strip() or settings["downloadDir"]).expanduser()
        if subfolder_by_author:
            base_dir = base_dir / sanitize_filename(item["author"]["nickname"], 32)
        quality_slug = "原画母版" if stream.get("isLossless") else (stream.get("resolution") or stream.get("badge") or "HD")
        filename = render_filename(
            settings["filenameTemplate"],
            item["author"]["nickname"],
            item["title"],
            item["awemeId"],
            quality_slug,
            stream.get("ext") or "mp4",
        )
        target_path = unique_target_path(base_dir, filename)
        task_id = uuid.uuid4().hex[:12]
        task = self.storage.insert_task(
            {
                "id": task_id,
                "awemeId": item["awemeId"],
                "title": item["title"],
                "author": item["author"]["nickname"],
                "mediaType": "video",
                "qualityId": stream["id"],
                "qualityLabel": stream["label"],
                "isLossless": bool(stream.get("isLossless")),
                "codec": stream.get("codec") or "",
                "resolution": stream.get("resolution") or "",
                "fps": float(stream.get("fps") or 0),
                "bitrateKbps": int(stream.get("bitrateKbps") or 0),
                "sourceUrl": stream["url"],
                "coverUrl": item.get("coverUrl") or "",
                "savePath": str(target_path),
                "filename": target_path.name,
                "status": "queued",
                "totalBytes": int(stream.get("sizeBytes") or 0),
                "_headers": stream.get("headers") or CDN_HEADERS,
                "_meta": {"fallbackUrl": stream.get("fallbackUrl") or "", "ext": stream.get("ext") or "mp4"},
            }
        )
        self._emit_task(task)
        self._submit(task_id)
        return task

    def enqueue_asset(
        self,
        item: dict[str, Any],
        url: str,
        label: str,
        media_type: str,
        ext: str,
        index: int | None = None,
        headers: dict[str, str] | None = None,
        custom_dir: str = "",
        subfolder_by_author: bool = False,
    ) -> dict[str, Any]:
        settings = load_settings()
        base_dir = Path(custom_dir.strip() or settings["downloadDir"]).expanduser()
        if subfolder_by_author:
            base_dir = base_dir / sanitize_filename(item["author"]["nickname"], 32)
        filename = render_filename(
            settings["filenameTemplate"],
            item["author"]["nickname"],
            item["title"],
            item["awemeId"],
            label,
            ext,
            index=index,
        )
        target_path = unique_target_path(base_dir, filename)
        task_id = uuid.uuid4().hex[:12]
        task = self.storage.insert_task(
            {
                "id": task_id,
                "awemeId": item["awemeId"],
                "title": item["title"],
                "author": item["author"]["nickname"],
                "mediaType": media_type,
                "qualityId": f"{media_type}_{index or 0}",
                "qualityLabel": label,
                "isLossless": media_type in ("images", "cover", "audio"),
                "codec": ext.upper(),
                "resolution": "",
                "fps": 0,
                "bitrateKbps": 0,
                "sourceUrl": url,
                "coverUrl": item.get("coverUrl") or "",
                "savePath": str(target_path),
                "filename": target_path.name,
                "status": "queued",
                "_headers": headers or CDN_HEADERS,
                "_meta": {"ext": ext},
            }
        )
        self._emit_task(task)
        self._submit(task_id)
        return task

    def _submit(self, task_id: str) -> None:
        with self._lock:
            self._signals.pop(task_id, None)
        self._pool.submit(self._run_task, task_id)

    def pause_task(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            if task_id in self._active:
                self._signals[task_id] = "pause"
                return self.storage.update_task(task_id, status="paused", speedBps=0)
        task = self.storage.update_task(task_id, status="paused", speedBps=0)
        self._emit_task(task)
        return task

    def resume_task(self, task_id: str) -> dict[str, Any] | None:
        internal = self.storage.get_task_internal(task_id)
        if not internal:
            return None
        if internal["status"] in ("downloading", "queued", "completed"):
            return self.storage.update_task(task_id)
        task = self.storage.update_task(task_id, status="queued", error="", speedBps=0)
        self._emit_task(task)
        self._submit(task_id)
        return task

    def cancel_task(self, task_id: str) -> dict[str, Any] | None:
        internal = self.storage.get_task_internal(task_id)
        if not internal:
            return None
        with self._lock:
            if task_id in self._active:
                self._signals[task_id] = "cancel"
        part = Path(internal["savePath"] + ".part") if internal.get("savePath") else None
        if part and part.exists() and task_id not in self._active:
            try:
                part.unlink()
            except OSError:
                pass
        task = self.storage.update_task(task_id, status="cancelled", speedBps=0)
        self._emit_task(task)
        return task

    def _acquire_slot(self, task_id: str) -> bool:
        with self._queue_cond:
            while True:
                sig = self._signals.get(task_id)
                if sig in ("pause", "cancel"):
                    return False
                self._sem_limit = max(1, min(8, int(load_settings().get("maxConcurrent", 3))))
                if len(self._active) < self._sem_limit:
                    self._active.add(task_id)
                    return True
                self._queue_cond.wait(timeout=0.5)

    def _release_slot(self, task_id: str) -> None:
        with self._queue_cond:
            self._active.discard(task_id)
            self._signals.pop(task_id, None)
            self._queue_cond.notify_all()

    def _run_task(self, task_id: str) -> None:
        if not self._acquire_slot(task_id):
            return
        try:
            internal = self.storage.get_task_internal(task_id)
            if not internal:
                return
            settings = load_settings()
            target = Path(internal["savePath"])
            target.parent.mkdir(parents=True, exist_ok=True)
            part = target.with_name(target.name + ".part")
            existing = part.stat().st_size if part.exists() else 0

            headers = dict(internal.get("_headers") or CDN_HEADERS)
            if existing > 0:
                headers["Range"] = f"bytes={existing}-"

            proxy = settings.get("proxyUrl") or None
            timeout = httpx.Timeout(connect=15.0, read=60.0, write=30.0, pool=15.0)
            url = internal["sourceUrl"]
            fallback_url = (internal.get("_meta") or {}).get("fallbackUrl") or ""
            ext = (internal.get("_meta") or {}).get("ext") or target.suffix.lstrip(".") or "mp4"

            task = self.storage.update_task(
                task_id, status="downloading", downloadedBytes=existing, error=""
            )
            self._emit_task(task)

            downloaded = existing
            total = int(internal.get("totalBytes") or 0)
            hasher = hashlib.sha256() if (settings.get("verifySha256") and existing == 0) else None

            def attempt_stream(target_url: str, resume_from: int) -> str:
                nonlocal downloaded, total, hasher
                req_h = dict(internal.get("_headers") or CDN_HEADERS)
                if resume_from > 0:
                    req_h["Range"] = f"bytes={resume_from}-"
                with httpx.Client(timeout=timeout, proxy=proxy, follow_redirects=True) as client:
                    with client.stream("GET", target_url, headers=req_h) as resp:
                        if resp.status_code == 416 and part.exists() and total > 0 and resume_from >= total:
                            return "done"
                        if resp.status_code not in (200, 206):
                            raise RuntimeError(f"CDN 返回 HTTP {resp.status_code}")

                        if resp.status_code == 200:
                            # Server ignored Range, restart clean
                            resume_from = 0
                            downloaded = 0
                            mode = "wb"
                            hasher = hashlib.sha256() if settings.get("verifySha256") else None
                            cl = resp.headers.get("content-length", "")
                            if cl.isdigit():
                                total = int(cl)
                        else:
                            mode = "ab"
                            cr = resp.headers.get("content-range", "")
                            if "/" in cr:
                                tail = cr.rsplit("/", 1)[-1].strip()
                                if tail.isdigit():
                                    total = int(tail)

                        last_emit = time.monotonic()
                        last_bytes = downloaded
                        speed_ema = 0.0

                        with part.open(mode) as fh:
                            for chunk in resp.iter_bytes(chunk_size=262144):
                                with self._lock:
                                    sig = self._signals.get(task_id)
                                if sig == "pause":
                                    return "paused"
                                if sig == "cancel":
                                    return "cancelled"
                                if not chunk:
                                    continue
                                fh.write(chunk)
                                if hasher is not None:
                                    hasher.update(chunk)
                                downloaded += len(chunk)

                                now = time.monotonic()
                                dt = now - last_emit
                                if dt >= 0.25:
                                    inst = (downloaded - last_bytes) / dt
                                    speed_ema = inst if speed_ema == 0 else (speed_ema * 0.65 + inst * 0.35)
                                    pct = (downloaded / total * 100.0) if total > 0 else 0.0
                                    upd = self.storage.update_task(
                                        task_id,
                                        status="downloading",
                                        progress=min(99.9, pct),
                                        downloadedBytes=downloaded,
                                        totalBytes=total,
                                        speedBps=int(speed_ema),
                                    )
                                    self._emit_task(upd)
                                    last_emit = now
                                    last_bytes = downloaded
                return "done"

            try:
                outcome = attempt_stream(url, existing)
            except Exception as first_err:
                if fallback_url and fallback_url != url:
                    outcome = attempt_stream(fallback_url, part.stat().st_size if part.exists() else 0)
                else:
                    raise first_err

            if outcome == "paused":
                pct = (downloaded / total * 100.0) if total > 0 else 0.0
                upd = self.storage.update_task(
                    task_id, status="paused", progress=pct, downloadedBytes=downloaded, totalBytes=total, speedBps=0
                )
                self._emit_task(upd)
                return

            if outcome == "cancelled":
                if part.exists():
                    try:
                        part.unlink()
                    except OSError:
                        pass
                upd = self.storage.update_task(task_id, status="cancelled", speedBps=0)
                self._emit_task(upd)
                return

            # Validate magic header to ensure lossless authentic media file
            ok, reason = _verify_file_signature(part, internal["mediaType"], ext)
            if not ok:
                raise RuntimeError(reason)

            # Finalize atomically
            os.replace(part, target)
            final_size = target.stat().st_size
            digest = ""
            if settings.get("verifySha256"):
                if hasher is not None:
                    digest = hasher.hexdigest()
                else:
                    h = hashlib.sha256()
                    with target.open("rb") as f:
                        for buf in iter(lambda: f.read(1048576), b""):
                            h.update(buf)
                    digest = h.hexdigest()

            upd = self.storage.update_task(
                task_id,
                status="completed",
                progress=100.0,
                downloadedBytes=final_size,
                totalBytes=final_size,
                speedBps=0,
                sha256=digest,
                savePath=str(target),
                filename=target.name,
                completedAt=int(time.time() * 1000),
                error="",
            )
            self._emit_task(upd)
        except Exception as exc:
            upd = self.storage.update_task(task_id, status="failed", speedBps=0, error=str(exc))
            self._emit_task(upd)
        finally:
            self._release_slot(task_id)
