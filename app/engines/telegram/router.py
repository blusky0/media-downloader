"""Telegram 频道 / 群组归档 API 路由。"""
from __future__ import annotations

import time
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from . import service as svc

router = APIRouter(prefix="/api/engines/telegram", tags=["telegram"])


class TgSendCodeReq(BaseModel):
    phone: str
    api_id: str = ""
    api_hash: str = ""
    proxy_override: str | None = None


class TgVerifyReq(BaseModel):
    code: str = ""
    password: str = ""


class TgAddReq(BaseModel):
    target: str
    label: str = ""
    media_filter: str = "media"
    limit: int = 50
    min_id: int = 0


class TgSubReq(BaseModel):
    target: str
    label: str = ""
    media_filter: str = "media"
    limit: int = 100
    run_now: bool = True


class TgIdReq(BaseModel):
    id: str


@router.get("/state")
async def get_state() -> dict[str, Any]:
    auth = await run_in_threadpool(svc.get_auth_status)
    with svc.STATE_LOCK:
        next_ts = float(svc.SUBS_STATE.get("next_sync_at") or time.time())
        return {
            "auth": auth,
            "storage": svc.get_storage_stats(),
            "current": svc.QUEUE_STATE["current"],
            "pending": svc.QUEUE_STATE["pending"],
            "history": svc.QUEUE_STATE["history"][:40],
            "subscriptions": svc.SUBS_STATE["items"],
            "last_sync_at": svc.SUBS_STATE.get("last_sync_at") or "尚未执行",
            "next_sync_at": datetime.fromtimestamp(next_ts).strftime("%Y-%m-%d %H:%M:%S"),
        }


@router.post("/auth/send_code")
async def auth_send_code(req: TgSendCodeReq) -> dict[str, Any]:
    try:
        return await run_in_threadpool(svc.send_login_code, req.phone, req.api_id, req.api_hash, req.proxy_override)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/auth/resend_code")
async def auth_resend_code() -> dict[str, Any]:
    try:
        return await run_in_threadpool(svc.resend_login_code)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/auth/verify")
async def auth_verify(req: TgVerifyReq) -> dict[str, Any]:
    try:
        return await run_in_threadpool(svc.verify_login, req.code, req.password)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/auth/logout")
async def auth_logout() -> dict[str, Any]:
    return await run_in_threadpool(svc.logout_session)


@router.get("/dialogs")
async def get_dialogs() -> dict[str, Any]:
    try:
        items = await run_in_threadpool(svc.list_dialogs)
        return {"dialogs": items}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/queue/add")
async def queue_add(req: TgAddReq) -> dict[str, Any]:
    try:
        item = svc.enqueue_target(
            req.target,
            label=req.label,
            media_filter=req.media_filter,
            limit=req.limit,
            min_id=req.min_id,
            source="manual",
        )
        return {"success": True, "item": item}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/queue/cancel")
async def queue_cancel(req: TgIdReq) -> dict[str, Any]:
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
async def subs_add(req: TgSubReq) -> dict[str, Any]:
    norm = svc._normalize_target(req.target)
    if not norm:
        raise HTTPException(status_code=400, detail="请输入频道或群组")
    with svc.STATE_LOCK:
        if any(s["target"] == norm for s in svc.SUBS_STATE["items"]):
            raise HTTPException(status_code=400, detail="该频道已在订阅列表中")
        item = {
            "id": uuid.uuid4().hex[:10],
            "target": norm,
            "url": norm,
            "label": req.label.strip() or norm,
            "media_filter": req.media_filter if req.media_filter in {"all", "media", "video", "photo"} else "media",
            "limit": max(1, min(int(req.limit or 100), 1000)),
            "last_msg_id": 0,
            "enabled": True,
            "added_at": svc.now_str(),
        }
        svc.SUBS_STATE["items"].append(item)
        svc._save_subs()
    if req.run_now:
        svc.enqueue_target(
            item["target"],
            label=item["label"],
            media_filter=item["media_filter"],
            limit=item["limit"],
            min_id=0,
            source="subscription",
        )
    return {"success": True, "added": 1}


@router.post("/subscriptions/toggle")
async def subs_toggle(req: TgIdReq) -> dict[str, Any]:
    with svc.STATE_LOCK:
        for s in svc.SUBS_STATE["items"]:
            if s["id"] == req.id:
                s["enabled"] = not s.get("enabled", True)
                svc._save_subs()
                return {"success": True, "enabled": s["enabled"]}
    raise HTTPException(status_code=404, detail="未找到订阅频道")


@router.post("/subscriptions/delete")
async def subs_delete(req: TgIdReq) -> dict[str, Any]:
    with svc.STATE_LOCK:
        before = len(svc.SUBS_STATE["items"])
        svc.SUBS_STATE["items"] = [s for s in svc.SUBS_STATE["items"] if s["id"] != req.id]
        svc._save_subs()
        return {"success": len(svc.SUBS_STATE["items"]) < before}


@router.post("/subscriptions/sync-now")
async def subs_sync_now() -> dict[str, Any]:
    return {"success": True, "enqueued": svc.trigger_subscriptions_sync("手动触发归档")}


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
        "engine_id": "telegram",
        "active": active,
        "completed": done,
        "failed": failed,
        "download_dir": str(svc.TG_DOWNLOAD_DIR),
    }


def get_unified_tasks() -> list[dict[str, Any]]:
    status_map = {"pending": "queued", "downloading": "downloading", "done": "completed", "failed": "failed", "aborted": "canceled"}
    out: list[dict[str, Any]] = []
    with svc.STATE_LOCK:
        items = ([svc.QUEUE_STATE["current"]] if svc.QUEUE_STATE.get("current") else []) + list(svc.QUEUE_STATE["pending"]) + list(svc.QUEUE_STATE["history"][:30])
        for it in items:
            st = status_map.get(str(it.get("status") or "pending"), "queued")
            out.append({
                "id": f"tg_{it['id']}",
                "engine": "telegram",
                "engine_title": "Telegram",
                "title": it.get("label") or it.get("target"),
                "status": st,
                "progress": float(it.get("progress") or (100.0 if st == "completed" else 0.0)),
                "speed": it.get("note") or "",
                "file_path": str(svc.TG_DOWNLOAD_DIR),
                "error_msg": it.get("note") if st == "failed" else "",
                "created_at": it.get("added_at") or it.get("started_at") or "",
                "updated_at": it.get("finished_at") or it.get("started_at") or it.get("added_at") or "",
            })
    return out
