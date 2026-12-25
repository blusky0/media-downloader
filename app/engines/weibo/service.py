"""微博图文/视频可筛选下载引擎（基于 gallery-dl + CookieCloud）。"""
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
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote, urlparse

import httpx

from app.core.config import WEIBO_CONFIG_DIR, WEIBO_DOWNLOAD_DIR
from app.core.cookiecloud import (
    NETSCAPE_TARGET_SPECS,
    auto_sync_target,
    check_netscape_cookie_file,
    write_netscape_cookie_file,
)
from app.core.media_meta import (
    append_engine_log,
    consolidate_same_title,
    format_date_ymd,
    get_dir_storage_stats,
    load_json_state,
    move_with_sidecars,
    now_str,
    sanitize_name,
    save_json_state,
    unique_dest_path,
    write_video_nfo,
)

QUEUE_FILE = WEIBO_CONFIG_DIR / "queue_state.json"
SUBS_FILE = WEIBO_CONFIG_DIR / "subscriptions.json"
ARCHIVE_FILE = WEIBO_CONFIG_DIR / "weibo-archive.sqlite3"
GDL_CONF_FILE = WEIBO_CONFIG_DIR / "weibo-gallery-dl.json"
LOG_FILE = WEIBO_CONFIG_DIR / "weibo.log"
COOKIE_FILE: Path = NETSCAPE_TARGET_SPECS["weibo"]["cookie_file"]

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


def append_log(level: str, msg: str) -> None:
    append_engine_log(LOG_FILE, LOG_LOCK, level, msg)


def _save_queue() -> None:
    save_json_state(QUEUE_FILE, QUEUE_STATE)


def _save_subs() -> None:
    save_json_state(SUBS_FILE, SUBS_STATE)


def _ensure_gdl_config() -> None:
    WEIBO_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    WEIBO_DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    conf = {
        "extractor": {
            "base-directory": str(WEIBO_DOWNLOAD_DIR),
            "archive": str(ARCHIVE_FILE),
            "sleep-request": [1.5, 3.5],
            "weibo": {
                "directory": ["{user[screen_name]|status[user][screen_name]|user[id]|weibo}"],
                "filename": {
                    "status[text_raw]": "{status[text_raw][:35]!t}___WBID___{status[date]:%Y-%m-%d|}___{status[id]|pid}___{num:>02}.{extension}",
                    "": "{status[date]:%Y-%m-%d|}___WBID___{status[date]:%Y-%m-%d|}___{status[id]|pid|filename}___{num:>02}.{extension}",
                },
                "retweets": False,
                "videos": True,
                "livephoto": True,
            },
        }
    }
    GDL_CONF_FILE.write_text(json.dumps(conf, ensure_ascii=False, indent=2), encoding="utf-8")


def extract_urls(raw_text: str) -> List[str]:
    out: List[str] = []
    seen = set()
    for line in re.split(r"[\r\n]+", raw_text or ""):
        for u in URL_RE.findall(line.strip()):
            low = u.lower()
            if any(h in low for h in ("weibo.com", "weibo.cn", "m.weibo.cn", "sinaimg.cn")):
                if u not in seen:
                    seen.add(u)
                    out.append(u)
    return out


def classify_target(url: str) -> Tuple[str, str, str]:
    raw = url.strip()
    parsed = urlparse(raw)
    host = parsed.netloc.lower()
    path = parsed.path.rstrip("/")

    if "sinaimg.cn" in host:
        fname = unquote(path.rsplit("/", 1)[-1] or "image.jpg")
        return "sinaimg", raw, f"微博单图 {fname[:24]}"

    if "/tv/show/" in path or "video.weibo.com" in host:
        oid = path.rsplit("/", 1)[-1] or "video"
        return "tv_video", raw, f"微博视频 {oid[:24]}"

    m_u = re.search(r"/(?:u|profile)/(\d+)", path) or re.match(r"^/(\d+)$", path)
    if m_u:
        uid = m_u.group(1)
        return "user", raw if "tabtype=" in parsed.query else f"https://weibo.com/u/{uid}", f"微博博主 #{uid}"

    m_n = re.match(r"^/n/([^/]+)", path)
    if m_n:
        name = unquote(m_n.group(1))
        return "user", raw, f"微博博主 {name[:20]}"

    if "tabtype=" in parsed.query:
        return "user", raw, f"微博主页 {unquote(path.rsplit('/', 1)[-1] or '')[:20]}"

    return "post", raw, f"微博 {unquote(path.rsplit('/', 1)[-1])[:20] or '内容'}"


def check_cookie_status() -> Dict[str, Any]:
    return check_netscape_cookie_file(COOKIE_FILE, NETSCAPE_TARGET_SPECS["weibo"]["required_keys"])


def update_cookies_text(content: str) -> Dict[str, Any]:
    write_netscape_cookie_file(COOKIE_FILE, content)
    append_log("INFO", "已手动更新微博 Cookie 文件")
    return check_cookie_status()


def enqueue_inputs(
    raw_text: str,
    media_filter: str = "all",
    mode: str = "auto",
    limit: int = 40,
    source: str = "manual",
) -> Dict[str, Any]:
    urls = extract_urls(raw_text)
    if not urls:
        return {"added": 0, "skipped": 0, "items": []}

    mf = media_filter if media_filter in {"all", "image", "video"} else "all"
    md = mode if mode in {"auto", "full"} else "auto"
    lim = max(1, min(int(limit or 40), 500))
    added: List[Dict[str, Any]] = []
    skipped = 0

    with STATE_LOCK:
        existing = {(t["url"], t.get("media_filter", "all")) for t in QUEUE_STATE["pending"]}
        for u in urls:
            kind, norm_url, label = classify_target(u)
            if (norm_url, mf) in existing:
                skipped += 1
                continue
            item = {
                "id": uuid.uuid4().hex[:10],
                "url": norm_url,
                "kind": kind,
                "label": label,
                "media_filter": mf,
                "mode": md,
                "limit": lim,
                "source": source,
                "status": "pending",
                "note": f"排队中（{ {'all':'图文全下','image':'仅图片','video':'仅视频'}[mf] }）",
                "added_at": now_str(),
            }
            QUEUE_STATE["pending"].append(item)
            existing.add((norm_url, mf))
            added.append(item)
        _save_queue()

    if added:
        append_log("INFO", f"已向微博队列添加 {len(added)} 项任务（筛选: {mf}）")
        WAKEUP_EVENT.set()
    return {"added": len(added), "skipped": skipped, "items": added}


def _download_sinaimg(task: Dict[str, Any]) -> Tuple[int, int, str]:
    if task.get("media_filter") == "video":
        return 0, 0, "筛选为仅视频，已跳过 sinaimg 图片链接"
    url = task["url"]
    parsed = urlparse(url)
    fname = unquote(Path(parsed.path).name or f"wb_{int(time.time())}.jpg")
    dest_dir = WEIBO_DOWNLOAD_DIR / "单图直链"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / fname
    if dest.exists() and dest.stat().st_size > 0:
        return 0, 0, f"已存在跳过: {fname}"

    candidates = []
    upgraded = re.sub(r"/(?:orj\d+|mw\d+|bmiddle|thumbnail)/", "/large/", url, count=1)
    if upgraded != url:
        candidates.append(upgraded)
    candidates.append(url)

    last_err = ""
    for cand in candidates:
        try:
            with httpx.Client(
                timeout=20.0,
                follow_redirects=True,
                headers={"Referer": "https://weibo.com/", "User-Agent": "Mozilla/5.0"},
            ) as cli:
                r = cli.get(cand)
                if r.status_code == 200 and len(r.content) > 512:
                    dest.write_bytes(r.content)
                    append_log("INFO", f"已保存微博直链图片: 单图直链/{fname} ({len(r.content)} bytes)")
                    return 0, 1, f"完成（已保存 {fname}）"
                last_err = f"HTTP {r.status_code}"
        except Exception as exc:
            last_err = str(exc)
    return 1, 0, f"下载失败: {last_err}"


def _run_tv_video(task: Dict[str, Any]) -> Tuple[int, int, str]:
    global ACTIVE_PROC, ACTIVE_ABORTED
    if task.get("media_filter") == "image":
        return 0, 0, "筛选为仅图片，已跳过微博视频号链接"
    out_tpl = str(WEIBO_DOWNLOAD_DIR / "%(uploader|微博视频).60B" / "%(title).80B__WBID__%(id)s.%(ext)s")
    cmd = [
        "yt-dlp", "--newline", "--no-overwrites", "--merge-output-format", "mp4",
        "--print", "after_move:AFTER_MOVE\t%(filepath)s\t%(uploader|)s\t%(title|)s\t%(upload_date|)s",
        "-o", out_tpl,
    ]
    if COOKIE_FILE.exists():
        cmd.extend(["--cookies", str(COOKIE_FILE)])
    cmd.append(task["url"])
    env = os.environ.copy()
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        env.pop(k, None)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", bufsize=1, env=env)
    with ACTIVE_PROC_LOCK:
        ACTIVE_PROC = proc
    dl_cnt = 0
    assert proc.stdout is not None
    for raw_line in proc.stdout:
        line = raw_line.rstrip("\r\n")
        if not line:
            continue
        if line.startswith("AFTER_MOVE\t"):
            parts = line.split("\t")
            raw_p = Path(parts[1].strip())
            creator = parts[2].strip() if len(parts) > 2 else "微博视频"
            title = parts[3].strip() if len(parts) > 3 else raw_p.stem
            aired = parts[4].strip() if len(parts) > 4 else ""
            p = raw_p
            if raw_p.exists():
                clean_stem = raw_p.stem.split("__WBID__", 1)[0].strip() or title or format_date_ymd(aired)
                dst = unique_dest_path(raw_p.parent, clean_stem, raw_p.suffix, fallback_date=format_date_ymd(aired))
                p = move_with_sidecars(raw_p, dst)
            dl_cnt += 1
            write_video_nfo(p, title=title, creator=creator, aired=aired, platform="微博", source_url=task["url"])
            cdir = consolidate_same_title(p.parent, p.stem)
            if cdir:
                append_log("INFO", f"已保存微博视频并归集: {creator}/{cdir.name}")
            else:
                append_log("INFO", f"已保存微博视频: {creator}/{p.name}")
            continue
        append_log("TASK", line)
    rc = proc.wait()
    with ACTIVE_PROC_LOCK:
        ACTIVE_PROC = None
    if ACTIVE_ABORTED:
        return -1, dl_cnt, "已被用户手动中止"
    return rc, dl_cnt, f"完成（新下 {dl_cnt} 个视频）" if rc == 0 else f"yt-dlp 退出码 {rc}"


def _run_task(task: Dict[str, Any]) -> Tuple[int, int, str]:
    global ACTIVE_PROC, ACTIVE_ABORTED
    ACTIVE_ABORTED = False
    kind, _, _ = classify_target(task["url"])
    if kind == "sinaimg":
        return _download_sinaimg(task)
    if kind == "tv_video":
        return _run_tv_video(task)

    _ensure_gdl_config()

    cmd = ["gallery-dl", "--config", str(GDL_CONF_FILE)]
    if COOKIE_FILE.exists():
        cmd.extend(["--cookies", str(COOKIE_FILE)])

    mf = task.get("media_filter", "all")
    if mf == "image":
        cmd.extend(["--filter", "extension in ('jpg', 'jpeg', 'png', 'gif', 'webp')"])
    elif mf == "video":
        cmd.extend(["--filter", "extension in ('mp4', 'mov', 'm4v', 'flv')"])

    if kind == "user" and task.get("mode", "auto") != "full":
        lim = int(task.get("limit") or 40)
        cmd.extend(["--range", f"1-{lim}"])

    cmd.append(task["url"])

    env = os.environ.copy()
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        env.pop(k, None)

    append_log("INFO", f"执行微博任务 [{task['label']}] 筛选={mf}")
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", bufsize=1, env=env
    )
    with ACTIVE_PROC_LOCK:
        ACTIVE_PROC = proc

    assert proc.stdout is not None
    dl_cnt = 0
    note = ""
    for raw_line in proc.stdout:
        line = raw_line.rstrip("\r\n")
        if not line:
            continue
        append_log("TASK", line)
        # gallery-dl 以 "#" 开头表示已存在跳过，不计入本次新下载，避免错误计数
        if not line.startswith("#") and line.strip().startswith("/") and Path(line.strip()).exists():
            p = Path(line.strip())
            if p.suffix.lower() in {".mp4", ".mov", ".m4v", ".flv", ".jpg", ".jpeg", ".png", ".gif", ".webp"}:
                if "___WBID___" in p.stem:
                    parts = p.stem.split("___WBID___")
                    raw_txt = parts[0].strip()
                    date_seg = parts[1].strip() if len(parts) > 1 else ""
                    num_seg = parts[3].strip() if len(parts) > 3 else ""
                    base_title = sanitize_name(raw_txt, max_len=38, fallback="")
                    if not base_title or re.fullmatch(r"\d{4}-\d{2}-\d{2}", base_title):
                        base_title = format_date_ymd(date_seg)
                    is_vid = p.suffix.lower() in {".mp4", ".mov", ".m4v", ".flv"}
                    stem_target = base_title if (is_vid and num_seg in {"", "01"}) else (f"{base_title}_{num_seg}" if num_seg else base_title)
                    dst = unique_dest_path(p.parent, stem_target, p.suffix, fallback_date=format_date_ymd(date_seg))
                    p = move_with_sidecars(p, dst)
                dl_cnt += 1
                if p.suffix.lower() in {".mp4", ".mov", ".m4v", ".flv"}:
                    write_video_nfo(p, title=p.stem, creator=p.parent.name, platform="微博", source_url=task["url"])
                    consolidate_same_title(p.parent, p.stem)
        elif line.startswith("[") and any(w in line.lower() for w in ("403", "unauthorized", "login", "cookies")):
            note = "可能需要更新微博 Cookie（建议点 CookieCloud 同步）"

    rc = proc.wait()
    with ACTIVE_PROC_LOCK:
        ACTIVE_PROC = None
    if ACTIVE_ABORTED:
        return -1, dl_cnt, "已被用户手动中止"
    if rc == 0:
        return 0, dl_cnt, f"完成（新下 {dl_cnt} 个文件）"
    return rc, dl_cnt, note


def trigger_subscriptions_sync(reason: str = "定时追更") -> int:
    with STATE_LOCK:
        enabled = [s for s in SUBS_STATE["items"] if s.get("enabled", True)]
        SUBS_STATE["last_sync_at"] = now_str()
        SUBS_STATE["next_sync_at"] = time.time() + random.uniform(SYNC_MIN_SEC, SYNC_MAX_SEC)
        _save_subs()
    if not enabled:
        return 0
    ok_cc, msg_cc = auto_sync_target("weibo")
    if ok_cc or "失败" in msg_cc:
        append_log("INFO" if ok_cc else "WARN", f"[{reason}] CookieCloud 预同步: {msg_cc}")
    total = 0
    for s in enabled:
        res = enqueue_inputs(
            s["url"],
            media_filter=s.get("media_filter", "all"),
            mode="auto",
            limit=int(s.get("limit") or 40),
            source=reason,
        )
        total += int(res.get("added") or 0)
    return total


def _worker_loop() -> None:
    append_log("INFO", "微博串行下载调度器已启动")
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

        try:
            rc, dl_cnt, note = _run_task(task)
            status = "done" if rc == 0 else ("aborted" if rc == -1 else "failed")
            final_note = note or (f"完成（新下 {dl_cnt} 个文件）" if rc == 0 else f"退出码 {rc}")
            with STATE_LOCK:
                finished = dict(task, finished_at=now_str(), status=status, files_downloaded=dl_cnt, note=final_note)
                QUEUE_STATE["history"].insert(0, finished)
                QUEUE_STATE["history"] = QUEUE_STATE["history"][:80]
                QUEUE_STATE["current"] = None
                _save_queue()
            append_log("INFO" if status == "done" else "WARN", f"微博任务结束 [{task['label']}] -> {final_note}")
        except Exception as exc:
            append_log("ERROR", f"微博任务异常 [{task['label']}]: {exc}")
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
            with ACTIVE_PROC_LOCK:
                if ACTIVE_PROC is not None:
                    ACTIVE_ABORTED = True
                    ACTIVE_PROC.send_signal(signal.SIGTERM)
                    return {"success": True, "message": "已发送中止信号"}
    return {"success": False, "error": "未找到对应任务"}


def get_storage_stats() -> Dict[str, Any]:
    return get_dir_storage_stats(WEIBO_DOWNLOAD_DIR)


def start_engine() -> None:
    global _STARTED, QUEUE_STATE, SUBS_STATE
    if _STARTED:
        return
    _STARTED = True
    _ensure_gdl_config()
    QUEUE_STATE = load_json_state(QUEUE_FILE, {"current": None, "pending": [], "history": []})
    if QUEUE_STATE.get("current"):
        QUEUE_STATE["pending"].insert(0, QUEUE_STATE["current"])
        QUEUE_STATE["current"] = None
    for it in QUEUE_STATE.get("pending", []):
        if it.get("url"):
            k, norm_u, lbl = classify_target(it["url"])
            it["kind"] = k
            it["url"] = norm_u
            it["label"] = lbl
    _save_queue()
    SUBS_STATE = load_json_state(SUBS_FILE, {"last_sync_at": None, "next_sync_at": 0.0, "items": []})
    if not SUBS_STATE.get("next_sync_at"):
        SUBS_STATE["next_sync_at"] = time.time() + random.uniform(SYNC_MIN_SEC, SYNC_MAX_SEC)
        _save_subs()
    threading.Thread(target=_worker_loop, daemon=True, name="weibo-serial-worker").start()
