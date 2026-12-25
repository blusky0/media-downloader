"""抖音 / TikTok 引擎服务：调用 TikTokDownloader Web API + 单线程防风控队列 + 增量追更 + 单条免 Cookie 兜底。"""
from __future__ import annotations

import json
import os
import random
import re
import ssl
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
import requests

from app.core.config import (
    DY_CONFIG_DIR,
    DY_DOWNLOAD_DIR,
    TIKTOK_DOWNLOADER_URL,
    load_global_settings,
)
from app.core.media_meta import (
    consolidate_same_title,
    format_date_ymd,
    unique_dest_path,
    unique_dir_path,
)

CONFIG_DIR = DY_CONFIG_DIR
DOWNLOAD_DIR = DY_DOWNLOAD_DIR

QUEUE_FILE = CONFIG_DIR / "queue_state.json"
SUBS_FILE = CONFIG_DIR / "subscriptions.json"
DOWNLOADED_FILE = CONFIG_DIR / "downloaded_ids.json"
LOG_FILE = CONFIG_DIR / "server_app.log"
COOKIE_FILE = CONFIG_DIR / "dy_cookie.txt"
TT_COOKIE_FILE = CONFIG_DIR / "tt_cookie.txt"

SYNC_MIN_SEC = 22 * 3600
SYNC_MAX_SEC = 27 * 3600
BETWEEN_JOBS_MIN_SEC = 4
BETWEEN_JOBS_MAX_SEC = 9

STATE_LOCK = threading.RLock()
LOG_LOCK = threading.Lock()
WAKEUP_EVENT = threading.Event()
ACTIVE_ABORT_EVENT = threading.Event()
_STARTED = False

URL_EXTRACT_RE = re.compile(
    r"https?://[^\s<>\"'）】》」』、，。！？；：\u3000-\u303f\uff00-\uffef]+",
    re.IGNORECASE,
)
DOUYIN_USER_RE = re.compile(r"douyin\.com/user/([A-Za-z0-9_.-]+)", re.IGNORECASE)
DOUYIN_VIDEO_RE = re.compile(r"(?:douyin|iesdouyin)\.com/(?:share/)?(?:video|note)/(\d+)", re.IGNORECASE)
DOUYIN_MODAL_RE = re.compile(r"[?&]modal_id=(\d+)", re.IGNORECASE)
DOUYIN_MIX_RE = re.compile(r"douyin\.com/collection/(\d+)", re.IGNORECASE)
TIKTOK_USER_RE = re.compile(r"tiktok\.com/@([A-Za-z0-9_.-]+)", re.IGNORECASE)
TIKTOK_VIDEO_RE = re.compile(r"tiktok\.com/@[^/]+/(?:video|photo)/(\d+)", re.IGNORECASE)
SEC_UID_BARE_RE = re.compile(r"^MS4wLjABAAAA[A-Za-z0-9_-]{20,}$")

MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.0 Mobile/15E148 Safari/604.1"
)
DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def sanitize_filename(name: str, max_len: int = 48, fallback: str = "untitled") -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", (name or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(" .")
    return cleaned or fallback


def append_log(level: str, msg: str) -> None:
    line = f"{now_str()} [{level}] {msg}"
    print(f"[DOUYIN] {line}", flush=True)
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


QUEUE_STATE: Dict[str, Any] = {
    "pending": [],
    "current": None,
    "history": [],
    "initialized_creators": {},
}
SUBS_STATE: Dict[str, Any] = {
    "items": [],
    "next_sync_at": time.time() + SYNC_MIN_SEC,
    "last_sync_at": None,
}
DOWNLOADED_IDS: Dict[str, str] = {}


def _load_all_state() -> None:
    global QUEUE_STATE, SUBS_STATE, DOWNLOADED_IDS
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)

    default_q = {"pending": [], "current": None, "history": [], "initialized_creators": {}}
    if QUEUE_FILE.exists():
        try:
            d = json.loads(QUEUE_FILE.read_text(encoding="utf-8"))
            for k, v in default_q.items():
                d.setdefault(k, v)
            if d.get("current"):
                prev = d["current"]
                prev["status"] = "pending"
                d["pending"].insert(0, prev)
                d["current"] = None
            QUEUE_STATE = d
        except Exception as e:
            append_log("ERROR", f"读取抖音队列状态失败: {e}")
            QUEUE_STATE = default_q
    save_queue_state()

    default_s = {
        "items": [],
        "next_sync_at": time.time() + random.uniform(SYNC_MIN_SEC, SYNC_MAX_SEC),
        "last_sync_at": None,
    }
    if SUBS_FILE.exists():
        try:
            d = json.loads(SUBS_FILE.read_text(encoding="utf-8"))
            for k, v in default_s.items():
                d.setdefault(k, v)
            SUBS_STATE = d
        except Exception as e:
            append_log("ERROR", f"读取抖音订阅列表失败: {e}")
            SUBS_STATE = default_s
    save_subs_state()

    if DOWNLOADED_FILE.exists():
        try:
            d = json.loads(DOWNLOADED_FILE.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                DOWNLOADED_IDS = d
        except Exception:
            DOWNLOADED_IDS = {}
    else:
        atomic_write_json(DOWNLOADED_FILE, DOWNLOADED_IDS)


def save_queue_state() -> None:
    atomic_write_json(QUEUE_FILE, QUEUE_STATE)


def save_subs_state() -> None:
    atomic_write_json(SUBS_FILE, SUBS_STATE)


def save_downloaded_ids() -> None:
    atomic_write_json(DOWNLOADED_FILE, DOWNLOADED_IDS)


def _read_cookie(file_path: Path) -> str:
    if not file_path.exists():
        return ""
    return file_path.read_text(encoding="utf-8", errors="ignore").strip()


def check_cookie_status() -> Dict[str, Any]:
    dy = _read_cookie(COOKIE_FILE)
    tt = _read_cookie(TT_COOKIE_FILE)
    dy_ok = len(dy) >= 20
    mtime = (
        datetime.fromtimestamp(COOKIE_FILE.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
        if COOKIE_FILE.exists()
        else ""
    )
    return {
        "ok": dy_ok,
        "has_douyin": dy_ok,
        "has_tiktok": len(tt) >= 20,
        "updated_at": mtime,
        "message": (
            f"抖音 Cookie 已就绪（更新于 {mtime}）"
            if dy_ok
            else "未配置抖音 Cookie（单条视频可免 Cookie 兜底，抓账号全部作品需配置）"
        ),
    }


def _sync_cookie_to_backend(dy_cookie: Optional[str] = None, tt_cookie: Optional[str] = None) -> None:
    payload: Dict[str, Any] = {}
    if dy_cookie and len(dy_cookie.strip()) >= 20:
        payload["cookie"] = dy_cookie.strip()
    if tt_cookie and "msToken=" in tt_cookie and len(tt_cookie.strip()) >= 40:
        payload["cookie_tiktok"] = tt_cookie.strip()
        from app.core.config import load_global_settings

        proxy_url = str(load_global_settings().get("proxy_url") or "").strip()
        if proxy_url:
            payload["proxy_tiktok"] = proxy_url
    if not payload:
        return
    # TikTokDownloader /settings 端点若缺少 browser_info 字段会将其设为 None 并触发 .pop() 500 异常
    payload["browser_info"] = {}
    payload["browser_info_tiktok"] = {}
    try:
        with httpx.Client(timeout=20) as cli:
            r = cli.post(f"{TIKTOK_DOWNLOADER_URL.rstrip('/')}/settings", json=payload)
            r.raise_for_status()
        append_log("INFO", "已同步 Cookie 至 TikTokDownloader 后端")
    except Exception as e:
        append_log("WARN", f"同步 Cookie 到后端失败（任务执行时仍会自动随请求携带）: {e}")


def update_cookies(dy_cookie: str = "", tt_cookie: str = "") -> Dict[str, Any]:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    dy_clean = (dy_cookie or "").strip()
    tt_clean = (tt_cookie or "").strip()
    if not dy_clean and not tt_clean:
        raise ValueError("Cookie 内容不能为空")
    if dy_clean:
        COOKIE_FILE.write_text(dy_clean + "\n", encoding="utf-8")
        append_log("INFO", "已通过 WebUI 更新抖音 Cookie")
    if tt_clean:
        TT_COOKIE_FILE.write_text(tt_clean + "\n", encoding="utf-8")
        append_log("INFO", "已通过 WebUI 更新 TikTok Cookie")
    _sync_cookie_to_backend(
        dy_cookie=dy_clean or None,
        tt_cookie=tt_clean or None,
    )
    return check_cookie_status()


def check_backend_health() -> Dict[str, Any]:
    try:
        with httpx.Client(timeout=3) as cli:
            r = cli.get(f"{TIKTOK_DOWNLOADER_URL.rstrip('/')}/token")
            if r.status_code == 200:
                return {"ok": True, "url": TIKTOK_DOWNLOADER_URL, "message": "TikTokDownloader 在线"}
            return {"ok": False, "url": TIKTOK_DOWNLOADER_URL, "message": f"HTTP {r.status_code}"}
    except Exception as e:
        return {"ok": False, "url": TIKTOK_DOWNLOADER_URL, "message": f"离线: {e}"}


def extract_inputs(raw_text: str) -> List[str]:
    """从分享口令或混杂多行文本中提取所有链接或裸 sec_uid。"""
    text = (raw_text or "").strip()
    if not text:
        return []
    found: List[str] = []
    seen: set[str] = set()
    for line in re.split(r"[\r\n]+", text):
        s = line.strip()
        if not s:
            continue
        urls = [m.group(0).rstrip(".,;:!?)\\'") for m in URL_EXTRACT_RE.finditer(s)]
        if urls:
            for u in urls:
                if u not in seen:
                    seen.add(u)
                    found.append(u)
        elif SEC_UID_BARE_RE.match(s):
            full = f"https://www.douyin.com/user/{s}"
            if full not in seen:
                seen.add(full)
                found.append(full)
    return found


def _resolve_short_url(url: str, proxy_url: str = "") -> str:
    """将 v.douyin.com / vm.tiktok.com 短链还原为长链。"""
    low = url.lower()
    if "v.douyin.com" in low:
        try:
            with httpx.Client(timeout=15) as cli:
                r = cli.post(
                    f"{TIKTOK_DOWNLOADER_URL.rstrip('/')}/douyin/share",
                    json={"text": url, "proxy": ""},
                )
                if r.status_code == 200 and r.json().get("url"):
                    return str(r.json()["url"])
        except Exception:
            pass
    if any(d in low for d in ("v.douyin.com", "vt.tiktok.com", "vm.tiktok.com")):
        try:
            kwargs: Dict[str, Any] = {"follow_redirects": True, "timeout": 15}
            if "tiktok.com" in low and proxy_url:
                kwargs["proxy"] = proxy_url
            with httpx.Client(headers={"User-Agent": MOBILE_UA}, **kwargs) as cli:
                resp = cli.get(url)
                return str(resp.url)
        except Exception:
            pass
    return url


def classify_target(url: str) -> Tuple[str, str, str]:
    """返回 (kind, target_id, display_label)。"""
    m = DOUYIN_USER_RE.search(url)
    if m:
        sec_uid = m.group(1)
        return "douyin_account", sec_uid, f"抖音主页 ({sec_uid[:16]}...)"
    m = DOUYIN_MIX_RE.search(url)
    if m:
        mid = m.group(1)
        return "douyin_mix", mid, f"抖音合集 #{mid}"
    m = DOUYIN_VIDEO_RE.search(url) or DOUYIN_MODAL_RE.search(url)
    if m:
        vid = m.group(1)
        return "douyin_detail", vid, f"抖音作品 #{vid}"
    m = TIKTOK_VIDEO_RE.search(url)
    if m:
        vid = m.group(1)
        return "tiktok_detail", vid, f"TikTok 作品 #{vid}"
    m = TIKTOK_USER_RE.search(url)
    if m:
        handle = m.group(1)
        return "tiktok_account", handle, f"TikTok @{handle}"
    if SEC_UID_BARE_RE.match(url):
        return "douyin_account", url, f"抖音主页 ({url[:16]}...)"
    return "unknown", url, url


def enqueue_inputs(
    raw_text: str,
    mode: str = "auto",
    tab: str = "post",
    source: str = "manual",
) -> Dict[str, Any]:
    items = extract_inputs(raw_text)
    if not items:
        return {"added": 0, "skipped": 0, "tasks": []}

    proxy_url = str(load_global_settings().get("proxy_url") or "").strip()
    added = []
    skipped = []
    with STATE_LOCK:
        existing_urls = {t["url"].rstrip("/").lower() for t in QUEUE_STATE["pending"]}
        if QUEUE_STATE.get("current"):
            existing_urls.add(QUEUE_STATE["current"]["url"].rstrip("/").lower())
        for raw_u in items:
            resolved = _resolve_short_url(raw_u, proxy_url=proxy_url)
            kind, target_id, label = classify_target(resolved)
            if kind == "unknown":
                skipped.append(raw_u)
                continue
            norm_key = f"{kind}:{target_id}".lower()
            cur_keys = {
                f"{t.get('kind')}:{t.get('target_id')}".lower()
                for t in QUEUE_STATE["pending"]
            }
            if QUEUE_STATE.get("current"):
                cur_keys.add(
                    f"{QUEUE_STATE['current'].get('kind')}:{QUEUE_STATE['current'].get('target_id')}".lower()
                )
            if norm_key in cur_keys or resolved.rstrip("/").lower() in existing_urls:
                skipped.append(raw_u)
                continue
            task = {
                "id": uuid.uuid4().hex[:10],
                "url": resolved,
                "orig_url": raw_u,
                "kind": kind,
                "target_id": target_id,
                "label": label,
                "mode": mode,
                "tab": tab,
                "source": source,
                "added_at": now_str(),
                "progress": 0.0,
                "note": "",
            }
            QUEUE_STATE["pending"].append(task)
            existing_urls.add(resolved.rstrip("/").lower())
            added.append(task)
        save_queue_state()

    if added:
        append_log("INFO", f"已向抖音串行队列添加 {len(added)} 项任务（来源: {source}）")
        WAKEUP_EVENT.set()
    return {"added": len(added), "skipped": len(skipped), "tasks": added}


def cancel_task(tid: str) -> Dict[str, Any]:
    with STATE_LOCK:
        for i, t in enumerate(QUEUE_STATE["pending"]):
            if t["id"] == tid:
                removed = QUEUE_STATE["pending"].pop(i)
                removed["status"] = "aborted"
                removed["finished_at"] = now_str()
                removed["note"] = "手动移出"
                QUEUE_STATE["history"].insert(0, removed)
                QUEUE_STATE["history"] = QUEUE_STATE["history"][:120]
                save_queue_state()
                append_log("INFO", f"已从队列移出: {removed['label']}")
                return {"success": True}
        if QUEUE_STATE.get("current") and QUEUE_STATE["current"]["id"] == tid:
            ACTIVE_ABORT_EVENT.set()
            append_log("WARN", f"正在中止当前任务: {QUEUE_STATE['current']['label']}")
            return {"success": True}
    return {"success": False, "error": "未找到对应任务"}


def _tls12_ctx() -> ssl.SSLContext:
    """部分字节跳动/iesdouyin 边缘节点会重置 Debian OpenSSL3 的 TLS 1.3 握手，强制 TLS 1.2 可稳定直连。"""
    ctx = ssl.create_default_context()
    ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def _fallback_douyin_single_ssr(vid: str, proxy_url: str = "") -> Optional[Dict[str, Any]]:
    """免 Cookie 兜底：通过 iesdouyin share SSR 页面提取单条无水印视频（requests HTTP/1.1 + 重试）。"""
    headers = {"User-Agent": MOBILE_UA, "Connection": "close"}
    for attempt in range(3):
        try:
            proxies = {"http": proxy_url, "https": proxy_url} if (attempt == 2 and proxy_url) else None
            resp = requests.get(
                f"https://www.iesdouyin.com/share/video/{vid}",
                headers=headers,
                proxies=proxies,
                allow_redirects=True,
                timeout=20,
            )
            resp.raise_for_status()
            m = re.search(r"window\._ROUTER_DATA\s*=\s*(.*?)</script>", resp.text, re.S | re.I)
            if not m:
                return None
            raw_str = m.group(1).strip().rstrip("; \r\n\t")
            if not raw_str.startswith("{") and "{" in raw_str:
                raw_str = raw_str[raw_str.find("{") :]
            data = json.loads(raw_str)
            loader = data.get("loaderData") or {}
            page_data = loader.get("video_(id)/page") or {}
            item_list = ((page_data.get("videoInfoRes") or {}).get("item_list")) or []
            if not item_list:
                return None
            item = item_list[0]
            uri = ((item.get("video") or {}).get("play_addr") or {}).get("uri")
            if not uri:
                return None
            nickname = ((item.get("author") or {}).get("nickname")) or "未知作者"
            sec_uid = ((item.get("author") or {}).get("sec_uid")) or ""
            desc = item.get("desc") or ""
            ct = item.get("create_time")
            ct_str = (
                datetime.fromtimestamp(int(ct)).strftime("%Y%m%d_%H%M%S")
                if ct
                else datetime.now().strftime("%Y%m%d_%H%M%S")
            )
            return {
                "id": str(item.get("aweme_id") or vid),
                "type": "视频",
                "desc": desc,
                "create_time": ct_str,
                "nickname": nickname,
                "sec_uid": sec_uid,
                "downloads": f"http://www.iesdouyin.com/aweme/v1/play/?video_id={uri}&ratio=1080p&line=0",
            }
        except Exception as e:
            if attempt < 2:
                time.sleep(0.8 * (attempt + 1))
                continue
            append_log("WARN", f"免 Cookie 兜底解析作品 {vid} 失败: {e}")
            return None


def _normalize_downloads_field(downloads: Any) -> List[str]:
    if not downloads:
        return []
    if isinstance(downloads, str):
        return [downloads] if downloads.startswith("http") else []
    if isinstance(downloads, list):
        urls: List[str] = []
        for x in downloads:
            if isinstance(x, str) and x.startswith("http"):
                urls.append(x)
            elif isinstance(x, list):
                for sub in x:
                    if isinstance(sub, str) and sub.startswith("http"):
                        urls.append(sub)
                        break
        return urls
    return []


def _format_create_date(ct_raw: Any) -> str:
    return format_date_ymd(str(ct_raw or ""))


def _guess_ext(url: str, work_type: str, content_type: str = "") -> str:
    ct = content_type.lower()
    if "mp4" in ct or "video" in ct:
        return ".mp4"
    if "jpeg" in ct or "jpg" in ct:
        return ".jpg"
    if "png" in ct:
        return ".png"
    if "webp" in ct:
        return ".webp"
    if work_type == "图集":
        return ".jpg"
    return ".mp4"


def _download_file(
    url: str,
    dest_no_ext: Path,
    work_type: str,
    referer: str,
    proxy_url: str = "",
) -> Path:
    ua = MOBILE_UA if "iesdouyin.com" in url else DESKTOP_UA
    kwargs: Dict[str, Any] = {
        "headers": {"User-Agent": ua, "Referer": referer},
        "follow_redirects": True,
        "timeout": 60,
    }
    if proxy_url:
        kwargs["proxy"] = proxy_url

    dest_no_ext.parent.mkdir(parents=True, exist_ok=True)
    last_err: Optional[Exception] = None
    for attempt in range(3):
        verify_arg: Any = _tls12_ctx() if ("iesdouyin.com" in url or attempt >= 1) else True
        try:
            with httpx.Client(verify=verify_arg, **kwargs) as cli:
                with cli.stream("GET", url) as resp:
                    resp.raise_for_status()
                    ext = _guess_ext(str(resp.url), work_type, resp.headers.get("content-type", ""))
                    final_path = dest_no_ext.with_suffix(ext)
                    if final_path.exists() and final_path.stat().st_size > 1024:
                        return final_path
                    tmp_path = dest_no_ext.with_suffix(ext + ".part")
                    with open(tmp_path, "wb") as f:
                        for chunk in resp.iter_bytes(chunk_size=131072):
                            if ACTIVE_ABORT_EVENT.is_set():
                                raise InterruptedError("任务已手动中止")
                            if chunk:
                                f.write(chunk)
                    os.replace(tmp_path, final_path)
                    return final_path
        except (httpx.HTTPError, OSError) as exc:
            last_err = exc
            if attempt < 2 and not ACTIVE_ABORT_EVENT.is_set():
                time.sleep(1.0 * (attempt + 1))
                continue
            raise
    assert last_err is not None
    raise last_err


def _save_work_items(
    works: List[Dict[str, Any]],
    task: Dict[str, Any],
    proxy_url: str = "",
    referer: str = "https://www.douyin.com/",
) -> Tuple[int, int, str]:
    """下载作品列表，返回 (新下载数量, 已存在跳过数量, 检测到最新作者昵称)。"""
    downloaded_cnt = 0
    skipped_cnt = 0
    author_name = ""
    total = len(works)

    for idx, item in enumerate(works, start=1):
        if ACTIVE_ABORT_EVENT.is_set():
            raise InterruptedError("任务已手动中止")
        aweme_id = str(item.get("id") or "").strip()
        if not aweme_id:
            continue
        nick = sanitize_filename(str(item.get("nickname") or ""), max_len=32)
        if nick and nick != "untitled":
            author_name = nick

        if aweme_id in DOWNLOADED_IDS:
            existing_file = Path(DOWNLOADED_IDS[aweme_id])
            if existing_file.exists():
                skipped_cnt += 1
                with STATE_LOCK:
                    if QUEUE_STATE.get("current"):
                        QUEUE_STATE["current"]["progress"] = round(idx * 100.0 / max(1, total), 1)
                        QUEUE_STATE["current"]["note"] = f"{idx}/{total} (已跳过 {skipped_cnt})"
                continue

        dl_urls = _normalize_downloads_field(item.get("downloads"))
        if not dl_urls:
            continue

        work_type = str(item.get("type") or "视频")
        date_tag = _format_create_date(item.get("create_time"))
        desc_part = sanitize_filename(str(item.get("desc") or ""), max_len=45, fallback="")
        folder_name = author_name or "单条视频"
        target_dir = DOWNLOAD_DIR / folder_name
        stem_base = date_tag if (not desc_part or desc_part == aweme_id or desc_part.isdigit()) else desc_part

        saved_path: Optional[Path] = None
        if len(dl_urls) == 1:
            raw_dl = _download_file(
                dl_urls[0],
                target_dir / f".tmp_{aweme_id}",
                work_type=work_type,
                referer=referer,
                proxy_url=proxy_url,
            )
            final_dest = unique_dest_path(target_dir, stem_base, raw_dl.suffix, fallback_date=date_tag)
            raw_dl.replace(final_dest)
            saved_path = consolidate_same_title(target_dir, stem_base, track_file=final_dest) or final_dest
        else:
            album_dir = unique_dir_path(target_dir, stem_base, fallback_date=date_tag)
            for p_i, media_url in enumerate(dl_urls, start=1):
                saved_path = _download_file(
                    media_url,
                    album_dir / f"{p_i:02d}",
                    work_type=work_type,
                    referer=referer,
                    proxy_url=proxy_url,
                )

        if saved_path:
            DOWNLOADED_IDS[aweme_id] = str(saved_path)
            save_downloaded_ids()
            downloaded_cnt += 1
            if saved_path.suffix.lower() in {".mp4", ".mov", ".m4v", ".webm"}:
                from app.core.media_meta import write_video_nfo
                write_video_nfo(
                    saved_path,
                    title=str(item.get("desc") or saved_path.stem),
                    creator=author_name or "抖音",
                    aired=date_tag,
                    platform="TikTok" if "tiktok" in str(task.get("url") or "").lower() else "抖音",
                    source_url=str(task.get("url") or ""),
                )

        with STATE_LOCK:
            if QUEUE_STATE.get("current"):
                QUEUE_STATE["current"]["progress"] = round(idx * 100.0 / max(1, total), 1)
                QUEUE_STATE["current"]["note"] = f"{idx}/{total} (新下 {downloaded_cnt} · 跳过 {skipped_cnt})"

        if idx < total:
            time.sleep(random.uniform(0.6, 1.5))

    return downloaded_cnt, skipped_cnt, author_name


def _execute_task(task: Dict[str, Any]) -> Tuple[bool, str]:
    kind = task["kind"]
    target_id = task["target_id"]
    mode = task.get("mode", "auto")
    tab = task.get("tab", "post")
    dy_cookie = _read_cookie(COOKIE_FILE)
    tt_cookie = _read_cookie(TT_COOKIE_FILE)
    proxy_url = str(load_global_settings().get("proxy_url") or "").strip()
    api_base = TIKTOK_DOWNLOADER_URL.rstrip("/")

    if kind == "douyin_detail":
        if mode == "auto" and target_id in DOWNLOADED_IDS and Path(DOWNLOADED_IDS[target_id]).exists():
            return True, f"完成（已存在跳过：{Path(DOWNLOADED_IDS[target_id]).name}）"
        works: List[Dict[str, Any]] = []
        if dy_cookie:
            try:
                with httpx.Client(timeout=45) as cli:
                    r = cli.post(
                        f"{api_base}/douyin/detail",
                        json={"detail_id": target_id, "cookie": dy_cookie, "source": False},
                    )
                    data = r.json().get("data")
                    if isinstance(data, dict) and data.get("id"):
                        works = [data]
            except Exception as e:
                append_log("WARN", f"后端解析单条作品 {target_id} 异常，尝试免 Cookie 兜底: {e}")
        if not works:
            ssr_item = _fallback_douyin_single_ssr(target_id, proxy_url=proxy_url)
            if ssr_item:
                works = [ssr_item]
        if not works:
            return False, "未能解析作品（若为私密或图文作品请先配置抖音 Cookie）"
        dl_n, sk_n, author = _save_work_items(works, task)
        return True, f"完成（{author or '抖音'}：新下 {dl_n}，已存在跳过 {sk_n}）"

    if kind == "douyin_account":
        if not dy_cookie:
            return False, "抓账号全部作品需先配置抖音网页版 Cookie"
        earliest = ""
        with STATE_LOCK:
            creator_rec = QUEUE_STATE["initialized_creators"].get(target_id)
        if mode == "auto" and creator_rec and creator_rec.get("last_sync_ts"):
            # 留 3 天安全重叠窗口，配合 aweme_id 精确去重防止漏作品
            dt_from = datetime.fromtimestamp(float(creator_rec["last_sync_ts"])) - timedelta(days=3)
            earliest = dt_from.strftime("%Y/%m/%d")
            append_log("INFO", f"博主 {target_id} 已建档，启用增量扫描 (earliest={earliest})")

        payload: Dict[str, Any] = {
            "sec_user_id": target_id,
            "cookie": dy_cookie,
            "tab": tab,
            "source": False,
        }
        if earliest:
            payload["earliest"] = earliest

        with httpx.Client(timeout=300) as cli:
            r = cli.post(f"{api_base}/douyin/account", json=payload)
            r.raise_for_status()
            res_json = r.json()
        works = res_json.get("data") or []
        if not isinstance(works, list) or not works:
            msg = str(res_json.get("message") or "未获取到作品列表，请检查 Cookie 是否有效")
            return False, msg

        dl_n, sk_n, author = _save_work_items(works, task)
        with STATE_LOCK:
            QUEUE_STATE["initialized_creators"][target_id] = {
                "sec_user_id": target_id,
                "label": author or task["label"],
                "last_sync_ts": time.time(),
                "last_sync_at": now_str(),
                "total_seen": len(works),
            }
            for sub in SUBS_STATE["items"]:
                if sub.get("sec_user_id") == target_id:
                    sub["last_checked_at"] = now_str()
                    sub["last_count"] = len(works)
                    if author:
                        sub["label"] = author
            save_queue_state()
            save_subs_state()
        return True, f"{author or target_id}: 扫到 {len(works)} 个（新下 {dl_n}，跳过 {sk_n}）"

    if kind == "douyin_mix":
        if not dy_cookie:
            return False, "抓取合集全部作品需先配置抖音网页版 Cookie"
        with httpx.Client(timeout=300) as cli:
            r = cli.post(
                f"{api_base}/douyin/mix",
                json={"mix_id": target_id, "cookie": dy_cookie, "source": False},
            )
            r.raise_for_status()
            res_json = r.json()
        works = res_json.get("data") or []
        if not isinstance(works, list) or not works:
            return False, str(res_json.get("message") or "合集获取失败")
        dl_n, sk_n, author = _save_work_items(works, task)
        return True, f"合集完成（新下 {dl_n}，跳过 {sk_n}）"

    if kind == "tiktok_detail":
        with httpx.Client(timeout=60) as cli:
            r = cli.post(
                f"{api_base}/tiktok/detail",
                json={"detail_id": target_id, "cookie": tt_cookie, "proxy": proxy_url, "source": False},
            )
            data = r.json().get("data")
        if not isinstance(data, dict) or not data.get("id"):
            return False, "TikTok 单条作品解析失败，请检查代理或 TikTok Cookie"
        dl_n, sk_n, author = _save_work_items(
            [data], task, proxy_url=proxy_url, referer="https://www.tiktok.com/"
        )
        return True, f"TikTok 完成（新下 {dl_n}，跳过 {sk_n}）"

    if kind == "tiktok_account":
        return False, "TikTok 主页批量请传入包含 secUid 的链接或先用通用测试页（yt-dlp）"

    return False, f"不支持的类型: {kind}"


def trigger_subscriptions_sync(reason: str = "定时追更") -> int:
    with STATE_LOCK:
        enabled = [s for s in SUBS_STATE["items"] if s.get("enabled", True)]
        urls = [s["url"] for s in enabled]
        SUBS_STATE["last_sync_at"] = now_str()
        SUBS_STATE["next_sync_at"] = time.time() + random.uniform(SYNC_MIN_SEC, SYNC_MAX_SEC)
        save_subs_state()
    if not urls:
        return 0
    from app.core.cookiecloud import auto_sync_target
    ok_cc, msg_cc = auto_sync_target("douyin")
    if ok_cc or "失败" in msg_cc:
        append_log("INFO" if ok_cc else "WARN", f"{reason} CookieCloud 预同步: {msg_cc}")
    append_log("INFO", f"{reason}：将 {len(urls)} 个抖音关注博主加入追更队列")
    res = enqueue_inputs("\n".join(urls), mode="auto", tab="post", source=reason)
    return int(res.get("added") or 0)


def _worker_loop() -> None:
    append_log("INFO", "抖音 / TikTok 串行下载队列线程已启动")
    while True:
        task: Optional[Dict[str, Any]] = None
        with STATE_LOCK:
            if QUEUE_STATE["pending"]:
                task = QUEUE_STATE["pending"].pop(0)
                task["status"] = "downloading"
                task["started_at"] = now_str()
                QUEUE_STATE["current"] = task
                save_queue_state()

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

        ACTIVE_ABORT_EVENT.clear()
        append_log("INFO", f"开始处理任务: {task['label']} ({task['url']})")
        try:
            ok, msg = _execute_task(task)
            status = "done" if ok else "failed"
        except InterruptedError as exc:
            status = "aborted"
            msg = str(exc)
        except Exception as exc:
            status = "failed"
            msg = str(exc)

        with STATE_LOCK:
            finished = QUEUE_STATE.pop("current", None) or task
            QUEUE_STATE["current"] = None
            finished["status"] = status
            finished["note"] = msg
            finished["finished_at"] = now_str()
            finished["progress"] = 100.0 if status == "done" else finished.get("progress", 0.0)
            QUEUE_STATE["history"].insert(0, finished)
            QUEUE_STATE["history"] = QUEUE_STATE["history"][:120]
            save_queue_state()

        append_log("INFO" if status == "done" else "ERROR", f"任务结束 [{status}]: {finished['label']} | {msg}")
        with STATE_LOCK:
            has_more = bool(QUEUE_STATE["pending"])
        if has_more:
            time.sleep(random.uniform(BETWEEN_JOBS_MIN_SEC, BETWEEN_JOBS_MAX_SEC))


def get_storage_stats() -> Dict[str, Any]:
    if not DOWNLOAD_DIR.exists():
        return {"file_count": 0, "total_bytes": 0, "size_text": "0 MB"}
    cnt = 0
    total = 0
    for p in DOWNLOAD_DIR.rglob("*"):
        if p.is_file() and not p.name.endswith(".part"):
            cnt += 1
            total += p.stat().st_size
    if total >= 1024**3:
        txt = f"{total / (1024**3):.2f} GB"
    else:
        txt = f"{total / (1024**2):.1f} MB"
    return {"file_count": cnt, "total_bytes": total, "size_text": txt}


def start_engine() -> None:
    global _STARTED
    if _STARTED:
        return
    _STARTED = True
    _load_all_state()
    # 启动后尝试把本地已存 Cookie 同步一次到伴生容器
    dy_c = _read_cookie(COOKIE_FILE)
    tt_c = _read_cookie(TT_COOKIE_FILE)
    if dy_c or tt_c:
        threading.Thread(
            target=_sync_cookie_to_backend,
            kwargs={"dy_cookie": dy_c or None, "tt_cookie": tt_c or None},
            daemon=True,
        ).start()
    threading.Thread(target=_worker_loop, daemon=True).start()
