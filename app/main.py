"""Media Downloader 统一入口：插件化多引擎下载中心。"""
from __future__ import annotations

import asyncio
import inspect
import re
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Form, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.core.config import DOWNLOAD_ROOT, is_disk_below_redline, load_global_settings, save_global_settings
from app.core.cookiecloud import sync_from_cookiecloud
from app.core.ingest import ingest_text
from app.core.media_browser import router as media_browser_router
from app.core.registry import list_engines, register_engine
from app.engines.douyin import ENGINE as DY_ENGINE
from app.engines.gallery_dl import ENGINE as GDL_ENGINE
from app.engines.gallery_dl import service as gdl_svc
from app.engines.generic import ENGINE as GENERIC_ENGINE
from app.engines.happy_capy import ENGINE as HC_ENGINE
from app.engines.podcast import ENGINE as PODCAST_ENGINE
from app.engines.telegram import ENGINE as TG_ENGINE
from app.engines.video_subs import ENGINE as VIDEO_SUBS_ENGINE
from app.engines.weibo import ENGINE as WEIBO_ENGINE

STATIC_DIR = Path(__file__).parent / "static"
VERSION_FILE = Path(__file__).parent.parent / "VERSION"


def _read_app_version() -> str:
    """读取仓库根目录 VERSION 文件作为统一应用版本号（默认 1.0，后续按 0.1 递增）。"""
    try:
        v = VERSION_FILE.read_text(encoding="utf-8").strip()
        if v:
            return v
    except Exception:
        pass
    return "1.0"


APP_VERSION = _read_app_version()

# 注册下载引擎（未来新增下载器只需在此处加一行）
register_engine(HC_ENGINE)
register_engine(VIDEO_SUBS_ENGINE)
register_engine(PODCAST_ENGINE)
register_engine(WEIBO_ENGINE)
register_engine(TG_ENGINE)
register_engine(GDL_ENGINE)
register_engine(DY_ENGINE)
register_engine(GENERIC_ENGINE)


@asynccontextmanager
async def lifespan(_: FastAPI):
    for eng in list_engines():
        if eng.startup:
            res = eng.startup()
            if inspect.isawaitable(res):
                await res
    try:
        yield
    finally:
        for eng in list_engines():
            if eng.shutdown:
                res = eng.shutdown()
                if inspect.isawaitable(res):
                    await res


app = FastAPI(title="Media Downloader 统一媒体下载中心", version=APP_VERSION, lifespan=lifespan)

for _eng in list_engines():
    app.include_router(_eng.router)
app.include_router(media_browser_router)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.middleware("http")
async def no_cache_static_middleware(request: Request, call_next):
    response = await call_next(request)
    p = request.url.path
    if p == "/" or p.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


class GlobalSettingsUpdate(BaseModel):
    proxy_url: str | None = None
    hc_widgets_url: str | None = None
    hc_max_concurrent: int | None = None
    hc_segment_threads: int | None = None
    hc_search_concurrency: int | None = None
    hc_search_timeout_sec: int | None = None
    hc_batch_soft_limit: int | None = None
    hc_min_free_gb: int | None = None
    global_min_free_gb: int | None = None
    hc_folder_template: str | None = None
    hc_pc_transcode_enabled: bool | None = None
    hc_pc_transcode_url: str | None = None
    hc_pc_transcode_token: str | None = None
    hc_pc_wol_mac: str | None = None
    hc_pc_wol_broadcast: str | None = None
    generic_max_concurrent: int | None = None
    generic_default_proxy: bool | None = None
    generic_subdir: str | None = None
    cookiecloud_url: str | None = None
    cookiecloud_uuid: str | None = None
    cookiecloud_password: str | None = None
    cookiecloud_auto_sync: bool | None = None
    cookiecloud_clear_password: bool | None = None
    emby_nfo_enabled: bool | None = None
    ingest_token: str | None = None
    podcast_output_mode: str | None = None
    tg_api_id: str | None = None
    tg_api_hash: str | None = None
    tg_clear_api_hash: bool | None = None


class CookieCloudSyncRequest(BaseModel):
    targets: list[str] | None = None
    url: str | None = None
    uuid: str | None = None
    password: str | None = None


class IngestRequest(BaseModel):
    text: str = ""
    url: str = ""
    target: str = "auto"
    media_filter: str = "all"
    book_name: str = ""
    token: str = ""


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    icon_path = STATIC_DIR / "favicon.svg"
    if icon_path.exists():
        return FileResponse(str(icon_path), media_type="image/svg+xml")
    return JSONResponse({}, status_code=404)


@app.get("/")
async def index() -> HTMLResponse:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    css_ver = int((STATIC_DIR / "style.css").stat().st_mtime) if (STATIC_DIR / "style.css").exists() else 1
    js_ver = int((STATIC_DIR / "app.js").stat().st_mtime) if (STATIC_DIR / "app.js").exists() else 1
    ico_ver = int((STATIC_DIR / "favicon.svg").stat().st_mtime) if (STATIC_DIR / "favicon.svg").exists() else 1
    html = (
        html.replace("/static/style.css?v=20261225", f"/static/style.css?v={css_ver}")
        .replace("/static/app.js?v=20261225", f"/static/app.js?v={js_ver}")
        .replace("/static/favicon.svg?v=20261225", f"/static/favicon.svg?v={ico_ver}")
    )
    html = html.replace('href="/static/style.css"', f'href="/static/style.css?v={css_ver}"').replace(
        'src="/static/app.js"', f'src="/static/app.js?v={js_ver}"'
    )
    html = re.sub(
        r'(<span[^>]*id="appVersion"[^>]*>).*?(</span>)',
        rf"\g<1>v{APP_VERSION}\g<2>",
        html,
    )
    return HTMLResponse(content=html)


@app.get("/api/health")
async def health() -> dict[str, Any]:
    disk = await asyncio.to_thread(shutil.disk_usage, str(DOWNLOAD_ROOT)) if DOWNLOAD_ROOT.exists() else None
    summaries = [e.get_summary() for e in list_engines() if e.get_summary]
    total_active = sum(int(s.get("active") or 0) for s in summaries)
    below_redline, _, redline_gb = await asyncio.to_thread(is_disk_below_redline, DOWNLOAD_ROOT)
    return {
        "ok": True,
        "version": APP_VERSION,
        "download_root": str(DOWNLOAD_ROOT),
        "free_gb": round(disk.free / (1024**3), 1) if disk else 0,
        "global_min_free_gb": redline_gb,
        "disk_redline_paused": below_redline,
        "active_total": total_active,
        "engines": summaries,
    }


@app.get("/api/engines")
async def engines_meta() -> dict[str, Any]:
    return {
        "engines": [
            {
                "engine_id": e.engine_id,
                "title": e.title,
                "description": e.description,
                "default_dir": e.default_dir,
            }
            for e in list_engines()
        ]
    }


@app.get("/api/settings")
async def get_settings() -> dict[str, Any]:
    return load_global_settings()


@app.post("/api/settings")
async def update_settings(req: GlobalSettingsUpdate) -> dict[str, Any]:
    return save_global_settings(req.model_dump(exclude_none=True))


# ---------- 跨设备界面偏好同步（PC ↔ 手机端共享） ----------
import json as _json
import threading as _threading
from app.core.config import MD_CONFIG_DIR as _MD_CONFIG_DIR

_UI_PREFS_PATH = _MD_CONFIG_DIR / "ui_prefs.json"
_UI_PREFS_LOCK = _threading.Lock()


class UiPrefsUpdate(BaseModel):
    hc_provider_order: list[str] | None = None
    fields: dict[str, Any] | None = None
    hc_last: dict[str, Any] | None = None


def _read_ui_prefs() -> dict[str, Any]:
    with _UI_PREFS_LOCK:
        if _UI_PREFS_PATH.exists():
            try:
                data = _json.loads(_UI_PREFS_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return {
                        "hc_provider_order": [str(x) for x in (data.get("hc_provider_order") or []) if str(x).strip()],
                        "fields": dict(data.get("fields") or {}),
                        "hc_last": dict(data.get("hc_last") or {}),
                    }
            except Exception:
                pass
        return {"hc_provider_order": [], "fields": {}, "hc_last": {}}


def _write_ui_prefs(patch: dict[str, Any]) -> dict[str, Any]:
    with _UI_PREFS_LOCK:
        cur = {"hc_provider_order": [], "fields": {}, "hc_last": {}}
        if _UI_PREFS_PATH.exists():
            try:
                raw = _json.loads(_UI_PREFS_PATH.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    cur["hc_provider_order"] = [str(x) for x in (raw.get("hc_provider_order") or []) if str(x).strip()]
                    cur["fields"] = dict(raw.get("fields") or {})
                    cur["hc_last"] = dict(raw.get("hc_last") or {})
            except Exception:
                pass
        if patch.get("hc_provider_order") is not None:
            seen: set[str] = set()
            clean_order: list[str] = []
            for x in patch["hc_provider_order"]:
                s = str(x or "").strip()
                if s and s not in seen:
                    seen.add(s)
                    clean_order.append(s)
            cur["hc_provider_order"] = clean_order
        if isinstance(patch.get("fields"), dict):
            cur["fields"].update(patch["fields"])
        if isinstance(patch.get("hc_last"), dict):
            cur["hc_last"].update(patch["hc_last"])
        _MD_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        tmp = _UI_PREFS_PATH.with_suffix(".json.tmp")
        tmp.write_text(_json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(_UI_PREFS_PATH)
        return cur


@app.get("/api/ui-prefs")
async def get_ui_prefs() -> dict[str, Any]:
    return _read_ui_prefs()


@app.post("/api/ui-prefs")
async def update_ui_prefs(req: UiPrefsUpdate) -> dict[str, Any]:
    return _write_ui_prefs(req.model_dump(exclude_none=True))


@app.post("/api/cookiecloud/sync")
async def cookiecloud_sync(req: CookieCloudSyncRequest | None = None) -> JSONResponse:
    body = req or CookieCloudSyncRequest()
    try:
        res = await run_in_threadpool(
            sync_from_cookiecloud,
            targets=body.targets,
            url=body.url,
            uuid=body.uuid,
            password=body.password,
        )
        return JSONResponse(res)
    except ValueError as exc:
        return JSONResponse({"ok": False, "detail": str(exc), "error": str(exc)}, status_code=400)
    except Exception as exc:
        msg = f"CookieCloud 同步异常: {exc}"
        return JSONResponse({"ok": False, "detail": msg, "error": msg}, status_code=502)


@app.post("/api/ingest")
async def api_ingest(req: IngestRequest, request: Request) -> JSONResponse:
    """统一快捷投递入口（支持 iOS 快捷指令与混合分享口令自动分流）。"""
    settings = load_global_settings(include_secrets=True)
    expected_token = str(settings.get("ingest_token") or "").strip()
    supplied = (req.token or request.headers.get("X-Ingest-Token") or request.query_params.get("token") or "").strip()
    if expected_token and supplied != expected_token:
        return JSONResponse({"ok": False, "detail": "投递密钥校验失败", "error": "投递密钥校验失败"}, status_code=401)
    raw = (req.text or req.url or "").strip()
    if not raw:
        return JSONResponse({"ok": False, "detail": "请传入 text 或 url 参数", "error": "缺少链接内容"}, status_code=400)
    try:
        res = await run_in_threadpool(
            ingest_text,
            text=raw,
            target_hint=req.target,
            media_filter=req.media_filter,
            book_name=req.book_name,
        )
        return JSONResponse(res)
    except ValueError as exc:
        return JSONResponse({"ok": False, "detail": str(exc), "error": str(exc)}, status_code=400)
    except Exception as exc:
        msg = f"智能投递失败: {exc}"
        return JSONResponse({"ok": False, "detail": msg, "error": msg}, status_code=500)


def _parse_task_ts(val: Any) -> int:
    """将各种格式的时间（Unix 秒/毫秒、YYYY-MM-DD HH:MM:SS、ISO 字符串）统一解析为 Unix 秒。"""
    if val is None or val == "":
        return 0
    if isinstance(val, (int, float)):
        ts = int(val)
        return ts // 1000 if ts > 10_000_000_000 else max(ts, 0)
    s = str(val).strip()
    if not s:
        return 0
    if s.isdigit():
        ts = int(s)
        return ts // 1000 if ts > 10_000_000_000 else max(ts, 0)
    from datetime import datetime as _dt
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return int(_dt.strptime(s[:19], fmt).timestamp())
        except ValueError:
            continue
    return 0


@app.get("/api/tasks/unified")
async def unified_tasks(
    engine: str = Query("all"),
    status: str = Query("all"),
) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for e in list_engines():
        if engine != "all" and e.engine_id != engine:
            continue
        if e.get_unified_tasks:
            items.extend(e.get_unified_tasks())
    if status != "all":
        items = [x for x in items if x.get("status") == status]
    for it in items:
        c_ts = _parse_task_ts(it.get("created_at"))
        u_ts = _parse_task_ts(it.get("updated_at"))
        if c_ts == 0 and u_ts > 0:
            c_ts = u_ts
        if u_ts == 0 and c_ts > 0:
            u_ts = c_ts
        it["created_at"] = c_ts
        it["updated_at"] = u_ts
        if "engine_id" not in it and "engine" in it:
            it["engine_id"] = it["engine"]
    # 进行中/排队中置顶，其余全部（成功/失败/取消）严格按最新时间倒序排列
    active_states = {"downloading": 0, "resolving": 1, "queued": 2}
    items.sort(
        key=lambda x: (
            0 if str(x.get("status")) in active_states else 1,
            active_states.get(str(x.get("status")), 9),
            -max(int(x.get("updated_at") or 0), int(x.get("created_at") or 0)),
        )
    )
    return {"tasks": items}


@app.post("/gallery-dl/q")
async def legacy_gdl_submit(
    url: str = Form(""),
    video_opts: str = Form("none-selected", alias="video-opts"),
) -> JSONResponse:
    """兼容旧版 /gallery-dl/q POST 表单提交与浏览器书签插件。"""
    raw = (url or "").strip()
    if not raw:
        return JSONResponse({"success": False, "error": "缺少 url 参数"}, status_code=400)
    mode_map = {"none-selected": "auto", "download-video": "ytdl", "extract-audio": "audio"}
    mode = mode_map.get(video_opts, "auto")
    urls = [line.strip() for line in re.split(r"[\r\n]+", raw) if line.strip()]
    res = gdl_svc.enqueue_urls(urls, mode=mode, source="manual")
    return JSONResponse({"success": True, "url": raw, **res})
