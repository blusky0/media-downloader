"""通用下载测试引擎 API 路由。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.core.config import GENERIC_DOWNLOAD_DIR

from . import service as svc

router = APIRouter(prefix="/api/engines/generic", tags=["generic"])
manager = svc.GenericDownloadManager()


class GenericAddReq(BaseModel):
    url: str
    mode: str = "auto"  # auto | m3u8 | direct | ytdlp | audio
    title: str = ""
    subdir: str = ""
    use_proxy: bool = True
    no_playlist: bool = True
    referer: str = ""


@router.get("/tasks")
async def get_tasks() -> dict[str, Any]:
    return {"tasks": svc.list_tasks(100), "default_dir": str(GENERIC_DOWNLOAD_DIR)}


@router.post("/tasks/add")
async def add_task(req: GenericAddReq) -> dict[str, Any]:
    try:
        task = svc.add_task(
            url=req.url,
            mode=req.mode,
            title=req.title,
            subdir=req.subdir,
            use_proxy=req.use_proxy,
            no_playlist=req.no_playlist,
            referer=req.referer,
        )
        return {"success": True, "task": task}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.post("/tasks/{tid}/retry")
async def retry_task(tid: int) -> dict[str, Any]:
    svc.update_task(tid, status="queued", progress=0, speed="", error_msg="", log_tail="")
    return {"ok": True}


@router.post("/tasks/{tid}/cancel")
async def cancel_task(tid: int) -> dict[str, Any]:
    manager.cancel(tid)
    return {"ok": True}


@router.delete("/tasks/{tid}")
async def remove_task(tid: int) -> dict[str, Any]:
    svc.delete_task(tid)
    return {"ok": True}


def startup() -> None:
    manager.start()


async def shutdown() -> None:
    await manager.stop()


def get_summary() -> dict[str, Any]:
    rows = svc.list_tasks(200)
    return {
        "engine_id": "generic",
        "active": sum(1 for r in rows if r["status"] in ("queued", "downloading")),
        "completed": sum(1 for r in rows if r["status"] == "completed"),
        "failed": sum(1 for r in rows if r["status"] == "failed"),
        "download_dir": str(GENERIC_DOWNLOAD_DIR),
    }


def get_unified_tasks() -> list[dict[str, Any]]:
    rows = svc.list_tasks(50)
    return [
        {
            "engine_id": "generic",
            "engine_title": "通用下载",
            "task_id": r["id"],
            "title": r["title"] or r["url"][:50],
            "status": r["status"],
            "progress": float(r.get("progress") or 0),
            "speed": r.get("speed") or "",
            "file_path": r.get("file_path") or "",
            "error_msg": r.get("error_msg") or "",
            "log_tail": r.get("log_tail") or "",
            "created_at": r.get("created_at") or r.get("updated_at") or 0,
            "updated_at": r.get("updated_at") or r.get("created_at") or 0,
        }
        for r in rows
    ]
