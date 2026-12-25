"""Happy Capy 引擎 API 路由（完整保留原全部能力）。"""
from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .client import HappyCapyClient
from .config import DOWNLOAD_DIR, load_settings, save_settings
from .db import (
    clear_finished_tasks,
    delete_task,
    enqueue_task,
    get_active_keys,
    get_downloaded_keys,
    get_provider_proxy,
    get_stats,
    init_db,
    list_tasks,
    load_providers,
    save_provider_health,
    save_providers,
    set_provider_proxy,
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


class BatchEnqueueItem(BaseModel):
    provider_id: str
    provider_title: str = ""
    item_id: str
    title: str = ""
    category_title: str = ""
    poster_url: str = ""
    episode_index: int = 1
    force: bool = False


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


class ProviderProxyRequest(BaseModel):
    use_proxy: bool


@router.get("/providers")
async def get_providers() -> dict[str, Any]:
    providers = load_providers()
    return {
        "widgets_url": load_settings()["widgets_url"],
        "count": len(providers),
        "providers": providers,
    }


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


@router.post("/providers/health_check")
async def check_providers_health() -> dict[str, Any]:
    settings = load_settings()
    providers = load_providers()
    if not providers:
        client = HappyCapyClient(settings["widgets_url"])
        providers = await client.fetch_providers()
        save_providers(providers)

    client = HappyCapyClient(settings["widgets_url"], timeout=8.0)
    sem = asyncio.Semaphore(10)

    async def _probe(p: dict[str, Any]) -> dict[str, Any]:
        pid = p["id"]
        use_proxy = bool(p.get("use_proxy"))
        proxy_url = str(settings.get("proxy_url") or "") if use_proxy else None
        async with sem:
            try:
                res = await client.browse(
                    pid, p["title"], "__home__", "推荐/最新", page=1, proxy_url=proxy_url
                )
                cnt = len(res.get("items") or [])
                return {
                    "provider_id": pid,
                    "status": "ok" if cnt > 0 else "empty",
                    "item_count": cnt,
                    "error_msg": "" if cnt > 0 else "返回空列表",
                }
            except Exception as exc:
                return {
                    "provider_id": pid,
                    "status": "error",
                    "item_count": 0,
                    "error_msg": str(exc)[:180],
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


@router.get("/browse")
async def browse_category(
    provider_id: str = Query(...),
    category_id: str = Query("__home__"),
    category_title: str = Query(""),
    page: int = Query(1, ge=1),
) -> dict[str, Any]:
    providers = {p["id"]: p for p in load_providers()}
    pinfo = providers.get(provider_id)
    ptitle = pinfo["title"] if pinfo else provider_id
    settings = load_settings()
    use_proxy = get_provider_proxy(provider_id)
    proxy_url = str(settings.get("proxy_url") or "") if use_proxy else None
    client = HappyCapyClient(settings["widgets_url"])
    try:
        res = await client.browse(
            provider_id, ptitle, category_id, category_title, page, proxy_url=proxy_url
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"拉取列表失败: {exc}") from exc

    done_keys = get_downloaded_keys(provider_id)
    active_keys = get_active_keys()
    for it in res["items"]:
        key = (it["provider_id"], it["item_id"])
        it["downloaded"] = key in done_keys
        it["active"] = key in active_keys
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
    done_keys = get_downloaded_keys()
    active_keys = get_active_keys()

    async def gen():
        async for line in client.stream_search(
            targets,
            keyword=keyword,
            page=max(1, req.page),
            concurrency=int(settings.get("search_concurrency", 6)),
            timeout=float(settings.get("search_timeout_sec", 10)),
        ):
            obj = json.loads(line)
            if obj.get("type") == "result":
                for it in obj.get("items") or []:
                    key = (it["provider_id"], it["item_id"])
                    it["downloaded"] = key in done_keys
                    it["active"] = key in active_keys
                yield json.dumps(obj, ensure_ascii=False) + "\n"
            else:
                yield line

    return StreamingResponse(gen(), media_type="application/x-ndjson")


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
    for it in collected:
        _, reason = enqueue_task(it)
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


@router.delete("/tasks/{task_id}")
async def remove_task(task_id: int) -> dict[str, Any]:
    delete_task(task_id)
    return {"ok": True}


@router.post("/tasks/clear_finished")
async def clear_finished() -> dict[str, Any]:
    return {"removed": clear_finished_tasks()}


def startup() -> None:
    init_db()
    dl_manager.start()


async def shutdown() -> None:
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
                "updated_at": t.get("updated_at") or 0,
            }
        )
    return out
