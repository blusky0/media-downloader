"""微博下载 API 路由。"""
from __future__ import annotations

import time
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from . import service as svc

router = APIRouter(prefix="/api/engines/weibo", tags=["weibo"])


class WbAddReq(BaseModel):
    urls: str
    media_filter: str = "all"  # all | image | video
    mode: str = "auto"
    limit: int = 40


class WbSubReq(BaseModel):
    url: str
    label: str = ""
    media_filter: str = "all"
    limit: int = 40
    run_now: bool = True


class WbIdReq(BaseModel):
    id: str


class WbCookieReq(BaseModel):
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


@router.post("/queue/add")
async def queue_add(req: WbAddReq) -> dict[str, Any]:
    res = svc.enqueue_inputs(
        req.urls,
        media_filter=req.media_filter,
        mode=req.mode,
        limit=req.limit,
        source="manual",
    )
    if res["added"] == 0 and res["skipped"] == 0:
        raise HTTPException(status_code=400, detail="未识别到有效的微博链接")
    return {"success": True, **res}


@router.post("/queue/cancel")
async def queue_cancel(req: WbIdReq) -> dict[str, Any]:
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
async def subs_add(req: WbSubReq) -> dict[str, Any]:
    urls = svc.extract_urls(req.url)
    if not urls:
        raise HTTPException(status_code=400, detail="请输入微博博主主页链接")
    added = []
    for u in urls:
        _, norm_url, default_label = svc.classify_target(u)
        with svc.STATE_LOCK:
            if any(s["url"] == norm_url for s in svc.SUBS_STATE["items"]):
                continue
            item = {
                "id": uuid.uuid4().hex[:10],
                "url": norm_url,
                "label": req.label.strip() or default_label,
                "media_filter": req.media_filter if req.media_filter in {"all", "image", "video"} else "all",
                "limit": max(1, min(int(req.limit or 40), 500)),
                "enabled": True,
                "added_at": svc.now_str(),
            }
            svc.SUBS_STATE["items"].append(item)
            svc._save_subs()
            added.append(item)
    if not added:
        raise HTTPException(status_code=400, detail="未识别到新的微博博主或已在列表中")
    if req.run_now:
        for item in added:
            svc.enqueue_inputs(
                item["url"],
                media_filter=item["media_filter"],
                mode="auto",
                limit=item["limit"],
                source="subscription",
            )
    return {"success": True, "added": len(added)}


@router.post("/subscriptions/toggle")
async def subs_toggle(req: WbIdReq) -> dict[str, Any]:
    with svc.STATE_LOCK:
        for s in svc.SUBS_STATE["items"]:
            if s["id"] == req.id:
                s["enabled"] = not s.get("enabled", True)
                svc._save_subs()
                return {"success": True, "enabled": s["enabled"]}
    raise HTTPException(status_code=404, detail="未找到订阅博主")


@router.post("/subscriptions/delete")
async def subs_delete(req: WbIdReq) -> dict[str, Any]:
    with svc.STATE_LOCK:
        before = len(svc.SUBS_STATE["items"])
        svc.SUBS_STATE["items"] = [s for s in svc.SUBS_STATE["items"] if s["id"] != req.id]
        svc._save_subs()
        return {"success": len(svc.SUBS_STATE["items"]) < before}


@router.post("/subscriptions/sync-now")
async def subs_sync_now() -> dict[str, Any]:
    return {"success": True, "enqueued": svc.trigger_subscriptions_sync("手动触发追更")}


@router.post("/cookies/update")
async def cookies_update(req: WbCookieReq) -> dict[str, Any]:
    try:
        return {"success": True, "cookie": svc.update_cookies_text(req.content)}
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
        "engine_id": "weibo",
        "active": active,
        "completed": done,
        "failed": failed,
        "download_dir": str(svc.WEIBO_DOWNLOAD_DIR),
    }


def get_unified_tasks() -> list[dict[str, Any]]:
    status_map = {"pending": "queued", "downloading": "downloading", "done": "completed", "failed": "failed", "aborted": "canceled"}
    out: list[dict[str, Any]] = []
    with svc.STATE_LOCK:
        items = ([svc.QUEUE_STATE["current"]] if svc.QUEUE_STATE.get("current") else []) + list(svc.QUEUE_STATE["pending"]) + list(svc.QUEUE_STATE["history"][:30])
        for it in items:
            st = status_map.get(str(it.get("status") or "pending"), "queued")
            out.append({
                "id": f"wb_{it['id']}",
                "engine": "weibo",
                "engine_title": "微博",
                "title": it.get("label") or it.get("url"),
                "status": st,
                "progress": 100.0 if st == "completed" else 0.0,
                "speed": it.get("note") or "",
                "file_path": str(svc.WEIBO_DOWNLOAD_DIR),
                "error_msg": it.get("note") if st == "failed" else "",
                "created_at": it.get("added_at") or it.get("started_at") or "",
                "updated_at": it.get("finished_at") or it.get("started_at") or it.get("added_at") or "",
            })
    return out
