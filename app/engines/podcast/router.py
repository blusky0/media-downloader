"""有声书 / 播客转换 API 路由。"""
from __future__ import annotations

import time
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from . import service as svc

router = APIRouter(prefix="/api/engines/podcast", tags=["podcast"])


class PodAddReq(BaseModel):
    urls: str
    book_name: str = ""
    audio_format: str = "m4a"
    limit: int = 15
    use_proxy: bool | None = None


class PodSubReq(BaseModel):
    url: str
    book_name: str = ""
    audio_format: str = "m4a"
    limit: int = 15
    use_proxy: bool | None = None
    run_now: bool = True


class PodIdReq(BaseModel):
    id: str


@router.get("/state")
async def get_state() -> dict[str, Any]:
    with svc.STATE_LOCK:
        next_ts = float(svc.SUBS_STATE.get("next_sync_at") or time.time())
        return {
            "storage": svc.get_storage_stats(),
            "current": svc.QUEUE_STATE["current"],
            "pending": svc.QUEUE_STATE["pending"],
            "history": svc.QUEUE_STATE["history"][:40],
            "subscriptions": svc.SUBS_STATE["items"],
            "last_sync_at": svc.SUBS_STATE.get("last_sync_at") or "尚未执行",
            "next_sync_at": datetime.fromtimestamp(next_ts).strftime("%Y-%m-%d %H:%M:%S"),
        }


@router.post("/queue/add")
async def queue_add(req: PodAddReq) -> dict[str, Any]:
    res = svc.enqueue_inputs(
        req.urls,
        book_name=req.book_name,
        audio_format=req.audio_format,
        limit=req.limit,
        use_proxy=req.use_proxy,
        source="manual",
    )
    if res["added"] == 0 and res["skipped"] == 0:
        raise HTTPException(status_code=400, detail="未识别到有效的播客、RSS 或视频链接")
    return {"success": True, **res}


@router.post("/queue/cancel")
async def queue_cancel(req: PodIdReq) -> dict[str, Any]:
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
    return {"success": True, "cleared": cnt}


@router.post("/subscriptions/add")
async def subs_add(req: PodSubReq) -> dict[str, Any]:
    urls = svc.extract_urls(req.url)
    if not urls:
        raise HTTPException(status_code=400, detail="请输入小宇宙播客主页、RSS 订阅源或频道链接")
    added = []
    for u in urls:
        _, label = svc.classify_source(u)
        with svc.STATE_LOCK:
            if any(s["url"] == u for s in svc.SUBS_STATE["items"]):
                continue
            item = {
                "id": uuid.uuid4().hex[:10],
                "url": u,
                "label": req.book_name.strip() or label,
                "book_name": req.book_name.strip(),
                "audio_format": req.audio_format,
                "limit": max(1, min(int(req.limit or 15), 200)),
                "use_proxy": req.use_proxy,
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
                book_name=item["book_name"],
                audio_format=item["audio_format"],
                limit=item["limit"],
                use_proxy=item["use_proxy"],
                source="subscription",
            )
    return {"success": True, "added": len(added)}


@router.post("/subscriptions/toggle")
async def subs_toggle(req: PodIdReq) -> dict[str, Any]:
    with svc.STATE_LOCK:
        for s in svc.SUBS_STATE["items"]:
            if s["id"] == req.id:
                s["enabled"] = not s.get("enabled", True)
                svc._save_subs()
                return {"success": True, "enabled": s["enabled"]}
    raise HTTPException(status_code=404, detail="未找到订阅源")


@router.post("/subscriptions/delete")
async def subs_delete(req: PodIdReq) -> dict[str, Any]:
    with svc.STATE_LOCK:
        before = len(svc.SUBS_STATE["items"])
        svc.SUBS_STATE["items"] = [s for s in svc.SUBS_STATE["items"] if s["id"] != req.id]
        svc._save_subs()
        return {"success": len(svc.SUBS_STATE["items"]) < before}


@router.post("/subscriptions/sync-now")
async def subs_sync_now() -> dict[str, Any]:
    return {"success": True, "enqueued": svc.trigger_subscriptions_sync("手动触发追更")}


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
        "engine_id": "podcast",
        "active": active,
        "completed": done,
        "failed": failed,
        "download_dir": str(svc.get_podcast_download_dir()),
    }


def get_unified_tasks() -> list[dict[str, Any]]:
    status_map = {"pending": "queued", "downloading": "downloading", "done": "completed", "failed": "failed", "aborted": "canceled"}
    out: list[dict[str, Any]] = []
    target_dir = str(svc.get_podcast_download_dir())
    with svc.STATE_LOCK:
        items = ([svc.QUEUE_STATE["current"]] if svc.QUEUE_STATE.get("current") else []) + list(svc.QUEUE_STATE["pending"]) + list(svc.QUEUE_STATE["history"][:30])
        for it in items:
            st = status_map.get(str(it.get("status") or "pending"), "queued")
            out.append({
                "id": f"pod_{it['id']}",
                "engine": "podcast",
                "engine_title": "有声书 / 播客",
                "title": it.get("label") or it.get("url"),
                "status": st,
                "progress": float(it.get("progress") or (100.0 if st == "completed" else 0.0)),
                "speed": it.get("note") or "",
                "file_path": target_dir,
                "error_msg": it.get("note") if st == "failed" else "",
                "created_at": it.get("added_at") or it.get("started_at") or "",
                "updated_at": it.get("finished_at") or it.get("started_at") or it.get("added_at") or "",
            })
    return out
