"""抖音 / TikTok 引擎 API 路由。"""
from __future__ import annotations

import time
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from . import service as svc

router = APIRouter(prefix="/api/engines/douyin", tags=["douyin"])


class DyQueueAddReq(BaseModel):
    urls: str
    mode: str = "auto"  # auto | full
    tab: str = "post"   # post | favorite


class DyCancelReq(BaseModel):
    id: str


class DySubAddReq(BaseModel):
    url: str
    label: str = ""
    run_now: bool = True


class DySubIdReq(BaseModel):
    id: str


class DyCookieReq(BaseModel):
    dy_cookie: str = ""
    tt_cookie: str = ""


@router.get("/state")
async def get_state() -> dict[str, Any]:
    with svc.STATE_LOCK:
        next_ts = float(svc.SUBS_STATE.get("next_sync_at") or time.time())
        return {
            "backend": svc.check_backend_health(),
            "cookie": svc.check_cookie_status(),
            "storage": svc.get_storage_stats(),
            "current": svc.QUEUE_STATE["current"],
            "pending": svc.QUEUE_STATE["pending"],
            "history": svc.QUEUE_STATE["history"][:40],
            "initialized_count": len(svc.QUEUE_STATE["initialized_creators"]),
            "subscriptions": svc.SUBS_STATE["items"],
            "last_sync_at": svc.SUBS_STATE.get("last_sync_at") or "尚未执行",
            "next_sync_at": datetime.fromtimestamp(next_ts).strftime("%Y-%m-%d %H:%M:%S"),
            "downloaded_total": len(svc.DOWNLOADED_IDS),
        }


@router.post("/queue/add")
async def queue_add(req: DyQueueAddReq) -> dict[str, Any]:
    mode = req.mode if req.mode in {"auto", "full"} else "auto"
    tab = req.tab if req.tab in {"post", "favorite"} else "post"
    res = svc.enqueue_inputs(req.urls, mode=mode, tab=tab, source="manual")
    if res["added"] == 0 and res["skipped"] == 0:
        raise HTTPException(status_code=400, detail="未识别到有效的抖音或 TikTok 链接")
    return {"success": True, **res}


@router.post("/queue/cancel")
async def queue_cancel(req: DyCancelReq) -> dict[str, Any]:
    res = svc.cancel_task(req.id)
    if not res.get("success"):
        raise HTTPException(status_code=404, detail=res.get("error", "未找到任务"))
    return res


@router.post("/queue/clear")
async def queue_clear() -> dict[str, Any]:
    with svc.STATE_LOCK:
        cnt = len(svc.QUEUE_STATE["pending"])
        svc.QUEUE_STATE["pending"] = []
        svc.save_queue_state()
    svc.append_log("INFO", f"已清空抖音待下载队列（共移出 {cnt} 项）")
    return {"success": True, "cleared": cnt}


@router.post("/subscriptions/add")
async def subs_add(req: DySubAddReq) -> dict[str, Any]:
    items = svc.extract_inputs(req.url)
    if not items:
        raise HTTPException(status_code=400, detail="请输入抖音博主主页链接或分享口令")
    added = []
    for raw_u in items:
        resolved = svc._resolve_short_url(raw_u)
        kind, sec_uid, default_label = svc.classify_target(resolved)
        if kind != "douyin_account":
            continue
        norm_url = f"https://www.douyin.com/user/{sec_uid}"
        with svc.STATE_LOCK:
            existing = {s.get("sec_user_id") for s in svc.SUBS_STATE["items"]}
            if sec_uid in existing:
                continue
            item = {
                "id": uuid.uuid4().hex[:10],
                "url": norm_url,
                "sec_user_id": sec_uid,
                "label": req.label.strip() if (req.label.strip() and len(items) == 1) else default_label,
                "enabled": True,
                "added_at": svc.now_str(),
                "last_checked_at": None,
                "last_count": None,
            }
            svc.SUBS_STATE["items"].append(item)
            svc.save_subs_state()
            added.append(item)
    if not added:
        raise HTTPException(status_code=400, detail="未识别到新的抖音博主主页链接（或已在订阅列表中）")
    if req.run_now:
        svc.enqueue_inputs("\n".join(x["url"] for x in added), mode="auto", tab="post", source="subscription")
    return {"success": True, "added": len(added)}


@router.post("/subscriptions/toggle")
async def subs_toggle(req: DySubIdReq) -> dict[str, Any]:
    with svc.STATE_LOCK:
        for s in svc.SUBS_STATE["items"]:
            if s["id"] == req.id:
                s["enabled"] = not s.get("enabled", True)
                svc.save_subs_state()
                return {"success": True, "enabled": s["enabled"]}
    raise HTTPException(status_code=404, detail="未找到订阅博主")


@router.post("/subscriptions/delete")
async def subs_delete(req: DySubIdReq) -> dict[str, Any]:
    with svc.STATE_LOCK:
        before = len(svc.SUBS_STATE["items"])
        svc.SUBS_STATE["items"] = [s for s in svc.SUBS_STATE["items"] if s["id"] != req.id]
        svc.save_subs_state()
        return {"success": len(svc.SUBS_STATE["items"]) < before}


@router.post("/subscriptions/sync-now")
async def subs_sync_now() -> dict[str, Any]:
    return {"success": True, "enqueued": svc.trigger_subscriptions_sync("手动触发追更")}


@router.post("/cookies/update")
async def cookies_update(req: DyCookieReq) -> dict[str, Any]:
    try:
        return {"success": True, "cookie": svc.update_cookies(req.dy_cookie, req.tt_cookie)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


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
        "engine_id": "douyin",
        "active": active,
        "completed": done,
        "failed": failed,
        "download_dir": str(svc.DOWNLOAD_DIR),
    }


def get_unified_tasks() -> list[dict[str, Any]]:
    status_map = {"pending": "queued", "done": "completed", "aborted": "canceled", "failed": "failed"}
    out: list[dict[str, Any]] = []
    with svc.STATE_LOCK:
        if svc.QUEUE_STATE.get("current"):
            c = svc.QUEUE_STATE["current"]
            out.append({
                "engine_id": "douyin",
                "engine_title": "抖音 / TikTok",
                "task_id": c["id"],
                "title": c["label"],
                "status": "downloading",
                "progress": float(c.get("progress") or 0),
                "speed": c.get("note") or "执行中",
                "file_path": str(svc.DOWNLOAD_DIR),
                "error_msg": "",
                "log_tail": c["url"],
                "created_at": c.get("added_at") or c.get("started_at") or int(time.time()),
                "updated_at": int(time.time()),
            })
        for p in svc.QUEUE_STATE["pending"]:
            out.append({
                "engine_id": "douyin",
                "engine_title": "抖音 / TikTok",
                "task_id": p["id"],
                "title": p["label"],
                "status": "queued",
                "progress": 0.0,
                "speed": "",
                "file_path": str(svc.DOWNLOAD_DIR),
                "error_msg": "",
                "log_tail": p["url"],
                "created_at": p.get("added_at") or int(time.time()),
                "updated_at": int(time.time()),
            })
        for h in svc.QUEUE_STATE["history"][:30]:
            st = status_map.get(h.get("status", ""), h.get("status", "unknown"))
            out.append({
                "engine_id": "douyin",
                "engine_title": "抖音 / TikTok",
                "task_id": h["id"],
                "title": h["label"],
                "status": st,
                "progress": 100.0 if st == "completed" else 0.0,
                "speed": h.get("note") or "",
                "file_path": str(svc.DOWNLOAD_DIR),
                "error_msg": h.get("note") or "" if st == "failed" else "",
                "log_tail": h["url"],
                "created_at": h.get("added_at") or h.get("started_at") or "",
                "updated_at": h.get("finished_at") or h.get("started_at") or h.get("added_at") or "",
            })
    return out
