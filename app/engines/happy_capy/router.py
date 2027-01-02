"""Happy Capy 引擎 API 路由（完整保留原全部能力）。"""
from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from . import capy_backup
from . import player as hc_player
from .client import HappyCapyClient
from .config import DOWNLOAD_DIR, load_settings, save_settings
from .db import (
    clear_finished_tasks,
    clear_queued_tasks,
    delete_task,
    enqueue_task,
    get_active_keys,
    get_downloaded_keys,
    get_downloaded_map,
    get_provider_proxy,
    get_stats,
    get_task,
    init_db,
    list_downloaded_items,
    list_tasks,
    load_providers,
    save_provider_health,
    save_providers,
    set_provider_proxy,
    update_latest_ep_count,
    update_task,
)
from .downloader import DownloadManager, create_search_hardlink, extract_search_keyword, is_from_search, sanitize_name

router = APIRouter(prefix="/api/engines/happy_capy", tags=["happy_capy"])
dl_manager = DownloadManager()


class SyncRequest(BaseModel):
    widgets_url: str | None = None


class SearchRequest(BaseModel):
    keyword: str
    scope: str = "single"
    provider_ids: list[str] = Field(default_factory=list)
    page: int = 1
    include_live: bool = False
    min_score: int = 40


def _search_norm(text: str) -> str:
    import re
    return re.sub(r"[\s·\-_:：,，.。!！?？\(\)（）\[\]【】《》〈〉~～+＋'\"“”‘’/\\|]+", "", str(text or "")).lower()


def _search_relevance_score(keyword: str, title: str) -> int:
    """计算搜索关键词与影片标题的相关度得分（0~100），用于降噪与排序。"""
    from .cross_dup import normalize_show_title

    kw_raw = str(keyword or "").strip()
    t_raw = str(title or "").strip()
    if not kw_raw or not t_raw:
        return 0
    kn = _search_norm(kw_raw)
    tn = _search_norm(t_raw)
    if not kn or not tn:
        return 0

    # 完全一致（或去掉括号副标题/季数后完全一致）
    kb = normalize_show_title(kw_raw) or kn
    tb = normalize_show_title(t_raw) or tn
    if kn == tn or (len(kb) >= 2 and kb == tb):
        return 100

    # 连续子串完整包含
    if kn in tn or (len(kb) >= 2 and kb in tb):
        return 92 if len(kn) >= 2 else 60
    # 反向完整包含（例如用户搜了带副标题的完整长标题，而上游标题是简洁主标题）
    if len(tb) >= 2 and tb in kb:
        return 90

    # 多词（空格分隔）命中度：全部词命中时达到「仅完整匹配」门槛(>=90)
    parts = [_search_norm(p) for p in kw_raw.split() if _search_norm(p)]
    if len(parts) >= 2:
        hit_cnt = sum(1 for p in parts if p in tn)
        if hit_cnt == len(parts):
            return 92
        if hit_cnt > 0:
            return int(40 + 38 * (hit_cnt / len(parts)))

    # 较长关键词（>=4字）：用 2-gram 重合率衡量，过滤孤立单字或单个2字撞车（如“一品布衣”命中“一品官”）
    if len(kn) >= 4:
        k_bg = {kn[i:i + 2] for i in range(len(kn) - 1)}
        hit_bg = sum(1 for bg in k_bg if bg in tn)
        if hit_bg < 2:
            return 0
        ratio = hit_bg / len(k_bg)
        if ratio >= 0.85:
            return int(88 + 6 * ratio)
        if ratio >= 0.7:
            return int(72 + 12 * ratio)
        return int(48 + 20 * ratio)

    # 2~3 字短词：完整包含已在上方返回 92；允许 3 字词命中连续 2 字
    if len(kn) == 3:
        if kn[:2] in tn or kn[1:] in tn:
            return 45

    return 0


class BatchEnqueueItem(BaseModel):
    provider_id: str
    provider_title: str = ""
    item_id: str
    title: str = ""
    category_title: str = ""
    poster_url: str = ""
    episode_index: int = 1
    force: bool = False
    merge_enabled: bool = False
    merge_minutes: int = 60
    merge_mode: str = "duration"  # duration | episodes | season
    merge_value: int = 60
    max_file_mb: int = 0
    max_episodes: int = 0


class ManualMergeRequest(BaseModel):
    dir_path: str
    target_minutes: int = 60
    merge_mode: str = "duration"
    merge_value: int | None = None
    max_file_mb: int = 0
    auto_delete_sources: bool = True


class EnqueueRequest(BaseModel):
    items: list[BatchEnqueueItem]


class EnqueueRangeRequest(BaseModel):
    provider_id: str
    provider_title: str
    category_id: str = "__home__"
    category_title: str = ""
    mode: str = "count"
    limit: int = 20
    start_page: int = 1
    skip_downloaded: bool = True
    merge_enabled: bool = False
    merge_mode: str = "duration"
    merge_value: int = 60
    max_file_mb: int = 0


class ProviderProxyRequest(BaseModel):
    use_proxy: bool


import base64 as _b64
import ipaddress as _ipaddr
import time as _time
from collections import OrderedDict as _OD
from urllib.parse import urlparse as _urlparse
import httpx as _httpx

_HC_COVER_CACHE: _OD[str, tuple[float, str, bytes]] = _OD()
_HC_COVER_TTL = 900.0
_HC_COVER_MAX = 200
_HC_COVER_MAX_BYTES = 3 * 1024 * 1024
_HC_COVER_FAIL_CACHE: _OD[str, tuple[float, str]] = _OD()
_HC_COVER_FAIL_TTL = 300.0
_HC_COVER_FAIL_MAX = 500


def _sniff_img_ctype(data: bytes, raw_ct: str) -> str:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"RIFF") and len(data) >= 12 and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if raw_ct.startswith("image/"):
        return raw_ct
    return "image/jpeg"


def _maybe_decode_base64_img(data: bytes, ctype: str) -> tuple[bytes, str]:
    low = ctype.lower()
    if "base64" not in low and not data.startswith(b"data:image/"):
        return data, ctype
    try:
        txt = data.decode("utf-8", errors="ignore").strip()
        if txt.startswith("data:image/") and "," in txt:
            txt = txt.split(",", 1)[1].strip()
        decoded = _b64.b64decode(txt, validate=False)
        if len(decoded) > 100:
            return decoded, _sniff_img_ctype(decoded, "image/jpeg")
    except Exception:
        pass
    return data, ctype


def _transcode_heic_to_jpeg(data: bytes) -> bytes | None:
    """使用 ffmpeg 将 HEIC/HEIF 图片字节转为标准 JPEG（临时文件支持 seek）。"""
    import subprocess
    import tempfile
    from pathlib import Path

    if not data or len(data) < 32:
        return None
    try:
        with tempfile.TemporaryDirectory(prefix="hc_heic_") as td:
            src = Path(td) / "in.heic"
            dst = Path(td) / "out.jpg"
            src.write_bytes(data)
            proc = subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-frames:v", "1", "-f", "image2", "-q:v", "3", str(dst)],
                capture_output=True,
                timeout=12,
            )
            if proc.returncode == 0 and dst.exists() and dst.stat().st_size > 256:
                return dst.read_bytes()
    except Exception:
        pass
    return None


@router.get("/cover")
async def proxy_hc_cover(
    url: str = Query(..., min_length=8, max_length=2048),
    pid: str = Query(""),
) -> Response:
    """Happy Capy 智能封面中转：支持 base64 解码、魔数修正、SSL 忽略、直连/代理自动回退。"""
    u = url.strip()
    parsed = _urlparse(u)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise HTTPException(status_code=400, detail="无效的封面 URL")
    host = parsed.hostname.lower()
    # 防 SSRF：仅放行当前配置的 widgets_url 所在内网主机端口，拦截其余内网地址
    try:
        ip = _ipaddr.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local:
            cfg_url = str(load_settings().get("widgets_url") or "").strip()
            cfg_parsed = _urlparse(cfg_url) if cfg_url else None
            allowed_host = (cfg_parsed.hostname or "").lower() if cfg_parsed else ""
            allowed_port = cfg_parsed.port if cfg_parsed else None
            if not (allowed_host and host == allowed_host and parsed.port == allowed_port):
                raise HTTPException(status_code=400, detail="禁止访问内网地址")
    except ValueError:
        pass

    now = _time.time()
    hit = _HC_COVER_CACHE.get(u)
    if hit and (now - hit[0]) < _HC_COVER_TTL:
        _HC_COVER_CACHE.move_to_end(u)
        return Response(content=hit[2], media_type=hit[1], headers={"Cache-Control": "public, max-age=3600"})
    fhit = _HC_COVER_FAIL_CACHE.get(u)
    if fhit and (now - fhit[0]) < _HC_COVER_FAIL_TTL:
        _HC_COVER_FAIL_CACHE.move_to_end(u)
        raise HTTPException(status_code=502, detail=f"封面加载失败(缓存快速失败): {fhit[1]}")

    from app.core.config import load_global_settings
    gs = load_global_settings(include_secrets=True)
    proxy_url = str(gs.get("proxy_url") or "").strip() or None
    use_proxy = get_provider_proxy(pid) if pid else False

    attempts = [proxy_url, None] if (use_proxy and proxy_url) else ([None, proxy_url] if proxy_url else [None])
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
        "Referer": f"{parsed.scheme}://{parsed.netloc}/",
    }
    last_err = ""
    for px in attempts:
        try:
            async with _httpx.AsyncClient(timeout=12.0, follow_redirects=True, verify=False, proxy=px, trust_env=False) as cli:
                r = await cli.get(u, headers=headers)
                if r.status_code != 200:
                    last_err = f"HTTP {r.status_code}"
                    continue
                raw_ct = (r.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
                raw_data = r.content
                if len(raw_data) > _HC_COVER_MAX_BYTES:
                    raise HTTPException(status_code=400, detail="封面过大")
                dec_data, dec_ct = _maybe_decode_base64_img(raw_data, raw_ct)
                final_ct = _sniff_img_ctype(dec_data, dec_ct)
                # Chrome/Edge 原生不支持 HEIC/HEIF 封面，自动在后台线程池用 ffmpeg 转为标准 JPEG 并缓存
                is_heic = (
                    final_ct in ("image/heic", "image/heif", "image/heic-sequence", "image/heif-sequence")
                    or (len(dec_data) >= 12 and dec_data[4:8] == b"ftyp" and dec_data[8:12] in (b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"))
                )
                if is_heic:
                    jpg_data = await asyncio.to_thread(_transcode_heic_to_jpeg, dec_data)
                    if jpg_data:
                        dec_data = jpg_data
                        final_ct = "image/jpeg"
                if len(dec_data) > 64:
                    _HC_COVER_CACHE[u] = (now, final_ct, dec_data)
                    _HC_COVER_CACHE.move_to_end(u)
                    while len(_HC_COVER_CACHE) > _HC_COVER_MAX:
                        _HC_COVER_CACHE.popitem(last=False)
                    return Response(content=dec_data, media_type=final_ct, headers={"Cache-Control": "public, max-age=3600"})
                last_err = "empty_img"
        except HTTPException:
            raise
        except Exception as exc:
            last_err = str(exc)
    _HC_COVER_FAIL_CACHE[u] = (now, last_err)
    _HC_COVER_FAIL_CACHE.move_to_end(u)
    while len(_HC_COVER_FAIL_CACHE) > _HC_COVER_FAIL_MAX:
        _HC_COVER_FAIL_CACHE.popitem(last=False)
    raise HTTPException(status_code=502, detail=f"封面加载失败: {last_err}")


@router.get("/providers")
async def get_providers() -> dict[str, Any]:
    providers = load_providers()
    return {
        "widgets_url": load_settings()["widgets_url"],
        "count": len(providers),
        "providers": providers,
    }


@router.get("/capyplayer/backup/export")
async def export_capyplayer_backup(widgets_url: str | None = Query(None)) -> Response:
    settings = load_settings()
    target_url = (widgets_url or settings.get("widgets_url") or "").strip()
    if not target_url:
        raise HTTPException(status_code=400, detail="请先配置 widgets.json 地址")
    try:
        fname, raw_bytes, _ = await run_in_threadpool(capy_backup.build_backup_bytes, target_url)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"生成 CapyPlayer 备份失败: {exc}") from exc
    return Response(
        content=raw_bytes,
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/providers/sync")
async def sync_providers(req: SyncRequest) -> dict[str, Any]:
    settings = load_settings()
    target_url = (req.widgets_url or settings["widgets_url"]).strip()
    if req.widgets_url:
        save_settings({"widgets_url": target_url})
    client = HappyCapyClient(target_url)
    try:
        providers = await client.fetch_providers()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"拉取后端组件失败: {exc}") from exc
    save_providers(providers)
    return {
        "widgets_url": target_url,
        "backend_base": client.base_url,
        "count": len(providers),
        "providers": providers,
    }


@router.post("/providers/{provider_id}/proxy")
async def update_provider_proxy(provider_id: str, req: ProviderProxyRequest) -> dict[str, Any]:
    set_provider_proxy(provider_id, req.use_proxy)
    return {"provider_id": provider_id, "use_proxy": req.use_proxy}


@router.get("/routes/stats")
async def routes_stats(provider_id: str = Query("")) -> dict[str, Any]:
    """查询已持久化记录的组件多线路测速与成功率排行。"""
    from .route_stats import get_all_route_stats
    return get_all_route_stats(provider_id)


@router.post("/providers/health_check")
async def check_providers_health() -> dict[str, Any]:
    settings = load_settings()
    providers = load_providers()
    if not providers:
        client = HappyCapyClient(settings["widgets_url"])
        providers = await client.fetch_providers()
        save_providers(providers)

    client = HappyCapyClient(settings["widgets_url"], timeout=18.0)
    sem = asyncio.Semaphore(4)

    async def _probe(p: dict[str, Any]) -> dict[str, Any]:
        pid = p["id"]
        ptitle = p.get("title") or pid
        use_proxy = bool(p.get("use_proxy"))
        proxy_url = str(settings.get("proxy_url") or "") if use_proxy else None
        # 优先探测 __home__；若失败/空则重试一次或探测前 2 个真实分类，避免个别空分类误判
        cand_cats: list[tuple[str, str]] = [("__home__", "推荐/最新")]
        for cat in (p.get("categories") or [])[:2]:
            if isinstance(cat, dict) and cat.get("id") and cat["id"] != "__home__":
                cand_cats.append((str(cat["id"]), str(cat.get("title") or cat["id"])))

        last_err = ""
        saw_empty = False
        async with sem:
            for cid, ctitle in cand_cats:
                for attempt in range(2):
                    try:
                        res = await client.browse(
                            pid, ptitle, cid, ctitle, page=1, proxy_url=proxy_url
                        )
                        cnt = len(res.get("items") or [])
                        if cnt > 0:
                            return {
                                "provider_id": pid,
                                "status": "ok",
                                "item_count": cnt,
                                "error_msg": "",
                            }
                        saw_empty = True
                        break
                    except Exception as exc:
                        last_err = f"{type(exc).__name__}: {exc}".strip(": ")[:180]
                        if attempt == 0:
                            await asyncio.sleep(0.5)
        if saw_empty:
            return {
                "provider_id": pid,
                "status": "empty",
                "item_count": 0,
                "error_msg": "返回空列表",
            }
        return {
            "provider_id": pid,
            "status": "error",
            "item_count": 0,
            "error_msg": last_err or "请求超时或失败",
        }

    rows = await asyncio.gather(*[_probe(p) for p in providers])
    save_provider_health(rows)
    return {
        "total": len(rows),
        "ok": sum(1 for r in rows if r["status"] == "ok"),
        "empty": sum(1 for r in rows if r["status"] == "empty"),
        "error": sum(1 for r in rows if r["status"] == "error"),
        "providers": load_providers(),
    }


import re as _re

_EP_NUM_RE = _re.compile(r"(?:更新至|全|共|第)?\s*(\d{1,4})\s*集")


def _extract_ep_count(remark: str) -> int:
    """从 remark（如 '9.2分 · 全75集'、'更新至8集'、'5集'）提取总集数。"""
    if not remark:
        return 0
    m = _EP_NUM_RE.search(str(remark))
    return int(m.group(1)) if m else 0


def _annotate_item_status(
    it: dict[str, Any],
    done_map: dict[tuple[str, str], dict[str, Any]],
    active_keys: set[tuple[str, str]],
    cross_index: dict[str, list[dict[str, Any]]] | None = None,
) -> None:
    key = (it["provider_id"], it["item_id"])
    rec = done_map.get(key)
    downloaded = rec is not None
    dl_eps = int(rec["episode_count"]) if rec else 0
    db_latest = int(rec["latest_ep_count"]) if rec else 0
    remark_eps = _extract_ep_count(str(it.get("remark") or ""))
    latest_eps = max(db_latest, remark_eps)
    if downloaded and remark_eps > db_latest:
        # 顺便把最新 remark 集数回写数据库
        update_latest_ep_count(key[0], key[1], remark_eps)
    it["downloaded"] = downloaded
    it["file_path"] = str(rec.get("file_path") or "") if rec else ""
    it["active"] = key in active_keys
    it["downloaded_ep_count"] = dl_eps
    it["latest_ep_count"] = latest_eps
    it["has_update"] = bool(downloaded and dl_eps > 0 and latest_eps > dl_eps)
    from .seasons import parse_season_info
    it["season_info"] = parse_season_info(str(it.get("title") or ""))
    if cross_index is not None:
        from .cross_dup import find_cross_matches
        it["cross_matches"] = find_cross_matches(key[0], str(it.get("title") or ""), cross_index, key[1])
    else:
        it["cross_matches"] = []


class CacheConfigRequest(BaseModel):
    max_cats_per_provider: int | None = None
    ttl_seconds: int | None = None
    non_pinned_refresh_cats: int | None = None
    daily_refresh_enabled: bool | None = None
    daily_refresh_hour: int | None = None
    pinned_providers: list[str] | None = None


class CacheRefreshRequest(BaseModel):
    scope: str = "all"  # "all" | "single"
    provider_id: str = ""


class CheckUpdatesRequest(BaseModel):
    provider_id: str = ""
    check_seasons: bool = True


class IgnoreSeasonRequest(BaseModel):
    provider_id: str
    item_id: str
    ignore: bool = True


def _ignored_seasons_path():
    from .config import CONFIG_DIR
    return CONFIG_DIR / "ignored_seasons.json"


def _load_ignored_seasons() -> set[str]:
    p = _ignored_seasons_path()
    if not p.exists():
        return set()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return {str(x) for x in raw if x}
    except Exception:
        pass
    return set()


def _save_ignored_seasons(keys: set[str]) -> None:
    p = _ignored_seasons_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(sorted(keys), ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


async def _find_series_seasons_core(
    client: HappyCapyClient,
    provider_id: str,
    ptitle: str,
    title: str,
    keyword: str = "",
    proxy_url: str | None = None,
) -> tuple[str, dict[str, Any], list[dict[str, Any]]]:
    """公共逻辑：按主剧名 + 去语气词 + 翻页精确检索同系列全部季并去重排序。"""
    import re as _sre
    from .seasons import matches_series_base, parse_season_info

    sinfo = parse_season_info(title)
    kw = (keyword or "").strip() or sinfo["base_title"] or title.strip()
    if not kw:
        return "", sinfo, []

    by_id: dict[str, dict[str, Any]] = {}
    search_kws = [kw]
    if not keyword:
        stripped_particle = _sre.sub(r"[啊呀呢吧啦嘛哦哇]+$", "", kw).strip()
        if stripped_particle and len(stripped_particle) >= 2 and stripped_particle not in search_kws:
            search_kws.append(stripped_particle)
        if sinfo["short_keyword"] and sinfo["short_keyword"] not in search_kws:
            search_kws.append(sinfo["short_keyword"])
        # 按中文逗号切分前缀（如 "十八岁太奶奶驾到，重整家族荣耀" -> "十八岁太奶奶驾到"）
        # 可打破红果搜索对完整剧名精确匹配时的“去季号覆盖”机制
        comma_head = _sre.split(r"[，,！!？?]", kw, maxsplit=1)[0].strip()
        if len(comma_head) >= 4 and comma_head not in search_kws:
            search_kws.append(comma_head)
        # 若仍无更短关键词且主剧名较长，追加一个去掉末尾 2 字的短词用于还原真实季号标题
        if len(search_kws) == 1 and len(kw) >= 6:
            trimmed = kw[:-2].strip()
            if len(trimmed) >= 4 and trimmed not in search_kws:
                search_kws.append(trimmed)

    target_base = sinfo["base_title"] if not keyword else kw
    short_kw = (sinfo["short_keyword"] if not keyword else "")
    short_real_titles: dict[str, str] = {}
    for q_kw in search_kws:
        is_short_q = bool(q_kw != kw and len(q_kw) < len(kw))
        for pg in (1, 2):
            res = await client.search_one(
                provider_id, ptitle, q_kw, page=pg, timeout=12.0, proxy_url=proxy_url
            )
            page_items = res.get("items") or []
            added_this_page = 0
            for it in page_items:
                iid = str(it.get("item_id") or "")
                if not iid:
                    continue
                cand_title = str(it.get("title") or "")
                if is_short_q and cand_title:
                    short_real_titles[iid] = cand_title
                if not matches_series_base(cand_title, target_base, short_kw):
                    continue
                if iid in by_id:
                    prev_t = str(by_id[iid].get("title") or "")
                    if len(cand_title) > len(prev_t):
                        by_id[iid]["title"] = cand_title
                    continue
                by_id[iid] = it
                added_this_page += 1
            if not page_items or added_this_page == 0:
                break
        found_nums = sorted(set(
            n for n in (parse_season_info(str(v.get("title") or "")).get("season_num", 0) for v in by_id.values()) if n > 0
        ))
        if found_nums and found_nums[0] == 1 and len(found_nums) >= found_nums[-1]:
            break

    # 若已找到多季但中间存在断季（如发现 S01 和 S03，缺失 S02），定向补搜缺失季号还原真名
    _found_nums = sorted(set(
        n for n in (parse_season_info(str(v.get("title") or "")).get("season_num", 0) for v in by_id.values()) if n > 0
    ))
    if _found_nums:
        _cn_num_map = {1: "一", 2: "二", 3: "三", 4: "四", 5: "五", 6: "六", 7: "七", 8: "八", 9: "九", 10: "十"}
        _gaps = [n for n in range(1, max(_found_nums) + 1) if n not in _found_nums][:3]
        for gn in _gaps:
            cn = _cn_num_map.get(gn, str(gn))
            for gap_kw in (f"{target_base}第{cn}季",):
                try:
                    res = await client.search_one(provider_id, ptitle, gap_kw, page=1, timeout=10.0, proxy_url=proxy_url)
                    for it in (res.get("items") or []):
                        iid = str(it.get("item_id") or "")
                        cand_title = str(it.get("title") or "")
                        if not iid or not matches_series_base(cand_title, target_base, short_kw):
                            continue
                        if iid in by_id:
                            prev_t = str(by_id[iid].get("title") or "")
                            if len(cand_title) > len(prev_t):
                                by_id[iid]["title"] = cand_title
                        else:
                            by_id[iid] = it
                except Exception:
                    pass

    # 交叉校验：若短关键词返回了真实原名，且与主剧名不匹配（剔除红果长关键词“套同名”的异剧）
    if short_real_titles:
        for iid in list(by_id.keys()):
            real_t = short_real_titles.get(iid)
            if real_t and not matches_series_base(real_t, target_base, short_kw):
                by_id.pop(iid, None)

    items = list(by_id.values())
    done_map = get_downloaded_map(provider_id)
    active_keys = get_active_keys()
    for it in items:
        _annotate_item_status(it, done_map, active_keys)

    def _ep_cnt(x: dict[str, Any]) -> int:
        m = _sre.search(r"(\d{1,4})\s*集", str(x.get("remark") or ""))
        return int(m.group(1)) if m else 0

    # 若缺失 S01 但存在同名无季号候选，按真名精确度 + 发布时间紧邻度 + 集数接近度评出最可信的「推荐S01」
    known_seasons = [
        x for x in items
        if (x.get("season_info") or {}).get("is_multi_season")
    ]
    has_s01 = any(int((x.get("season_info") or {}).get("season_num") or 0) == 1 for x in known_seasons)
    # 1) 当同一季号出现多条候选时（如主剧 S01 与衍生/外传《云鹤劫》S01），只保留最匹配的唯一正牌季，其余标为 _alt_dup 默认不勾选
    by_snum: dict[int, list[dict[str, Any]]] = {}
    for x in known_seasons:
        sn = int((x.get("season_info") or {}).get("season_num") or 0)
        if sn > 0:
            by_snum.setdefault(sn, []).append(x)
    norm_tgt = _sre.sub(r"[\s·\-_:：（）\(\)\[\]【】,，。!！?？]+", "", target_base).lower()
    for sn, grp in by_snum.items():
        if len(grp) <= 1:
            continue
        def _score_same_season(x: dict[str, Any]) -> tuple[int, int, int]:
            c_base = str((x.get("season_info") or {}).get("base_title") or x.get("title") or "")
            norm_cb = _sre.sub(r"[\s·\-_:：（）\(\)\[\]【】,，。!！?？]+", "", c_base).lower()
            exact_base = 1 if norm_cb == norm_tgt else 0
            eps = _ep_cnt(x)
            sid_val = int(str(x.get("item_id") or "0")) if str(x.get("item_id") or "").isdigit() else 0
            return (exact_base, eps, sid_val)
        grp.sort(key=_score_same_season, reverse=True)
        for alt in grp[1:]:
            r_alt = str(alt.get("remark") or "").strip()
            alt["remark"] = f"衍生/同名版 · {r_alt}" if r_alt else "衍生/同名版"
            alt["_alt_dup"] = True

    # 2) 若已有明确 S01，则其余无季号同名条目一律标为 _alt_dup（疑似同名版，沉底且默认不勾选）
    if has_s01:
        for it in items:
            si = it.get("season_info") or {}
            if not si.get("is_multi_season") and not it.get("_alt_dup"):
                r_dup = str(it.get("remark") or "").strip()
                it["remark"] = f"疑似同名版 · {r_dup}" if r_dup else "疑似同名版"
                it["_alt_dup"] = True

    # 3) 若缺失 S01 但存在同名无季号候选，按真名精确度 + 发布时间紧邻度 + 集数接近度评出唯一「推荐S01」
    if not has_s01 and known_seasons:
        s02_ref = min(known_seasons, key=lambda x: int((x.get("season_info") or {}).get("season_num") or 999))
        ref_id = int(str(s02_ref.get("item_id") or "0")) if str(s02_ref.get("item_id") or "").isdigit() else 0
        ref_eps = _ep_cnt(s02_ref)
        cand_s01: list[dict[str, Any]] = []
        for it in items:
            si = it.get("season_info") or {}
            sid = str(it.get("item_id") or "")
            if not si.get("is_multi_season") and (ref_id <= 0 or (sid.isdigit() and int(sid) < ref_id)):
                cand_s01.append(it)
        if cand_s01:
            def _score_s01(x: dict[str, Any]) -> tuple[int, int, int]:
                t_raw = str(x.get("title") or "").strip()
                exact_match = 1 if t_raw == target_base else 0
                sid_val = int(str(x.get("item_id") or "0")) if str(x.get("item_id") or "").isdigit() else 0
                closeness = -abs(ref_id - sid_val) if (ref_id > 0 and sid_val > 0) else 0
                eps = _ep_cnt(x)
                ep_score = -abs(eps - ref_eps) if (eps > 0 and ref_eps > 0) else -9999
                return (exact_match, ep_score, closeness)

            cand_s01.sort(key=_score_s01, reverse=True)
            best = cand_s01[0]
            rem = str(best.get("remark") or "").strip()
            best["remark"] = f"推荐S01（最可信） · {rem}" if rem else "推荐S01（最可信）"
            best["_recommended_s01"] = True
            for alt in cand_s01[1:]:
                r2 = str(alt.get("remark") or "").strip()
                alt["remark"] = f"疑似同名版 · {r2}" if r2 else "疑似同名版"
                alt["_alt_dup"] = True

    items.sort(
        key=lambda x: (
            3 if x.get("_alt_dup") else (0 if x.get("_recommended_s01") else (1 if (x.get("season_info") or {}).get("is_multi_season") else 2)),
            int((x.get("season_info") or {}).get("season_num") or 0),
            -(int(str(x.get("item_id") or "0")) if str(x.get("item_id") or "").isdigit() else 0),
            str(x.get("title") or ""),
        )
    )
    return kw, sinfo, items


@router.get("/cache/config")
async def get_hc_cache_config() -> dict[str, Any]:
    from .browse_cache import get_cache_config
    return get_cache_config()


@router.post("/cache/config")
async def update_hc_cache_config(req: CacheConfigRequest) -> dict[str, Any]:
    from .browse_cache import set_cache_config
    return set_cache_config(
        max_cats_per_provider=req.max_cats_per_provider,
        ttl_seconds=req.ttl_seconds,
        non_pinned_refresh_cats=req.non_pinned_refresh_cats,
        daily_refresh_enabled=req.daily_refresh_enabled,
        daily_refresh_hour=req.daily_refresh_hour,
        pinned_providers=req.pinned_providers,
    )


@router.post("/cache/refresh")
async def trigger_hc_cache_refresh(req: CacheRefreshRequest) -> dict[str, Any]:
    from .cache_refresher import start_refresh
    return start_refresh(scope=req.scope, provider_id=req.provider_id)


@router.get("/cache/refresh/status")
async def get_hc_cache_refresh_status() -> dict[str, Any]:
    from .cache_refresher import get_refresh_status
    return get_refresh_status()


@router.post("/cache/clear")
async def clear_hc_cache(provider_id: str = Query("")) -> dict[str, Any]:
    from .browse_cache import clear_browse_cache
    return clear_browse_cache(provider_id)


@router.get("/updates/ignored")
async def get_ignored_seasons() -> dict[str, Any]:
    return {"ignored": sorted(_load_ignored_seasons())}


@router.post("/updates/ignore")
async def set_ignore_season(req: IgnoreSeasonRequest) -> dict[str, Any]:
    key = f"{req.provider_id}::{req.item_id}"
    keys = _load_ignored_seasons()
    if req.ignore:
        keys.add(key)
    else:
        keys.discard(key)
    _save_ignored_seasons(keys)
    return {"ok": True, "key": key, "ignored": req.ignore, "total": len(keys)}


@router.post("/updates/check")
async def check_downloaded_updates(req: CheckUpdatesRequest) -> dict[str, Any]:
    """低并发巡检已下载剧集的新集更新，并按系列去重检查新季/缺季。"""
    from .extras import huangguo_get_episode_count
    from .seasons import parse_season_info

    pid_filter = (req.provider_id or "").strip() or None
    all_targets = list_downloaded_items(pid_filter)
    total = len(all_targets)
    limit = 30 if pid_filter else 100
    targets = all_targets[:limit]
    provider_count = len({str(t.get("provider_id") or "") for t in targets if t.get("provider_id")})
    providers_map = {p["id"]: p for p in load_providers()}
    settings = load_settings()
    client = HappyCapyClient(settings["widgets_url"])
    sem = asyncio.Semaphore(3)
    updated_items: list[dict[str, Any]] = []

    async def _check_one(item: dict[str, Any]) -> None:
        pid = item["provider_id"]
        iid = item["item_id"]
        dl_eps = int(item.get("episode_count") or 0)
        async with sem:
            try:
                if pid == "huangguo_ai":
                    use_proxy = get_provider_proxy(pid)
                    proxy_url = str(settings.get("proxy_url") or "") if use_proxy else None
                    remote_eps = await huangguo_get_episode_count(client.base_url, iid, proxy_url=proxy_url)
                else:
                    detail = await client.get_detail(pid, iid)
                    eps = 0
                    for s in (detail.get("seasons") or []):
                        eps += len(s.get("episodes") or [])
                    if eps == 0 and detail.get("episodes"):
                        eps = len(detail.get("episodes") or [])
                    remote_eps = eps
                if remote_eps > 0:
                    update_latest_ep_count(pid, iid, remote_eps)
                    if dl_eps > 0 and remote_eps > dl_eps:
                        updated_items.append({
                            "provider_id": pid,
                            "provider_title": (providers_map.get(pid) or {}).get("title") or pid,
                            "item_id": iid,
                            "title": item.get("title") or iid,
                            "downloaded_ep_count": dl_eps,
                            "latest_ep_count": remote_eps,
                            "category_title": "推荐 最新",
                        })
            except Exception:
                pass

    await asyncio.gather(*[_check_one(t) for t in targets])

    # 第二步：按 (provider_id, canonical_base) 去重巡检新季 / 缺季
    missing_seasons: list[dict[str, Any]] = []
    checked_series = 0
    if req.check_seasons:
        series_groups: dict[tuple[str, str], dict[str, Any]] = {}
        for item in all_targets:
            pid = str(item.get("provider_id") or "")
            if pid == "huangguo_ai":
                continue  # 黄果短剧通常为单季独立条，暂不做多季搜索
            sinfo = parse_season_info(str(item.get("title") or ""))
            if not sinfo.get("is_multi_season"):
                continue
            canon = str(sinfo.get("canonical_base") or sinfo.get("base_title") or "").strip()
            if not canon:
                continue
            gkey = (pid, canon)
            grp = series_groups.setdefault(gkey, {
                "provider_id": pid,
                "canonical_base": canon,
                "sample_title": str(item.get("title") or ""),
                "downloaded_ids": set(),
                "downloaded_nums": [],
            })
            grp["downloaded_ids"].add(str(item.get("item_id") or ""))
            snum = int(sinfo.get("season_num") or 0)
            if snum > 0:
                grp["downloaded_nums"].append(snum)

        ignored_keys = _load_ignored_seasons()
        active_keys = get_active_keys()
        s_list = list(series_groups.values())[:20]
        checked_series = len(s_list)
        s_sem = asyncio.Semaphore(2)

        async def _check_series(grp: dict[str, Any]) -> None:
            pid = grp["provider_id"]
            pinfo = providers_map.get(pid)
            ptitle = pinfo["title"] if pinfo else pid
            use_proxy = get_provider_proxy(pid)
            proxy_url = str(settings.get("proxy_url") or "") if use_proxy else None
            max_dl_num = max(grp["downloaded_nums"]) if grp["downloaded_nums"] else 0
            async with s_sem:
                try:
                    _, _, found = await _find_series_seasons_core(
                        client, pid, ptitle, grp["sample_title"], "", proxy_url=proxy_url
                    )
                    for it in found:
                        iid = str(it.get("item_id") or "")
                        if not iid or iid in grp["downloaded_ids"]:
                            continue
                        if (pid, iid) in active_keys:
                            continue
                        if f"{pid}::{iid}" in ignored_keys:
                            continue
                        if it.get("downloaded"):
                            continue
                        si = it.get("season_info") or {}
                        sn = int(si.get("season_num") or 0)
                        # 若搜索结果未带季号，回查一次详情页真实标题再做精确甄别，避免衍生剧/重名剧误报为缺季
                        if sn == 0:
                            try:
                                from .seasons import matches_series_base, parse_season_info as _psi
                                detail = await client.get_detail(pid, iid)
                                real_title = str(detail.get("title") or "").strip()
                                if real_title:
                                    it["title"] = real_title
                                    si = _psi(real_title)
                                    it["season_info"] = si
                                    sn = int(si.get("season_num") or 0)
                                    if not matches_series_base(real_title, grp["canonical_base"], ""):
                                        continue
                            except Exception:
                                pass
                        kind = "new_season" if (max_dl_num > 0 and sn > max_dl_num) else "missing_season"
                        missing_seasons.append({
                            **it,
                            "provider_id": pid,
                            "provider_title": ptitle,
                            "canonical_base": grp["canonical_base"],
                            "missing_kind": kind,
                            "downloaded_max_season": max_dl_num,
                        })
                except Exception:
                    pass

        if s_list:
            await asyncio.gather(*[_check_series(g) for g in s_list])

        missing_seasons.sort(
            key=lambda x: (
                0 if x.get("missing_kind") == "new_season" else 1,
                str(x.get("canonical_base") or ""),
                int((x.get("season_info") or {}).get("season_num") or 999),
            )
        )

    new_season_count = sum(1 for x in missing_seasons if x.get("missing_kind") == "new_season")
    missing_season_count = sum(1 for x in missing_seasons if x.get("missing_kind") != "new_season")
    return {
        "scope": "single" if pid_filter else "all",
        "provider_count": provider_count,
        "total": total,
        "checked": len(targets),
        "updated_count": len(updated_items),
        "updated_items": updated_items,
        "checked_series": checked_series,
        "new_season_count": new_season_count,
        "missing_season_count": missing_season_count,
        "missing_seasons": missing_seasons,
    }


@router.get("/browse")
async def browse_category(
    provider_id: str = Query(...),
    category_id: str = Query("__home__"),
    category_title: str = Query(""),
    page: int = Query(1, ge=1),
    refresh: bool = Query(False),
) -> dict[str, Any]:
    from .browse_cache import get_cached_browse, set_cached_browse
    providers = {p["id"]: p for p in load_providers()}
    pinfo = providers.get(provider_id)
    ptitle = pinfo["title"] if pinfo else provider_id
    res: dict[str, Any] | None = None
    if not refresh:
        res = get_cached_browse(provider_id, category_id, page)
    if res is None:
        settings = load_settings()
        use_proxy = get_provider_proxy(provider_id)
        proxy_url = str(settings.get("proxy_url") or "") if use_proxy else None
        client = HappyCapyClient(settings["widgets_url"])
        try:
            res = await client.browse(
                provider_id, ptitle, category_id, category_title, page, proxy_url=proxy_url
            )
            if res.get("items"):
                set_cached_browse(provider_id, category_id, page, res)
        except Exception as exc:
            # 远端瞬时异常时降级返回旧缓存（若存在），避免白屏
            stale = get_cached_browse(provider_id, category_id, page, allow_stale=True)
            if stale is None:
                raise HTTPException(status_code=502, detail=f"拉取列表失败: {exc}") from exc
            res = stale

    # 自愈健康状态：只要实际浏览能拿到内容（含实时与缓存）且当前非 ok，立即更新为 ok
    if res.get("items") and pinfo and pinfo.get("health_status") != "ok":
        try:
            await asyncio.to_thread(
                save_provider_health,
                [{
                    "provider_id": provider_id,
                    "status": "ok",
                    "item_count": len(res["items"]),
                    "error_msg": "",
                }],
            )
        except Exception:
            pass

    done_map = get_downloaded_map(provider_id)
    all_done_map = get_downloaded_map()
    pt_map = {p["id"]: p.get("title") or p["id"] for p in providers.values()}
    from .cross_dup import build_cross_index
    cross_idx = build_cross_index(all_done_map, pt_map)
    active_keys = get_active_keys()
    for it in res["items"]:
        _annotate_item_status(it, done_map, active_keys, cross_index=cross_idx)
    return res


@router.post("/search/stream")
async def search_stream(req: SearchRequest) -> StreamingResponse:
    keyword = req.keyword.strip()
    if not keyword:
        raise HTTPException(status_code=400, detail="搜索关键词不能为空")

    all_providers = load_providers()
    if not all_providers:
        client = HappyCapyClient(load_settings()["widgets_url"])
        all_providers = await client.fetch_providers()
        save_providers(all_providers)

    if req.scope == "all":
        targets = [p for p in all_providers if req.include_live or not p.get("is_live")]
    elif req.scope == "multi":
        wanted = set(req.provider_ids)
        targets = [p for p in all_providers if p["id"] in wanted]
    else:
        wanted = set(req.provider_ids[:1])
        targets = [p for p in all_providers if p["id"] in wanted]

    if not targets:
        raise HTTPException(status_code=400, detail="未选择任何可搜索的组件")

    settings = load_settings()
    client = HappyCapyClient(settings["widgets_url"])
    done_map = get_downloaded_map()
    pt_map = {p["id"]: p.get("title") or p["id"] for p in all_providers}
    from .cross_dup import build_cross_index
    cross_idx = build_cross_index(done_map, pt_map)
    active_keys = get_active_keys()

    min_score = max(0, min(100, int(req.min_score or 0)))
    scope_label = (
        "全部后端组件" if req.scope == "all"
        else (f"多选 {len(targets)} 个组件" if req.scope == "multi" else str(targets[0].get("title") or targets[0]["id"]))
    )

    async def gen():
        all_kept: list[dict[str, Any]] = []
        total_filtered_low = 0
        total_provs = len(targets)
        async for line in client.stream_search(
            targets,
            keyword=keyword,
            page=max(1, req.page),
            concurrency=int(settings.get("search_concurrency", 6)),
            timeout=float(settings.get("search_timeout_sec", 10)),
        ):
            obj = json.loads(line)
            if obj.get("type") == "result":
                raw_items = obj.get("items") or []
                kept: list[dict[str, Any]] = []
                filtered_low = 0
                for it in raw_items:
                    score = _search_relevance_score(keyword, str(it.get("title") or ""))
                    it["search_score"] = score
                    if min_score > 0 and score < min_score:
                        filtered_low += 1
                        continue
                    _annotate_item_status(it, done_map, active_keys, cross_index=cross_idx)
                    kept.append(it)
                kept.sort(key=lambda x: -int(x.get("search_score") or 0))
                all_kept.extend(kept)
                total_filtered_low += filtered_low
                obj["items"] = kept
                obj["filtered_low_rel"] = filtered_low
                yield json.dumps(obj, ensure_ascii=False) + "\n"
            elif obj.get("type") == "done":
                if all_kept:
                    all_kept.sort(key=lambda x: -int(x.get("search_score") or 0))
                    f_note = f"（已过滤低相关 {total_filtered_low} 条）" if total_filtered_low else ""
                    done_txt = f"搜索完成（{total_provs} 个组件），命中 {len(all_kept)} 条{f_note}"
                    from .db import save_search_snapshot
                    try:
                        snap_id = await asyncio.to_thread(
                            save_search_snapshot,
                            keyword,
                            req.scope,
                            [t["id"] for t in targets],
                            scope_label,
                            min_score,
                            all_kept,
                            total_filtered_low,
                            total_provs,
                            done_txt,
                        )
                        obj["snapshot_id"] = snap_id
                    except Exception:
                        pass
                yield json.dumps(obj, ensure_ascii=False) + "\n"
            else:
                yield line

    return StreamingResponse(gen(), media_type="application/x-ndjson")


@router.get("/search/snapshots")
async def api_list_search_snapshots() -> dict[str, Any]:
    from .db import list_search_snapshots
    return await asyncio.to_thread(list_search_snapshots)


@router.get("/search/snapshots/{snap_id}")
async def api_get_search_snapshot(snap_id: int) -> dict[str, Any]:
    from .db import get_search_snapshot
    snap = await asyncio.to_thread(get_search_snapshot, snap_id)
    if not snap:
        raise HTTPException(status_code=404, detail="快照不存在")
    return snap


@router.delete("/search/snapshots/{snap_id}")
async def api_delete_search_snapshot(snap_id: int) -> dict[str, Any]:
    from .db import delete_search_snapshot
    ok = await asyncio.to_thread(delete_search_snapshot, snap_id)
    return {"ok": ok}


@router.delete("/search/snapshots")
async def api_clear_search_snapshots() -> dict[str, Any]:
    from .db import clear_search_snapshots
    deleted = await asyncio.to_thread(clear_search_snapshots)
    return {"ok": True, "deleted": deleted}


def _extract_upstream_err(exc: Exception) -> str:
    """从 httpx.HTTPStatusError 中提取上游可读错误原因，避免透传冗长的默认 URL/MDN 文案并自动脱敏 token。"""
    import re
    resp = getattr(exc, "response", None)
    if resp is not None:
        code = getattr(resp, "status_code", "")
        detail = ""
        try:
            data = resp.json()
            if isinstance(data, dict):
                detail = str(data.get("detail") or data.get("error") or data.get("message") or "").strip()
        except Exception:
            try:
                detail = str(resp.text or "").strip()[:180]
            except Exception:
                detail = ""
        if detail:
            return re.sub(r"([?&](?:token|access_token|api_key|key)=)[^&\s'\"]+", r"\1***", f"上游源异常 ({code})：{detail}", flags=re.I)
        if code:
            return f"上游源异常 (HTTP {code})"
    return re.sub(r"([?&](?:token|access_token|api_key|key)=)[^&\s'\"]+", r"\1***", str(exc), flags=re.I)


@router.get("/pc_worker/status")
async def api_pc_worker_status() -> dict[str, Any]:
    """查询 PC 硬编节点在线/忙碌状态与 WOL 配置情况。"""
    import httpx
    from app.core.config import load_global_settings

    g = load_global_settings()
    url = str(g.get("hc_pc_transcode_url") or "").strip().rstrip("/")
    mac = str(g.get("hc_pc_wol_mac") or "").strip()
    if url and not url.startswith(("http://", "https://")):
        url = "http://" + url
    if not url:
        return {"configured": False, "online": False, "busy": False, "wol_configured": bool(mac)}
    try:
        async with httpx.AsyncClient(timeout=1.5, trust_env=False) as cli:
            r = await cli.get(f"{url}/health")
            if r.status_code == 200:
                d = r.json()
                return {
                    "configured": True,
                    "online": bool(d.get("ok")),
                    "busy": bool(d.get("busy")),
                    "encoder": str(d.get("encoder") or "hevc_qsv"),
                    "stats": d.get("stats") or {},
                    "wol_configured": bool(mac),
                }
    except Exception:
        pass
    return {"configured": True, "online": False, "busy": False, "wol_configured": bool(mac)}


@router.post("/pc_worker/wake")
async def api_pc_worker_wake() -> dict[str, Any]:
    """发送 Wake-on-LAN 魔术包远程唤醒已配置的 PC 硬编节点。"""
    import re
    import socket
    from app.core.config import load_global_settings

    g = load_global_settings()
    mac_raw = str(g.get("hc_pc_wol_mac") or "").strip()
    if not mac_raw:
        raise HTTPException(status_code=400, detail="尚未配置 PC 网卡 MAC 地址（hc_pc_wol_mac）")
    mac_hex = re.sub(r"[^0-9a-fA-F]", "", mac_raw)
    if len(mac_hex) != 12:
        raise HTTPException(status_code=400, detail="MAC 地址格式无效")
    broadcast = str(g.get("hc_pc_wol_broadcast") or "255.255.255.255").strip() or "255.255.255.255"
    packet = b"\xff" * 6 + bytes.fromhex(mac_hex) * 16
    targets = list(dict.fromkeys([broadcast, "255.255.255.255"]))
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            for tgt in targets:
                for port in (9, 7):
                    sock.sendto(packet, (tgt, port))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"发送唤醒包失败: {exc}") from exc
    return {"ok": True, "mac": mac_raw, "broadcast": broadcast}


@router.get("/episodes")
async def get_item_episodes(
    provider_id: str = Query(...),
    item_id: str = Query(...),
    force: bool = Query(False),
) -> dict[str, Any]:
    try:
        return await hc_player.list_episodes(provider_id, item_id, force=force)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=_extract_upstream_err(exc)) from exc


@router.get("/play_url")
async def get_episode_play_url(
    provider_id: str = Query(...),
    item_id: str = Query(...),
    ep: int = Query(1, ge=1),
) -> dict[str, Any]:
    try:
        return await hc_player.resolve_play_url(provider_id, item_id, ep)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=_extract_upstream_err(exc)) from exc


@router.get("/stream")
async def stream_proxied_media(
    request: Request,
    token: str = Query(..., min_length=8),
) -> Response:
    return await hc_player.proxy_stream(token, range_header=request.headers.get("range"))


@router.get("/ep_stream")
async def lazy_episode_stream(
    provider_id: str = Query(...),
    item_id: str = Query(...),
    ep: int = Query(1, ge=1),
) -> RedirectResponse:
    """供外部播放器 .m3u 使用的懒解析入口：播到哪集再实时解析并 302 跳转至 /stream?token=..."""
    info = await hc_player.resolve_play_url(provider_id, item_id, ep)
    return RedirectResponse(url=info["stream_url"], status_code=302)


@router.get("/playlist.m3u")
async def export_season_m3u(
    request: Request,
    provider_id: str = Query(...),
    item_id: str = Query(...),
    start_ep: int = Query(1, ge=1),
    title: str = Query("playlist"),
) -> Response:
    """生成整季完整 .m3u 播放列表（从 start_ep 开始懒解析，PotPlayer/VLC 可无缝连播整季）。"""
    from urllib.parse import quote as _q

    data = await hc_player.list_episodes(provider_id, item_id, force=False)
    eps = data.get("episodes") or []
    base = str(request.base_url).rstrip("/")
    lines = ["#EXTM3U"]
    for ep in eps:
        idx = int(ep.get("index") or 1)
        if idx < start_ep:
            continue
        ep_title = str(ep.get("title") or f"第{ep.get('episode_number') or idx}集")
        ep_url = f"{base}/api/engines/happy_capy/ep_stream?provider_id={_q(provider_id, safe='')}&item_id={_q(item_id, safe='')}&ep={idx}"
        lines.append(f"#EXTINF:-1,{title} - {ep_title}")
        lines.append(ep_url)
    safe_name = "".join(ch if ch not in '\\/:*?"<>|' else "_" for ch in title).strip() or "playlist"
    body = ("\r\n".join(lines) + "\r\n").encode("utf-8")
    return Response(
        content=body,
        media_type="audio/x-mpegurl; charset=utf-8",
        headers={
            "Content-Disposition": f"inline; filename*=UTF-8''{_q(safe_name)}.m3u",
            "Cache-Control": "no-store",
        },
    )


@router.get("/seasons")
async def search_series_seasons(
    provider_id: str = Query(...),
    title: str = Query(""),
    keyword: str = Query(""),
) -> dict[str, Any]:
    """根据当前剧名或自定义关键词检索同组件内的所有季，按季号升序去重返回。"""
    settings = load_settings()
    providers = {p["id"]: p for p in load_providers()}
    pinfo = providers.get(provider_id)
    ptitle = pinfo["title"] if pinfo else provider_id
    use_proxy = get_provider_proxy(provider_id)
    proxy_url = str(settings.get("proxy_url") or "") if use_proxy else None
    client = HappyCapyClient(settings["widgets_url"])
    kw, sinfo, items = await _find_series_seasons_core(
        client, provider_id, ptitle, title, keyword, proxy_url=proxy_url
    )
    return {
        "keyword": kw,
        "base_title": sinfo["base_title"] or kw,
        "short_keyword": sinfo["short_keyword"],
        "seasons": items,
    }


@router.post("/seasons/merge")
async def manual_merge_season(req: ManualMergeRequest) -> dict[str, Any]:
    """手动触发单个季目录按时长无损合并（严格白名单校验，禁止跨目录操作）。"""
    from pathlib import Path
    from .merger import merge_season_dir
    target = Path(req.dir_path).resolve()
    base = DOWNLOAD_DIR.resolve()
    try:
        target.relative_to(base)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="禁止操作下载目录以外的路径") from exc
    if not target.is_dir():
        raise HTTPException(status_code=404, detail="目标季目录不存在")
    return await asyncio.to_thread(
        merge_season_dir,
        target,
        max(1, min(int(req.target_minutes or 60), 360)),
        bool(req.auto_delete_sources),
        600.0,
        req.merge_mode,
        req.merge_value,
        max(0, min(int(req.max_file_mb or 0), 102400)),
    )


@router.post("/tasks/enqueue")
async def enqueue_items(req: EnqueueRequest) -> dict[str, Any]:
    enqueued = skipped = requeued = linked = 0
    done_lookup: dict[tuple[str, str], str] = {}
    if any(is_from_search(it.category_title) for it in req.items):
        # 查出已下载资源的真实路径，便于跳过重复下载时直接补建硬链接到“搜索”文件夹
        from .db import _connect
        conn = _connect()
        try:
            for r in conn.execute("SELECT provider_id, item_id, file_path FROM downloaded_items").fetchall():
                done_lookup[(r["provider_id"], r["item_id"])] = r["file_path"] or ""
        finally:
            conn.close()

    for item in req.items:
        data = item.model_dump()
        _, reason = enqueue_task(data)
        if reason == "enqueued":
            enqueued += 1
        elif reason == "requeued":
            requeued += 1
        else:
            skipped += 1
            if reason == "already_downloaded" and is_from_search(item.category_title):
                src = done_lookup.get((item.provider_id, item.item_id), "")
                if src:
                    from pathlib import Path
                    lp = create_search_hardlink(
                        Path(src),
                        extract_search_keyword(item.category_title),
                        sanitize_name(item.title, 100),
                    )
                    if lp:
                        linked += 1
    return {"enqueued": enqueued, "requeued": requeued, "skipped": skipped, "linked": linked}


@router.post("/tasks/enqueue_range")
async def enqueue_range(req: EnqueueRangeRequest) -> dict[str, Any]:
    settings = load_settings()
    soft_limit = max(1, int(settings.get("batch_soft_limit", 200)))
    target_count = soft_limit if req.mode == "all" else max(1, min(req.limit, soft_limit))
    use_proxy = get_provider_proxy(req.provider_id)
    proxy_url = str(settings.get("proxy_url") or "") if use_proxy else None

    client = HappyCapyClient(settings["widgets_url"])
    done_keys = get_downloaded_keys(req.provider_id) if req.skip_downloaded else set()

    collected: list[dict[str, Any]] = []
    seen: set[str] = set()
    page = max(1, req.start_page)
    pages_fetched = 0

    while len(collected) < target_count and pages_fetched < 30:
        try:
            res = await client.browse(
                req.provider_id,
                req.provider_title,
                req.category_id,
                req.category_title,
                page=page,
                proxy_url=proxy_url,
            )
        except Exception as exc:
            if not collected:
                raise HTTPException(status_code=502, detail=f"抓取分页失败: {exc}") from exc
            break
        pages_fetched += 1
        items = res.get("items") or []
        if not items:
            break
        for it in items:
            iid = str(it["item_id"])
            if iid in seen:
                continue
            seen.add(iid)
            if req.skip_downloaded and (req.provider_id, iid) in done_keys:
                continue
            collected.append(it)
            if len(collected) >= target_count:
                break
        if page >= int(res.get("page_count") or 1):
            break
        page += 1

    enqueued = skipped = 0
    m_mode = req.merge_mode if req.merge_mode in ("duration", "episodes", "season") else "duration"
    m_val = max(1, min(int(req.merge_value or 60), 5000))
    m_max_mb = max(0, min(int(req.max_file_mb or 0), 102400))
    for it in collected:
        payload = {
            **it,
            "merge_enabled": bool(req.merge_enabled),
            "merge_mode": m_mode if req.merge_enabled else "duration",
            "merge_value": m_val,
            "merge_minutes": m_val if m_mode == "duration" else 60,
            "max_file_mb": m_max_mb if req.merge_enabled else 0,
        }
        _, reason = enqueue_task(payload)
        if reason in ("enqueued", "requeued"):
            enqueued += 1
        else:
            skipped += 1
    return {
        "pages_fetched": pages_fetched,
        "collected": len(collected),
        "enqueued": enqueued,
        "skipped": skipped,
        "soft_limit": soft_limit,
    }


@router.get("/tasks")
async def get_tasks(status: str = Query("all")) -> dict[str, Any]:
    return {"tasks": list_tasks(status), "stats": get_stats()}


@router.post("/tasks/{task_id}/retry")
async def retry_task(task_id: int) -> dict[str, Any]:
    update_task(task_id, status="queued", progress=0, speed="", error_msg="", log_tail="")
    return {"ok": True}


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(task_id: int) -> dict[str, Any]:
    dl_manager.cancel_task(task_id)
    return {"ok": True}


_TASK_SOURCES_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_TASK_SOURCES_TTL = 600.0


def _safe_delete_task_files(raw_path: str) -> dict[str, Any]:
    """安全删除任务对应的季/剧集目录，严禁越界误删下载根目录或组件根目录。"""
    import shutil
    from pathlib import Path

    if not raw_path:
        return {"deleted_files": False, "reason": "no_path"}
    try:
        base = Path(DOWNLOAD_DIR).resolve()
        target = Path(raw_path).resolve()
        if target.is_file():
            target = target.parent
        # 必须在 DOWNLOAD_DIR 内，且至少深入 2 层（禁止删 /HappyCapy 或 /HappyCapy/<组件>）
        rel = target.relative_to(base)
        if len(rel.parts) < 2:
            return {"deleted_files": False, "reason": "protected_path"}
        if not target.exists():
            return {"deleted_files": False, "reason": "not_exists"}
        shutil.rmtree(target)
        # 若父级剧集目录已空（或仅剩 metadata），顺便清理空父目录
        parent = target.parent
        try:
            prel = parent.relative_to(base)
            if len(prel.parts) >= 2 and parent.exists():
                rem = list(parent.iterdir())
                if not rem or all(p.is_file() and p.suffix.lower() in (".nfo", ".jpg", ".jpeg", ".png", ".json") for p in rem):
                    shutil.rmtree(parent)
        except Exception:
            pass
        return {"deleted_files": True, "deleted_path": str(target)}
    except ValueError:
        return {"deleted_files": False, "reason": "out_of_root"}
    except Exception as exc:
        return {"deleted_files": False, "reason": str(exc)}


@router.delete("/tasks/{task_id}")
async def remove_task(task_id: int, delete_files: bool = Query(False)) -> dict[str, Any]:
    task = get_task(task_id)
    file_res: dict[str, Any] = {"deleted_files": False}
    if delete_files and task:
        file_res = _safe_delete_task_files(str(task.get("file_path") or ""))
        if file_res.get("deleted_files"):
            try:
                from .db import _connect
                conn = _connect()
                try:
                    conn.execute(
                        "DELETE FROM downloaded WHERE provider_id=? AND item_id=?",
                        (task.get("provider_id"), task.get("item_id")),
                    )
                    conn.commit()
                finally:
                    conn.close()
            except Exception:
                pass
    delete_task(task_id)
    return {"ok": True, **file_res}


@router.get("/tasks/{task_id}/sources")
async def get_task_sources(task_id: int, force: bool = Query(False)) -> dict[str, Any]:
    """为失败/异常任务在其他组件中按剧名并发检索同名候选源（带 10 分钟缓存）。"""
    import time

    task = get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="未找到任务")
    title = str(task.get("title") or "").strip()
    origin_pid = str(task.get("provider_id") or "").strip()
    if not title:
        return {"task_id": task_id, "title": "", "sources": [], "cached": False}

    cache_key = f"{origin_pid}|{title.lower()}"
    now = time.time()
    if not force:
        cached = _TASK_SOURCES_CACHE.get(cache_key)
        if cached and (now - cached[0]) < _TASK_SOURCES_TTL:
            return {"task_id": task_id, "title": title, "sources": cached[1], "cached": True}

    kw = extract_search_keyword(title) or title
    provs = [p for p in (load_providers() or []) if p.get("id") and p.get("id") != origin_pid and p.get("healthy", True) is not False]
    # 最多并发探测 20 个健康组件，避免耗时过长
    provs = provs[:20]
    if not provs:
        return {"task_id": task_id, "title": title, "sources": [], "cached": False}

    settings = load_settings()
    cli = HappyCapyClient(str(settings.get("widgets_url") or ""))
    sem = asyncio.Semaphore(6)
    results: list[dict[str, Any]] = []

    async def _probe(p: dict[str, Any]) -> None:
        pid = str(p["id"])
        ptitle = str(p.get("title") or pid)
        async with sem:
            try:
                resp = await asyncio.wait_for(cli.search_one(pid, ptitle, kw, page=1, timeout=8.0), timeout=9.0)
                items = resp.get("items") or []
                for it in items:
                    it_title = str(it.get("title") or "").strip()
                    if not it_title:
                        continue
                    score = _search_relevance_score(kw, it_title)
                    if score < 40:
                        continue
                    results.append({
                        "provider_id": pid,
                        "provider_title": ptitle,
                        "item_id": str(it.get("id") or it.get("item_id") or ""),
                        "title": it_title,
                        "poster_url": str(it.get("posterUrl") or it.get("poster_url") or ""),
                        "remark": str(it.get("remark") or ""),
                        "description": str(it.get("description") or it.get("summary") or "")[:160],
                        "score": score,
                    })
            except Exception:
                return

    await asyncio.gather(*[_probe(p) for p in provs])
    results.sort(key=lambda x: (-int(x.get("score") or 0), x.get("provider_title") or ""))
    # 去重同一源同一条目
    seen: set[tuple[str, str]] = set()
    uniq: list[dict[str, Any]] = []
    for r in results:
        k = (r["provider_id"], r["item_id"])
        if not r["item_id"] or k in seen:
            continue
        seen.add(k)
        uniq.append(r)
        if len(uniq) >= 30:
            break

    _TASK_SOURCES_CACHE[cache_key] = (now, uniq)
    return {"task_id": task_id, "title": title, "keyword": kw, "sources": uniq, "cached": False}


class SwitchSourceRequest(BaseModel):
    provider_id: str
    provider_title: str = ""
    item_id: str
    title: str
    poster_url: str = ""
    remark: str = ""


@router.post("/tasks/{task_id}/switch_source")
async def switch_task_source(task_id: int, req: SwitchSourceRequest) -> dict[str, Any]:
    """使用选中的候选源重新入队下载（沿用原任务的合并设置）。"""
    orig = get_task(task_id)
    if not orig:
        raise HTTPException(status_code=404, detail="未找到原任务")
    item = {
        "provider_id": req.provider_id,
        "provider_title": req.provider_title or req.provider_id,
        "item_id": req.item_id,
        "title": req.title,
        "poster_url": req.poster_url,
        "remark": req.remark,
        "category_title": str(orig.get("category_title") or ""),
    }
    res = enqueue_task(
        item,
        force=True,
        merge_mode=str(orig.get("merge_mode") or "none"),
        merge_value=int(orig.get("merge_value") or 60),
        max_file_mb=int(orig.get("max_file_mb") or 0),
        auto_delete_sources=bool(orig.get("auto_delete_sources", True)),
    )
    return {"ok": True, **res}


class BatchScanRequest(BaseModel):
    provider_id: str
    scope: str = "current"  # current | selected | all
    category_ids: list[str] = Field(default_factory=list)
    max_pages_per_cat: int = 10
    max_items: int = 0
    skip_downloaded: bool = True
    min_rating: float = 0.0
    min_episodes: int = 0


class CatSubRequest(BaseModel):
    id: str = ""
    provider_id: str
    provider_title: str = ""
    category_id: str = "__home__"
    category_title: str = ""
    interval_hours: int = 24
    max_pages: int = 3
    min_rating: float = 0.0
    min_episodes: int = 0
    merge_mode: str = "duration"
    merge_value: int = 60
    max_file_mb: int = 0
    enabled: bool = True


class CrossCompareRequest(BaseModel):
    local_path: str
    remote_provider_id: str
    remote_item_id: str
    local_eps: int = 0
    remote_eps: int = 0
    remote_remark: str = ""
    include_dhash: bool = True


@router.post("/compare")
async def compare_cross_downloaded(req: CrossCompareRequest) -> dict[str, Any]:
    """跨组件同名剧集第 1 集深度对比（ffprobe 时长/分辨率 + 72B dHash 画面指纹）。"""
    from pathlib import Path
    target = Path(req.local_path).resolve()
    base = DOWNLOAD_DIR.resolve()
    try:
        target.relative_to(base)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="禁止访问下载目录以外的路径") from exc
    from .cross_dup import compare_cross_media
    return await compare_cross_media(
        local_path=str(target),
        remote_provider_id=req.remote_provider_id,
        remote_item_id=req.remote_item_id,
        local_eps=max(0, int(req.local_eps or 0)),
        remote_eps=max(0, int(req.remote_eps or 0)),
        remote_remark=str(req.remote_remark or ""),
        include_dhash=bool(req.include_dhash),
    )


class BatchConfirmEnqueueRequest(BaseModel):
    merge_enabled: bool = True
    merge_mode: str = "duration"
    merge_value: int = 60
    max_file_mb: int = 0
    max_episodes: int = 0
    skip_cross_downloaded: bool = False


@router.post("/batch/scan")
async def start_batch_scan(req: BatchScanRequest) -> dict[str, Any]:
    from .batch_scan import start_scan
    providers = {p["id"]: p for p in load_providers()}
    if req.provider_id not in providers:
        raise HTTPException(status_code=404, detail=f"未找到组件: {req.provider_id}")
    return start_scan(
        provider_id=req.provider_id,
        scope=req.scope,
        category_ids=req.category_ids,
        max_pages_per_cat=req.max_pages_per_cat,
        max_items=req.max_items,
        skip_downloaded=req.skip_downloaded,
        min_rating=req.min_rating,
        min_episodes=req.min_episodes,
    )


@router.get("/batch/status")
async def get_batch_scan_status(sample: bool = Query(False)) -> dict[str, Any]:
    from .batch_scan import get_scan_status
    return get_scan_status(include_sample=sample)


@router.post("/batch/cancel")
async def cancel_batch_scan() -> dict[str, Any]:
    from .batch_scan import cancel_scan
    return cancel_scan()


@router.post("/batch/enqueue")
async def confirm_batch_enqueue(req: BatchConfirmEnqueueRequest) -> dict[str, Any]:
    from .batch_scan import clear_scan_result, get_ready_items
    items = get_ready_items()
    if not items:
        return {"enqueued": 0, "requeued": 0, "skipped": 0}
    mode = req.merge_mode if req.merge_mode in ("duration", "episodes", "season") else "duration"
    val = max(1, min(int(req.merge_value or 60), 5000))
    enqueued = requeued = skipped = skipped_cross = 0
    cross_idx: dict[str, list[dict[str, Any]]] = {}
    if req.skip_cross_downloaded:
        from .cross_dup import build_cross_index
        pt_map = {p["id"]: p.get("title") or p["id"] for p in load_providers()}
        cross_idx = build_cross_index(get_downloaded_map(), pt_map)
    for it in items:
        if req.skip_cross_downloaded and cross_idx:
            from .cross_dup import find_cross_matches
            cm = find_cross_matches(str(it.get("provider_id") or ""), str(it.get("title") or ""), cross_idx, str(it.get("item_id") or ""))
            rem_eps = _extract_ep_count(str(it.get("remark") or ""))
            if cm and any(int(c.get("episode_count") or 0) >= rem_eps for c in cm):
                skipped += 1
                skipped_cross += 1
                continue
        payload = {
            **it,
            "force": False,
            "merge_enabled": bool(req.merge_enabled),
            "merge_mode": mode,
            "merge_value": val,
            "merge_minutes": val if mode == "duration" else 60,
            "max_file_mb": max(0, min(int(req.max_file_mb or 0), 102400)),
            "max_episodes": max(0, int(req.max_episodes or 0)),
        }
        _, reason = enqueue_task(payload)
        if reason == "enqueued":
            enqueued += 1
        elif reason == "requeued":
            requeued += 1
        else:
            skipped += 1
    clear_scan_result()
    return {"enqueued": enqueued, "requeued": requeued, "skipped": skipped, "skipped_cross": skipped_cross}


@router.get("/batch/subs")
async def get_hc_cat_subs() -> dict[str, Any]:
    from .cat_subs import list_cat_subs
    return {"subs": list_cat_subs()}


@router.post("/batch/subs")
async def save_hc_cat_sub(req: CatSubRequest) -> dict[str, Any]:
    from .cat_subs import upsert_cat_sub
    try:
        return {"ok": True, "sub": upsert_cat_sub(req.model_dump())}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/batch/subs/{sub_id}")
async def remove_hc_cat_sub(sub_id: str) -> dict[str, Any]:
    from .cat_subs import delete_cat_sub
    ok = delete_cat_sub(sub_id)
    if not ok:
        raise HTTPException(status_code=404, detail="订阅不存在")
    return {"ok": True}


@router.post("/batch/subs/{sub_id}/run")
async def run_hc_cat_sub_now(sub_id: str) -> dict[str, Any]:
    from .cat_subs import run_cat_sub
    return await run_cat_sub(sub_id)


@router.post("/tasks/clear_finished")
async def clear_finished() -> dict[str, Any]:
    return {"removed": clear_finished_tasks()}


@router.post("/tasks/clear_queued")
async def clear_queued() -> dict[str, Any]:
    return {"removed": clear_queued_tasks()}


def startup() -> None:
    from .cache_refresher import start_scheduler
    from .cat_subs import start_cat_subs_scheduler
    init_db()
    dl_manager.start()
    start_scheduler()
    start_cat_subs_scheduler()


async def shutdown() -> None:
    from .cache_refresher import stop_scheduler
    from .cat_subs import stop_cat_subs_scheduler
    await stop_scheduler()
    await stop_cat_subs_scheduler()
    await dl_manager.stop()


def get_summary() -> dict[str, Any]:
    s = get_stats()
    return {
        "engine_id": "happy_capy",
        "active": (s.get("queued", 0) + s.get("resolving", 0) + s.get("downloading", 0)),
        "completed": s.get("completed", 0),
        "failed": s.get("failed", 0),
        "download_dir": str(DOWNLOAD_DIR),
    }


def get_unified_tasks() -> list[dict[str, Any]]:
    rows = list_tasks("all", limit=120)
    out: list[dict[str, Any]] = []
    for t in rows:
        out.append(
            {
                "engine_id": "happy_capy",
                "engine_title": "Happy Capy",
                "task_id": t["id"],
                "title": f"[{t['provider_title']}] {t['title']}",
                "status": t["status"],
                "progress": float(t.get("progress") or 0),
                "speed": t.get("speed") or "",
                "file_path": t.get("file_path") or "",
                "error_msg": t.get("error_msg") or "",
                "log_tail": t.get("log_tail") or "",
                "created_at": t.get("created_at") or t.get("updated_at") or 0,
                "updated_at": t.get("updated_at") or t.get("created_at") or 0,
            }
        )
    return out
