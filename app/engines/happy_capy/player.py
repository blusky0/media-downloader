"""Happy Capy 在线选集解析与轻量流式透传模块（支持 Range 与 HLS m3u8 重写）。"""
from __future__ import annotations

import base64
import html as _html
import ipaddress
import json
import re
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin, urlparse

import httpx
from fastapi import HTTPException
from fastapi.responses import Response, StreamingResponse

from app.core.config import HC_CONFIG_DIR, load_global_settings
from .client import HappyCapyClient
from .config import load_settings
from .db import get_downloaded_record, get_provider_proxy
from .extras import HUANGGUO_ID, huangguo_get_episode_count

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

# 选集列表短时缓存（2 min）
_EP_CACHE_LOCK = threading.Lock()
_EP_CACHE: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
_EP_CACHE_TTL = 600.0
_EP_CACHE_MAX = 80

_PLAY_CACHE_LOCK = threading.Lock()
_PLAY_CACHE: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
_PLAY_CACHE_TTL = 300.0
_PLAY_CACHE_MAX = 160

# 播放流 token 映射表（彻底防 SSRF 并避免超长/暴露上游 Headers）
_TOKEN_LOCK = threading.Lock()
_TOKEN_MAP: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
_TOKEN_TTL = 24 * 3600.0
_TOKEN_MAX = 15000
_TOKEN_FILE = HC_CONFIG_DIR / "stream_tokens.json"
_TOKEN_LAST_SAVE = 0.0
_TOKEN_LOADED = False


def _load_tokens_once() -> None:
    global _TOKEN_LOADED
    if _TOKEN_LOADED:
        return
    _TOKEN_LOADED = True
    try:
        if _TOKEN_FILE.exists():
            raw = json.loads(_TOKEN_FILE.read_text(encoding="utf-8"))
            now = time.time()
            for tok, item in (raw or {}).items():
                if isinstance(item, list) and len(item) == 2 and (now - float(item[0])) <= _TOKEN_TTL:
                    _TOKEN_MAP[str(tok)] = (float(item[0]), dict(item[1]))
    except Exception:
        pass


def _save_tokens_throttled(force: bool = False) -> None:
    global _TOKEN_LAST_SAVE
    now = time.time()
    if not force and (now - _TOKEN_LAST_SAVE) < 5.0:
        return
    _TOKEN_LAST_SAVE = now
    try:
        HC_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        # 仅持久化最近 1500 条有效 token，防止文件过大
        items = list(_TOKEN_MAP.items())[-1500:]
        tmp = _TOKEN_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(dict(items), ensure_ascii=False), encoding="utf-8")
        tmp.replace(_TOKEN_FILE)
    except Exception:
        pass

_URI_ATTR_RE = re.compile(r'URI="([^"]+)"')
_VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".ts"}
_EP_NUM_RE = re.compile(r"(?:EP?|第)\s*(\d{1,4})\s*(?:集|话|期)?", re.IGNORECASE)
_MAIN_TITLE_KEYS = {"正片", "超清正片", "高清正片", "完整版", "高清", "超清", "播放", "hd", "full", "第1集"}
_REAL_EP_RE = re.compile(r"^(?:第\s*\d+\s*[集话期部]|ep?\s*\d+\b|p\s*\d+\b|part\s*\d+|上集|中集|下集|预告|花絮|番外)", re.IGNORECASE)
# 跨影片推荐列表几乎 100% 相同的静态池组件（实测重复率 >= 90%，只保留第 1 集正片）
_STATIC_FAKE_REC_PROVIDERS = {"ikanx", "xingkongyy"}


def _ep_label(ep: dict[str, Any]) -> str:
    """优先取 episode_title，避免部分组件将 title 统一填为剧名时误判长剧正片为推荐视频。"""
    return str(ep.get("episode_title") or ep.get("title") or "").strip()


def _mark_rec_episodes(episodes: list[dict[str, Any]], provider_id: str = "") -> list[dict[str, Any]]:
    """智能识别「ep1=正片 + 后续为推荐视频」场景；静态重复池仅保留正片，真实推荐标短名称。"""
    if len(episodes) < 2:
        return episodes
    t0 = _ep_label(episodes[0]).lower()
    is_main_key = (t0 in _MAIN_TITLE_KEYS) or t0.startswith("▶ 当前播放") or t0.startswith("当前播放")
    rest = episodes[1:]
    rec_like = sum(
        1 for ep in rest
        if len(_ep_label(ep)) >= 8 and not _REAL_EP_RE.match(_ep_label(ep))
    )
    if not is_main_key and rec_like < max(1, int(len(rest) * 0.8)):
        return episodes
    if rec_like < max(1, int(len(rest) * 0.6)):
        return episodes
    if provider_id in _STATIC_FAKE_REC_PROVIDERS:
        episodes[0]["is_rec"] = False
        episodes[0]["short_label"] = "正片"
        return [episodes[0]]
    episodes[0]["is_rec"] = False
    episodes[0]["short_label"] = "正片"
    main_t = _ep_label(episodes[0])
    out = [episodes[0]]
    seen_rec = {main_t} if main_t else set()
    for ep in rest:
        rt = _ep_label(ep)
        if rt and rt in seen_rec:
            continue
        if rt:
            seen_rec.add(rt)
        short = rt[:10] + "…" if len(rt) > 10 else rt
        ep["is_rec"] = True
        ep["short_label"] = short
        out.append(ep)
    return out


def _find_local_ep_map(provider_id: str, item_id: str) -> dict[int, Path]:
    """扫描已下载记录对应的本地视频文件，返回 {集号: 文件路径}。"""
    try:
        rec = get_downloaded_record(provider_id, item_id)
    except Exception:
        return {}
    if not rec:
        return {}
    raw_path = str(rec.get("file_path") or "").strip()
    if not raw_path:
        return {}
    fp = Path(raw_path)
    if not fp.exists():
        return {}
    if fp.is_file():
        return {1: fp} if fp.suffix.lower() in _VIDEO_EXTS else {}

    out: dict[int, Path] = {}
    try:
        files = sorted(
            (p for p in fp.iterdir() if p.is_file() and p.suffix.lower() in _VIDEO_EXTS),
            key=lambda x: x.name,
        )
    except OSError:
        return {}
    for p in files:
        m = _EP_NUM_RE.search(p.stem)
        if m:
            num = int(m.group(1))
            if num > 0 and num not in out:
                out[num] = p
    # 若文件名无明确集号且仅 1 个文件，映射为第 1 集
    if not out and len(files) == 1:
        out[1] = files[0]
    return out


def _make_local_stream_url(fp: Path) -> str:
    return f"/api/media/stream?abs_path={quote(str(fp), safe='')}"


def _register_token(url: str, headers: dict[str, str], use_proxy: bool, fallback_url: str = "") -> str:
    now = time.time()
    tok = uuid.uuid4().hex
    entry = {"url": url, "headers": dict(headers or {}), "use_proxy": bool(use_proxy), "fallback_url": str(fallback_url or "")}
    with _TOKEN_LOCK:
        _load_tokens_once()
        _TOKEN_MAP[tok] = (now, entry)
        _TOKEN_MAP.move_to_end(tok)
        while len(_TOKEN_MAP) > _TOKEN_MAX:
            _TOKEN_MAP.popitem(last=False)
        _save_tokens_throttled()
    return tok


def _lookup_token(tok: str) -> dict[str, Any]:
    now = time.time()
    with _TOKEN_LOCK:
        _load_tokens_once()
        hit = _TOKEN_MAP.get(tok)
        if not hit or (now - hit[0]) > _TOKEN_TTL:
            raise HTTPException(status_code=404, detail="播放链接已过期，请重新点击该集")
        _TOKEN_MAP.move_to_end(tok)
        return hit[1]


def _get_proxy_url(use_proxy: bool) -> str | None:
    if not use_proxy:
        return None
    gs = load_global_settings(include_secrets=True)
    p = str(gs.get("proxy_url") or "").strip()
    return p or None


def _is_hls_url(url: str) -> bool:
    low = url.lower().split("?", 1)[0]
    return low.endswith(".m3u8") or ".m3u8" in url.lower()


async def list_episodes(provider_id: str, item_id: str, force: bool = False) -> dict[str, Any]:
    """拉取剧集选集清单（绝不提前预探测全部真实视频地址），并标记本地已下载集数。"""
    key = f"{provider_id}|{item_id}"
    now = time.time()
    result: dict[str, Any] | None = None
    if not force:
        with _EP_CACHE_LOCK:
            hit = _EP_CACHE.get(key)
            if hit and (now - hit[0]) < _EP_CACHE_TTL:
                _EP_CACHE.move_to_end(key)
                result = dict(hit[1])
                result["episodes"] = [dict(x) for x in result["episodes"]]

    if result is None:
        settings = load_settings()
        client = HappyCapyClient(settings["widgets_url"])
        use_proxy = get_provider_proxy(provider_id)
        proxy_url = _get_proxy_url(use_proxy)

        if provider_id == HUANGGUO_ID:
            cnt = await huangguo_get_episode_count(client.base_url, item_id, proxy_url=proxy_url)
            cnt = max(0, int(cnt or 0))
            episodes = [
                {"index": i, "episode_number": i, "title": f"第{i}集", "season_number": 1}
                for i in range(1, cnt + 1)
            ]
            result = {"provider_id": provider_id, "item_id": item_id, "title": "", "total": len(episodes), "episodes": episodes}
        else:
            raw_eps = await client.get_all_episodes(provider_id, item_id)
            title = str(raw_eps[0].get("title") or "") if raw_eps else ""
            episodes = [
                {
                    "index": idx,
                    "episode_number": int(ep.get("episode_number") or idx),
                    "title": str(ep.get("episode_title") or f"第{idx}集"),
                    "season_number": int(ep.get("season_number") or 1),
                }
                for idx, ep in enumerate(raw_eps, 1)
            ]
            result = {"provider_id": provider_id, "item_id": item_id, "title": title, "total": len(episodes), "episodes": episodes}

        result["episodes"] = _mark_rec_episodes(result["episodes"], provider_id)
        result["total"] = len(result["episodes"])

        if result["episodes"]:
            with _EP_CACHE_LOCK:
                _EP_CACHE[key] = (now, result)
                _EP_CACHE.move_to_end(key)
                while len(_EP_CACHE) > _EP_CACHE_MAX:
                    _EP_CACHE.popitem(last=False)

    # 动态附加最新本地已下载标记（不缓存在 _EP_CACHE 内，下载完成后立即生效）
    local_map = _find_local_ep_map(provider_id, item_id)
    local_cnt = 0
    out_eps: list[dict[str, Any]] = []
    for ep in result["episodes"]:
        ec = dict(ep)
        ep_num = int(ec.get("episode_number") or ec.get("index") or 1)
        is_loc = ep_num in local_map
        ec["is_local"] = is_loc
        if is_loc:
            local_cnt += 1
        out_eps.append(ec)
    return {**result, "episodes": out_eps, "local_count": local_cnt}


_HC_STREAM_TOKEN_RE = re.compile(r"/api/v1/stream/([A-Za-z0-9_-]+)\.[A-Za-z0-9_-]+/")
_FORCE_PROXY_DOMAINS = (
    "twimg.com", "twitter.com", "x.com",
    "redtube.com", "rdtcdn.com", "xvideos.com", "xv-cdn.com",
    "xhamster.com", "xhcdn.com", "eporner.com", "ixxx-xnx.click",
)


def _unwrap_hc_stream_url(url: str) -> str:
    """尝试解包 happy-capy /api/v1/stream/<b64>.<sig>/... 中包裹的真实 stream_url 并反转义 &amp;。"""
    m = _HC_STREAM_TOKEN_RE.search(url or "")
    if not m:
        return url
    b64_part = m.group(1)
    pad = "=" * ((4 - len(b64_part) % 4) % 4)
    try:
        outer = json.loads(base64.urlsafe_b64decode((b64_part + pad).encode("ascii")).decode("utf-8"))
        raw_r = outer.get("r")
        inner = json.loads(raw_r) if isinstance(raw_r, str) else (raw_r if isinstance(raw_r, dict) else {})
        real_u = _html.unescape(str(inner.get("stream_url") or "")).strip()
        if real_u.startswith(("http://", "https://")):
            return real_u
    except Exception:
        pass
    return url


def _is_private_host(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    if not host:
        return False
    if host in ("localhost", "127.0.0.1"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip.is_link_local
    except ValueError:
        return False


def _should_prefer_proxy(url: str, default_use_proxy: bool) -> bool:
    if _is_private_host(url):
        return False
    host = (urlparse(url).hostname or "").lower()
    if any(host == d or host.endswith("." + d) for d in _FORCE_PROXY_DOMAINS):
        return True
    return default_use_proxy


async def resolve_play_url(provider_id: str, item_id: str, ep: int) -> dict[str, Any]:
    """按需解析单集真实播放地址：优先直连本地已下载文件，否则签发轻量透传 token。"""
    ep_i = max(1, int(ep))
    local_map = _find_local_ep_map(provider_id, item_id)
    if ep_i in local_map:
        lf = local_map[ep_i]
        return {
            "provider_id": provider_id,
            "item_id": item_id,
            "ep": ep_i,
            "title": "",
            "episode_title": f"第{ep_i}集",
            "is_hls": False,
            "is_local": True,
            "stream_url": _make_local_stream_url(lf),
        }

    cache_key = f"{provider_id}|{item_id}|{ep_i}"
    now = time.time()
    with _PLAY_CACHE_LOCK:
        hit = _PLAY_CACHE.get(cache_key)
        if hit and (now - hit[0]) < _PLAY_CACHE_TTL:
            _PLAY_CACHE.move_to_end(cache_key)
            return dict(hit[1])

    settings = load_settings()
    client = HappyCapyClient(settings["widgets_url"])
    use_proxy = get_provider_proxy(provider_id)

    info = await client.resolve_stream_info(provider_id, item_id, ep_i)
    orig_url = _html.unescape(str(info.get("url") or "").strip())
    if not orig_url:
        raise HTTPException(status_code=404, detail="未解析到该集播放地址")
    unwrapped = _unwrap_hc_stream_url(orig_url)
    if unwrapped != orig_url:
        # 仅当原始包装地址含 &amp; 时优先用解包反转义地址，并保留原始地址互备回退
        if "&amp;" in orig_url or "twimg.com" in unwrapped.lower():
            raw_url = unwrapped
            fallback_url = orig_url
        else:
            raw_url = unwrapped
            fallback_url = orig_url
    else:
        raw_url = orig_url
        fallback_url = ""
    use_proxy = _should_prefer_proxy(raw_url, use_proxy)

    headers = {str(k): str(v) for k, v in (info.get("headers") or {}).items() if v}
    if not any(k.lower() == "user-agent" for k in headers):
        headers["User-Agent"] = _UA

    tok = _register_token(raw_url, headers, use_proxy, fallback_url=fallback_url)
    res = {
        "provider_id": provider_id,
        "item_id": item_id,
        "ep": ep_i,
        "title": str(info.get("title") or ""),
        "episode_title": str(info.get("episode_title") or f"第{ep_i}集"),
        "is_hls": _is_hls_url(raw_url),
        "is_local": False,
        "stream_url": f"/api/engines/happy_capy/stream?token={tok}",
    }
    with _PLAY_CACHE_LOCK:
        _PLAY_CACHE[cache_key] = (now, res)
        _PLAY_CACHE.move_to_end(cache_key)
        while len(_PLAY_CACHE) > _PLAY_CACHE_MAX:
            _PLAY_CACHE.popitem(last=False)
    return dict(res)


def _rewrite_m3u8(content: str, base_url: str, headers: dict[str, str], use_proxy: bool) -> str:
    """把 m3u8 内的所有分片、子播放列表和 KEY URI 重写为本地 token 透传地址。"""
    lines_out: list[str] = []
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            lines_out.append(raw_line)
            continue
        if line.startswith("#"):
            if 'URI="' in line:
                def _repl(m: re.Match[str]) -> str:
                    abs_u = urljoin(base_url, m.group(1))
                    sub_tok = _register_token(abs_u, headers, use_proxy)
                    return f'URI="/api/engines/happy_capy/stream?token={sub_tok}"'
                lines_out.append(_URI_ATTR_RE.sub(_repl, raw_line))
            else:
                lines_out.append(raw_line)
            continue
        abs_u = urljoin(base_url, line)
        sub_tok = _register_token(abs_u, headers, use_proxy)
        lines_out.append(f"/api/engines/happy_capy/stream?token={sub_tok}")
    return "\n".join(lines_out)


async def proxy_stream(token: str, range_header: str | None = None) -> Response:
    """轻量流式透传（支持 Range 进度条拖动 + HLS m3u8 实时重写，绝不落盘）。"""
    info = _lookup_token(token)
    url = info["url"]
    fb_url = str(info.get("fallback_url") or "")
    headers = dict(info.get("headers") or {})
    if not any(k.lower() == "user-agent" for k in headers):
        headers["User-Agent"] = _UA

    # 构造候选 (目标URL, 代理URL) 列表：自动兼顾解包直连/代理 + 原始内网包装流互备回退
    candidate_pairs: list[tuple[str, str | None]] = []
    def _add_url_attempts(u: str) -> None:
        if not u:
            return
        if _is_private_host(u):
            candidate_pairs.append((u, None))
        else:
            pref = _should_prefer_proxy(u, bool(info.get("use_proxy")))
            p1 = _get_proxy_url(pref)
            p2 = None if p1 else _get_proxy_url(True)
            candidate_pairs.append((u, p1))
            if p2 != p1:
                candidate_pairs.append((u, p2))

    _add_url_attempts(url)
    if fb_url and fb_url != url:
        _add_url_attempts(fb_url)

    if range_header:
        headers["Range"] = range_header

    _tm = httpx.Timeout(connect=6.0, read=18.0, write=10.0, pool=10.0)

    # 对 m3u8 先拉取文本并重写相对分片路径（忽略 SSL 证书错误 + 多候选自动回退）
    if _is_hls_url(url):
        headers.pop("Range", None)
        last_err = ""
        for cu, px in candidate_pairs:
            try:
                async with httpx.AsyncClient(timeout=_tm, follow_redirects=True, verify=False, proxy=px, trust_env=False) as cli:
                    resp = await cli.get(cu, headers=headers)
                    if resp.status_code >= 400:
                        last_err = f"HTTP {resp.status_code}"
                        continue
                    final_base = str(resp.url)
                    rewritten = _rewrite_m3u8(resp.text, final_base, info.get("headers") or {}, px is not None)
                return Response(
                    content=rewritten,
                    media_type="application/vnd.apple.mpegurl",
                    headers={"Cache-Control": "no-store", "Access-Control-Allow-Origin": "*"},
                )
            except Exception as exc:
                last_err = str(exc)
        raise HTTPException(status_code=502, detail=f"上游播放列表加载失败: {last_err}")

    # 非 m3u8：流式透传并保留 Range 状态码与头（忽略 SSL 证书错误 + 多候选自动回退）
    client = None
    upstream = None
    used_px = False
    last_err = ""
    for cu, px in candidate_pairs:
        c = httpx.AsyncClient(timeout=_tm, follow_redirects=True, verify=False, proxy=px, trust_env=False)
        try:
            req = c.build_request("GET", cu, headers=headers)
            up = await c.send(req, stream=True)
            if up.status_code >= 400:
                last_err = f"HTTP {up.status_code}"
                await up.aclose()
                await c.aclose()
                continue
            client = c
            upstream = up
            used_px = px is not None
            break
        except Exception as exc:
            last_err = str(exc)
            await c.aclose()
    if client is None or upstream is None:
        raise HTTPException(status_code=502, detail=f"视频流连接失败: {last_err}")

    # 若上游无后缀但实际返回 m3u8
    ctype = (upstream.headers.get("content-type") or "video/mp4").split(";", 1)[0].strip().lower()
    if "mpegurl" in ctype:
        try:
            body_bytes = await upstream.aread()
            final_base = str(upstream.url)
            text = body_bytes.decode("utf-8", errors="replace")
            rewritten = _rewrite_m3u8(text, final_base, info.get("headers") or {}, used_px)
            return Response(
                content=rewritten,
                media_type="application/vnd.apple.mpegurl",
                headers={"Cache-Control": "no-store", "Access-Control-Allow-Origin": "*"},
            )
        finally:
            await upstream.aclose()
            await client.aclose()

    out_headers: dict[str, str] = {"Accept-Ranges": "bytes", "Cache-Control": "no-store"}
    for h in ("content-length", "content-range"):
        val = upstream.headers.get(h)
        if val:
            out_headers[h] = val

    async def _gen():
        try:
            async for chunk in upstream.aiter_bytes(chunk_size=131072):
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    return StreamingResponse(_gen(), status_code=upstream.status_code, media_type=ctype, headers=out_headers)
