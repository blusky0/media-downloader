"""Telegram 频道 / 群组媒体归档引擎（基于 Telethon 单线程 asyncio 专用循环）。"""
from __future__ import annotations

import asyncio
import random
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Coroutine, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import python_socks
from telethon import TelegramClient
from telethon.errors import FloodWaitError, SessionPasswordNeededError
from telethon.tl.functions.auth import ResendCodeRequest
from telethon.tl.types import DocumentAttributeFilename

from app.core.config import (
    DEFAULT_PROXY_URL,
    DEFAULT_SOCKS5_PROXY,
    TG_CONFIG_DIR,
    TG_DOWNLOAD_DIR,
    load_global_settings,
    save_global_settings,
)
from app.core.media_meta import (
    append_engine_log,
    consolidate_same_title,
    format_date_ymd,
    get_dir_storage_stats,
    load_json_state,
    now_str,
    sanitize_name,
    save_json_state,
    unique_dest_path,
    write_video_nfo,
)

SESSION_BASE = TG_CONFIG_DIR / "tg_user"
QUEUE_FILE = TG_CONFIG_DIR / "queue_state.json"
SUBS_FILE = TG_CONFIG_DIR / "subscriptions.json"
AUTH_META_FILE = TG_CONFIG_DIR / "auth_meta.json"
ARCHIVED_IDS_FILE = TG_CONFIG_DIR / "archived_msg_ids.json"
LOG_FILE = TG_CONFIG_DIR / "telegram.log"
_GENERIC_TG_NAME_RE = re.compile(
    r"^(?:photo|video|img|image|file|doc|document|media|clip|animation|sticker|IMG|VID|DSC|PXL|Screenshot)[_-]?\d*$|^video\d+$|^\d+$",
    re.IGNORECASE,
)

SYNC_MIN_SEC = 12 * 3600
SYNC_MAX_SEC = 18 * 3600

STATE_LOCK = threading.RLock()
LOG_LOCK = threading.Lock()
QUEUE_STATE: Dict[str, Any] = {"current": None, "pending": [], "history": []}
SUBS_STATE: Dict[str, Any] = {"last_sync_at": None, "next_sync_at": 0.0, "items": []}
AUTH_META: Dict[str, Any] = {"phone": "", "user_name": "", "username": "", "proxy_override": ""}

_LOOP: Optional[asyncio.AbstractEventLoop] = None
_LOOP_READY = threading.Event()
_WAKEUP_ASYNC: Optional[asyncio.Event] = None
_CLIENT: Optional[TelegramClient] = None
_CLIENT_KEY: Tuple[str, str, str] = ("", "", "")
_PENDING_CODE_HASH: str = ""
_PENDING_PHONE: str = ""
_LAST_SENT_HINT: str = ""
_NEED_2FA: bool = False
_ABORT_CURRENT = False
_STARTED = False


def append_log(level: str, msg: str) -> None:
    append_engine_log(LOG_FILE, LOG_LOCK, level, msg)


def _save_queue() -> None:
    save_json_state(QUEUE_FILE, QUEUE_STATE)


def _save_subs() -> None:
    save_json_state(SUBS_FILE, SUBS_STATE)


def _save_auth_meta() -> None:
    save_json_state(AUTH_META_FILE, AUTH_META)


def _parse_proxy(proxy_str: str) -> Optional[Tuple[Any, ...]]:
    raw = (proxy_str or "").strip()
    if not raw or raw.lower() in {"none", "off", "direct"}:
        return None
    if ":" not in raw:
        raise ValueError("代理地址格式无效（缺少端口），例如 socks5://127.0.0.1:1080；若无需覆盖请留空")
    parsed = urlparse(raw if "://" in raw else f"http://{raw}")
    host = parsed.hostname
    port = parsed.port
    if not host or not port:
        raise ValueError("代理地址格式无效，例如 http://127.0.0.1:7890 或 socks5://127.0.0.1:1080")
    scheme = (parsed.scheme or "http").lower()
    ptype = python_socks.ProxyType.SOCKS5 if scheme.startswith("socks") else python_socks.ProxyType.HTTP
    if parsed.username and parsed.password:
        return (ptype, host, int(port), True, parsed.username, parsed.password)
    return (ptype, host, int(port))


def _effective_proxy() -> str:
    ovr = str(AUTH_META.get("proxy_override") or "").strip()
    if ovr.lower() in {"none", "off", "direct"}:
        return ""
    if ovr.lower() == "socks5":
        if DEFAULT_SOCKS5_PROXY:
            return DEFAULT_SOCKS5_PROXY
        base_host = urlparse(str(load_global_settings(include_secrets=True).get("proxy_url") or DEFAULT_PROXY_URL)).hostname or "127.0.0.1"
        return f"socks5://{base_host}:1080"
    if ovr and ovr.lower() != "global":
        try:
            _parse_proxy(ovr)
            return ovr
        except ValueError:
            # 清理历史误填的无效代理覆盖值，回退使用全局代理
            AUTH_META["proxy_override"] = ""
            _save_auth_meta()
    return str(load_global_settings(include_secrets=True).get("proxy_url") or "").strip()


def _describe_sent_type(sent: Any) -> str:
    tname = type(getattr(sent, "type", None)).__name__
    if "App" in tname:
        return "验证码已发往你已登录的 Telegram 客户端对话（来自官方账号 Telegram），请打开手机或电脑端 Telegram 查看消息；若所有设备都已退出，可点「改用短信重发」"
    if "Sms" in tname:
        return "短信验证码已发送至手机，请查收短信（如被拦截可检查垃圾短信箱）"
    if "Fragment" in tname:
        return "验证码已发送至 Fragment 匿名号码绑定平台，请前往 Fragment 查看"
    if "Call" in tname or "Flash" in tname:
        return "Telegram 正在发起语音/闪信验证，请注意来电显示"
    return f"验证码已发送（通道: {tname}），请查收 Telegram 官方消息或短信"


async def _get_client() -> TelegramClient:
    global _CLIENT, _CLIENT_KEY
    settings = load_global_settings(include_secrets=True)
    api_id_str = str(settings.get("tg_api_id") or "").strip()
    api_hash = str(settings.get("tg_api_hash") or "").strip()
    if not api_id_str or not api_hash:
        raise ValueError("请先填写 Telegram API ID 和 API Hash（可在 my.telegram.org 申请）")
    try:
        api_id = int(api_id_str)
    except ValueError as exc:
        raise ValueError("Telegram API ID 必须为纯数字") from exc

    proxy_str = _effective_proxy()
    cur_key = (str(api_id), api_hash, proxy_str)
    if _CLIENT is not None and _CLIENT_KEY != cur_key:
        try:
            await _CLIENT.disconnect()
        except Exception:
            pass
        _CLIENT = None

    if _CLIENT is None:
        TG_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        proxy_cfg = _parse_proxy(proxy_str)
        _CLIENT = TelegramClient(
            str(SESSION_BASE),
            api_id,
            api_hash,
            proxy=proxy_cfg,
            connection_retries=3,
            timeout=20,
        )
        _CLIENT_KEY = cur_key

    if not _CLIENT.is_connected():
        await _CLIENT.connect()
    return _CLIENT


def _run_in_tg_loop(coro: Coroutine[Any, Any, Any], timeout: float = 40.0) -> Any:
    _LOOP_READY.wait(timeout=10.0)
    assert _LOOP is not None
    fut = asyncio.run_coroutine_threadsafe(coro, _LOOP)
    return fut.result(timeout=timeout)


async def _auth_status_coro() -> Dict[str, Any]:
    settings = load_global_settings(include_secrets=True)
    has_creds = bool(str(settings.get("tg_api_id") or "").strip() and str(settings.get("tg_api_hash") or "").strip())
    proxy_now = _effective_proxy()
    if not has_creds:
        return {
            "status": "unconfigured",
            "authorized": False,
            "has_api_creds": False,
            "proxy": proxy_now,
            "message": "请先配置 API ID 与 API Hash",
        }
    if _NEED_2FA:
        return {"status": "need_password", "authorized": False, "has_api_creds": True, "proxy": proxy_now, "message": "已开启两步验证，请输入云密码"}
    if _PENDING_CODE_HASH:
        return {"status": "code_sent", "authorized": False, "has_api_creds": True, "proxy": proxy_now, "message": _LAST_SENT_HINT or f"验证码已发送至 {_PENDING_PHONE}，请输入验证码"}
    session_file = Path(f"{SESSION_BASE}.session")
    if not session_file.exists():
        # 尚未生成会话文件时不阻塞前端 3 秒轮询，直接返回待登录状态
        return {"status": "need_login", "authorized": False, "has_api_creds": True, "proxy": proxy_now, "message": "凭据就绪，请输入手机号并发送验证码"}
    try:
        client = await asyncio.wait_for(_get_client(), timeout=10.0)
        if await asyncio.wait_for(client.is_user_authorized(), timeout=6.0):
            me = await asyncio.wait_for(client.get_me(), timeout=6.0)
            name = " ".join(x for x in (getattr(me, "first_name", ""), getattr(me, "last_name", "")) if x).strip() or "Telegram用户"
            uname = getattr(me, "username", "") or ""
            AUTH_META["user_name"] = name
            AUTH_META["username"] = uname
            _save_auth_meta()
            return {
                "status": "authorized",
                "authorized": True,
                "has_api_creds": True,
                "user_name": name,
                "username": uname,
                "proxy": proxy_now,
                "message": f"已登录：{name}" + (f" (@{uname})" if uname else ""),
            }
        return {"status": "need_login", "authorized": False, "has_api_creds": True, "proxy": proxy_now, "message": "会话未授权，请重新发送验证码登录"}
    except Exception as exc:
        return {
            "status": "error",
            "authorized": False,
            "has_api_creds": True,
            "proxy": proxy_now,
            "message": f"连接 Telegram 失败（请检查代理）: {exc}",
        }


def get_auth_status() -> Dict[str, Any]:
    try:
        return _run_in_tg_loop(_auth_status_coro(), timeout=15.0)
    except Exception as exc:
        return {"status": "error", "authorized": False, "has_api_creds": True, "proxy": _effective_proxy(), "message": f"状态检查超时: {exc}"}


def send_login_code(phone: str, api_id: str = "", api_hash: str = "", proxy_override: Optional[str] = None) -> Dict[str, Any]:
    global _PENDING_CODE_HASH, _PENDING_PHONE, _LAST_SENT_HINT, _NEED_2FA
    if api_id.strip() or api_hash.strip():
        patch: Dict[str, Any] = {}
        if api_id.strip():
            patch["tg_api_id"] = api_id.strip()
        if api_hash.strip():
            patch["tg_api_hash"] = api_hash.strip()
        save_global_settings(patch)
    if proxy_override is not None:
        ovr_val = proxy_override.strip()
        if ovr_val and ovr_val.lower() not in {"global", "socks5", "direct", "none", "off"}:
            _parse_proxy(ovr_val)
        AUTH_META["proxy_override"] = "" if ovr_val.lower() == "global" else ovr_val
        _save_auth_meta()

    ph = re.sub(r"\s+", "", phone or "")
    if not ph.startswith("+"):
        raise ValueError("手机号请带国际区号，例如 +8613800138000")

    async def _do():
        global _PENDING_CODE_HASH, _PENDING_PHONE, _LAST_SENT_HINT, _NEED_2FA
        client = await asyncio.wait_for(_get_client(), timeout=15.0)
        if await client.is_user_authorized():
            return {"authorized": True, "message": "当前会话已处于登录状态"}
        sent = await asyncio.wait_for(client.send_code_request(ph), timeout=15.0)
        _PENDING_CODE_HASH = sent.phone_code_hash
        _PENDING_PHONE = ph
        _NEED_2FA = False
        hint = _describe_sent_type(sent)
        _LAST_SENT_HINT = hint
        AUTH_META["phone"] = ph
        _save_auth_meta()
        append_log("INFO", f"Telegram 发码响应 ({type(getattr(sent, 'type', None)).__name__}): {hint}")
        return {"authorized": False, "code_sent": True, "send_type": type(getattr(sent, "type", None)).__name__, "message": hint}

    return _run_in_tg_loop(_do(), timeout=30.0)


def resend_login_code() -> Dict[str, Any]:
    async def _do():
        global _PENDING_CODE_HASH, _LAST_SENT_HINT
        if not _PENDING_PHONE or not _PENDING_CODE_HASH:
            raise ValueError("请先填写手机号并点击「1. 发送验证码」")
        client = await asyncio.wait_for(_get_client(), timeout=15.0)
        sent = await asyncio.wait_for(client(ResendCodeRequest(_PENDING_PHONE, _PENDING_CODE_HASH)), timeout=15.0)
        _PENDING_CODE_HASH = sent.phone_code_hash
        hint = _describe_sent_type(sent)
        _LAST_SENT_HINT = hint
        append_log("INFO", f"Telegram 重发验证码 ({type(getattr(sent, 'type', None)).__name__}): {hint}")
        return {"code_sent": True, "send_type": type(getattr(sent, "type", None)).__name__, "message": hint}

    return _run_in_tg_loop(_do(), timeout=25.0)


def verify_login(code: str = "", password: str = "") -> Dict[str, Any]:
    async def _do():
        global _PENDING_CODE_HASH, _NEED_2FA
        client = await _get_client()
        if await client.is_user_authorized():
            return await _auth_status_coro()
        if _NEED_2FA or (password.strip() and not code.strip()):
            if not password.strip():
                raise ValueError("请输入两步验证密码")
            await client.sign_in(password=password.strip())
            _NEED_2FA = False
            _PENDING_CODE_HASH = ""
            append_log("INFO", "Telegram 两步验证登录成功")
            return await _auth_status_coro()

        if not _PENDING_PHONE or not _PENDING_CODE_HASH:
            raise ValueError("请先点击「发送验证码」")
        if not code.strip():
            raise ValueError("请输入收到的验证码")
        try:
            await client.sign_in(phone=_PENDING_PHONE, code=code.strip(), phone_code_hash=_PENDING_CODE_HASH)
            _PENDING_CODE_HASH = ""
            _NEED_2FA = False
            append_log("INFO", "Telegram 账号登录成功")
        except SessionPasswordNeededError:
            _NEED_2FA = True
            append_log("INFO", "账号开启了两步验证，等待输入密码")
            if password.strip():
                await client.sign_in(password=password.strip())
                _NEED_2FA = False
                _PENDING_CODE_HASH = ""
                append_log("INFO", "Telegram 两步验证登录成功")
        return await _auth_status_coro()

    return _run_in_tg_loop(_do(), timeout=35.0)


def logout_session() -> Dict[str, Any]:
    async def _do():
        global _CLIENT, _PENDING_CODE_HASH, _PENDING_PHONE, _NEED_2FA
        if _CLIENT is not None:
            try:
                await _CLIENT.log_out()
            except Exception:
                pass
            _CLIENT = None
        for p in TG_CONFIG_DIR.glob("tg_user.session*"):
            try:
                p.unlink()
            except Exception:
                pass
        _PENDING_CODE_HASH = ""
        _PENDING_PHONE = ""
        _NEED_2FA = False
        AUTH_META.update({"phone": "", "user_name": "", "username": ""})
        _save_auth_meta()
        append_log("INFO", "已注销 Telegram 会话")
        return await _auth_status_coro()

    return _run_in_tg_loop(_do(), timeout=20.0)


def list_dialogs(limit: int = 80) -> List[Dict[str, Any]]:
    async def _do():
        client = await _get_client()
        if not await client.is_user_authorized():
            raise ValueError("Telegram 尚未登录，请先完成验证码登录")
        out: List[Dict[str, Any]] = []
        async for dlg in client.iter_dialogs(limit=limit):
            if not (dlg.is_channel or dlg.is_group):
                continue
            ent = dlg.entity
            uname = getattr(ent, "username", "") or ""
            out.append({
                "id": str(dlg.id),
                "target": f"@{uname}" if uname else str(dlg.id),
                "title": dlg.title or uname or str(dlg.id),
                "username": uname,
                "kind": "channel" if dlg.is_channel and not getattr(ent, "megagroup", False) else "group",
            })
        return out

    return _run_in_tg_loop(_do(), timeout=35.0)


def _normalize_target(raw: str) -> str:
    s = (raw or "").strip()
    if s.startswith(("https://t.me/", "http://t.me/")):
        path = urlparse(s).path.strip("/").split("/")[0]
        if path and not path.startswith("+"):
            return f"@{path}"
    return s


def enqueue_target(
    target: str,
    label: str = "",
    media_filter: str = "media",
    limit: int = 50,
    min_id: int = 0,
    source: str = "manual",
) -> Dict[str, Any]:
    norm = _normalize_target(target)
    if not norm:
        raise ValueError("请输入频道 @用户名、t.me 链接或会话 ID")
    mf = media_filter if media_filter in {"all", "media", "video", "photo"} else "media"
    lim = max(1, min(int(limit or 50), 1000))
    item = {
        "id": uuid.uuid4().hex[:10],
        "target": norm,
        "label": label.strip() or norm,
        "media_filter": mf,
        "limit": lim,
        "min_id": int(min_id or 0),
        "source": source,
        "status": "pending",
        "progress": 0.0,
        "note": "排队等待中",
        "added_at": now_str(),
    }
    with STATE_LOCK:
        QUEUE_STATE["pending"].append(item)
        _save_queue()
    append_log("INFO", f"已加入 Telegram 归档队列: {item['label']} (筛选={mf}, 上限={lim})")
    if _LOOP and _WAKEUP_ASYNC:
        _LOOP.call_soon_threadsafe(_WAKEUP_ASYNC.set)
    return item


def _match_media_filter(msg: Any, media_filter: str) -> Tuple[bool, str, str]:
    """返回 (是否命中, 媒体类别 photo|video|doc, 默认文件名)。"""
    if getattr(msg, "photo", None):
        return (media_filter in {"all", "media", "photo"}), "photo", f"photo_{msg.id}.jpg"
    doc = getattr(msg, "document", None)
    if not doc:
        return False, "", ""
    mime = str(getattr(doc, "mime_type", "") or "").lower()
    orig_name = ""
    for attr in getattr(doc, "attributes", []) or []:
        if isinstance(attr, DocumentAttributeFilename) and attr.file_name:
            orig_name = attr.file_name
            break
    is_video = mime.startswith("video/") or bool(getattr(msg, "video", None))
    is_image = mime.startswith("image/")
    if is_video:
        ok = media_filter in {"all", "media", "video"}
        return ok, "video", orig_name or f"video_{msg.id}.mp4"
    if is_image:
        ok = media_filter in {"all", "media", "photo"}
        return ok, "photo", orig_name or f"img_{msg.id}.jpg"
    ok = media_filter == "all"
    return ok, "doc", orig_name or f"file_{msg.id}"


async def _run_archive_task(task: Dict[str, Any]) -> Tuple[bool, str, int]:
    global _ABORT_CURRENT
    _ABORT_CURRENT = False
    client = await _get_client()
    if not await client.is_user_authorized():
        return False, "Telegram 尚未登录，请先在页面完成验证码登录", 0

    raw_target: Any = task["target"]
    if re.match(r"^-?\d+$", str(raw_target)):
        raw_target = int(str(raw_target))
    entity = await client.get_entity(raw_target)
    chat_title = sanitize_name(getattr(entity, "title", None) or getattr(entity, "username", None) or str(task["target"]))
    chat_dir = TG_DOWNLOAD_DIR / chat_title
    chat_dir.mkdir(parents=True, exist_ok=True)

    mf = task.get("media_filter", "media")
    lim = int(task.get("limit") or 50)
    min_id = int(task.get("min_id") or 0)
    max_id_seen = min_id
    dl_cnt = 0
    skip_cnt = 0

    append_log("INFO", f"开始拉取 [{chat_title}] 媒体 (min_id={min_id}, limit={lim}, 筛选={mf})")
    kwargs: Dict[str, Any] = {"limit": lim}
    if min_id > 0:
        kwargs["min_id"] = min_id
        kwargs["reverse"] = True

    processed = 0
    archived_ids: Dict[str, str] = load_json_state(ARCHIVED_IDS_FILE, {})
    chat_key_prefix = str(getattr(entity, "id", chat_title))
    async for msg in client.iter_messages(entity, **kwargs):
        if _ABORT_CURRENT:
            save_json_state(ARCHIVED_IDS_FILE, archived_ids)
            return False, "已被用户手动中止", max_id_seen
        if msg.id > max_id_seen:
            max_id_seen = msg.id
        matched, mkind, raw_fname = _match_media_filter(msg, mf)
        if not matched:
            continue

        msg_key = f"{chat_key_prefix}:{msg.id}"
        prev_saved = archived_ids.get(msg_key)
        if prev_saved and Path(prev_saved).exists() and Path(prev_saved).stat().st_size > 0:
            skip_cnt += 1
            continue

        date_tag = msg.date.strftime("%Y-%m-%d") if getattr(msg, "date", None) else format_date_ymd()
        raw_path = Path(raw_fname)
        raw_stem = raw_path.stem.strip()
        ext = raw_path.suffix or (".mp4" if mkind == "video" else (".jpg" if mkind == "photo" else ""))
        if not raw_stem or _GENERIC_TG_NAME_RE.match(raw_stem):
            txt_raw = re.sub(r"https?://\S+", "", getattr(msg, "text", "") or "").strip()
            first_line = txt_raw.splitlines()[0].strip() if txt_raw else ""
            stem = sanitize_name(first_line, max_len=45, fallback=date_tag)
        else:
            stem = sanitize_name(raw_stem, max_len=65, fallback=date_tag)

        dest = unique_dest_path(chat_dir, stem, ext, fallback_date=date_tag)
        tmp = dest.with_name(dest.name + ".part")
        try:
            await client.download_media(msg, file=str(tmp))
            if tmp.exists():
                tmp.replace(dest)
                dl_cnt += 1
                archived_ids[msg_key] = str(dest)
                if mkind == "video":
                    write_video_nfo(
                        dest,
                        title=stem,
                        creator=chat_title,
                        plot=getattr(msg, "text", "") or "",
                        aired=date_tag,
                        platform="Telegram",
                    )
                dest = consolidate_same_title(chat_dir, stem, track_file=dest) or dest
                archived_ids[msg_key] = str(dest)
                append_log("INFO", f"已归档: {chat_title}/{dest.name}")
        except FloodWaitError as fw:
            wait_s = min(int(getattr(fw, "seconds", 10)) + 2, 120)
            append_log("WARN", f"触发 Telegram 频控等待 {wait_s} 秒...")
            await asyncio.sleep(wait_s)
        finally:
            if tmp.exists() and not dest.exists():
                try:
                    tmp.unlink()
                except Exception:
                    pass

        processed += 1
        with STATE_LOCK:
            if QUEUE_STATE.get("current"):
                QUEUE_STATE["current"]["progress"] = min(99.0, round(processed * 100.0 / max(1, lim), 1))
                QUEUE_STATE["current"]["note"] = f"已处理 {processed} · 新下 {dl_cnt} · 跳过 {skip_cnt}"
        await asyncio.sleep(random.uniform(1.0, 2.2))

    save_json_state(ARCHIVED_IDS_FILE, archived_ids)
    # 若来自订阅源，更新断点 min_id
    with STATE_LOCK:
        for s in SUBS_STATE["items"]:
            if s["target"] == task["target"] and max_id_seen > int(s.get("last_msg_id") or 0):
                s["last_msg_id"] = max_id_seen
                s["last_checked_at"] = now_str()
        _save_subs()

    return True, f"完成（{chat_title}：新下 {dl_cnt}，跳过 {skip_cnt}，最新ID={max_id_seen}）", max_id_seen


def trigger_subscriptions_sync(reason: str = "定时归档") -> int:
    with STATE_LOCK:
        enabled = [s for s in SUBS_STATE["items"] if s.get("enabled", True)]
        SUBS_STATE["last_sync_at"] = now_str()
        SUBS_STATE["next_sync_at"] = time.time() + random.uniform(SYNC_MIN_SEC, SYNC_MAX_SEC)
        _save_subs()
    cnt = 0
    for s in enabled:
        enqueue_target(
            s["target"],
            label=s.get("label", s["target"]),
            media_filter=s.get("media_filter", "media"),
            limit=int(s.get("limit") or 100),
            min_id=int(s.get("last_msg_id") or 0),
            source=reason,
        )
        cnt += 1
    return cnt


async def _tg_worker_coro() -> None:
    global _WAKEUP_ASYNC
    _WAKEUP_ASYNC = asyncio.Event()
    append_log("INFO", "Telegram 客户端媒体归档工作线程已启动")
    while True:
        task: Optional[Dict[str, Any]] = None
        with STATE_LOCK:
            if QUEUE_STATE["pending"]:
                task = QUEUE_STATE["pending"].pop(0)
                task["status"] = "downloading"
                task["started_at"] = now_str()
                QUEUE_STATE["current"] = task
                _save_queue()

        if task is None:
            with STATE_LOCK:
                next_at = float(SUBS_STATE.get("next_sync_at") or (time.time() + SYNC_MIN_SEC))
                has_subs = any(s.get("enabled", True) for s in SUBS_STATE["items"])
            if has_subs and time.time() >= next_at:
                trigger_subscriptions_sync("定时自动归档")
                continue
            try:
                await asyncio.wait_for(_WAKEUP_ASYNC.wait(), timeout=30.0)
            except asyncio.TimeoutError:
                pass
            _WAKEUP_ASYNC.clear()
            continue

        try:
            ok, note, _ = await _run_archive_task(task)
            status = "done" if ok else ("aborted" if _ABORT_CURRENT else "failed")
            with STATE_LOCK:
                finished = dict(task, finished_at=now_str(), status=status, progress=100.0 if ok else 0.0, note=note)
                QUEUE_STATE["history"].insert(0, finished)
                QUEUE_STATE["history"] = QUEUE_STATE["history"][:80]
                QUEUE_STATE["current"] = None
                _save_queue()
            append_log("INFO" if ok else "WARN", f"TG 任务结束 [{task['label']}] -> {note}")
        except Exception as exc:
            append_log("ERROR", f"TG 任务异常 [{task['label']}]: {exc}")
            with STATE_LOCK:
                finished = dict(task, finished_at=now_str(), status="failed", note=str(exc))
                QUEUE_STATE["history"].insert(0, finished)
                QUEUE_STATE["history"] = QUEUE_STATE["history"][:80]
                QUEUE_STATE["current"] = None
                _save_queue()


def _tg_thread_main() -> None:
    global _LOOP
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    _LOOP = loop
    _LOOP_READY.set()
    loop.create_task(_tg_worker_coro())
    loop.run_forever()


def cancel_task(tid: str) -> Dict[str, Any]:
    global _ABORT_CURRENT
    with STATE_LOCK:
        for i, item in enumerate(QUEUE_STATE["pending"]):
            if item["id"] == tid:
                QUEUE_STATE["pending"].pop(i)
                _save_queue()
                return {"success": True, "message": "已移出队列"}
        if QUEUE_STATE.get("current") and QUEUE_STATE["current"]["id"] == tid:
            _ABORT_CURRENT = True
            return {"success": True, "message": "正在中止当前下载"}
    return {"success": False, "error": "未找到对应任务"}


def get_storage_stats() -> Dict[str, Any]:
    return get_dir_storage_stats(TG_DOWNLOAD_DIR)


def start_engine() -> None:
    global _STARTED, QUEUE_STATE, SUBS_STATE, AUTH_META
    if _STARTED:
        return
    _STARTED = True
    TG_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    TG_DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    AUTH_META = load_json_state(AUTH_META_FILE, {"phone": "", "user_name": "", "username": "", "proxy_override": ""})
    QUEUE_STATE = load_json_state(QUEUE_FILE, {"current": None, "pending": [], "history": []})
    if QUEUE_STATE.get("current"):
        QUEUE_STATE["pending"].insert(0, QUEUE_STATE["current"])
        QUEUE_STATE["current"] = None
    _save_queue()
    SUBS_STATE = load_json_state(SUBS_FILE, {"last_sync_at": None, "next_sync_at": 0.0, "items": []})
    if not SUBS_STATE.get("next_sync_at"):
        SUBS_STATE["next_sync_at"] = time.time() + random.uniform(SYNC_MIN_SEC, SYNC_MAX_SEC)
        _save_subs()
    threading.Thread(target=_tg_thread_main, daemon=True, name="tg-archive-loop").start()


def shutdown_engine() -> None:
    if _LOOP and _LOOP.is_running():
        _LOOP.call_soon_threadsafe(_LOOP.stop)
