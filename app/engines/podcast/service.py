"""播客 / 长视频一键转有声书引擎（支持小宇宙、Podcast RSS、YouTube/B站）。"""
from __future__ import annotations

import json
import os
import random
import re
import signal
import subprocess
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx

from app.core.config import PODCAST_CONFIG_DIR, get_podcast_download_dir, load_global_settings
from app.core.cookiecloud import NETSCAPE_TARGET_SPECS
from app.core.media_meta import (
    append_engine_log,
    get_dir_storage_stats,
    load_json_state,
    now_str,
    sanitize_name,
    save_json_state,
)

QUEUE_FILE = PODCAST_CONFIG_DIR / "queue_state.json"
SUBS_FILE = PODCAST_CONFIG_DIR / "subscriptions.json"
ARCHIVE_FILE = PODCAST_CONFIG_DIR / "podcast-archive.txt"
LOG_FILE = PODCAST_CONFIG_DIR / "podcast.log"

SYNC_MIN_SEC = 22 * 3600
SYNC_MAX_SEC = 27 * 3600

STATE_LOCK = threading.RLock()
LOG_LOCK = threading.Lock()
WAKEUP_EVENT = threading.Event()

ACTIVE_PROC_LOCK = threading.Lock()
ACTIVE_PROC: Optional[subprocess.Popen[str]] = None
ACTIVE_ABORTED = False
_STARTED = False

QUEUE_STATE: Dict[str, Any] = {"current": None, "pending": [], "history": []}
SUBS_STATE: Dict[str, Any] = {"last_sync_at": None, "next_sync_at": 0.0, "items": []}

URL_RE = re.compile(r"https?://[^\s<>\"'\]）)】，,]+", re.IGNORECASE)
NEXT_DATA_RE = re.compile(r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL | re.IGNORECASE)


def append_log(level: str, msg: str) -> None:
    append_engine_log(LOG_FILE, LOG_LOCK, level, msg)


def _save_queue() -> None:
    save_json_state(QUEUE_FILE, QUEUE_STATE)


def _save_subs() -> None:
    save_json_state(SUBS_FILE, SUBS_STATE)


def _load_archive() -> set[str]:
    if not ARCHIVE_FILE.exists():
        return set()
    return {x.strip() for x in ARCHIVE_FILE.read_text(encoding="utf-8", errors="replace").splitlines() if x.strip()}


def _mark_archive(key: str) -> None:
    PODCAST_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    with ARCHIVE_FILE.open("a", encoding="utf-8") as f:
        f.write(key + "\n")


def extract_urls(raw_text: str) -> List[str]:
    out: List[str] = []
    seen = set()
    for line in re.split(r"[\r\n]+", raw_text or ""):
        for u in URL_RE.findall(line.strip()):
            if u not in seen:
                seen.add(u)
                out.append(u)
    return out


def classify_source(url: str) -> Tuple[str, str]:
    low = url.lower()
    if "xiaoyuzhoufm.com" in low:
        kind = "xiaoyuzhou_podcast" if "/podcast/" in low else "xiaoyuzhou_episode"
        return kind, f"小宇宙 {urlparse(url).path.rsplit('/', 1)[-1][:16]}"
    if low.endswith((".xml", ".rss")) or "rss" in low or "feed" in low:
        return "rss", f"RSS 播客 {urlparse(url).netloc}"
    if "bilibili.com" in low or "b23.tv" in low:
        return "ytdlp_audio", f"B站音频 {urlparse(url).path.rsplit('/', 1)[-1][:18]}"
    if "youtube.com" in low or "youtu.be" in low:
        return "ytdlp_audio", f"YT音频 {urlparse(url).path.rsplit('/', 1)[-1][:18]}"
    return "ytdlp_audio", f"音频 {urlparse(url).netloc}"


def _download_binary(url: str, dest: Path, use_proxy: bool = False) -> None:
    if not url or dest.exists():
        return
    settings = load_global_settings(include_secrets=True)
    proxy_url = str(settings.get("proxy_url") or "").strip() if use_proxy else None
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    with httpx.Client(timeout=180.0, follow_redirects=True, proxy=proxy_url or None) as client:
        with client.stream("GET", url, headers={"User-Agent": "Mozilla/5.0"}) as r:
            r.raise_for_status()
            with tmp.open("wb") as f:
                for chunk in r.iter_bytes(chunk_size=131072):
                    if ACTIVE_ABORTED:
                        raise InterruptedError("任务已中止")
                    f.write(chunk)
    tmp.replace(dest)


def _save_album_meta(album_dir: Path, title: str, cover_url: str = "", desc: str = "", use_proxy: bool = False) -> None:
    album_dir.mkdir(parents=True, exist_ok=True)
    if cover_url and not (album_dir / "cover.jpg").exists():
        try:
            _download_binary(cover_url, album_dir / "cover.jpg", use_proxy=use_proxy)
        except Exception:
            pass
    if desc and not (album_dir / "desc.txt").exists():
        try:
            (album_dir / "desc.txt").write_text(desc.strip(), encoding="utf-8")
        except Exception:
            pass


def _run_xiaoyuzhou(task: Dict[str, Any]) -> Tuple[bool, str]:
    url = task["url"]
    book_override = (task.get("book_name") or "").strip()
    limit = int(task.get("limit") or 10)
    archive = _load_archive()

    with httpx.Client(timeout=25.0, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"}) as client:
        resp = client.get(url)
        resp.raise_for_status()
        html = resp.text

    m = NEXT_DATA_RE.search(html)
    if not m:
        return False, "未能解析小宇宙页面 __NEXT_DATA__ 结构"
    next_data = json.loads(m.group(1))
    props = (next_data.get("props") or {}).get("pageProps") or {}

    episodes: List[Dict[str, Any]] = []
    if isinstance(props.get("episode"), dict):
        episodes = [props["episode"]]
        pod = props["episode"].get("podcast") or props.get("podcast") or {}
    elif isinstance(props.get("podcast"), dict):
        pod = props["podcast"]
        episodes = list(pod.get("episodes") or props.get("episodes") or [])[:limit]
    else:
        return False, "未在页面中找到小宇宙单集或播客数据"

    album_title = sanitize_name(book_override or pod.get("title") or "小宇宙播客")
    cover_url = ((pod.get("image") or {}).get("picUrl") or "") if isinstance(pod, dict) else ""
    album_dir = get_podcast_download_dir() / album_title
    _save_album_meta(album_dir, album_title, cover_url, str(pod.get("description") or ""))

    done_cnt = 0
    skip_cnt = 0
    for ep in episodes:
        if ACTIVE_ABORTED:
            return False, "任务已被中止"
        eid = str(ep.get("eid") or ep.get("id") or "")
        arch_key = f"xyz:{eid}" if eid else ""
        if arch_key and arch_key in archive:
            skip_cnt += 1
            continue
        media = (ep.get("media") or {}).get("source") or ep.get("enclosure") or {}
        audio_url = str(media.get("url") or "").strip()
        if not audio_url:
            continue
        ep_title = sanitize_name(ep.get("title") or eid or "未命名单集")
        pub_date = str(ep.get("pubDate") or "")[:10].replace("-", "")
        ext = Path(urlparse(audio_url).path).suffix.lower()
        if ext not in {".m4a", ".mp3", ".aac", ".ogg", ".opus"}:
            ext = ".m4a"
        fname = f"{pub_date}_{ep_title}{ext}" if pub_date else f"{ep_title}{ext}"
        dest = album_dir / fname
        _download_binary(audio_url, dest)
        if arch_key:
            _mark_archive(arch_key)
            archive.add(arch_key)
        done_cnt += 1
        append_log("INFO", f"已保存小宇宙有声集: {album_title}/{fname}")

    return True, f"小宇宙完成（{album_title}：新下 {done_cnt} 集，跳过 {skip_cnt} 集）"


def _run_rss(task: Dict[str, Any]) -> Tuple[bool, str]:
    url = task["url"]
    book_override = (task.get("book_name") or "").strip()
    limit = int(task.get("limit") or 10)
    use_proxy = bool(task.get("use_proxy", False))
    settings = load_global_settings(include_secrets=True)
    proxy_url = str(settings.get("proxy_url") or "").strip() if use_proxy else None
    archive = _load_archive()

    with httpx.Client(timeout=25.0, follow_redirects=True, proxy=proxy_url or None) as client:
        resp = client.get(url, headers={"User-Agent": "Mozilla/5.0"})
        resp.raise_for_status()
        root = ET.fromstring(resp.text)

    channel = root.find("channel")
    if channel is None:
        return False, "RSS 格式不标准（缺少 <channel> 节点）"
    raw_title = (channel.findtext("title") or "").strip() or "RSS播客"
    album_title = sanitize_name(book_override or raw_title)
    desc = (channel.findtext("description") or "").strip()
    cover_url = ""
    for elem in channel:
        if elem.tag.lower().endswith("image"):
            cover_url = elem.attrib.get("href") or (elem.findtext("url") or "")
            if cover_url:
                break

    album_dir = get_podcast_download_dir() / album_title
    _save_album_meta(album_dir, album_title, cover_url, desc, use_proxy=use_proxy)

    items = channel.findall("item")[:limit]
    done_cnt = 0
    skip_cnt = 0
    for idx, item in enumerate(items, 1):
        if ACTIVE_ABORTED:
            return False, "任务已被中止"
        enclosure = item.find("enclosure")
        if enclosure is None:
            continue
        audio_url = str(enclosure.attrib.get("url") or "").strip()
        if not audio_url:
            continue
        guid = (item.findtext("guid") or audio_url).strip()
        arch_key = f"rss:{guid}"
        if arch_key in archive:
            skip_cnt += 1
            continue
        ep_title = sanitize_name(item.findtext("title") or f"第{idx}集")
        ext = Path(urlparse(audio_url).path).suffix.lower()
        if ext not in {".m4a", ".mp3", ".aac", ".ogg", ".opus"}:
            ext = ".m4a"
        fname = f"{idx:03d}_{ep_title}{ext}"
        _download_binary(audio_url, album_dir / fname, use_proxy=use_proxy)
        _mark_archive(arch_key)
        archive.add(arch_key)
        done_cnt += 1
        append_log("INFO", f"已保存 RSS 有声集: {album_title}/{fname}")

    return True, f"RSS 完成（{album_title}：新下 {done_cnt} 集，跳过 {skip_cnt} 集）"


def _run_ytdlp_audio(task: Dict[str, Any]) -> Tuple[bool, str]:
    global ACTIVE_PROC, ACTIVE_ABORTED
    url = task["url"]
    audio_fmt = task.get("audio_format") if task.get("audio_format") in {"m4a", "mp3"} else "m4a"
    book_override = sanitize_name(task.get("book_name") or "", fallback="")
    limit = int(task.get("limit") or 15)
    use_proxy = bool(task.get("use_proxy", True))
    settings = load_global_settings(include_secrets=True)
    proxy_url = str(settings.get("proxy_url") or "").strip()

    out_root = get_podcast_download_dir()
    out_root.mkdir(parents=True, exist_ok=True)
    if book_override:
        out_tpl = str(out_root / book_override / "%(autonumber)03d_%(title).80B.%(ext)s")
    else:
        out_tpl = str(out_root / "%(playlist_title,uploader,channel|未分类有声书).60B" / "%(autonumber)03d_%(title).80B.%(ext)s")

    cmd = [
        "yt-dlp",
        "--newline",
        "--ignore-errors",
        "--no-overwrites",
        "-x",
        "--audio-format",
        audio_fmt,
        "--audio-quality",
        "192K",
        "--embed-thumbnail",
        "--add-metadata",
        "--download-archive",
        str(ARCHIVE_FILE),
        "--playlist-end",
        str(limit),
        "-o",
        out_tpl,
    ]
    low = url.lower()
    if "bilibili.com" in low or "b23.tv" in low:
        ck = NETSCAPE_TARGET_SPECS["bilibili"]["cookie_file"]
        if ck.exists():
            cmd.extend(["--cookies", str(ck)])
    elif "youtube.com" in low or "youtu.be" in low:
        ck = NETSCAPE_TARGET_SPECS["youtube"]["cookie_file"]
        if ck.exists():
            cmd.extend(["--cookies", str(ck)])

    env = os.environ.copy()
    if use_proxy and proxy_url:
        cmd.extend(["--proxy", proxy_url])
    else:
        for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
            env.pop(k, None)

    cmd.append(url)
    append_log("INFO", f"开始转音频有声书: {url} -> {out_root}")
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", bufsize=1, env=env
    )
    with ACTIVE_PROC_LOCK:
        ACTIVE_PROC = proc

    assert proc.stdout is not None
    extracted = 0
    for raw_line in proc.stdout:
        line = raw_line.rstrip("\r\n")
        if not line:
            continue
        append_log("TASK", line)
        if "[ExtractAudio] Destination:" in line:
            extracted += 1
    rc = proc.wait()
    with ACTIVE_PROC_LOCK:
        ACTIVE_PROC = None
    if ACTIVE_ABORTED:
        return False, "已被用户手动中止"
    if rc == 0:
        return True, f"有声书转换完成（输出目录: {out_root}，新转 {extracted} 集）"
    return False, f"yt-dlp 退出码 {rc}"


def enqueue_inputs(
    raw_text: str,
    book_name: str = "",
    audio_format: str = "m4a",
    limit: int = 15,
    use_proxy: Optional[bool] = None,
    source: str = "manual",
) -> Dict[str, Any]:
    urls = extract_urls(raw_text)
    if not urls:
        return {"added": 0, "skipped": 0, "items": []}

    added: List[Dict[str, Any]] = []
    skipped = 0
    lim = max(1, min(int(limit or 15), 200))
    fmt = audio_format if audio_format in {"m4a", "mp3"} else "m4a"

    with STATE_LOCK:
        existing = {t["url"] for t in QUEUE_STATE["pending"]}
        if QUEUE_STATE.get("current"):
            existing.add(QUEUE_STATE["current"]["url"])
        for u in urls:
            if u in existing:
                skipped += 1
                continue
            kind, label = classify_source(u)
            is_cn = any(h in u.lower() for h in ("xiaoyuzhoufm.com", "bilibili.com", "b23.tv", "ximalaya.com"))
            proxy_flag = (not is_cn) if use_proxy is None else bool(use_proxy)
            item = {
                "id": uuid.uuid4().hex[:10],
                "url": u,
                "kind": kind,
                "label": book_name.strip() or label,
                "book_name": book_name.strip(),
                "audio_format": fmt,
                "limit": lim,
                "use_proxy": proxy_flag,
                "source": source,
                "status": "pending",
                "progress": 0.0,
                "note": "排队等待中",
                "added_at": now_str(),
            }
            QUEUE_STATE["pending"].append(item)
            existing.add(u)
            added.append(item)
        _save_queue()

    if added:
        append_log("INFO", f"已加入有声书转换队列 {len(added)} 项（来源: {source}）")
        WAKEUP_EVENT.set()
    return {"added": len(added), "skipped": skipped, "items": added}


def trigger_subscriptions_sync(reason: str = "定时追更") -> int:
    with STATE_LOCK:
        enabled = [s for s in SUBS_STATE["items"] if s.get("enabled", True)]
        SUBS_STATE["last_sync_at"] = now_str()
        SUBS_STATE["next_sync_at"] = time.time() + random.uniform(SYNC_MIN_SEC, SYNC_MAX_SEC)
        _save_subs()
    if not enabled:
        return 0
    total = 0
    for s in enabled:
        res = enqueue_inputs(
            s["url"],
            book_name=s.get("book_name", ""),
            audio_format=s.get("audio_format", "m4a"),
            limit=int(s.get("limit") or 15),
            use_proxy=s.get("use_proxy"),
            source=reason,
        )
        total += int(res.get("added") or 0)
    return total


def _worker_loop() -> None:
    append_log("INFO", "有声书 / 播客转换调度器已启动")
    while True:
        task: Optional[Dict[str, Any]] = None
        with STATE_LOCK:
            if QUEUE_STATE["pending"]:
                task = QUEUE_STATE["pending"].pop(0)
                task["status"] = "downloading"
                task["started_at"] = now_str()
                QUEUE_STATE["current"] = task
                _save_queue()

        if task is None:
            with STATE_LOCK:
                next_at = float(SUBS_STATE.get("next_sync_at") or (time.time() + SYNC_MIN_SEC))
                has_subs = any(s.get("enabled", True) for s in SUBS_STATE["items"])
            if has_subs and time.time() >= next_at:
                trigger_subscriptions_sync("定时随机追更")
                continue
            wait_sec = min(60.0, max(2.0, next_at - time.time())) if has_subs else 30.0
            WAKEUP_EVENT.wait(timeout=wait_sec)
            WAKEUP_EVENT.clear()
            continue

        global ACTIVE_ABORTED
        ACTIVE_ABORTED = False
        try:
            kind = task.get("kind", "ytdlp_audio")
            if kind in {"xiaoyuzhou_episode", "xiaoyuzhou_podcast"}:
                ok, note = _run_xiaoyuzhou(task)
            elif kind == "rss":
                ok, note = _run_rss(task)
            else:
                ok, note = _run_ytdlp_audio(task)
            status = "done" if ok else ("aborted" if ACTIVE_ABORTED else "failed")
            with STATE_LOCK:
                finished = dict(task, finished_at=now_str(), status=status, progress=100.0 if ok else 0.0, note=note)
                QUEUE_STATE["history"].insert(0, finished)
                QUEUE_STATE["history"] = QUEUE_STATE["history"][:80]
                QUEUE_STATE["current"] = None
                _save_queue()
            append_log("INFO" if ok else "WARN", f"转换结束 [{task['label']}] -> {note}")
        except Exception as exc:
            append_log("ERROR", f"转换异常 [{task['label']}]: {exc}")
            with STATE_LOCK:
                finished = dict(task, finished_at=now_str(), status="failed", note=str(exc))
                QUEUE_STATE["history"].insert(0, finished)
                QUEUE_STATE["history"] = QUEUE_STATE["history"][:80]
                QUEUE_STATE["current"] = None
                _save_queue()


def cancel_task(tid: str) -> Dict[str, Any]:
    global ACTIVE_ABORTED
    with STATE_LOCK:
        for i, item in enumerate(QUEUE_STATE["pending"]):
            if item["id"] == tid:
                QUEUE_STATE["pending"].pop(i)
                _save_queue()
                return {"success": True, "message": "已移出队列"}
        if QUEUE_STATE.get("current") and QUEUE_STATE["current"]["id"] == tid:
            ACTIVE_ABORTED = True
            with ACTIVE_PROC_LOCK:
                if ACTIVE_PROC is not None:
                    ACTIVE_PROC.send_signal(signal.SIGTERM)
            return {"success": True, "message": "已发送中止信号"}
    return {"success": False, "error": "未找到对应任务"}


def get_storage_stats() -> Dict[str, Any]:
    target = get_podcast_download_dir()
    st = get_dir_storage_stats(target)
    st["target_dir"] = str(target)
    return st


def start_engine() -> None:
    global _STARTED, QUEUE_STATE, SUBS_STATE
    if _STARTED:
        return
    _STARTED = True
    PODCAST_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    QUEUE_STATE = load_json_state(QUEUE_FILE, {"current": None, "pending": [], "history": []})
    if QUEUE_STATE.get("current"):
        QUEUE_STATE["pending"].insert(0, QUEUE_STATE["current"])
        QUEUE_STATE["current"] = None
    _save_queue()
    SUBS_STATE = load_json_state(SUBS_FILE, {"last_sync_at": None, "next_sync_at": 0.0, "items": []})
    if not SUBS_STATE.get("next_sync_at"):
        SUBS_STATE["next_sync_at"] = time.time() + random.uniform(SYNC_MIN_SEC, SYNC_MAX_SEC)
        _save_subs()
    threading.Thread(target=_worker_loop, daemon=True, name="podcast-audiobook-worker").start()
