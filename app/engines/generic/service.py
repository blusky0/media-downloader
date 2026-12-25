"""通用下载测试引擎：自动识别直链 MP4 / .m3u8 (N_m3u8DL-RE) / 任意视频站 (yt-dlp)。"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from app.core.config import GENERIC_DOWNLOAD_DIR, MD_CONFIG_DIR, MEDIA_BASE_DIR, load_global_settings
from app.core.cookiecloud import mark_cookie_rotated, resolve_cookie_file_for_url
from app.core.media_meta import consolidate_same_title, move_with_sidecars, unique_dest_path

DB_PATH = MD_CONFIG_DIR / "generic.db"
_LOCK = threading.Lock()
_INVALID_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_PCT_RE = re.compile(r"(\d{1,3}(?:\.\d+)?)%")
_SPEED_RE = re.compile(r"(\d+(?:\.\d+)?\s*(?:Ki?B|Mi?B|Gi?B|B)/s)", re.IGNORECASE)


def _sanitize(name: str, max_len: int = 100) -> str:
    s = _INVALID_RE.sub(" ", (name or "").strip())
    s = re.sub(r"\s+", " ", s).strip(" .")
    return (s[:max_len].rstrip(" .")) or f"video_{int(time.time())}"


def _connect() -> sqlite3.Connection:
    MD_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def init_db() -> None:
    with _LOCK:
        conn = _connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS generic_tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    url TEXT NOT NULL,
                    mode TEXT NOT NULL DEFAULT 'auto',
                    title TEXT DEFAULT '',
                    subdir TEXT DEFAULT '',
                    use_proxy INTEGER DEFAULT 1,
                    no_playlist INTEGER DEFAULT 1,
                    referer TEXT DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'queued',
                    engine_used TEXT DEFAULT '',
                    progress REAL DEFAULT 0,
                    speed TEXT DEFAULT '',
                    file_path TEXT DEFAULT '',
                    file_size INTEGER DEFAULT 0,
                    error_msg TEXT DEFAULT '',
                    log_tail TEXT DEFAULT '',
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                );
                """
            )
            # 兼容已有旧库自动补列
            cols = {r[1] for r in conn.execute("PRAGMA table_info(generic_tasks)").fetchall()}
            if "no_playlist" not in cols:
                conn.execute("ALTER TABLE generic_tasks ADD COLUMN no_playlist INTEGER DEFAULT 1")
            conn.execute(
                "UPDATE generic_tasks SET status='queued', speed='' WHERE status IN ('downloading', 'resolving')"
            )
            conn.commit()
        finally:
            conn.close()


def detect_mode(url: str, requested: str = "auto") -> str:
    if requested in ("m3u8", "direct", "ytdlp", "audio"):
        return requested
    low = url.lower().split("?", 1)[0]
    if low.endswith(".m3u8"):
        return "m3u8"
    if low.endswith((".mp4", ".mkv", ".mov", ".webm", ".m4v", ".flv")):
        return "direct"
    return "ytdlp"


def add_task(
    url: str,
    mode: str = "auto",
    title: str = "",
    subdir: str = "",
    use_proxy: bool = True,
    no_playlist: bool = True,
    referer: str = "",
) -> dict[str, Any]:
    now = int(time.time())
    u = url.strip()
    if not u.startswith(("http://", "https://")):
        raise ValueError("请输入以 http:// 或 https:// 开头的有效链接")
    guess_title = title.strip() or (Path(urlparse(u).path).stem or u[:60])
    with _LOCK:
        conn = _connect()
        try:
            cur = conn.execute(
                """
                INSERT INTO generic_tasks
                (url, mode, title, subdir, use_proxy, no_playlist, referer, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?)
                """,
                (u, mode, guess_title, subdir.strip(), 1 if use_proxy else 0, 1 if no_playlist else 0, referer.strip(), now, now),
            )
            conn.commit()
            tid = int(cur.lastrowid)
            row = conn.execute("SELECT * FROM generic_tasks WHERE id=?", (tid,)).fetchone()
            return dict(row)
        finally:
            conn.close()


def list_tasks(limit: int = 100) -> list[dict[str, Any]]:
    with _LOCK:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT * FROM generic_tasks ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def update_task(tid: int, **fields: Any) -> None:
    if not fields:
        return
    fields["updated_at"] = int(time.time())
    cols = ", ".join(f"{k}=?" for k in fields.keys())
    with _LOCK:
        conn = _connect()
        try:
            conn.execute(f"UPDATE generic_tasks SET {cols} WHERE id=?", list(fields.values()) + [tid])
            conn.commit()
        finally:
            conn.close()


def delete_task(tid: int) -> None:
    with _LOCK:
        conn = _connect()
        try:
            conn.execute("DELETE FROM generic_tasks WHERE id=?", (tid,))
            conn.commit()
        finally:
            conn.close()


def fetch_next(limit: int) -> list[dict[str, Any]]:
    with _LOCK:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT * FROM generic_tasks WHERE status='queued' ORDER BY id ASC LIMIT ?", (limit,)
            ).fetchall()
            out = []
            now = int(time.time())
            for r in rows:
                conn.execute("UPDATE generic_tasks SET status='downloading', updated_at=? WHERE id=?", (now, r["id"]))
                d = dict(r)
                d["status"] = "downloading"
                out.append(d)
            conn.commit()
            return out
        finally:
            conn.close()


class GenericDownloadManager:
    def __init__(self) -> None:
        self._running: dict[int, asyncio.Task[None]] = {}
        self._procs: dict[int, asyncio.subprocess.Process] = {}
        self._canceled: set[int] = set()
        self._loop: asyncio.Task[None] | None = None
        self._stopping = False

    def start(self) -> None:
        init_db()
        if self._loop is None or self._loop.done():
            self._stopping = False
            self._loop = asyncio.create_task(self._scheduler())

    async def stop(self) -> None:
        self._stopping = True
        for proc in list(self._procs.values()):
            try:
                proc.terminate()
            except Exception:
                pass
        if self._loop:
            self._loop.cancel()

    def cancel(self, tid: int) -> None:
        self._canceled.add(tid)
        proc = self._procs.get(tid)
        if proc and proc.returncode is None:
            try:
                proc.terminate()
            except Exception:
                pass
        update_task(tid, status="canceled", speed="", error_msg="已手动取消")

    async def _scheduler(self) -> None:
        while not self._stopping:
            try:
                g = load_global_settings()
                max_c = max(1, min(int(g.get("generic_max_concurrent", 2)), 6))
                for tid in list(self._running.keys()):
                    if self._running[tid].done():
                        self._running.pop(tid, None)
                        self._procs.pop(tid, None)
                slots = max_c - len(self._running)
                if slots > 0:
                    for t in fetch_next(slots):
                        tid = int(t["id"])
                        self._canceled.discard(tid)
                        self._running[tid] = asyncio.create_task(self._run(t, g))
            except Exception:
                pass
            await asyncio.sleep(1.0)

    def _resolve_out_dir(self, subdir: str, g: dict[str, Any]) -> Path:
        base_name = (subdir or str(g.get("generic_subdir") or "通用")).strip().strip("/\\")
        if not base_name:
            return GENERIC_DOWNLOAD_DIR
        target = (MEDIA_BASE_DIR / _sanitize(base_name, 80)) if "/" not in base_name else (MEDIA_BASE_DIR / base_name)
        target.mkdir(parents=True, exist_ok=True)
        return target

    async def _run(self, task: dict[str, Any], g: dict[str, Any]) -> None:
        tid = int(task["id"])
        url = str(task["url"])
        mode = detect_mode(url, str(task.get("mode") or "auto"))
        use_proxy = bool(task.get("use_proxy"))
        proxy_url = str(g.get("proxy_url") or "").strip() if use_proxy else ""
        if proxy_url and ("192.168." in url or "127.0.0.1" in url or "localhost" in url):
            proxy_url = ""
        out_dir = self._resolve_out_dir(str(task.get("subdir") or ""), g)
        referer = str(task.get("referer") or "").strip()
        base_name = _sanitize(str(task.get("title") or ""), 90)
        update_task(tid, engine_used=mode, progress=1, speed="准备中...", file_path=str(out_dir))

        try:
            if mode == "direct":
                target = out_dir / f"{base_name}.mp4"
                await self._run_direct(tid, url, referer, proxy_url, target)
            elif mode == "m3u8":
                await self._run_m3u8(tid, url, referer, proxy_url, out_dir, base_name)
            else:
                no_pl = True if task.get("no_playlist") is None else bool(task.get("no_playlist"))
                await self._run_ytdlp(tid, url, mode, referer, proxy_url, out_dir, no_pl)

            if tid in self._canceled:
                return
            update_task(tid, status="completed", progress=100, speed="完成", error_msg="")
        except Exception as exc:
            if tid in self._canceled:
                return
            update_task(tid, status="failed", speed="", error_msg=str(exc)[:400])

    async def _run_direct(self, tid: int, url: str, referer: str, proxy_url: str, target: Path) -> None:
        headers = {"User-Agent": "Mozilla/5.0"}
        if referer:
            headers["Referer"] = referer
        kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(connect=20.0, read=60.0, write=30.0, pool=20.0),
            "follow_redirects": True,
            "trust_env": False,
        }
        if proxy_url:
            kwargs["proxy"] = proxy_url
        tmp = target.with_suffix(".part")
        downloaded = 0
        last = 0
        async with httpx.AsyncClient(**kwargs) as client:
            async with client.stream("GET", url, headers=headers) as resp:
                resp.raise_for_status()
                total = int(resp.headers.get("content-length") or 0)
                with tmp.open("wb") as fh:
                    async for chunk in resp.aiter_bytes(262144):
                        if tid in self._canceled:
                            tmp.unlink(missing_ok=True)
                            return
                        fh.write(chunk)
                        downloaded += len(chunk)
                        if downloaded - last >= 1024 * 1024:
                            pct = round(downloaded * 100.0 / total, 1) if total > 0 else 0
                            update_task(tid, progress=min(99.0, pct), file_size=downloaded, speed=f"{downloaded / 1048576:.1f} MB")
                            last = downloaded
        tmp.replace(target)
        update_task(tid, file_path=str(target), file_size=downloaded)

    async def _run_m3u8(self, tid: int, url: str, referer: str, proxy_url: str, out_dir: Path, base_name: str) -> None:
        if shutil.which("N_m3u8DL-RE"):
            tmp_dir = Path("/tmp/md_generic") / f"t_{tid}"
            tmp_dir.mkdir(parents=True, exist_ok=True)
            cmd = [
                "N_m3u8DL-RE", url,
                "--save-dir", str(out_dir), "--tmp-dir", str(tmp_dir),
                "--save-name", base_name, "--thread-count", "6",
                "--auto-select", "--del-after-done", "--no-ansi-color",
                "--mux-after-done", "format=mp4",
            ]
            if proxy_url:
                cmd.extend(["--custom-proxy", proxy_url])
            else:
                cmd.append("--use-system-proxy=false")
            if referer:
                cmd.extend(["--header", f"Referer: {referer}"])
            rc, _ = await self._stream_proc(tid, cmd)
            shutil.rmtree(tmp_dir, ignore_errors=True)
            if rc == 0:
                target = out_dir / f"{base_name}.mp4"
                if target.exists():
                    update_task(tid, file_path=str(target), file_size=target.stat().st_size)
                return
        # 回退 ffmpeg
        target = out_dir / f"{base_name}.mp4"
        cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "warning"]
        if proxy_url:
            cmd.extend(["-http_proxy", proxy_url])
        if referer:
            cmd.extend(["-headers", f"Referer: {referer}\r\n"])
        cmd.extend(["-i", url, "-c", "copy", "-bsf:a", "aac_adtstoasc", str(target)])
        rc = await self._stream_proc(tid, cmd)
        if rc != 0:
            raise RuntimeError(f"m3u8 下载失败 (退出码 {rc})")
        if target.exists():
            update_task(tid, file_path=str(target), file_size=target.stat().st_size)

    async def _run_ytdlp(
        self,
        tid: int,
        url: str,
        mode: str,
        referer: str,
        proxy_url: str,
        out_dir: Path,
        no_playlist: bool = True,
    ) -> None:
        base_cmd = [
            "yt-dlp", "--newline", "--no-warnings",
            "-P", str(out_dir),
            "-o", "%(title).85B__GENID__%(id)s.%(ext)s",
            "--print", "after_move:AFTER_MOVE\t%(filepath)s\t%(title|)s",
        ]
        if no_playlist:
            base_cmd.append("--no-playlist")
        if mode == "audio":
            base_cmd.extend(["-x", "--audio-format", "mp3"])
        if proxy_url:
            base_cmd.extend(["--proxy", proxy_url])
        if referer:
            base_cmd.extend(["--referer", referer])

        cookie_file = resolve_cookie_file_for_url(url)
        cmd = list(base_cmd)
        if cookie_file is not None:
            cmd.extend(["--cookies", str(cookie_file)])
        cmd.append(url)
        rc, tail_text = await self._stream_proc(tid, cmd)
        low_tail = tail_text.lower()
        if "cookies are no longer valid" in low_tail or "rotated in the browser" in low_tail:
            if "youtube.com" in url.lower() or "youtu.be" in url.lower():
                mark_cookie_rotated("youtube")
            if cookie_file is not None and rc != 0:
                rc, tail_text = await self._stream_proc(tid, [*base_cmd, url])
        if rc != 0:
            raise RuntimeError(f"yt-dlp 退出码 {rc}")
        for ln in tail_text.splitlines():
            if ln.startswith("AFTER_MOVE\t"):
                parts = ln.split("\t")
                raw_p = Path(parts[1].strip())
                if raw_p.exists():
                    clean_stem = raw_p.stem.split("__GENID__", 1)[0].strip() or (parts[2].strip() if len(parts) > 2 else raw_p.stem)
                    dst = unique_dest_path(raw_p.parent, clean_stem, raw_p.suffix)
                    final_p = move_with_sidecars(raw_p, dst)
                    final_p = consolidate_same_title(final_p.parent, clean_stem, track_file=final_p) or final_p
                    update_task(tid, file_path=str(final_p), file_size=final_p.stat().st_size)

    async def _stream_proc(self, tid: int, cmd: list[str]) -> tuple[int, str]:
        env = dict(os.environ)
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            env.pop(k, None)
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
        )
        self._procs[tid] = proc
        lines: list[str] = []
        extra_meta: list[str] = []
        assert proc.stdout is not None
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            if line.startswith("AFTER_MOVE\t"):
                extra_meta.append(line)
                continue
            lines.append(line)
            if len(lines) > 12:
                lines.pop(0)
            fields: dict[str, Any] = {"log_tail": "\n".join(lines[-5:])}
            mp = _PCT_RE.search(line)
            if mp:
                try:
                    pct = float(mp.group(1))
                    if 0 <= pct <= 100:
                        fields["progress"] = min(99.0, pct)
                except ValueError:
                    pass
            ms = _SPEED_RE.search(line)
            if ms:
                fields["speed"] = ms.group(1)
            update_task(tid, **fields)
        return await proc.wait(), "\n".join([*lines, *extra_meta])
