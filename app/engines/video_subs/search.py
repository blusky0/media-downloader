"""B站 / YouTube 搜索与轻量封面中转模块。"""
from __future__ import annotations

import html
import json
import re
import subprocess
import threading
import time
from collections import OrderedDict
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlencode, urlparse

import httpx

from app.core.config import load_global_settings
from app.core.cookiecloud import is_cookie_file_usable
from . import service as svc

# 搜索内存缓存（30s TTL，防连点触发风控）
_SEARCH_CACHE_LOCK = threading.Lock()
_SEARCH_CACHE: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
_SEARCH_CACHE_TTL = 30.0
_SEARCH_CACHE_MAX = 100

# 封面中转内存缓存（10min TTL，单张 <= 2MB，最多 120 张）
_COVER_CACHE_LOCK = threading.Lock()
_COVER_CACHE: OrderedDict[str, tuple[float, str, bytes]] = OrderedDict()
_COVER_CACHE_TTL = 600.0
_COVER_CACHE_MAX = 120
_COVER_MAX_BYTES = 2 * 1024 * 1024

# 仅允许白名单图片域名，防止 SSRF
_BILI_IMG_SUFFIXES = ("hdslb.com", "biliimg.com", "bilibili.com")
_YT_IMG_SUFFIXES = ("ytimg.com", "ggpht.com", "googleusercontent.com", "youtube.com")

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


def _strip_tags(text: Any) -> str:
    s = _HTML_TAG_RE.sub("", str(text or ""))
    return html.unescape(s).strip()


def _normalize_img_url(url: str) -> str:
    u = str(url or "").strip()
    if not u:
        return ""
    if u.startswith("//"):
        return "https:" + u
    if u.startswith("http://"):
        return "https://" + u[7:]
    return u


def _make_cover_proxy_url(raw_url: str) -> str:
    u = _normalize_img_url(raw_url)
    if not u:
        return ""
    return f"/api/engines/video_subs/cover?url={quote(u, safe='')}"


def _classify_cover_host(url: str) -> str:
    """返回 'bili' / 'yt' / ''（不在白名单中）。"""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return ""
    host = (parsed.hostname or "").lower()
    if not host:
        return ""
    if any(host == suf or host.endswith("." + suf) for suf in _BILI_IMG_SUFFIXES):
        return "bili"
    if any(host == suf or host.endswith("." + suf) for suf in _YT_IMG_SUFFIXES):
        return "yt"
    return ""


def _fmt_duration_sec(sec: Any) -> str:
    try:
        total = int(float(sec))
    except (TypeError, ValueError):
        return ""
    if total <= 0:
        return ""
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def _fmt_count(val: Any) -> str:
    try:
        n = int(val)
    except (TypeError, ValueError):
        return ""
    if n < 0:
        return ""
    if n >= 100_000_000:
        return f"{n / 100_000_000:.1f}亿"
    if n >= 10_000:
        return f"{n / 10_000:.1f}万"
    return str(n)


def _fmt_timestamp(ts: Any) -> str:
    try:
        t = int(ts)
    except (TypeError, ValueError):
        return ""
    if t <= 0:
        return ""
    try:
        return datetime.fromtimestamp(t).strftime("%Y-%m-%d")
    except (OSError, ValueError):
        return ""


def _fmt_upload_date(raw: Any) -> str:
    s = str(raw or "").strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return s


def _load_bili_cookie_header() -> str:
    """从 Netscape 格式 Cookie 文件读取 B站请求头 Cookie 字符串。"""
    if not is_cookie_file_usable("bilibili") or not svc.BILI_COOKIE_FILE.exists():
        return ""
    pairs: list[str] = []
    try:
        for line in svc.BILI_COOKIE_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            parts = s.split("\t")
            if len(parts) >= 7 and "bilibili" in parts[0].lower():
                pairs.append(f"{parts[5]}={parts[6]}")
    except Exception:
        return ""
    return "; ".join(pairs)


def _search_bilibili(
    query: str,
    kind: str = "video",
    sort: str = "default",
    page: int = 1,
    limit: int = 12,
) -> dict[str, Any]:
    """直调 B站公开搜索 API（直连，支持视频与 UP 主搜索）。"""
    search_type = "bili_user" if kind == "channel" else "video"
    order_map = {
        "default": "totalrank" if search_type == "video" else "0",
        "date": "pubdate" if search_type == "video" else "0",
        "views": "click" if search_type == "video" else "fans",
    }
    params: dict[str, Any] = {
        "search_type": search_type,
        "keyword": query,
        "page": max(1, page),
        "page_size": max(1, min(limit, 30)),
        "order": order_map.get(sort, order_map["default"]),
    }
    if search_type == "bili_user" and sort == "views":
        params["order"] = "fans"

    headers = {
        "User-Agent": _DESKTOP_UA,
        "Referer": "https://search.bilibili.com/",
        "Accept": "application/json, text/plain, */*",
    }
    cookie_hdr = _load_bili_cookie_header()
    if cookie_hdr:
        headers["Cookie"] = cookie_hdr

    url = f"https://api.bilibili.com/x/web-interface/search/type?{urlencode(params)}"
    try:
        with httpx.Client(timeout=10.0, follow_redirects=True, trust_env=False) as client:
            if not cookie_hdr:
                # 预热匿名 buvid3，降低 -412 概率
                try:
                    client.get("https://www.bilibili.com/", headers={"User-Agent": _DESKTOP_UA}, timeout=5.0)
                except Exception:
                    pass
            resp = client.get(url, headers=headers)
            if resp.status_code != 200:
                return {"items": [], "has_more": False, "error": f"B站接口返回 HTTP {resp.status_code}"}
            payload = resp.json()
    except Exception as exc:
        return {"items": [], "has_more": False, "error": f"B站搜索失败: {exc}"}

    code = int(payload.get("code", -1))
    if code != 0:
        msg = str(payload.get("message") or f"code={code}")
        return {"items": [], "has_more": False, "error": f"B站搜索受限: {msg}"}

    data = payload.get("data") or {}
    raw_list = data.get("result") or []
    num_pages = int(data.get("numPages") or 1)
    items: list[dict[str, Any]] = []

    if search_type == "bili_user":
        for row in raw_list[:limit]:
            mid = str(row.get("mid") or "").strip()
            if not mid:
                continue
            uname = _strip_tags(row.get("uname") or f"UP主 #{mid}")
            fans = _fmt_count(row.get("fans"))
            videos = int(row.get("videos") or 0)
            items.append({
                "platform": "bilibili",
                "kind": "channel",
                "id": f"bili_up_{mid}",
                "title": uname,
                "url": f"https://space.bilibili.com/{mid}/upload/video",
                "cover": _make_cover_proxy_url(row.get("upic") or ""),
                "author": _strip_tags(row.get("usign") or "")[:60],
                "duration": "",
                "views": f"{fans}粉丝" if fans else "",
                "meta_extra": f"{videos}投稿" if videos > 0 else "",
                "published_at": "",
                "is_collection": False,
            })
    else:
        for row in raw_list[:limit]:
            bvid = str(row.get("bvid") or "").strip()
            if not bvid:
                continue
            title = _strip_tags(row.get("title") or bvid)
            dur = str(row.get("duration") or "").strip()
            play_txt = _fmt_count(row.get("play"))
            items.append({
                "platform": "bilibili",
                "kind": "video",
                "id": bvid,
                "title": title,
                "url": f"https://www.bilibili.com/video/{bvid}",
                "cover": _make_cover_proxy_url(row.get("pic") or ""),
                "author": _strip_tags(row.get("author") or ""),
                "duration": dur,
                "views": f"{play_txt}播放" if play_txt else "",
                "meta_extra": "",
                "published_at": _fmt_timestamp(row.get("pubdate")),
                "is_collection": False,
            })

    return {"items": items, "has_more": page < num_pages, "error": ""}


def _pick_yt_thumbnail(entry: dict[str, Any]) -> str:
    thumb = str(entry.get("thumbnail") or "").strip()
    if thumb:
        return thumb
    thumbs = entry.get("thumbnails")
    if isinstance(thumbs, list) and thumbs:
        for t in reversed(thumbs):
            u = str((t or {}).get("url") or "").strip()
            if u:
                return u
    return ""


def _search_youtube(
    query: str,
    kind: str = "video",
    sort: str = "default",
    page: int = 1,
    limit: int = 12,
) -> dict[str, Any]:
    """使用 yt-dlp --flat-playlist 轻量搜索 YouTube 视频或频道。"""
    settings = load_global_settings(include_secrets=True)
    proxy_url = str(settings.get("proxy_url") or "").strip()

    safe_page = max(1, page)
    safe_limit = max(1, min(limit, 24))
    start_idx = (safe_page - 1) * safe_limit
    fetch_n = min(safe_page * safe_limit + 1, 60)

    if kind == "channel":
        target = f"https://www.youtube.com/results?search_query={quote(query)}&sp=EgIQAg%3D%3D"
    elif sort == "date":
        target = f"https://www.youtube.com/results?search_query={quote(query)}&sp=CAI%3D"
    elif sort == "views":
        target = f"https://www.youtube.com/results?search_query={quote(query)}&sp=CAM%3D"
    else:
        target = f"ytsearch{fetch_n}:{query}"

    cmd = [
        "yt-dlp",
        "--flat-playlist",
        "--dump-single-json",
        "--no-warnings",
        "--socket-timeout",
        "10",
    ]
    if not target.startswith("ytsearch"):
        cmd.extend(["--playlist-end", str(fetch_n)])
    if proxy_url:
        cmd.extend(["--proxy", proxy_url])
    cmd.append(target)

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=25,
        )
    except subprocess.TimeoutExpired:
        return {"items": [], "has_more": False, "error": "YouTube 搜索超时（请检查代理）"}
    except Exception as exc:
        return {"items": [], "has_more": False, "error": f"YouTube 搜索异常: {exc}"}

    if proc.returncode != 0 and not proc.stdout.strip():
        err_tail = (proc.stderr or "").strip().splitlines()
        msg = err_tail[-1][:120] if err_tail else f"退出码 {proc.returncode}"
        return {"items": [], "has_more": False, "error": f"YouTube 搜索失败: {msg}"}

    try:
        data = json.loads(proc.stdout)
    except Exception:
        return {"items": [], "has_more": False, "error": "YouTube 搜索结果解析失败"}

    entries = data.get("entries") or []
    sliced = entries[start_idx : start_idx + safe_limit]
    has_more = len(entries) > start_idx + safe_limit and (start_idx + safe_limit) < 60
    items: list[dict[str, Any]] = []

    for ent in sliced:
        if not isinstance(ent, dict):
            continue
        eid = str(ent.get("id") or "").strip()
        raw_url = str(ent.get("url") or ent.get("webpage_url") or "").strip()
        if not raw_url and eid:
            if kind == "channel":
                raw_url = f"https://www.youtube.com/channel/{eid}"
            else:
                raw_url = f"https://www.youtube.com/watch?v={eid}"
        if raw_url and raw_url.startswith("/"):
            raw_url = "https://www.youtube.com" + raw_url
        if not raw_url:
            continue

        title = _strip_tags(ent.get("title") or ent.get("channel") or eid or raw_url)
        thumb = _pick_yt_thumbnail(ent)
        if kind == "channel":
            subs_cnt = _fmt_count(ent.get("channel_follower_count"))
            items.append({
                "platform": "youtube",
                "kind": "channel",
                "id": f"yt_ch_{eid or raw_url[-12:]}",
                "title": title,
                "url": raw_url,
                "cover": _make_cover_proxy_url(thumb),
                "author": _strip_tags(ent.get("description") or "")[:60],
                "duration": "",
                "views": f"{subs_cnt}订阅" if subs_cnt else "",
                "meta_extra": "",
                "published_at": "",
                "is_collection": False,
            })
        else:
            v_txt = _fmt_count(ent.get("view_count"))
            items.append({
                "platform": "youtube",
                "kind": "video",
                "id": eid or raw_url[-12:],
                "title": title,
                "url": raw_url,
                "cover": _make_cover_proxy_url(thumb),
                "author": _strip_tags(ent.get("channel") or ent.get("uploader") or ""),
                "duration": _fmt_duration_sec(ent.get("duration")),
                "views": f"{v_txt}观看" if v_txt else "",
                "meta_extra": "",
                "published_at": _fmt_upload_date(ent.get("upload_date")),
                "is_collection": "list=" in raw_url,
            })

    return {"items": items, "has_more": has_more, "error": ""}


def _canonical_media_key(raw_url: str) -> str:
    """生成媒体唯一规范键：YouTube 保留视频 ID，防止 /watch?v=xxx 被截断成 /watch 造成全部误判已下载。"""
    u = str(raw_url or "").strip()
    if not u:
        return ""
    try:
        sp = urlsplit(u)
        host = (sp.netloc or "").lower().removeprefix("www.").removeprefix("m.")
        path = (sp.path or "").rstrip("/")
        qs = parse_qs(sp.query or "")
        if "youtu.be" in host:
            vid = path.lstrip("/").split("/")[0]
            if vid:
                return f"yt:{vid}"
        if "youtube.com" in host:
            if path == "/watch":
                vid = (qs.get("v") or [""])[0].strip()
                if vid:
                    return f"yt:{vid}"
                lid = (qs.get("list") or [""])[0].strip()
                if lid:
                    return f"ytlist:{lid}"
            for prefix in ("/shorts/", "/live/", "/embed/"):
                if path.startswith(prefix):
                    vid = path[len(prefix):].split("/")[0]
                    if vid:
                        return f"yt:{vid}"
            if path == "/playlist":
                lid = (qs.get("list") or [""])[0].strip()
                if lid:
                    return f"ytlist:{lid}"
        if "bilibili.com" in host or "b23.tv" in host:
            return f"bili:{path}"
        return f"{host}{path}"
    except Exception:
        return u


def _annotate_existing_states(items: list[dict[str, Any]]) -> None:
    """为搜索结果标记已入队/已订阅状态，方便前端防重复点击。"""
    with svc.STATE_LOCK:
        active_keys = {_canonical_media_key(str(t.get("url") or "")) for t in svc.QUEUE_STATE.get("pending") or []}
        if svc.QUEUE_STATE.get("current"):
            active_keys.add(_canonical_media_key(str(svc.QUEUE_STATE["current"].get("url") or "")))
        active_keys.discard("")
        done_keys = {
            _canonical_media_key(str(h.get("url") or ""))
            for h in (svc.QUEUE_STATE.get("history") or [])
            if h.get("status") == "done"
        }
        done_keys.discard("")
        sub_urls = {str(s.get("url") or "").rstrip("/") for s in (svc.SUBS_STATE.get("items") or [])}

    for it in items:
        raw_u = str(it.get("url") or "")
        key = _canonical_media_key(raw_u)
        if it.get("kind") == "channel":
            it["is_subscribed"] = raw_u.rstrip("/") in sub_urls
            it["queue_status"] = ""
        else:
            it["is_subscribed"] = False
            if key and key in active_keys:
                it["queue_status"] = "queued"
            elif key and key in done_keys:
                it["queue_status"] = "done"
            else:
                it["queue_status"] = ""


def search_media(
    query: str,
    platform: str = "all",
    kind: str = "video",
    sort: str = "default",
    page: int = 1,
    limit: int = 12,
) -> dict[str, Any]:
    """统一搜索入口：支持双平台并发拉取 + 30 秒缓存。"""
    q = (query or "").strip()
    if not q:
        return {"query": "", "items": [], "counts": {"all": 0, "bilibili": 0, "youtube": 0}, "has_more": False, "errors": {}}

    plat = platform if platform in ("all", "bilibili", "youtube") else "all"
    k = "channel" if kind == "channel" else "video"
    s = sort if sort in ("default", "date", "views") else "default"
    pg = max(1, int(page or 1))
    lim = max(1, min(int(limit or 12), 24))

    cache_key = f"{plat}|{k}|{s}|{pg}|{lim}|{q.lower()}"
    now = time.time()
    with _SEARCH_CACHE_LOCK:
        cached = _SEARCH_CACHE.get(cache_key)
        if cached and (now - cached[0]) < _SEARCH_CACHE_TTL:
            _SEARCH_CACHE.move_to_end(cache_key)
            res = dict(cached[1])
            items_copy = [dict(x) for x in res["items"]]
            _annotate_existing_states(items_copy)
            res["items"] = items_copy
            res["cached"] = True
            return res

    bili_res: dict[str, Any] = {"items": [], "has_more": False, "error": ""}
    yt_res: dict[str, Any] = {"items": [], "has_more": False, "error": ""}
    threads: list[threading.Thread] = []

    if plat in ("all", "bilibili"):
        def _run_bili() -> None:
            nonlocal bili_res
            bili_res = _search_bilibili(q, kind=k, sort=s, page=pg, limit=lim)
        t = threading.Thread(target=_run_bili, daemon=True)
        threads.append(t)
        t.start()

    if plat in ("all", "youtube"):
        def _run_yt() -> None:
            nonlocal yt_res
            yt_res = _search_youtube(q, kind=k, sort=s, page=pg, limit=lim)
        t = threading.Thread(target=_run_yt, daemon=True)
        threads.append(t)
        t.start()

    for t in threads:
        t.join(timeout=28.0)

    # 双平台混排：交错放入，避免单平台占满前排
    b_items = bili_res["items"]
    y_items = yt_res["items"]
    merged: list[dict[str, Any]] = []
    max_len = max(len(b_items), len(y_items))
    for i in range(max_len):
        if i < len(b_items):
            merged.append(b_items[i])
        if i < len(y_items):
            merged.append(y_items[i])

    errors: dict[str, str] = {}
    if bili_res.get("error"):
        errors["bilibili"] = str(bili_res["error"])
    if yt_res.get("error"):
        errors["youtube"] = str(yt_res["error"])

    result = {
        "query": q,
        "platform": plat,
        "kind": k,
        "sort": s,
        "page": pg,
        "limit": lim,
        "items": merged,
        "counts": {"all": len(merged), "bilibili": len(b_items), "youtube": len(y_items)},
        "has_more": bool(bili_res.get("has_more") or yt_res.get("has_more")),
        "errors": errors,
        "cached": False,
    }

    if merged:
        with _SEARCH_CACHE_LOCK:
            _SEARCH_CACHE[cache_key] = (now, result)
            _SEARCH_CACHE.move_to_end(cache_key)
            while len(_SEARCH_CACHE) > _SEARCH_CACHE_MAX:
                _SEARCH_CACHE.popitem(last=False)

    items_out = [dict(x) for x in merged]
    _annotate_existing_states(items_out)
    result["items"] = items_out
    return result


def fetch_cover_bytes(raw_url: str) -> tuple[bytes, str]:
    """轻量封面中转：白名单校验 + 10 分钟内存缓存 + 自动代理/防盗链头。"""
    url = _normalize_img_url(raw_url)
    host_kind = _classify_cover_host(url)
    if not host_kind:
        raise ValueError("封面域名不在允许的白名单中")

    now = time.time()
    with _COVER_CACHE_LOCK:
        cached = _COVER_CACHE.get(url)
        if cached and (now - cached[0]) < _COVER_CACHE_TTL:
            _COVER_CACHE.move_to_end(url)
            return cached[2], cached[1]

    headers = {"User-Agent": _DESKTOP_UA}
    proxy_url: str | None = None
    if host_kind == "bili":
        headers["Referer"] = "https://www.bilibili.com/"
    else:
        settings = load_global_settings(include_secrets=True)
        p = str(settings.get("proxy_url") or "").strip()
        if p:
            proxy_url = p

    with httpx.Client(
        timeout=10.0,
        follow_redirects=True,
        proxy=proxy_url,
        trust_env=False,
    ) as client:
        resp = client.get(url, headers=headers)
        if resp.status_code != 200:
            raise RuntimeError(f"上游封面返回 HTTP {resp.status_code}")
        ctype = (resp.headers.get("content-type") or "image/jpeg").split(";", 1)[0].strip().lower()
        if not ctype.startswith("image/"):
            raise ValueError("上游返回的不是图片资源")
        data = resp.content
        if len(data) > _COVER_MAX_BYTES:
            raise ValueError("封面图片超过 2MB 限制")

    with _COVER_CACHE_LOCK:
        _COVER_CACHE[url] = (now, ctype, data)
        _COVER_CACHE.move_to_end(url)
        while len(_COVER_CACHE) > _COVER_CACHE_MAX:
            _COVER_CACHE.popitem(last=False)

    return data, ctype
