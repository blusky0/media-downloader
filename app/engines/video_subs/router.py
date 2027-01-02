"""B站 / YouTube 专线追更 API 路由。"""
from __future__ import annotations

import time
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel

from . import search as search_svc
from . import service as svc

router = APIRouter(prefix="/api/engines/video_subs", tags=["video_subs"])


class VsAddReq(BaseModel):
    urls: str
    mode: str = "auto"
    quality: str = "best"
    subtitles: bool = True
    limit: int = 20
    use_proxy: bool | None = None
    include_playlist: bool = False


class VsSubAddReq(BaseModel):
    url: str
    label: str = ""
    quality: str = "best"
    subtitles: bool = True
    limit: int = 20
    use_proxy: bool | None = None
    include_playlist: bool = False
    run_now: bool = True


class VsIdReq(BaseModel):
    id: str


class VsCookieReq(BaseModel):
    platform: str
    content: str


@router.get("/state")
async def get_state() -> dict[str, Any]:
    with svc.STATE_LOCK:
        next_ts = float(svc.SUBS_STATE.get("next_sync_at") or time.time())
        return {
            "cookie": svc.check_cookie_status(),
            "storage": svc.get_storage_stats(),
            "current": svc.QUEUE_STATE["current"],
            "pending": svc.QUEUE_STATE["pending"],
            "history": svc.QUEUE_STATE["history"][:40],
            "subscriptions": svc.SUBS_STATE["items"],
            "last_sync_at": svc.SUBS_STATE.get("last_sync_at") or "尚未执行",
            "next_sync_at": datetime.fromtimestamp(next_ts).strftime("%Y-%m-%d %H:%M:%S"),
        }


@router.get("/search")
async def search_videos(
    q: str = Query(..., min_length=1, max_length=120),
    platform: str = Query("all"),
    kind: str = Query("video"),
    sort: str = Query("default"),
    page: int = Query(1, ge=1, le=20),
    limit: int = Query(12, ge=1, le=24),
) -> dict[str, Any]:
    return await run_in_threadpool(
        search_svc.search_media,
        query=q,
        platform=platform,
        kind=kind,
        sort=sort,
        page=page,
        limit=limit,
    )


@router.get("/playlist_preview")
async def playlist_preview(url: str = Query(..., min_length=8, max_length=1024)) -> dict[str, Any]:
    try:
        return await run_in_threadpool(svc.preview_playlist, url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"获取选集列表失败: {exc}") from exc


@router.get("/cover")
async def proxy_cover(url: str = Query(..., min_length=8, max_length=1024)) -> Response:
    try:
        data, ctype = await run_in_threadpool(search_svc.fetch_cover_bytes, url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return Response(
        content=data,
        media_type=ctype,
        headers={"Cache-Control": "public, max-age=3600"},
    )


@router.post("/queue/add")
async def queue_add(req: VsAddReq) -> dict[str, Any]:
    res = svc.enqueue_inputs(
        req.urls,
        mode=req.mode,
        quality=req.quality,
        subtitles=req.subtitles,
        limit=req.limit,
        use_proxy=req.use_proxy,
        include_playlist=req.include_playlist,
        source="manual",
    )
    if res["added"] == 0 and res["skipped"] == 0:
        raise HTTPException(status_code=400, detail="未识别到有效的 B站 或 YouTube 链接")
    return {"success": True, **res}


@router.post("/queue/cancel")
async def queue_cancel(req: VsIdReq) -> dict[str, Any]:
    res = svc.cancel_task(req.id)
    if not res.get("success"):
        raise HTTPException(status_code=404, detail=res.get("error", "未找到任务"))
    return res


@router.post("/queue/clear")
async def queue_clear() -> dict[str, Any]:
    with svc.STATE_LOCK:
        cnt = len(svc.QUEUE_STATE["pending"])
        svc.QUEUE_STATE["pending"] = []
        svc._save_queue()
    svc.append_log("INFO", f"已清空待下载队列（{cnt} 项）")
    return {"success": True, "cleared": cnt}


@router.post("/subscriptions/add")
async def subs_add(req: VsSubAddReq) -> dict[str, Any]:
    urls = svc.extract_urls(req.url)
    if not urls:
        raise HTTPException(status_code=400, detail="请输入有效的 B站 UP主主页或 YouTube 频道/播放列表链接")
    added = []
    for raw_u in urls:
        try:
            plat, _, norm_url, default_label = svc.classify_target(raw_u, include_playlist=req.include_playlist)
        except Exception:
            continue
        with svc.STATE_LOCK:
            if any(s["url"] == norm_url for s in svc.SUBS_STATE["items"]):
                continue
            item = {
                "id": uuid.uuid4().hex[:10],
                "url": norm_url,
                "platform": plat,
                "label": req.label.strip() if (req.label.strip() and len(urls) == 1) else default_label,
                "quality": req.quality,
                "subtitles": bool(req.subtitles),
                "limit": max(1, min(int(req.limit or 20), 500)),
                "use_proxy": (plat == "youtube") if req.use_proxy is None else bool(req.use_proxy),
                "include_playlist": bool(req.include_playlist),
                "enabled": True,
                "added_at": svc.now_str(),
            }
            svc.SUBS_STATE["items"].append(item)
            svc._save_subs()
            added.append(item)
    if not added:
        raise HTTPException(status_code=400, detail="未识别到新的订阅源或已在列表中")
    if req.run_now:
        for item in added:
            svc.enqueue_inputs(
                item["url"],
                mode="auto",
                quality=item["quality"],
                subtitles=item["subtitles"],
                limit=item["limit"],
                use_proxy=item["use_proxy"],
                include_playlist=bool(item.get("include_playlist")),
                source="subscription",
            )
    return {"success": True, "added": len(added)}


@router.post("/subscriptions/toggle")
async def subs_toggle(req: VsIdReq) -> dict[str, Any]:
    with svc.STATE_LOCK:
        for s in svc.SUBS_STATE["items"]:
            if s["id"] == req.id:
                s["enabled"] = not s.get("enabled", True)
                svc._save_subs()
                return {"success": True, "enabled": s["enabled"]}
    raise HTTPException(status_code=404, detail="未找到订阅源")


@router.post("/subscriptions/delete")
async def subs_delete(req: VsIdReq) -> dict[str, Any]:
    with svc.STATE_LOCK:
        before = len(svc.SUBS_STATE["items"])
        svc.SUBS_STATE["items"] = [s for s in svc.SUBS_STATE["items"] if s["id"] != req.id]
        svc._save_subs()
        return {"success": len(svc.SUBS_STATE["items"]) < before}


@router.post("/subscriptions/sync-now")
async def subs_sync_now() -> dict[str, Any]:
    return {"success": True, "enqueued": svc.trigger_subscriptions_sync("手动触发追更")}


@router.post("/cookies/update")
async def cookies_update(req: VsCookieReq) -> dict[str, Any]:
    try:
        return {"success": True, "cookie": svc.update_cookies_text(req.platform, req.content)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/logs")
async def get_logs() -> dict[str, Any]:
    with svc.LOG_LOCK:
        if not svc.LOG_FILE.exists():
            return {"logs": "暂无运行日志"}
        lines = svc.LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
    return {"logs": "\n".join(lines[-250:])}


@router.post("/logs/clear")
async def clear_logs() -> dict[str, Any]:
    with svc.LOG_LOCK:
        svc.LOG_FILE.write_text("", encoding="utf-8")
    return {"success": True}


def get_summary() -> dict[str, Any]:
    with svc.STATE_LOCK:
        active = len(svc.QUEUE_STATE["pending"]) + (1 if svc.QUEUE_STATE.get("current") else 0)
        done = sum(1 for h in svc.QUEUE_STATE["history"] if h.get("status") == "done")
        failed = sum(1 for h in svc.QUEUE_STATE["history"] if h.get("status") == "failed")
    return {
        "engine_id": "video_subs",
        "active": active,
        "completed": done,
        "failed": failed,
        "download_dir": f"{svc.BILI_DOWNLOAD_DIR} | {svc.YT_DOWNLOAD_DIR}",
    }


def get_unified_tasks() -> list[dict[str, Any]]:
    status_map = {"pending": "queued", "downloading": "downloading", "done": "completed", "failed": "failed", "aborted": "canceled"}
    out: list[dict[str, Any]] = []
    with svc.STATE_LOCK:
        items = ([svc.QUEUE_STATE["current"]] if svc.QUEUE_STATE.get("current") else []) + list(svc.QUEUE_STATE["pending"]) + list(svc.QUEUE_STATE["history"][:30])
        for it in items:
            st = status_map.get(str(it.get("status") or "pending"), "queued")
            out.append({
                "id": f"vs_{it['id']}",
                "engine": "video_subs",
                "engine_title": "B站 / YouTube",
                "title": it.get("label") or it.get("url"),
                "status": st,
                "progress": float(it.get("progress") or (100.0 if st == "completed" else 0.0)),
                "speed": it.get("note") or "",
                "file_path": str(it.get("file_path") or it.get("last_file_path") or it.get("output_dir") or (svc.BILI_DOWNLOAD_DIR if it.get("platform") == "bilibili" else svc.YT_DOWNLOAD_DIR)),
                "error_msg": it.get("note") if st == "failed" else "",
                "created_at": it.get("added_at") or it.get("started_at") or "",
                "updated_at": it.get("finished_at") or it.get("started_at") or it.get("added_at") or "",
            })
    return out
