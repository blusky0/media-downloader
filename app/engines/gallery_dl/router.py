"""Gallery-DL 引擎 API 路由。"""
from __future__ import annotations

import re
import time
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from . import service as svc

router = APIRouter(prefix="/api/engines/gallery_dl", tags=["gallery_dl"])


class QueueAddReq(BaseModel):
    urls: str
    mode: str = "auto"  # auto | full | ytdl | audio
    use_proxy: bool = True


class QueueCancelReq(BaseModel):
    id: str


class SubAddReq(BaseModel):
    url: str
    label: str = ""
    run_now: bool = True


class SubIdReq(BaseModel):
    id: str


class CookiesUpdateReq(BaseModel):
    content: str


@router.get("/state")
async def get_state() -> dict[str, Any]:
    import gallery_dl
    import yt_dlp

    with svc.STATE_LOCK:
        next_ts = float(svc.SUBS_STATE.get("next_sync_at") or time.time())
        return {
            "current": svc.QUEUE_STATE["current"],
            "pending": svc.QUEUE_STATE["pending"],
            "history": svc.QUEUE_STATE["history"][:40],
            "initialized_count": len(svc.QUEUE_STATE["initialized_creators"]),
            "initialized_creators": list(svc.QUEUE_STATE["initialized_creators"].values()),
            "subscriptions": svc.SUBS_STATE["items"],
            "last_sync_at": svc.SUBS_STATE.get("last_sync_at") or "尚未执行",
            "next_sync_at": datetime.fromtimestamp(next_ts).strftime("%Y-%m-%d %H:%M:%S"),
            "next_sync_in_sec": max(0, int(next_ts - time.time())),
            "cookie": svc.check_cookie_status(),
            "storage": svc.get_storage_stats(),
            "versions": {
                "gallery_dl": gallery_dl.version.__version__,
                "yt_dlp": yt_dlp.version.__version__,
            },
        }


@router.post("/queue/add")
async def queue_add(req: QueueAddReq) -> dict[str, Any]:
    mode = req.mode if req.mode in {"auto", "full", "ytdl", "audio"} else "auto"
    urls = [line.strip() for line in re.split(r"[\r\n]+", req.urls or "") if line.strip()]
    if not urls:
        raise HTTPException(status_code=400, detail="请输入至少一个有效链接")
    return {"success": True, **svc.enqueue_urls(urls, mode=mode, source="manual", use_proxy=req.use_proxy)}


@router.post("/queue/cancel")
async def queue_cancel(req: QueueCancelReq) -> dict[str, Any]:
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
    svc.append_log("INFO", f"已清空待下载队列（共移出 {cnt} 项）")
    return {"success": True, "cleared": cnt}


@router.post("/subscriptions/add")
async def subs_add(req: SubAddReq) -> dict[str, Any]:
    urls = [line.strip() for line in re.split(r"[\r\n]+", req.url or "") if line.strip()]
    if not urls:
        raise HTTPException(status_code=400, detail="请输入 X 列表或博主链接")
    added = []
    with svc.STATE_LOCK:
        existing = {s["url"].rstrip("/").lower() for s in svc.SUBS_STATE["items"]}
        for r in urls:
            u = svc.normalize_url(r)
            if not u or u.rstrip("/").lower() in existing:
                continue
            kind, key = svc.classify_url(u)
            if kind == "list":
                lid = key.split(":", 1)[1]
                u, default_label = f"https://x.com/i/lists/{lid}", f"X列表 #{lid}"
            elif kind == "following":
                default_label = f"@{key.split(':', 1)[1]} 的关注"
            elif kind == "user":
                default_label = f"@{key}" if not key.startswith("id:") else key
            else:
                default_label = u
            item = {
                "id": uuid.uuid4().hex[:10],
                "url": u,
                "kind": kind,
                "label": req.label.strip() if (req.label.strip() and len(urls) == 1) else default_label,
                "enabled": True,
                "added_at": svc.now_str(),
                "last_checked_at": None,
                "last_member_count": None,
            }
            svc.SUBS_STATE["items"].append(item)
            existing.add(u.rstrip("/").lower())
            added.append(item)
        svc.save_subs_state()
    if added and req.run_now:
        svc.enqueue_urls([x["url"] for x in added], mode="auto", source="subscription")
    return {"success": True, "added": len(added)}


@router.post("/subscriptions/toggle")
async def subs_toggle(req: SubIdReq) -> dict[str, Any]:
    with svc.STATE_LOCK:
        for s in svc.SUBS_STATE["items"]:
            if s["id"] == req.id:
                s["enabled"] = not s.get("enabled", True)
                svc.save_subs_state()
                return {"success": True, "enabled": s["enabled"]}
    raise HTTPException(status_code=404, detail="未找到订阅项")


@router.post("/subscriptions/delete")
async def subs_delete(req: SubIdReq) -> dict[str, Any]:
    with svc.STATE_LOCK:
        before = len(svc.SUBS_STATE["items"])
        svc.SUBS_STATE["items"] = [s for s in svc.SUBS_STATE["items"] if s["id"] != req.id]
        svc.save_subs_state()
        return {"success": len(svc.SUBS_STATE["items"]) < before}


@router.post("/subscriptions/sync-now")
async def subs_sync_now() -> dict[str, Any]:
    return {"success": True, "enqueued": svc.trigger_subscriptions_sync("手动触发追更")}


@router.post("/cookies/update")
async def cookies_update(req: CookiesUpdateReq) -> dict[str, Any]:
    try:
        return {"success": True, "cookie": svc.update_cookies_text(req.content)}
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
        "engine_id": "gallery_dl",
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
                "engine_id": "gallery_dl",
                "engine_title": "X / Gallery-DL",
                "task_id": c["id"],
                "title": c["label"],
                "status": "downloading",
                "progress": 50.0,
                "speed": "串行执行中",
                "file_path": str(svc.DOWNLOAD_DIR),
                "error_msg": "",
                "log_tail": c["url"],
                "created_at": c.get("added_at") or c.get("started_at") or int(time.time()),
                "updated_at": int(time.time()),
            })
        for p in svc.QUEUE_STATE["pending"]:
            out.append({
                "engine_id": "gallery_dl",
                "engine_title": "X / Gallery-DL",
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
                "engine_id": "gallery_dl",
                "engine_title": "X / Gallery-DL",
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
