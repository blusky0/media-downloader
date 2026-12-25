"""Gallery-DL 引擎服务：100% 保留原 X/媒体串行队列、列表展开、22~27h 随机追更、增量 -A 10 与 Cookie 管理。"""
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
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.core.config import GDL_CONFIG_DIR, GDL_DOWNLOAD_DIR, load_global_settings
from app.core.media_meta import (
    consolidate_same_title,
    format_date_ymd,
    move_with_sidecars,
    sanitize_name,
    unique_dest_path,
)

CONFIG_DIR = GDL_CONFIG_DIR
DOWNLOAD_DIR = GDL_DOWNLOAD_DIR

QUEUE_FILE = CONFIG_DIR / "queue_state.json"
SUBS_FILE = CONFIG_DIR / "subscriptions.json"
LOG_FILE = CONFIG_DIR / "server_app.log"
GDL_CONF_FILE = CONFIG_DIR / "gallery-dl.conf"
COOKIES_FILE = CONFIG_DIR / "x-cookies.txt"

SYNC_MIN_SEC = 22 * 3600
SYNC_MAX_SEC = 27 * 3600
BETWEEN_JOBS_MIN_SEC = 12
BETWEEN_JOBS_MAX_SEC = 30
INCREMENTAL_ABORT_SKIPS = 10

STATE_LOCK = threading.RLock()
LOG_LOCK = threading.Lock()
WAKEUP_EVENT = threading.Event()
ACTIVE_PROC_LOCK = threading.Lock()
ACTIVE_PROC: Optional[subprocess.Popen[str]] = None
ACTIVE_TASK_ABORTED = False
_STARTED = False

LIST_URL_RE = re.compile(
    r"^https?://(?:www\.)?(?:x\.com|twitter\.com)/i/lists/(\d+)(?:/members)?(?:[/?#].*)?$",
    re.IGNORECASE,
)
FOLLOWING_URL_RE = re.compile(
    r"^https?://(?:www\.)?(?:x\.com|twitter\.com)/([^/?#]+)/following(?:[/?#].*)?$",
    re.IGNORECASE,
)
USER_URL_RE = re.compile(
    r"^https?://(?:www\.)?(?:x\.com|twitter\.com)/(?:i/user/(\d+)|([^/?#]+))(?:/(?:media|timeline|all|tweets|posts|with_replies))?(?:[/?#].*)?$",
    re.IGNORECASE,
)


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def append_log(level: str, msg: str) -> None:
    line = f"{now_str()} [{level}] {msg}"
    print(f"[GDL] {line}", flush=True)
    with LOG_LOCK:
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line + "\n")
            if LOG_FILE.stat().st_size > 1_500_000:
                lines = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
                LOG_FILE.write_text("\n".join(lines[-3000:]) + "\n", encoding="utf-8")
        except Exception:
            pass


def atomic_write_json(path: Path, data: Any) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _load_queue_state() -> Dict[str, Any]:
    default_state: Dict[str, Any] = {
        "pending": [],
        "current": None,
        "history": [],
        "initialized_creators": {},
    }
    if QUEUE_FILE.exists():
        try:
            data = json.loads(QUEUE_FILE.read_text(encoding="utf-8"))
            for k, v in default_state.items():
                data.setdefault(k, v)
            if data.get("current"):
                prev = data["current"]
                prev["status"] = "pending"
                data["pending"].insert(0, prev)
                data["current"] = None
                atomic_write_json(QUEUE_FILE, data)
            return data
        except Exception as e:
            append_log("ERROR", f"读取队列状态失败: {e}")
    atomic_write_json(QUEUE_FILE, default_state)
    return default_state


def _load_subs_state() -> Dict[str, Any]:
    default_subs: Dict[str, Any] = {
        "items": [],
        "next_sync_at": time.time() + random.uniform(SYNC_MIN_SEC, SYNC_MAX_SEC),
        "last_sync_at": None,
    }
    if SUBS_FILE.exists():
        try:
            data = json.loads(SUBS_FILE.read_text(encoding="utf-8"))
            for k, v in default_subs.items():
                data.setdefault(k, v)
            return data
        except Exception as e:
            append_log("ERROR", f"读取订阅配置失败: {e}")
    atomic_write_json(SUBS_FILE, default_subs)
    return default_subs


QUEUE_STATE: Dict[str, Any] = {"pending": [], "current": None, "history": [], "initialized_creators": {}}
SUBS_STATE: Dict[str, Any] = {"items": [], "next_sync_at": time.time() + SYNC_MIN_SEC, "last_sync_at": None}


def save_queue_state() -> None:
    atomic_write_json(QUEUE_FILE, QUEUE_STATE)


def save_subs_state() -> None:
    atomic_write_json(SUBS_FILE, SUBS_STATE)


def _default_gdl_config() -> Dict[str, Any]:
    return {
        "extractor": {
            "base-directory": f"{DOWNLOAD_DIR.as_posix().rstrip('/')}/",
            "skip": True,
            "user-agent": "auto",
            "proxy": None,
            "proxy-env": True,
            "retries": 5,
            "timeout": 30.0,
            "verify": True,
            "download": True,
            "fallback": True,
            "archive": None,
            "cookies": None,
            "cookies-update": True,
            "path-restrict": "auto",
            "path-replace": "_",
            "path-remove": "\\u0000-\\u001f\\u007f",
            "path-strip": "auto",
            "path-extended": True,
            "sleep": "1.5-3.0",
            "sleep-request": "2.5-5.0",
            "sleep-extractor": "3.0-6.0",
            "sleep-429": 300.0,
            "extension-map": {
                "jpeg": "jpg",
                "jpe": "jpg",
                "jfif": "jpg",
                "jif": "jpg",
                "jfi": "jpg",
            },
            "twitter": {
                "cookies": str(COOKIES_FILE),
                "archive": str(CONFIG_DIR / "twitter-archive.sqlite3"),
                "ads": False,
                "cards": False,
                "csrf": "cookies",
                "cursor": True,
                "expand": False,
                "include": ["timeline"],
                "locked": "abort",
                "logout": True,
                "pinned": False,
                "quoted": False,
                "ratelimit": "wait",
                "relogin": True,
                "replies": True,
                "retweets": False,
                "size": ["orig", "4096x4096", "large", "medium", "small"],
                "text-tweets": False,
                "tweet-endpoint": "auto",
                "transform": True,
                "twitpic": False,
                "unavailable": False,
                "unique": True,
                "users": "user",
                "videos": True,
                "sleep-request": "3.0-6.0",
                "sleep-extractor": "4.0-8.0",
                "sleep-429": 300.0,
                "timeline": {"strategy": "all", "search-threshold": 0},
                "tweet": {"conversations": False},
                "image-filter": "extension in ('mp4', 'm4v', 'mkv', 'webm', 'mov', 'ts')",
                "directory": ["{user[name]}"],
                "filename": {
                    "content": "{content[:48]!t}___XID___{date:%Y-%m-%d}___{tweet_id}___{num}.{extension}",
                    "": "{date:%Y-%m-%d}___XID___{date:%Y-%m-%d}___{tweet_id}___{num}.{extension}",
                },
                "postprocessors": [],
                "sleep": "2.0-4.0",
            },
        },
        "downloader": {
            "mtime": True,
            "part": True,
            "progress": 3.0,
            "retries": 5,
            "timeout": 30.0,
            "verify": True,
            "http": {
                "adjust-extensions": True,
                "chunk-size": 32768,
                "enabled": True,
                "retry-codes": [404, 429, 430],
                "validate": True,
            },
            "ytdl": {
                "enabled": True,
                "forward-cookies": True,
                "logging": True,
                "module": "yt_dlp",
            },
        },
        "output": {
            "mode": "auto",
            "progress": True,
            "shorten": True,
            "skip": True,
            "log": "[{name}] {message}",
            "logfile": str(CONFIG_DIR / "gallery-dl.log"),
        },
    }


def ensure_gdl_config() -> None:
    """确保 gallery-dl.conf 存在，并自动修正旧版硬编码路径。"""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    if not GDL_CONF_FILE.exists():
        atomic_write_json(GDL_CONF_FILE, _default_gdl_config())
        append_log("INFO", f"已生成默认 gallery-dl 配置: {GDL_CONF_FILE}")
        return
    try:
        data = json.loads(GDL_CONF_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return
    except Exception as e:
        append_log("WARN", f"读取 gallery-dl.conf 失败（跳过自动迁移）: {e}")
        return

    changed = False
    ext = data.setdefault("extractor", {})
    if isinstance(ext, dict):
        base_dir = str(ext.get("base-directory") or "")
        target_base = f"{DOWNLOAD_DIR.as_posix().rstrip('/')}/"
        if base_dir in {"", "/gallery-dl", "/gallery-dl/"}:
            ext["base-directory"] = target_base
            changed = True
        tw = ext.setdefault("twitter", {})
        if isinstance(tw, dict):
            if str(tw.get("cookies") or "") in {"", "/config/x-cookies.txt"}:
                tw["cookies"] = str(COOKIES_FILE)
                changed = True
            if str(tw.get("archive") or "") in {"", "/config/twitter-archive.sqlite3"}:
                tw["archive"] = str(CONFIG_DIR / "twitter-archive.sqlite3")
                changed = True
            cur_fn = tw.get("filename")
            old_content_tpl = "{content[:45]!t}_{date:%Y%m%d}_{tweet_id}_{num}.{extension}"
            if isinstance(cur_fn, dict) and cur_fn.get("content") == old_content_tpl:
                tw["filename"] = {
                    "content": "{content[:48]!t}___XID___{date:%Y-%m-%d}___{tweet_id}___{num}.{extension}",
                    "": "{date:%Y-%m-%d}___XID___{date:%Y-%m-%d}___{tweet_id}___{num}.{extension}",
                }
                changed = True
    out = data.setdefault("output", {})
    if isinstance(out, dict):
        if str(out.get("logfile") or "") in {"", "/config/gallery-dl.log"}:
            out["logfile"] = str(CONFIG_DIR / "gallery-dl.log")
            changed = True

    if changed:
        bak_path = GDL_CONF_FILE.with_suffix(".conf.bak")
        if not bak_path.exists():
            try:
                bak_path.write_text(GDL_CONF_FILE.read_text(encoding="utf-8"), encoding="utf-8")
            except Exception:
                pass
        atomic_write_json(GDL_CONF_FILE, data)
        append_log("INFO", "已自动修正 gallery-dl.conf 中的旧版 Cookie/档案/下载目录路径")


def normalize_url(raw: str) -> str:
    u = raw.strip()
    if not u:
        return ""
    if u.startswith("@"):
        u = f"https://x.com/{u[1:]}"
    elif not u.startswith(("http://", "https://")):
        u = f"https://x.com/{u}" if ("/" not in u and "." not in u) else "https://" + u
    return re.sub(r"^https?://(?:mobile\.)?twitter\.com", "https://x.com", u, flags=re.IGNORECASE)


def classify_url(url: str) -> Tuple[str, str]:
    m = LIST_URL_RE.match(url)
    if m:
        return "list", f"list:{m.group(1)}"
    m = FOLLOWING_URL_RE.match(url)
    if m:
        return "following", f"following:{m.group(1).lower()}"
    m = USER_URL_RE.match(url)
    if m:
        if m.group(1):
            return "user", f"id:{m.group(1)}"
        handle = m.group(2).lower()
        if handle not in {"i", "home", "explore", "notifications", "messages", "search", "hashtag", "settings"}:
            return "user", handle
    return "other", url


def check_cookie_status() -> Dict[str, Any]:
    if not COOKIES_FILE.exists():
        return {"ok": False, "message": "未找到 x-cookies.txt"}
    try:
        txt = COOKIES_FILE.read_text(encoding="utf-8", errors="ignore")
        has_auth = bool(re.search(r"\bauth_token\b", txt))
        has_ct0 = bool(re.search(r"\bct0\b", txt))
        mtime = datetime.fromtimestamp(COOKIES_FILE.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
        return {
            "ok": has_auth and has_ct0,
            "has_auth": has_auth,
            "has_ct0": has_ct0,
            "updated_at": mtime,
            "message": f"Cookie 就绪（更新于 {mtime}）" if (has_auth and has_ct0) else "Cookie 缺少 auth_token 或 ct0，请重新更新",
        }
    except Exception as e:
        return {"ok": False, "message": f"读取 Cookie 失败: {e}"}


def update_cookies_text(content: str) -> Dict[str, Any]:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    text = (content or "").strip()
    if not text:
        raise ValueError("Cookie 内容不能为空")
    COOKIES_FILE.write_text(text + "\n", encoding="utf-8")
    append_log("INFO", "已通过 WebUI 更新 x-cookies.txt")
    return check_cookie_status()


def _build_env(use_proxy: bool = True) -> dict[str, str]:
    env = dict(os.environ)
    proxy_url = str(load_global_settings().get("proxy_url") or "").strip()
    if use_proxy and proxy_url:
        env["HTTP_PROXY"] = proxy_url
        env["HTTPS_PROXY"] = proxy_url
        env["http_proxy"] = proxy_url
        env["https_proxy"] = proxy_url
        env["NO_PROXY"] = os.getenv("NO_PROXY", "localhost,127.0.0.1,192.168.0.0/16,10.0.0.0/8,172.16.0.0/12")
    else:
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            env.pop(k, None)
    return env


def expand_x_members(url: str) -> List[Dict[str, str]]:
    import gallery_dl.config as gcfg
    import gallery_dl.extractor as gex

    kind, key = classify_url(url)
    if kind == "list":
        target = f"https://x.com/i/lists/{key.split(':', 1)[1]}/members"
    elif kind == "following":
        target = url
    else:
        return []

    ensure_gdl_config()
    if not check_cookie_status().get("ok"):
        from app.core.cookiecloud import auto_sync_target

        ok_cc, msg_cc = auto_sync_target("gallery_dl")
        if ok_cc:
            append_log("INFO", f"[自动补齐Cookie] {msg_cc}")
    gcfg.clear()
    if GDL_CONF_FILE.exists():
        gcfg.load([str(GDL_CONF_FILE)])
    proxy_url = str(load_global_settings().get("proxy_url") or "").strip()
    if proxy_url:
        gcfg.set(("extractor",), "proxy", proxy_url)
    if COOKIES_FILE.exists():
        gcfg.set(("extractor", "twitter"), "cookies", str(COOKIES_FILE))

    ext = gex.find(target)
    if ext is None:
        raise RuntimeError(f"无法匹配列表提取器: {target}")
    ext.initialize()

    members: List[Dict[str, str]] = []
    seen: set[str] = set()
    for msg in ext:
        if not isinstance(msg, tuple) or len(msg) < 3 or not isinstance(msg[2], dict):
            continue
        d = msg[2]
        rest_id = str(d.get("rest_id") or "").strip()
        core = d.get("core") or {}
        legacy = d.get("legacy") or {}
        screen_name = str(core.get("screen_name") or legacy.get("screen_name") or d.get("name") or "").strip()
        nick = str(core.get("name") or legacy.get("name") or "").strip()
        if screen_name:
            m_url, c_key = f"https://x.com/{screen_name}", screen_name.lower()
            label = f"@{screen_name}" + (f" ({nick})" if nick else "")
        elif rest_id:
            m_url, c_key = f"https://x.com/i/user/{rest_id}", f"id:{rest_id}"
            label = f"ID:{rest_id}" + (f" ({nick})" if nick else "")
        else:
            continue
        if c_key not in seen:
            seen.add(c_key)
            members.append({"url": m_url, "creator_key": c_key, "label": label})
    return members


def enqueue_urls(urls: List[str], mode: str = "auto", source: str = "manual", use_proxy: bool = True) -> Dict[str, Any]:
    added = []
    skipped = []
    with STATE_LOCK:
        existing_urls = {t["url"].rstrip("/").lower() for t in QUEUE_STATE["pending"]}
        if QUEUE_STATE.get("current"):
            existing_urls.add(QUEUE_STATE["current"]["url"].rstrip("/").lower())
        for raw in urls:
            u = normalize_url(raw)
            if not u:
                continue
            norm_key = u.rstrip("/").lower()
            if norm_key in existing_urls:
                skipped.append(u)
                continue
            kind, key = classify_url(u)
            label = f"@{key}" if kind == "user" and not key.startswith("id:") else u
            if kind == "list":
                label = f"X列表 #{key.split(':', 1)[1]}"
            elif kind == "following":
                label = f"@{key.split(':', 1)[1]} 的关注列表"
            task = {
                "id": uuid.uuid4().hex[:10],
                "url": u,
                "kind": kind,
                "creator_key": key if kind == "user" else "",
                "label": label,
                "mode": mode,
                "use_proxy": bool(use_proxy),
                "source": source,
                "added_at": now_str(),
            }
            QUEUE_STATE["pending"].append(task)
            existing_urls.add(norm_key)
            added.append(task)
        save_queue_state()
    if added:
        append_log("INFO", f"已向串行队列添加 {len(added)} 项任务（来源: {source}）")
        WAKEUP_EVENT.set()
    return {"added": len(added), "skipped": len(skipped), "tasks": added}


def _run_subprocess_task(task: Dict[str, Any]) -> Tuple[int, int, str]:
    global ACTIVE_PROC, ACTIVE_TASK_ABORTED
    url = task["url"]
    mode = task.get("mode", "auto")
    kind = task.get("kind", "other")
    creator_key = task.get("creator_key", "")
    use_proxy = bool(task.get("use_proxy", True))

    use_incremental = False
    if mode == "ytdl":
        cmd = ["yt-dlp", "--no-playlist", "-P", str(DOWNLOAD_DIR), "--no-warnings"]
        if COOKIES_FILE.exists():
            cmd.extend(["--cookies", str(COOKIES_FILE)])
        cmd.append(url)
    elif mode == "audio":
        cmd = ["yt-dlp", "--no-playlist", "-x", "-P", str(DOWNLOAD_DIR), "--no-warnings"]
        if COOKIES_FILE.exists():
            cmd.extend(["--cookies", str(COOKIES_FILE)])
        cmd.append(url)
    else:
        ensure_gdl_config()
        if not check_cookie_status().get("ok"):
            from app.core.cookiecloud import auto_sync_target

            ok_cc, msg_cc = auto_sync_target("gallery_dl")
            if ok_cc:
                append_log("INFO", f"[自动补齐Cookie] {msg_cc}")
        cmd = ["gallery-dl", "-c", str(GDL_CONF_FILE)] if GDL_CONF_FILE.exists() else ["gallery-dl", "-d", str(DOWNLOAD_DIR)]
        if COOKIES_FILE.exists():
            cmd.extend(["--cookies", str(COOKIES_FILE)])
        if mode == "auto" and kind == "user" and creator_key:
            with STATE_LOCK:
                is_init = creator_key in QUEUE_STATE["initialized_creators"]
            if is_init:
                use_incremental = True
                cmd.extend(["-A", str(INCREMENTAL_ABORT_SKIPS)])
        cmd.append(url)

    mode_desc = "增量追更(-A 10)" if use_incremental else mode
    append_log("INFO", f"开始执行 [{task['label']}] | 模式: {mode_desc} | 代理: {'开启' if use_proxy else '直连'}")

    ACTIVE_TASK_ABORTED = False
    downloaded_count = 0
    note = ""
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        env=_build_env(use_proxy),
    )
    with ACTIVE_PROC_LOCK:
        ACTIVE_PROC = proc

    assert proc.stdout is not None
    for raw_line in proc.stdout:
        line = raw_line.rstrip("\r\n")
        if not line:
            continue
        append_log("TASK", line)
        if re.search(r"\.(mp4|m4v|mkv|webm|mov|ts|mp3|m4a|jpg|png)$", line, re.IGNORECASE) and not line.startswith(("#", "[warning]", "[error]")):
            if "already exists" not in line and "Skipping" not in line:
                downloaded_count += 1
                raw_p = Path(line.strip())
                if raw_p.exists() and raw_p.is_file() and "___XID___" in raw_p.stem:
                    parts = raw_p.stem.split("___XID___", 1)
                    title_part = parts[0].strip()
                    meta_part = parts[1] if len(parts) > 1 else ""
                    date_seg = meta_part.split("___", 1)[0].strip() if meta_part else ""
                    clean_stem = sanitize_name(title_part, max_len=75, fallback=format_date_ymd(date_seg))
                    if not title_part or re.fullmatch(r"\d{4}-\d{2}-\d{2}", title_part):
                        clean_stem = format_date_ymd(date_seg)
                    dst = unique_dest_path(raw_p.parent, clean_stem, raw_p.suffix, fallback_date=format_date_ymd(date_seg))
                    moved = move_with_sidecars(raw_p, dst)
                    consolidate_same_title(moved.parent, clean_stem)
        if "AuthRequired" in line or "suspended" in line.lower():
            note = "账号认证或状态受限，请检查 Cookie"
        elif "NotFoundError" in line or "could not be found" in line.lower():
            note = "未找到该 X 用户或内容不存在（请检查链接或 @用户名）"
        elif "429" in line or "rate limit" in line.lower():
            note = "触发 X 限流 (429)，建议稍后重试"

    rc = proc.wait()
    with ACTIVE_PROC_LOCK:
        ACTIVE_PROC = None
    if ACTIVE_TASK_ABORTED:
        return -1, downloaded_count, "已被用户手动中止"
    return rc, downloaded_count, note


def _worker_loop() -> None:
    append_log("INFO", "Gallery-DL 串行下载调度器已启动（单任务防风控模式）")
    while True:
        task: Optional[Dict[str, Any]] = None
        with STATE_LOCK:
            if QUEUE_STATE["pending"]:
                task = QUEUE_STATE["pending"].pop(0)
                task["started_at"] = now_str()
                QUEUE_STATE["current"] = task
                save_queue_state()
        if task is None:
            WAKEUP_EVENT.wait(timeout=10.0)
            WAKEUP_EVENT.clear()
            continue

        kind = task.get("kind", "other")
        started_ts = time.time()
        try:
            if kind in {"list", "following"} and task.get("mode", "auto") in {"auto", "full"}:
                append_log("INFO", f"正在解析列表成员: {task['url']}")
                members = expand_x_members(task["url"])
                with STATE_LOCK:
                    existing = {t["url"].rstrip("/").lower() for t in QUEUE_STATE["pending"]}
                    new_tasks = []
                    for m in members:
                        if m["url"].rstrip("/").lower() in existing:
                            continue
                        new_tasks.append({
                            "id": uuid.uuid4().hex[:10],
                            "url": m["url"],
                            "kind": "user",
                            "creator_key": m["creator_key"],
                            "label": m["label"],
                            "mode": task.get("mode", "auto"),
                            "use_proxy": task.get("use_proxy", True),
                            "source": task.get("source", "manual"),
                            "added_at": now_str(),
                        })
                        existing.add(m["url"].rstrip("/").lower())
                    QUEUE_STATE["pending"] = new_tasks + QUEUE_STATE["pending"]
                    for sub in SUBS_STATE["items"]:
                        if sub["url"].rstrip("/").lower() == task["url"].rstrip("/").lower():
                            sub["last_checked_at"] = now_str()
                            sub["last_member_count"] = len(members)
                    save_subs_state()
                    finished = dict(task, finished_at=now_str(), status="done", exit_code=0,
                                    files_downloaded=len(new_tasks), note=f"已展开 {len(members)} 位成员（新入队 {len(new_tasks)} 位）")
                    QUEUE_STATE["history"].insert(0, finished)
                    QUEUE_STATE["history"] = QUEUE_STATE["history"][:80]
                    QUEUE_STATE["current"] = None
                    save_queue_state()
                continue

            rc, dl_cnt, note = _run_subprocess_task(task)
            elapsed = int(time.time() - started_ts)
            with STATE_LOCK:
                c_key = task.get("creator_key", "")
                if rc == 0 and kind == "user" and c_key:
                    if c_key not in QUEUE_STATE["initialized_creators"]:
                        QUEUE_STATE["initialized_creators"][c_key] = {
                            "url": task["url"], "label": task["label"],
                            "initialized_at": now_str(), "last_sync_at": now_str(),
                        }
                    else:
                        QUEUE_STATE["initialized_creators"][c_key]["last_sync_at"] = now_str()
                status = "done" if rc == 0 else ("aborted" if rc == -1 else "failed")
                final_note = (
                    f"完成（新增 {dl_cnt} 个，耗时 {elapsed}s）"
                    if rc == 0
                    else (note or ("已中止" if rc == -1 else f"退出码 {rc}"))
                )
                finished = dict(
                    task, finished_at=now_str(), elapsed_sec=elapsed,
                    files_downloaded=dl_cnt, exit_code=rc, status=status,
                    note=final_note,
                )
                QUEUE_STATE["history"].insert(0, finished)
                QUEUE_STATE["history"] = QUEUE_STATE["history"][:80]
                QUEUE_STATE["current"] = None
                save_queue_state()
                has_more = len(QUEUE_STATE["pending"]) > 0
            append_log("INFO", f"任务结束 [{task['label']}] -> {finished['note']}")
            if has_more:
                time.sleep(random.uniform(BETWEEN_JOBS_MIN_SEC, BETWEEN_JOBS_MAX_SEC))
        except Exception as e:
            append_log("ERROR", f"任务异常 [{task.get('label', task['url'])}]: {e}")
            with STATE_LOCK:
                finished = dict(task, finished_at=now_str(), status="failed", exit_code=1, files_downloaded=0, note=str(e))
                QUEUE_STATE["history"].insert(0, finished)
                QUEUE_STATE["history"] = QUEUE_STATE["history"][:80]
                QUEUE_STATE["current"] = None
                save_queue_state()


def trigger_subscriptions_sync(reason: str = "定时随机追更") -> int:
    with STATE_LOCK:
        urls = [s["url"] for s in SUBS_STATE["items"] if s.get("enabled", True)]
        SUBS_STATE["last_sync_at"] = now_str()
        SUBS_STATE["next_sync_at"] = time.time() + random.uniform(SYNC_MIN_SEC, SYNC_MAX_SEC)
        save_subs_state()
    if not urls:
        return 0
    from app.core.cookiecloud import auto_sync_target
    ok_cc, msg_cc = auto_sync_target("gallery_dl")
    if ok_cc or "失败" in msg_cc:
        append_log("INFO" if ok_cc else "WARN", f"[{reason}] CookieCloud 预同步: {msg_cc}")
    append_log("INFO", f"[{reason}] 触发订阅同步，共 {len(urls)} 个订阅源入队")
    return enqueue_urls(urls, mode="auto", source="subscription")["added"]


def _scheduler_loop() -> None:
    while True:
        time.sleep(30)
        try:
            should_run = False
            with STATE_LOCK:
                has_enabled = any(s.get("enabled", True) for s in SUBS_STATE["items"])
                if time.time() >= float(SUBS_STATE.get("next_sync_at") or 0):
                    if has_enabled:
                        should_run = True
                    else:
                        SUBS_STATE["next_sync_at"] = time.time() + random.uniform(SYNC_MIN_SEC, SYNC_MAX_SEC)
                        save_subs_state()
            if should_run:
                trigger_subscriptions_sync("自动随机追更")
        except Exception as e:
            append_log("ERROR", f"定时调度异常: {e}")


def get_storage_stats() -> Dict[str, Any]:
    count = 0
    total_bytes = 0
    try:
        if DOWNLOAD_DIR.exists():
            for p in DOWNLOAD_DIR.rglob("*"):
                if p.is_file() and not p.name.endswith(".part"):
                    count += 1
                    total_bytes += p.stat().st_size
    except Exception:
        pass
    gb = total_bytes / (1024 ** 3)
    return {"file_count": count, "size_text": f"{gb:.2f} GB" if gb >= 1 else f"{total_bytes / (1024 ** 2):.1f} MB"}


def cancel_task(tid: str) -> Dict[str, Any]:
    global ACTIVE_TASK_ABORTED
    with STATE_LOCK:
        for i, item in enumerate(QUEUE_STATE["pending"]):
            if item["id"] == tid:
                removed = QUEUE_STATE["pending"].pop(i)
                save_queue_state()
                append_log("INFO", f"已移出队列: {removed['label']}")
                return {"success": True, "message": "已移出队列"}
        if QUEUE_STATE.get("current") and QUEUE_STATE["current"]["id"] == tid:
            with ACTIVE_PROC_LOCK:
                if ACTIVE_PROC is not None:
                    ACTIVE_TASK_ABORTED = True
                    ACTIVE_PROC.send_signal(signal.SIGTERM)
                    return {"success": True, "message": "已发送中止信号"}
    return {"success": False, "error": "未找到对应任务"}


def start_engine() -> None:
    global _STARTED, QUEUE_STATE, SUBS_STATE
    if _STARTED:
        return
    _STARTED = True
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    ensure_gdl_config()
    QUEUE_STATE = _load_queue_state()
    SUBS_STATE = _load_subs_state()
    # 兼容原 gallery-dl.conf 中硬编码的 /gallery-dl 路径
    legacy_link = Path("/gallery-dl")
    try:
        if legacy_link.is_symlink():
            legacy_link.unlink()
        if not legacy_link.exists():
            legacy_link.symlink_to(DOWNLOAD_DIR)
    except Exception:
        pass
    threading.Thread(target=_worker_loop, daemon=True, name="gdl-serial-worker").start()
    threading.Thread(target=_scheduler_loop, daemon=True, name="gdl-random-scheduler").start()
