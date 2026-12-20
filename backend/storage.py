from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from .config import DATA_DIR, ensure_dirs

DB_PATH = DATA_DIR / "app.db"


class Storage:
    """Thread-safe SQLite store for download tasks and parsed history."""

    def __init__(self, db_path: Path = DB_PATH) -> None:
        ensure_dirs()
        self.db_path = db_path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY,
                    aweme_id TEXT NOT NULL,
                    platform TEXT NOT NULL DEFAULT 'douyin',
                    title TEXT NOT NULL,
                    author TEXT NOT NULL,
                    media_type TEXT NOT NULL,
                    quality_id TEXT NOT NULL,
                    quality_label TEXT NOT NULL,
                    is_lossless INTEGER NOT NULL DEFAULT 0,
                    codec TEXT NOT NULL DEFAULT '',
                    resolution TEXT NOT NULL DEFAULT '',
                    fps REAL DEFAULT 0,
                    bitrate_kbps INTEGER DEFAULT 0,
                    source_url TEXT NOT NULL,
                    cover_url TEXT NOT NULL DEFAULT '',
                    save_path TEXT NOT NULL DEFAULT '',
                    filename TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    progress REAL NOT NULL DEFAULT 0,
                    downloaded_bytes INTEGER NOT NULL DEFAULT 0,
                    total_bytes INTEGER NOT NULL DEFAULT 0,
                    speed_bps INTEGER NOT NULL DEFAULT 0,
                    sha256 TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT '',
                    headers_json TEXT NOT NULL DEFAULT '{}',
                    meta_json TEXT NOT NULL DEFAULT '{}',
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    completed_at INTEGER
                );

                CREATE TABLE IF NOT EXISTS history (
                    aweme_id TEXT PRIMARY KEY,
                    platform TEXT NOT NULL DEFAULT 'douyin',
                    title TEXT NOT NULL,
                    author TEXT NOT NULL,
                    author_id TEXT NOT NULL DEFAULT '',
                    media_type TEXT NOT NULL,
                    cover_url TEXT NOT NULL DEFAULT '',
                    share_url TEXT NOT NULL DEFAULT '',
                    duration_ms INTEGER NOT NULL DEFAULT 0,
                    best_quality TEXT NOT NULL DEFAULT '',
                    best_resolution TEXT NOT NULL DEFAULT '',
                    best_size INTEGER NOT NULL DEFAULT 0,
                    best_is_lossless INTEGER NOT NULL DEFAULT 0,
                    payload_json TEXT NOT NULL,
                    parsed_at INTEGER NOT NULL
                );
                """
            )
            self._conn.commit()
            # Safe auto-migration for pre-v1.1.0 databases
            for table in ("tasks", "history"):
                cols = {r[1] for r in self._conn.execute(f"PRAGMA table_info({table})").fetchall()}
                if "platform" not in cols:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN platform TEXT NOT NULL DEFAULT 'douyin'")
            self._conn.commit()
            # Recover tasks interrupted by previous exit
            now_ms = int(time.time() * 1000)
            self._conn.execute(
                """
                UPDATE tasks
                SET status = 'paused', speed_bps = 0, updated_at = ?,
                    error = CASE WHEN error = '' THEN '应用重启，已暂停等待继续' ELSE error END
                WHERE status IN ('downloading', 'queued', 'muxing')
                """,
                (now_ms,),
            )
            self._conn.commit()

    def _row_to_task(self, row: sqlite3.Row) -> dict[str, Any]:
        save_path = row["save_path"] or ""
        exists = bool(save_path and Path(save_path).exists())
        return {
            "id": row["id"],
            "awemeId": row["aweme_id"],
            "platform": row["platform"] if "platform" in row.keys() and row["platform"] else "douyin",
            "title": row["title"],
            "author": row["author"],
            "mediaType": row["media_type"],
            "qualityId": row["quality_id"],
            "qualityLabel": row["quality_label"],
            "isLossless": bool(row["is_lossless"]),
            "codec": row["codec"],
            "resolution": row["resolution"],
            "fps": row["fps"] or 0,
            "bitrateKbps": row["bitrate_kbps"] or 0,
            "sourceUrl": row["source_url"],
            "coverUrl": row["cover_url"],
            "savePath": save_path,
            "filename": row["filename"],
            "fileExists": exists,
            "status": row["status"],
            "progress": round(float(row["progress"] or 0), 2),
            "downloadedBytes": int(row["downloaded_bytes"] or 0),
            "totalBytes": int(row["total_bytes"] or 0),
            "speedBps": int(row["speed_bps"] or 0),
            "sha256": row["sha256"] or "",
            "error": row["error"] or "",
            "createdAt": int(row["created_at"]),
            "updatedAt": int(row["updated_at"]),
            "completedAt": int(row["completed_at"]) if row["completed_at"] else None,
        }

    def get_task_internal(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if not row:
                return None
            data = self._row_to_task(row)
            data["_headers"] = json.loads(row["headers_json"] or "{}")
            data["_meta"] = json.loads(row["meta_json"] or "{}")
            return data

    def insert_task(self, task: dict[str, Any]) -> dict[str, Any]:
        now_ms = int(time.time() * 1000)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO tasks (
                    id, aweme_id, platform, title, author, media_type, quality_id, quality_label,
                    is_lossless, codec, resolution, fps, bitrate_kbps,
                    source_url, cover_url, save_path, filename, status,
                    progress, downloaded_bytes, total_bytes, speed_bps,
                    sha256, error, headers_json, meta_json, created_at, updated_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task["id"],
                    task["awemeId"],
                    task.get("platform", "douyin"),
                    task["title"],
                    task["author"],
                    task["mediaType"],
                    task["qualityId"],
                    task["qualityLabel"],
                    1 if task.get("isLossless") else 0,
                    task.get("codec", ""),
                    task.get("resolution", ""),
                    float(task.get("fps", 0) or 0),
                    int(task.get("bitrateKbps", 0) or 0),
                    task["sourceUrl"],
                    task.get("coverUrl", ""),
                    task.get("savePath", ""),
                    task.get("filename", ""),
                    task.get("status", "queued"),
                    float(task.get("progress", 0) or 0),
                    int(task.get("downloadedBytes", 0) or 0),
                    int(task.get("totalBytes", 0) or 0),
                    int(task.get("speedBps", 0) or 0),
                    task.get("sha256", ""),
                    task.get("error", ""),
                    json.dumps(task.get("_headers", {}), ensure_ascii=False),
                    json.dumps(task.get("_meta", {}), ensure_ascii=False),
                    now_ms,
                    now_ms,
                    None,
                ),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM tasks WHERE id = ?", (task["id"],)).fetchone()
            return self._row_to_task(row)

    def update_task(self, task_id: str, **fields: Any) -> dict[str, Any] | None:
        col_map = {
            "status": "status",
            "progress": "progress",
            "downloadedBytes": "downloaded_bytes",
            "totalBytes": "total_bytes",
            "speedBps": "speed_bps",
            "savePath": "save_path",
            "filename": "filename",
            "sha256": "sha256",
            "error": "error",
            "completedAt": "completed_at",
            "sourceUrl": "source_url",
            "codec": "codec",
            "resolution": "resolution",
            "fps": "fps",
            "bitrateKbps": "bitrate_kbps",
        }
        sets: list[str] = ["updated_at = ?"]
        vals: list[Any] = [int(time.time() * 1000)]
        for k, v in fields.items():
            col = col_map.get(k)
            if col:
                sets.append(f"{col} = ?")
                vals.append(v)
        vals.append(task_id)
        with self._lock:
            self._conn.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE id = ?", vals)
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            return self._row_to_task(row) if row else None

    def list_tasks(self, status: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock:
            if status:
                rows = self._conn.execute(
                    "SELECT * FROM tasks WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [self._row_to_task(r) for r in rows]

    def delete_task(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if not row:
                return None
            data = self._row_to_task(row)
            self._conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
            self._conn.commit()
            return data

    def clear_completed_tasks(self) -> int:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM tasks WHERE status IN ('completed', 'cancelled', 'failed')"
            )
            self._conn.commit()
            return cur.rowcount

    def save_history(self, item: dict[str, Any]) -> None:
        now_ms = int(time.time() * 1000)
        best = item.get("bestQuality") or {}
        author_obj = item.get("author") or {}
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO history (
                    aweme_id, platform, title, author, author_id, media_type, cover_url,
                    share_url, duration_ms, best_quality, best_resolution,
                    best_size, best_is_lossless, payload_json, parsed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(aweme_id) DO UPDATE SET
                    platform=excluded.platform,
                    title=excluded.title,
                    author=excluded.author,
                    cover_url=excluded.cover_url,
                    share_url=excluded.share_url,
                    duration_ms=excluded.duration_ms,
                    best_quality=excluded.best_quality,
                    best_resolution=excluded.best_resolution,
                    best_size=excluded.best_size,
                    best_is_lossless=excluded.best_is_lossless,
                    payload_json=excluded.payload_json,
                    parsed_at=excluded.parsed_at
                """,
                (
                    item["awemeId"],
                    item.get("platform", "douyin"),
                    item.get("title", ""),
                    author_obj.get("nickname", ""),
                    author_obj.get("uniqueId") or author_obj.get("uid", ""),
                    item.get("mediaType", "video"),
                    item.get("coverUrl", ""),
                    item.get("shareUrl", ""),
                    int(item.get("durationMs", 0) or 0),
                    best.get("label", ""),
                    best.get("resolution", ""),
                    int(best.get("sizeBytes", 0) or 0),
                    1 if best.get("isLossless") else 0,
                    json.dumps(item, ensure_ascii=False),
                    now_ms,
                ),
            )
            self._conn.commit()

    def list_history(self, query: str = "", limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            if query.strip():
                like = f"%{query.strip()}%"
                rows = self._conn.execute(
                    """
                    SELECT * FROM history
                    WHERE title LIKE ? OR author LIKE ? OR aweme_id LIKE ?
                    ORDER BY parsed_at DESC LIMIT ?
                    """,
                    (like, like, like, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM history ORDER BY parsed_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [
                {
                    "awemeId": r["aweme_id"],
                    "platform": r["platform"] if "platform" in r.keys() and r["platform"] else "douyin",
                    "title": r["title"],
                    "author": r["author"],
                    "authorId": r["author_id"],
                    "mediaType": r["media_type"],
                    "coverUrl": r["cover_url"],
                    "shareUrl": r["share_url"],
                    "durationMs": int(r["duration_ms"] or 0),
                    "bestQuality": r["best_quality"],
                    "bestResolution": r["best_resolution"],
                    "bestSize": int(r["best_size"] or 0),
                    "bestIsLossless": bool(r["best_is_lossless"]),
                    "parsedAt": int(r["parsed_at"]),
                }
                for r in rows
            ]

    def get_history_item(self, aweme_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload_json FROM history WHERE aweme_id = ?", (aweme_id,)
            ).fetchone()
            if not row:
                return None
            return json.loads(row["payload_json"])

    def delete_history(self, aweme_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM history WHERE aweme_id = ?", (aweme_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def clear_history(self) -> int:
        with self._lock:
            cur = self._conn.execute("DELETE FROM history")
            self._conn.commit()
            return cur.rowcount
