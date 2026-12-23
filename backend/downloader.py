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

from .config import load_settings, resolve_effective_proxy
from .douyin.client import CDN_HEADERS
from .ffmpeg_util import mux_lossless_mp4
from .storage import Storage

INVALID_CHARS = re.compile(r'[\\/:*?"<>|\r\n\t]+')
MULTISPACE = re.compile(r"\s+")


def sanitize_filename(name: str, max_len: int = 80) -> str:
    cleaned = INVALID_CHARS.sub("_", (name or "").strip())
    cleaned = MULTISPACE.sub(" ", cleaned).strip(" ._")
    if not cleaned:
        return "puredy_media"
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


def _expand_retry_urls(primary_url: str, backup_url: str, extra_urls: list[str] | None = None) -> list[str]:
    """Build deduplicated candidate mirror list, including dynamic Douyin play mirrors."""
    seen: set[str] = set()
    out: list[str] = []

    def add(u: str) -> None:
        if u and u not in seen:
            seen.add(u)
            out.append(u)

    add(primary_url)
    add(backup_url)
    for u in (extra_urls or []):
        add(u)

    # Dynamically add alternate Douyin play hosts/lines even for legacy saved DB tasks
    for u in list(out):
        if "/aweme/v1/play/" in u:
            if "line=0" in u:
                add(u.replace("line=0", "line=1"))
            for host in ("www.iesdouyin.com", "www.douyin.com", "aweme.snssdk.com"):
                add(re.sub(r"https?://[^/]+/aweme/v1/play/", f"https://{host}/aweme/v1/play/", u))
    return out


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
        index: int | None = None,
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
            index=index,
        )
        target_path = unique_target_path(base_dir, filename)
        task_id = uuid.uuid4().hex[:12]
        task = self.storage.insert_task(
            {
                "id": task_id,
                "awemeId": item["awemeId"],
                "platform": item.get("platform", "douyin"),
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
                "_meta": {
                    "fallbackUrl": stream.get("fallbackUrl") or "",
                    "fallbackUrls": list(stream.get("fallbackUrls") or []),
                    "ext": stream.get("ext") or "mp4",
                    "isDash": bool(stream.get("isDash")),
                    "audioUrl": stream.get("audioUrl") or "",
                    "audioFallbackUrl": stream.get("audioFallbackUrl") or "",
                    "audioExt": stream.get("audioExt") or "m4a",
                },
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
        fallback_urls: list[str] | None = None,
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
                "platform": item.get("platform", "douyin"),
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
                "_meta": {"ext": ext, "fallbackUrls": list(fallback_urls or [])},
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
        with self._queue_cond:
            self._signals[task_id] = "pause"
            self._queue_cond.notify_all()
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

    def pause_all(self) -> int:
        tasks = self.storage.list_tasks(limit=500)
        count = 0
        for t in tasks:
            if t["status"] in ("queued", "downloading"):
                if self.pause_task(t["id"]):
                    count += 1
        return count

    def resume_all(self) -> int:
        tasks = self.storage.list_tasks(limit=500)
        count = 0
        for t in reversed(tasks):
            if t["status"] in ("paused", "failed"):
                if self.resume_task(t["id"]):
                    count += 1
        return count

    def cancel_task(self, task_id: str) -> dict[str, Any] | None:
        internal = self.storage.get_task_internal(task_id)
        if not internal:
            return None
        with self._queue_cond:
            is_active = task_id in self._active
            self._signals[task_id] = "cancel"
            self._queue_cond.notify_all()
        if internal.get("savePath") and not is_active:
            p = Path(internal["savePath"])
            for cand in (
                p.with_name(p.name + ".part"),
                p.with_name(p.stem + ".video.m4s.part"),
                p.with_name(p.stem + ".audio.m4s.part"),
            ):
                if cand.exists():
                    try:
                        cand.unlink()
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
                    self._signals.pop(task_id, None)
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
            meta = internal.get("_meta") or {}
            is_dash = bool(meta.get("isDash") and meta.get("audioUrl"))
            proxy = resolve_effective_proxy(settings, prefer_system_proxy=(internal.get("platform") == "instagram"))
            timeout = httpx.Timeout(connect=15.0, read=60.0, write=30.0, pool=15.0)
            url = internal["sourceUrl"]
            fallback_url = meta.get("fallbackUrl") or ""
            ext = meta.get("ext") or target.suffix.lstrip(".") or "mp4"
            req_headers_base = dict(internal.get("_headers") or CDN_HEADERS)

            def download_file_stream(
                dest_part: Path,
                primary_url: str,
                backup_url: str,
                base_offset_bytes: int,
                known_total_ref: list[int],
                compute_hash: bool = False,
                extra_urls: list[str] | None = None,
            ) -> tuple[str, int, Any]:
                local_existing = dest_part.stat().st_size if dest_part.exists() else 0
                local_done = local_existing
                local_hasher = hashlib.sha256() if (compute_hash and local_existing == 0) else None
                candidates = _expand_retry_urls(primary_url, backup_url, extra_urls)

                def attempt(target_url: str, resume_from: int, alt_mobile_ua: bool = False) -> str:
                    nonlocal local_done, local_hasher
                    req_h = dict(req_headers_base)
                    if alt_mobile_ua:
                        req_h["User-Agent"] = (
                            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) "
                            "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Mobile/15E148 Safari/604.1"
                        )
                    if resume_from > 0:
                        req_h["Range"] = f"bytes={resume_from}-"
                    expected_len = 0
                    with httpx.Client(timeout=timeout, proxy=proxy, follow_redirects=True) as client:
                        with client.stream("GET", target_url, headers=req_h) as resp:
                            if resp.status_code == 416 and dest_part.exists() and resume_from > 0:
                                return "done"
                            if resp.status_code not in (200, 206):
                                raise RuntimeError(f"CDN 返回 HTTP {resp.status_code}")

                            ctype = (resp.headers.get("content-type") or "").lower()
                            if ctype.startswith(("text/html", "application/json")):
                                raise RuntimeError(f"CDN 返回了非媒体内容 ({ctype})")

                            if resp.status_code == 200:
                                cl_raw = (resp.headers.get("content-length") or "").strip()
                                if cl_raw.isdigit() and int(cl_raw) == 0:
                                    raise RuntimeError("CDN 返回空响应体 (Content-Length: 0)")
                                local_done = 0
                                mode = "wb"
                                local_hasher = hashlib.sha256() if compute_hash else None
                                if cl_raw.isdigit():
                                    expected_len = int(cl_raw)
                                    if not is_dash:
                                        known_total_ref[0] = expected_len
                                    else:
                                        known_total_ref[1] = expected_len
                            else:
                                mode = "ab"
                                cr = resp.headers.get("content-range", "")
                                if "/" in cr:
                                    tail = cr.rsplit("/", 1)[-1].strip()
                                    if tail.isdigit():
                                        expected_len = int(tail)
                                        if not is_dash:
                                            known_total_ref[0] = expected_len
                                        else:
                                            known_total_ref[1] = expected_len

                            last_emit = time.monotonic()
                            last_bytes = local_done
                            speed_ema = 0.0

                            with dest_part.open(mode) as fh:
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
                                    if local_hasher is not None:
                                        local_hasher.update(chunk)
                                    local_done += len(chunk)

                                    now = time.monotonic()
                                    dt = now - last_emit
                                    if dt >= 0.25:
                                        inst = (local_done - last_bytes) / dt
                                        speed_ema = inst if speed_ema == 0 else (speed_ema * 0.65 + inst * 0.35)
                                        agg_done = base_offset_bytes + local_done
                                        agg_total = max(known_total_ref[0], agg_done)
                                        pct = (agg_done / agg_total * 100.0) if agg_total > 0 else 0.0
                                        upd = self.storage.update_task(
                                            task_id,
                                            status="downloading",
                                            progress=min(99.5 if is_dash else 99.9, pct),
                                            downloadedBytes=agg_done,
                                            totalBytes=agg_total,
                                            speedBps=int(speed_ema),
                                        )
                                        self._emit_task(upd)
                                        last_emit = now
                                        last_bytes = local_done

                    if local_done < 64:
                        raise RuntimeError(f"CDN 返回内容过短 ({local_done} B)")
                    if expected_len > 0 and local_done < expected_len:
                        raise RuntimeError(f"传输提前中断 ({local_done}/{expected_len} B)")
                    return "done"

                last_err: Exception | None = None
                for round_idx in range(2):
                    for idx, cand_url in enumerate(candidates):
                        try:
                            cur_resume = dest_part.stat().st_size if dest_part.exists() else 0
                            # On second round or Douyin play URLs, alternate mobile UA
                            use_mobile = (round_idx == 1 and "/aweme/v1/play/" in cand_url)
                            out = attempt(cand_url, cur_resume, alt_mobile_ua=use_mobile)
                            return out, local_done, local_hasher
                        except Exception as exc:
                            last_err = exc
                            # Clean tiny invalid stub before trying next mirror
                            if dest_part.exists() and dest_part.stat().st_size < 64:
                                try:
                                    dest_part.unlink()
                                except OSError:
                                    pass
                            if round_idx == 0 and idx == 0 and "/aweme/v1/play/" in cand_url:
                                time.sleep(0.5)
                            continue
                    if round_idx == 0:
                        time.sleep(1.0)
                if last_err is not None:
                    raise last_err
                raise RuntimeError("没有可用的下载镜像地址")

            total_ref = [int(internal.get("totalBytes") or 0), 0]
            hasher = None

            if is_dash:
                audio_url = str(meta.get("audioUrl") or "")
                audio_backup = str(meta.get("audioFallbackUrl") or "")
                v_part = target.with_name(f"{target.stem}.video.m4s.part")
                a_part = target.with_name(f"{target.stem}.audio.m4s.part")
                v_done_flag = target.with_name(f"{target.stem}.video.m4s.ok")

                v_existing = v_part.stat().st_size if v_part.exists() else 0
                a_existing = a_part.stat().st_size if a_part.exists() else 0
                upd = self.storage.update_task(
                    task_id, status="downloading", downloadedBytes=v_existing + a_existing, error=""
                )
                self._emit_task(upd)

                if not v_done_flag.exists():
                    v_out, v_size, _ = download_file_stream(v_part, url, fallback_url, 0, total_ref, False)
                    if v_out in ("paused", "cancelled"):
                        if v_out == "cancelled":
                            for fp in (v_part, a_part, v_done_flag):
                                if fp.exists():
                                    try: fp.unlink()
                                    except OSError: pass
                            self._emit_task(self.storage.update_task(task_id, status="cancelled", speedBps=0))
                        else:
                            agg = v_size + a_existing
                            pct = (agg / total_ref[0] * 100.0) if total_ref[0] > 0 else 0.0
                            self._emit_task(self.storage.update_task(task_id, status="paused", progress=pct, downloadedBytes=agg, totalBytes=max(total_ref[0], agg), speedBps=0))
                        return
                    v_done_flag.write_text(str(v_size), encoding="utf-8")
                else:
                    v_size = v_part.stat().st_size if v_part.exists() else 0

                # Update total estimate cleanly with actual video size
                total_ref[0] = max(total_ref[0], v_size + a_existing)
                a_out, a_size, _ = download_file_stream(a_part, audio_url, audio_backup, v_size, total_ref, False)
                if a_out in ("paused", "cancelled"):
                    if a_out == "cancelled":
                        for fp in (v_part, a_part, v_done_flag):
                            if fp.exists():
                                try: fp.unlink()
                                except OSError: pass
                        self._emit_task(self.storage.update_task(task_id, status="cancelled", speedBps=0))
                    else:
                        agg = v_size + a_size
                        pct = (agg / total_ref[0] * 100.0) if total_ref[0] > 0 else 0.0
                        self._emit_task(self.storage.update_task(task_id, status="paused", progress=pct, downloadedBytes=agg, totalBytes=max(total_ref[0], agg), speedBps=0))
                    return

                # Stage 3: lossless ffmpeg stream copy mux
                self._emit_task(
                    self.storage.update_task(
                        task_id,
                        status="muxing",
                        progress=99.5,
                        downloadedBytes=v_size + a_size,
                        totalBytes=v_size + a_size,
                        speedBps=0,
                    )
                )
                mux_lossless_mp4(v_part, a_part, target)
                for fp in (v_part, a_part, v_done_flag):
                    if fp.exists():
                        try:
                            fp.unlink()
                        except OSError:
                            pass
            else:
                part = target.with_name(target.name + ".part")
                existing = part.stat().st_size if part.exists() else 0
                upd = self.storage.update_task(
                    task_id, status="downloading", downloadedBytes=existing, error=""
                )
                self._emit_task(upd)

                outcome, downloaded, hasher = download_file_stream(
                    part,
                    url,
                    fallback_url,
                    0,
                    total_ref,
                    compute_hash=bool(settings.get("verifySha256")),
                    extra_urls=list(meta.get("fallbackUrls") or []),
                )
                if outcome == "paused":
                    pct = (downloaded / total_ref[0] * 100.0) if total_ref[0] > 0 else 0.0
                    self._emit_task(
                        self.storage.update_task(
                            task_id, status="paused", progress=pct, downloadedBytes=downloaded, totalBytes=total_ref[0], speedBps=0
                        )
                    )
                    return

                if outcome == "cancelled":
                    if part.exists():
                        try:
                            part.unlink()
                        except OSError:
                            pass
                    self._emit_task(self.storage.update_task(task_id, status="cancelled", speedBps=0))
                    return

                ok, reason = _verify_file_signature(part, internal["mediaType"], ext)
                if not ok:
                    raise RuntimeError(reason)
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
