"""B站 / YouTube 专线追更下载引擎（基于 yt-dlp + ffmpeg + CookieCloud）。"""
from __future__ import annotations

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
from urllib.parse import parse_qs, urlparse

import httpx

from app.core.config import (
    BILI_DOWNLOAD_DIR,
    VIDEO_SUBS_CONFIG_DIR,
    YT_DOWNLOAD_DIR,
    load_global_settings,
)
from app.core.cookiecloud import (
    NETSCAPE_TARGET_SPECS,
    auto_sync_target,
    check_netscape_cookie_file,
    is_cookie_file_usable,
    mark_cookie_rotated,
    write_netscape_cookie_file,
)
from app.core.media_meta import (
    append_engine_log,
    consolidate_same_title,
    get_dir_storage_stats,
    load_json_state,
    move_with_sidecars,
    now_str,
    sanitize_name,
    save_json_state,
    unique_dest_path,
    write_video_nfo,
)

QUEUE_FILE = VIDEO_SUBS_CONFIG_DIR / "queue_state.json"
SUBS_FILE = VIDEO_SUBS_CONFIG_DIR / "subscriptions.json"
LOG_FILE = VIDEO_SUBS_CONFIG_DIR / "video_subs.log"

BILI_COOKIE_FILE: Path = NETSCAPE_TARGET_SPECS["bilibili"]["cookie_file"]
YT_COOKIE_FILE: Path = NETSCAPE_TARGET_SPECS["youtube"]["cookie_file"]
BILI_ARCHIVE_FILE = VIDEO_SUBS_CONFIG_DIR / "bili-archive.txt"
YT_ARCHIVE_FILE = VIDEO_SUBS_CONFIG_DIR / "yt-archive.txt"

SYNC_MIN_SEC = 22 * 3600
SYNC_MAX_SEC = 27 * 3600
BETWEEN_JOBS_MIN_SEC = 6
BETWEEN_JOBS_MAX_SEC = 15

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
PCT_RE = re.compile(r"(\d{1,3}(?:\.\d+)?)%")


def append_log(level: str, msg: str) -> None:
    append_engine_log(LOG_FILE, LOG_LOCK, level, msg)


def _save_queue() -> None:
    save_json_state(QUEUE_FILE, QUEUE_STATE)


def _save_subs() -> None:
    save_json_state(SUBS_FILE, SUBS_STATE)


def _resolve_b23(url: str) -> str:
    if "b23.tv" not in url.lower():
        return url
    try:
        with httpx.Client(timeout=12.0, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"}) as client:
            resp = client.get(url)
            final_u = str(resp.url)
            if "bilibili.com" in final_u:
                return final_u.split("#", 1)[0]
    except Exception:
        pass
    return url


def extract_urls(raw_text: str) -> List[str]:
    out: List[str] = []
    seen = set()
    for line in re.split(r"[\r\n]+", raw_text or ""):
        s = line.strip()
        if not s:
            continue
        found = URL_RE.findall(s)
        for u in found:
            low = u.lower()
            if any(h in low for h in ("bilibili.com", "b23.tv", "youtube.com", "youtu.be")):
                if u not in seen:
                    seen.add(u)
                    out.append(u)
    return out


def classify_target(url: str, include_playlist: bool = False) -> Tuple[str, str, str, str]:
    """返回 (platform, kind, norm_url, label)。"""
    resolved = _resolve_b23(url.strip())
    parsed = urlparse(resolved)
    host = parsed.netloc.lower()
    path = parsed.path.rstrip("/")

    if "bilibili.com" in host or "b23.tv" in host:
        m_space = re.match(r"^/(\d+)", path)
        if "space.bilibili.com" in host and m_space:
            uid = m_space.group(1)
            return "bilibili", "channel", f"https://space.bilibili.com/{uid}/upload/video", f"B站 UP主 #{uid}"
        if "playlist" in path or "medialist" in path or "/lists/" in path:
            return "bilibili", "playlist", resolved, f"B站合集 {path[-16:]}"
        m_bv = re.search(r"/(BV[0-9A-Za-z]+|av\d+)", path, re.IGNORECASE)
        if m_bv:
            vid = m_bv.group(1)
            qs = parse_qs(parsed.query)
            suffix = "" if include_playlist else (f"?p={qs['p'][0]}" if "p" in qs else "")
            return "bilibili", "video", f"https://www.bilibili.com/video/{vid}{suffix}", f"B站 {vid}"
        return "bilibili", "video", resolved, f"B站 {path.rsplit('/', 1)[-1] or '视频'}"

    if "youtube.com" in host or "youtu.be" in host:
        qs = parse_qs(parsed.query)
        if "youtu.be" in host:
            vid = path.lstrip("/")
            if include_playlist and "list" in qs:
                return "youtube", "playlist", f"https://www.youtube.com/playlist?list={qs['list'][0]}", f"YT 列表 {qs['list'][0][:12]}"
            return "youtube", "video", f"https://www.youtube.com/watch?v={vid}", f"YT #{vid}"
        if path.startswith("/watch") and "v" in qs:
            if "list" in qs and (not qs["v"][0] or include_playlist):
                return "youtube", "playlist", f"https://www.youtube.com/playlist?list={qs['list'][0]}", f"YT 列表 {qs['list'][0][:12]}"
            return "youtube", "video", f"https://www.youtube.com/watch?v={qs['v'][0]}", f"YT #{qs['v'][0]}"
        if path.startswith("/playlist") and "list" in qs:
            return "youtube", "playlist", f"https://www.youtube.com/playlist?list={qs['list'][0]}", f"YT 列表 {qs['list'][0][:12]}"
        if any(path.startswith(p) for p in ("/@", "/channel/", "/c/", "/user/")):
            name = path.strip("/").split("/")[-1]
            return "youtube", "channel", f"https://www.youtube.com{path}", f"YT 频道 {name}"
        if path.startswith("/shorts/"):
            vid = path.split("/shorts/", 1)[1].split("/", 1)[0]
            return "youtube", "video", f"https://www.youtube.com/shorts/{vid}", f"YT Shorts #{vid}"
        return "youtube", "video", resolved, f"YT {path or '视频'}"

    raise ValueError(f"不支持的链接格式（仅支持 B站 / YouTube）: {url}")


def check_cookie_status() -> Dict[str, Any]:
    bili_spec = NETSCAPE_TARGET_SPECS["bilibili"]
    yt_spec = NETSCAPE_TARGET_SPECS["youtube"]
    bili = check_netscape_cookie_file(
        bili_spec["cookie_file"], bili_spec["required_keys"],
        match_mode=str(bili_spec.get("match_mode", "all")), target="bilibili",
    )
    yt = check_netscape_cookie_file(
        yt_spec["cookie_file"], yt_spec["required_keys"],
        match_mode=str(yt_spec.get("match_mode", "any")), target="youtube",
    )
    return {
        "bilibili": bili,
        "youtube": yt,
        "ok": bool(bili["ok"] or yt["ok"]),
        "message": f"B站: {'就绪' if bili['ok'] else '未配置'} | YT: {'就绪' if yt['ok'] else ('已轮换失效' if yt.get('rotated') else '未登录/免Cookie')}",
    }


def update_cookies_text(platform: str, content: str) -> Dict[str, Any]:
    plat = platform.strip().lower()
    if plat == "bilibili":
        write_netscape_cookie_file(BILI_COOKIE_FILE, content)
    elif plat == "youtube":
        write_netscape_cookie_file(YT_COOKIE_FILE, content)
    else:
        raise ValueError("platform 必须为 bilibili 或 youtube")
    append_log("INFO", f"已手动更新 {plat} Cookie 文件")
    return check_cookie_status()


def enqueue_inputs(
    raw_text: str,
    mode: str = "auto",
    quality: str = "best",
    subtitles: bool = True,
    limit: int = 20,
    use_proxy: Optional[bool] = None,
    include_playlist: bool = False,
    source: str = "manual",
) -> Dict[str, Any]:
    urls = extract_urls(raw_text)
    if not urls:
        return {"added": 0, "skipped": 0, "items": []}

    added_items: List[Dict[str, Any]] = []
    skipped = 0
    lim = max(1, min(int(limit or 20), 500))
    qual = quality if quality in {"best", "1080p", "720p"} else "best"
    md = mode if mode in {"auto", "full"} else "auto"
    want_playlist = bool(include_playlist) or (md == "full")

    with STATE_LOCK:
        existing = {(t["url"], bool(t.get("include_playlist"))) for t in QUEUE_STATE["pending"]}
        if QUEUE_STATE.get("current"):
            c = QUEUE_STATE["current"]
            existing.add((c["url"], bool(c.get("include_playlist"))))
        for raw_u in urls:
            try:
                plat, kind, norm_url, label = classify_target(raw_u, include_playlist=want_playlist)
            except Exception:
                skipped += 1
                continue
            if (norm_url, want_playlist) in existing:
                skipped += 1
                continue
            proxy_flag = (plat == "youtube") if use_proxy is None else bool(use_proxy)
            item = {
                "id": uuid.uuid4().hex[:10],
                "url": norm_url,
                "orig_url": raw_u,
                "platform": plat,
                "kind": kind,
                "label": f"{label} (整套)" if (want_playlist and kind == "video") else label,
                "mode": md,
                "quality": qual,
                "subtitles": bool(subtitles),
                "limit": lim,
                "use_proxy": proxy_flag,
                "include_playlist": want_playlist,
                "source": source,
                "status": "pending",
                "progress": 0.0,
                "note": "排队等待中",
                "added_at": now_str(),
            }
            QUEUE_STATE["pending"].append(item)
            existing.add((norm_url, want_playlist))
            added_items.append(item)
        _save_queue()

    if added_items:
        append_log("INFO", f"已加入 B站/YouTube 队列 {len(added_items)} 项（来源: {source}）")
        WAKEUP_EVENT.set()
    return {"added": len(added_items), "skipped": skipped, "items": added_items}


def preview_playlist(url: str) -> Dict[str, Any]:
    """预览 B站分P/合集 或 YouTube 播放列表条目，供用户在弹窗中查看并勾选下载。"""
    u = (url or "").strip()
    if not u:
        raise ValueError("缺少视频或播放列表链接")
    plat, kind, norm_url, default_label = classify_target(u, include_playlist=True)

    # B站优先使用官方 view 接口（秒出分P和合集，无需启动 yt-dlp 子进程）
    if plat == "bilibili":
        m = re.search(r"/(BV[0-9A-Za-z]+)", norm_url, re.IGNORECASE)
        if m:
            bvid = m.group(1)
            try:
                with httpx.Client(timeout=10.0, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.bilibili.com/"}) as cli:
                    r = cli.get(f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}")
                    data = (r.json() or {}).get("data") or {}
                if data:
                    ugc = data.get("ugc_season")
                    if isinstance(ugc, dict):
                        entries: List[Dict[str, Any]] = []
                        seen: set[str] = set()
                        for sec in ugc.get("sections") or []:
                            for ep in sec.get("episodes") or []:
                                ebv = str(ep.get("bvid") or "").strip()
                                if not ebv or ebv in seen:
                                    continue
                                seen.add(ebv)
                                arc = ep.get("arc") or {}
                                dur = int(arc.get("duration") or ep.get("duration") or 0)
                                entries.append({
                                    "index": len(entries) + 1,
                                    "title": str(ep.get("title") or arc.get("title") or ebv).strip(),
                                    "url": f"https://www.bilibili.com/video/{ebv}",
                                    "duration": dur,
                                    "is_current": ebv.lower() == bvid.lower(),
                                })
                        if len(entries) > 1:
                            return {
                                "platform": "bilibili",
                                "collection_type": "season",
                                "title": str(ugc.get("title") or data.get("title") or default_label).strip(),
                                "total": len(entries),
                                "is_single": False,
                                "entries": entries,
                            }
                    pages = data.get("pages") or []
                    if len(pages) > 1:
                        entries = []
                        for i, pg in enumerate(pages, start=1):
                            entries.append({
                                "index": i,
                                "title": str(pg.get("part") or f"P{i}").strip(),
                                "url": f"https://www.bilibili.com/video/{bvid}?p={i}",
                                "duration": int(pg.get("duration") or 0),
                                "is_current": i == 1,
                            })
                        return {
                            "platform": "bilibili",
                            "collection_type": "multipart",
                            "title": str(data.get("title") or default_label).strip(),
                            "total": len(entries),
                            "is_single": False,
                            "entries": entries,
                        }
                    return {
                        "platform": "bilibili",
                        "collection_type": "single",
                        "title": str(data.get("title") or default_label).strip(),
                        "total": 1,
                        "is_single": True,
                        "entries": [{
                            "index": 1,
                            "title": str(data.get("title") or default_label).strip(),
                            "url": f"https://www.bilibili.com/video/{bvid}",
                            "duration": int(data.get("duration") or 0),
                            "is_current": True,
                        }],
                    }
            except Exception as exc:
                append_log("WARN", f"预览 B站选集接口异常 ({bvid}): {exc}，回退 yt-dlp")

    # YouTube 或 B站回退：使用 yt-dlp --flat-playlist --dump-single-json 快速读取
    settings = load_global_settings(include_secrets=True)
    proxy_url = str(settings.get("proxy_url") or "").strip()
    cmd = ["yt-dlp", "--flat-playlist", "--dump-single-json", "--no-warnings", "--playlist-end", "120"]
    if plat == "youtube" and proxy_url:
        cmd.extend(["--proxy", proxy_url])
    cfile = _cookie_file_for(plat)
    if cfile:
        cmd.extend(["--cookies", str(cfile)])
    cmd.append(norm_url)
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if proc.returncode != 0 or not (proc.stdout or "").strip():
        err = (proc.stderr or "").strip().splitlines()
        raise RuntimeError(err[-1] if err else "读取选集列表失败")
    info = json.loads(proc.stdout)
    raw_entries = info.get("entries")
    if isinstance(raw_entries, list) and raw_entries:
        entries = []
        for i, ent in enumerate(raw_entries, start=1):
            if not isinstance(ent, dict):
                continue
            eid = str(ent.get("id") or "").strip()
            eurl = str(ent.get("url") or ent.get("webpage_url") or "").strip()
            if eurl and not eurl.startswith("http"):
                eurl = f"https://www.youtube.com/watch?v={eid}" if plat == "youtube" else eurl
            elif not eurl and eid and plat == "youtube":
                eurl = f"https://www.youtube.com/watch?v={eid}"
            entries.append({
                "index": i,
                "title": str(ent.get("title") or f"第 {i} 项").strip(),
                "url": eurl or norm_url,
                "duration": int(ent.get("duration") or 0),
                "is_current": False,
            })
        return {
            "platform": plat,
            "collection_type": "playlist" if len(entries) > 1 else "single",
            "title": str(info.get("title") or default_label).strip(),
            "total": len(entries),
            "is_single": len(entries) <= 1,
            "entries": entries,
        }
    return {
        "platform": plat,
        "collection_type": "single",
        "title": str(info.get("title") or default_label).strip(),
        "total": 1,
        "is_single": True,
        "entries": [{
            "index": 1,
            "title": str(info.get("title") or default_label).strip(),
            "url": str(info.get("webpage_url") or norm_url),
            "duration": int(info.get("duration") or 0),
            "is_current": True,
        }],
    }


def _inspect_bili_collection(url: str) -> Tuple[str, str, List[str]]:
    """探测 B站 BV 链接属于单集、多P(multipart)还是合集(ugc_season)。
    返回 (collection_type, collection_title, ep_urls)。
    """
    m = re.search(r"/(BV[0-9A-Za-z]+)", url, re.IGNORECASE)
    if not m:
        return "single", "", []
    bvid = m.group(1)
    try:
        with httpx.Client(timeout=8.0, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.bilibili.com/"}) as cli:
            r = cli.get(f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}")
            data = (r.json() or {}).get("data") or {}
    except Exception as exc:
        append_log("WARN", f"探测 B站分P/合集信息异常 ({bvid}): {exc}，将回退 yt-dlp 自动识别")
        return "single", "", []

    ugc = data.get("ugc_season")
    if isinstance(ugc, dict):
        ep_urls: List[str] = []
        seen_bv: set[str] = set()
        for sec in ugc.get("sections") or []:
            for ep in sec.get("episodes") or []:
                ebv = str(ep.get("bvid") or "").strip()
                if ebv and ebv not in seen_bv:
                    seen_bv.add(ebv)
                    ep_urls.append(f"https://www.bilibili.com/video/{ebv}")
        if len(ep_urls) > 1:
            stitle = sanitize_name(str(ugc.get("title") or data.get("title") or "B站合集"), max_len=65, fallback="B站合集")
            return "season", stitle, ep_urls

    videos_cnt = int(data.get("videos") or len(data.get("pages") or []) or 1)
    if videos_cnt > 1:
        ptitle = sanitize_name(str(data.get("title") or "B站分P合集"), max_len=65, fallback="B站分P合集")
        return "multipart", ptitle, []

    return "single", "", []


def _build_ytdlp_cmd(
    task: Dict[str, Any],
    skip_cookies: bool = False,
    target_url: Optional[str] = None,
    collection_dir: str = "",
    force_no_playlist: Optional[bool] = None,
) -> Tuple[List[str], Dict[str, str], bool]:
    plat = task["platform"]
    kind = task["kind"]
    mode = task.get("mode", "auto")
    quality = task.get("quality", "best")
    subtitles = bool(task.get("subtitles", True))
    limit = int(task.get("limit") or 20)
    use_proxy = bool(task.get("use_proxy", plat == "youtube"))
    want_playlist = bool(task.get("include_playlist")) or (mode == "full")

    settings = load_global_settings(include_secrets=True)
    proxy_url = str(settings.get("proxy_url") or "").strip()

    sub_root = BILI_DOWNLOAD_DIR if plat == "bilibili" else YT_DOWNLOAD_DIR
    sub_root.mkdir(parents=True, exist_ok=True)
    safe_col = sanitize_name(collection_dir, max_len=65, fallback="") if collection_dir else ""
    if safe_col:
        out_tpl = str(sub_root / "%(uploader,channel|未知作者).60B" / safe_col / "%(title).85B__YTID__%(id)s.%(ext)s")
    elif kind == "playlist":
        out_tpl = str(sub_root / "%(uploader,channel|未知作者).60B" / "%(playlist_title,title|合集).65B" / "%(title).85B__YTID__%(id)s.%(ext)s")
    else:
        out_tpl = str(sub_root / "%(uploader,channel|未知作者).60B" / "%(title).85B__YTID__%(id)s.%(ext)s")

    fmt_map = {
        "best": "bv*+ba/b",
        "1080p": "bv*[height<=1080]+ba/b[height<=1080]/bv*+ba/b",
        "720p": "bv*[height<=720]+ba/b[height<=720]/bv*+ba/b",
    }
    cmd = [
        "yt-dlp",
        "--newline",
        "--progress",
        "--ignore-errors",
        "--no-overwrites",
        "--merge-output-format",
        "mp4",
        "-f",
        fmt_map.get(quality, fmt_map["best"]),
        "--write-thumbnail",
        "--convert-thumbnails",
        "jpg",
        "--print",
        "after_move:AFTER_MOVE\t%(filepath)s\t%(uploader,channel|)s\t%(title|)s\t%(upload_date|)s\t%(webpage_url|)s\t%(playlist_title|)s\t%(n_entries|1)s",
        "-o",
        out_tpl,
    ]

    if subtitles:
        cmd.extend(["--write-subs", "--write-auto-subs", "--sub-langs", "zh.*,zh-Hans,zh-Hant,en.*", "--convert-subs", "srt", "--embed-subs"])

    used_cookie = False
    if not skip_cookies and is_cookie_file_usable(plat):
        cookie_file = BILI_COOKIE_FILE if plat == "bilibili" else YT_COOKIE_FILE
        if cookie_file.exists():
            cmd.extend(["--cookies", str(cookie_file)])
            used_cookie = True

    archive_file = BILI_ARCHIVE_FILE if plat == "bilibili" else YT_ARCHIVE_FILE
    cmd.extend(["--download-archive", str(archive_file)])

    no_pl = force_no_playlist if force_no_playlist is not None else (kind == "video" and not want_playlist)
    if no_pl:
        cmd.append("--no-playlist")
    elif mode != "full":
        cmd.extend(["--playlist-end", str(limit)])

    env = os.environ.copy()
    if use_proxy and proxy_url:
        cmd.extend(["--proxy", proxy_url])
    else:
        for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
            env.pop(k, None)

    cmd.append(target_url or task["url"])
    return cmd, env, used_cookie


def _run_ytdlp_once(
    task: Dict[str, Any],
    skip_cookies: bool = False,
    target_url: Optional[str] = None,
    collection_dir: str = "",
    force_no_playlist: Optional[bool] = None,
) -> Tuple[int, int, str, bool, bool]:
    global ACTIVE_PROC, ACTIVE_ABORTED
    run_u = target_url or task["url"]
    cmd, env, used_cookie = _build_ytdlp_cmd(
        task,
        skip_cookies=skip_cookies,
        target_url=run_u,
        collection_dir=collection_dir,
        force_no_playlist=force_no_playlist,
    )
    append_log(
        "INFO",
        f"执行任务 [{task['label']}] ({'免Cookie' if not used_cookie else '带Cookie'}) -> {' '.join(cmd[:8])} ... {run_u}",
    )

    downloaded_cnt = 0
    note = ""
    cookie_rotated = False
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        env=env,
    )
    with ACTIVE_PROC_LOCK:
        ACTIVE_PROC = proc

    assert proc.stdout is not None
    for raw_line in proc.stdout:
        line = raw_line.rstrip("\r\n")
        if not line:
            continue
        if line.startswith("AFTER_MOVE\t"):
            parts = line.split("\t")
            if len(parts) >= 2:
                raw_fpath = Path(parts[1].strip())
                creator = parts[2].strip() if len(parts) > 2 else ""
                title = parts[3].strip() if len(parts) > 3 else ""
                aired = parts[4].strip() if len(parts) > 4 else ""
                page_url = parts[5].strip() if len(parts) > 5 else task["url"]
                pl_title = parts[6].strip() if len(parts) > 6 else ""
                n_entries_raw = parts[7].strip() if len(parts) > 7 else "1"
                try:
                    n_entries = int(n_entries_raw)
                except Exception:
                    n_entries = 1

                want_pl = bool(task.get("include_playlist")) or (task.get("mode") == "full")
                effective_col = (collection_dir or "").strip()
                if not effective_col and want_pl and n_entries > 1 and pl_title:
                    effective_col = pl_title
                safe_col_dir = sanitize_name(effective_col, max_len=65, fallback="") if effective_col else ""

                # 优先使用 yt-dlp 返回的完整原始标题，避免临时文件名 %(title).85B 按字节截断导致丢失分集后缀
                full_title = (title or "").strip() or raw_fpath.stem.split("__YTID__", 1)[0].strip() or "未命名视频"
                # 归入合集子目录时，先剥离冗余的母合集前缀再做长度规整
                clean_stem = full_title
                for pref in (effective_col.strip(), safe_col_dir):
                    if pref and clean_stem.startswith(pref) and len(clean_stem) > len(pref) + 2:
                        trimmed = clean_stem[len(pref):].lstrip(" _-｜|·:：")
                        if trimmed:
                            clean_stem = trimmed
                            break

                fpath = raw_fpath
                if raw_fpath.exists():
                    dest_dir = raw_fpath.parent
                    if safe_col_dir and dest_dir.name != safe_col_dir:
                        dest_dir = dest_dir / safe_col_dir
                    target_path = unique_dest_path(dest_dir, clean_stem, raw_fpath.suffix)
                    fpath = move_with_sidecars(raw_fpath, target_path)
                    # yt-dlp 会保留原 __YTID__ 缩略图名，确保同 stem .jpg 配对
                    old_jpg = raw_fpath.with_suffix(".jpg")
                    if old_jpg.exists() and not fpath.with_suffix(".jpg").exists():
                        old_jpg.replace(fpath.with_suffix(".jpg"))

                downloaded_cnt += 1
                write_video_nfo(
                    fpath,
                    title=clean_stem if safe_col_dir else (title or clean_stem),
                    creator=creator,
                    aired=aired,
                    platform="B站" if task["platform"] == "bilibili" else "YouTube",
                    source_url=page_url,
                )
                fpath = consolidate_same_title(fpath.parent, clean_stem, track_file=fpath) or fpath
                with STATE_LOCK:
                    cur = QUEUE_STATE.get("current")
                    if cur and cur["id"] == task["id"]:
                        cur["last_file_path"] = str(fpath)
                        cur["output_dir"] = str(fpath.parent)
                        # 单部记录具体文件，多部/合集记录目录以便连播整套
                        if downloaded_cnt <= 1:
                            cur["file_path"] = str(fpath)
                        else:
                            cur["file_path"] = str(fpath.parent)
                    task["last_file_path"] = str(fpath)
                    task["output_dir"] = str(fpath.parent)
                    task["file_path"] = str(fpath) if downloaded_cnt <= 1 else str(fpath.parent)
                append_log("INFO", f"已落盘: {fpath.name}")
            continue

        if "[download]" in line and "%" in line:
            m = PCT_RE.search(line)
            if m:
                pct = float(m.group(1))
                with STATE_LOCK:
                    if QUEUE_STATE.get("current") and QUEUE_STATE["current"]["id"] == task["id"]:
                        QUEUE_STATE["current"]["progress"] = pct
                        QUEUE_STATE["current"]["note"] = line[-60:]
            continue

        append_log("TASK", line)
        low = line.lower()
        if "cookies are no longer valid" in low or "rotated in the browser" in low:
            cookie_rotated = True
        elif "Sign in" in line or "412" in line or "403" in line or "风控" in line:
            note = "可能触发风控或需更新 Cookie"

    rc = proc.wait()
    with ACTIVE_PROC_LOCK:
        ACTIVE_PROC = None
    if ACTIVE_ABORTED:
        return -1, downloaded_cnt, "已被用户手动中止", used_cookie, cookie_rotated
    return rc, downloaded_cnt, note, used_cookie, cookie_rotated


def _run_task(task: Dict[str, Any]) -> Tuple[int, int, str]:
    global ACTIVE_ABORTED
    ACTIVE_ABORTED = False
    want_playlist = bool(task.get("include_playlist")) or (task.get("mode") == "full")
    collection_dir = ""
    force_no_playlist: Optional[bool] = None

    if task["platform"] == "bilibili" and task.get("kind") == "video" and want_playlist:
        col_type, col_title, ep_urls = _inspect_bili_collection(task["url"])
        if col_type == "season" and ep_urls:
            limit = int(task.get("limit") or 20)
            targets = ep_urls if task.get("mode") == "full" else ep_urls[:limit]
            append_log("INFO", f"识别到 B站合集「{col_title}」（共 {len(ep_urls)} 集，本次拉取 {len(targets)} 集）")
            total_dl = 0
            last_rc = 0
            last_note = ""
            for idx, ep_u in enumerate(targets, 1):
                if ACTIVE_ABORTED:
                    return -1, total_dl, "已被用户手动中止"
                with STATE_LOCK:
                    if QUEUE_STATE.get("current") and QUEUE_STATE["current"]["id"] == task["id"]:
                        QUEUE_STATE["current"]["note"] = f"合集 [{idx}/{len(targets)}] 下载中"
                rc, cnt, note, _, _ = _run_ytdlp_once(
                    task, skip_cookies=False, target_url=ep_u, collection_dir=col_title, force_no_playlist=True,
                )
                total_dl += cnt
                if rc != 0:
                    last_rc = rc
                    if note:
                        last_note = note
            return last_rc, total_dl, last_note or f"完成合集《{col_title}》（新增 {total_dl} 集）"
        elif col_type == "multipart":
            collection_dir = col_title
            force_no_playlist = False
            append_log("INFO", f"识别到 B站多P视频「{col_title}」，将自动归入合集子目录")

    rc, downloaded_cnt, note, used_cookie, cookie_rotated = _run_ytdlp_once(
        task, skip_cookies=False, collection_dir=collection_dir, force_no_playlist=force_no_playlist,
    )
    if cookie_rotated and task["platform"] == "youtube":
        mark_cookie_rotated("youtube")
        append_log(
            "WARN",
            "检测到 YouTube Cookie 已被浏览器安全轮换失效，已自动标记跳过；后续公开视频将自动免 Cookie 下载（如需会员/受限视频，请用无痕窗口登录导出后立即关闭无痕窗口）",
        )
        if used_cookie and rc != 0 and downloaded_cnt == 0 and not ACTIVE_ABORTED:
            append_log("INFO", "正自动切换免 Cookie 模式重试该 YouTube 任务...")
            rc2, cnt2, note2, _, _ = _run_ytdlp_once(
                task, skip_cookies=True, collection_dir=collection_dir, force_no_playlist=force_no_playlist,
            )
            return rc2, cnt2, note2 or ("完成（已自动回退免 Cookie）" if rc2 == 0 else "")
    return rc, downloaded_cnt, note


def trigger_subscriptions_sync(reason: str = "定时追更") -> int:
    with STATE_LOCK:
        enabled = [s for s in SUBS_STATE["items"] if s.get("enabled", True)]
        SUBS_STATE["last_sync_at"] = now_str()
        SUBS_STATE["next_sync_at"] = time.time() + random.uniform(SYNC_MIN_SEC, SYNC_MAX_SEC)
        _save_subs()
    if not enabled:
        return 0
    ok_cc, msg_cc = auto_sync_target("video_subs")
    if ok_cc or "失败" in msg_cc:
        append_log("INFO" if ok_cc else "WARN", f"[{reason}] CookieCloud 预同步: {msg_cc}")
    total_added = 0
    for s in enabled:
        res = enqueue_inputs(
            s["url"],
            mode="auto",
            quality=s.get("quality", "best"),
            subtitles=s.get("subtitles", True),
            limit=int(s.get("limit") or 20),
            use_proxy=s.get("use_proxy"),
            include_playlist=bool(s.get("include_playlist", False)),
            source=reason,
        )
        total_added += int(res.get("added") or 0)
    append_log("INFO", f"[{reason}] 已入队 {total_added} 个订阅源")
    return total_added


def _worker_loop() -> None:
    append_log("INFO", "B站 / YouTube 串行追更调度器已启动")
    while True:
        from app.core.config import is_disk_below_redline
        below, _, _ = is_disk_below_redline()
        if below:
            time.sleep(5.0)
            continue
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

        started_ts = time.time()
        try:
            rc, dl_cnt, note = _run_task(task)
            elapsed = int(time.time() - started_ts)
            status = "done" if rc == 0 else ("aborted" if rc == -1 else "failed")
            final_note = note or (f"完成（新增 {dl_cnt} 部，耗时 {elapsed}s）" if rc == 0 else f"退出码 {rc}")
            with STATE_LOCK:
                finished = dict(
                    task,
                    finished_at=now_str(),
                    elapsed_sec=elapsed,
                    files_downloaded=dl_cnt,
                    exit_code=rc,
                    status=status,
                    progress=100.0 if rc == 0 else float(task.get("progress") or 0),
                    note=final_note,
                )
                QUEUE_STATE["history"].insert(0, finished)
                QUEUE_STATE["history"] = QUEUE_STATE["history"][:80]
                QUEUE_STATE["current"] = None
                _save_queue()
                has_more = len(QUEUE_STATE["pending"]) > 0
            append_log("INFO" if status == "done" else "WARN", f"任务结束 [{task['label']}] -> {final_note}")
            if has_more:
                time.sleep(random.uniform(BETWEEN_JOBS_MIN_SEC, BETWEEN_JOBS_MAX_SEC))
        except Exception as exc:
            append_log("ERROR", f"任务异常 [{task['label']}]: {exc}")
            with STATE_LOCK:
                finished = dict(task, finished_at=now_str(), status="failed", exit_code=1, note=str(exc))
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
    s1 = get_dir_storage_stats(BILI_DOWNLOAD_DIR)
    s2 = get_dir_storage_stats(YT_DOWNLOAD_DIR)
    total_bytes = int(s1["total_bytes"]) + int(s2["total_bytes"])
    gb = total_bytes / (1024**3)
    return {
        "file_count": int(s1["file_count"]) + int(s2["file_count"]),
        "total_bytes": total_bytes,
        "size_text": f"{gb:.2f} GB" if gb >= 1 else f"{total_bytes / (1024**2):.1f} MB",
    }


def start_engine() -> None:
    global _STARTED, QUEUE_STATE, SUBS_STATE
    if _STARTED:
        return
    _STARTED = True
    VIDEO_SUBS_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    BILI_DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    YT_DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    QUEUE_STATE = load_json_state(QUEUE_FILE, {"current": None, "pending": [], "history": []})
    if QUEUE_STATE.get("current"):
        QUEUE_STATE["pending"].insert(0, QUEUE_STATE["current"])
        QUEUE_STATE["current"] = None
    _save_queue()
    SUBS_STATE = load_json_state(SUBS_FILE, {"last_sync_at": None, "next_sync_at": 0.0, "items": []})
    if not SUBS_STATE.get("next_sync_at"):
        SUBS_STATE["next_sync_at"] = time.time() + random.uniform(SYNC_MIN_SEC, SYNC_MAX_SEC)
        _save_subs()
    threading.Thread(target=_worker_loop, daemon=True, name="video-subs-worker").start()
