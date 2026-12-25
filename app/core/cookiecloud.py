from __future__ import annotations

import base64
import hashlib
import time
from pathlib import Path
from typing import Any

import httpx
from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad

from app.core.config import (
    GDL_CONFIG_DIR,
    VIDEO_SUBS_CONFIG_DIR,
    WEIBO_CONFIG_DIR,
    load_global_settings,
)

DOUYIN_DOMAINS = ("douyin.com",)
TIKTOK_DOMAINS = ("tiktok.com",)

# 统一 Netscape Cookie 同步配置表（目标名 -> 域名、输出路径、关键校验 Cookie 名）
NETSCAPE_TARGET_SPECS: dict[str, dict[str, Any]] = {
    "gallery_dl": {
        "label": "X/Twitter",
        "domains": ("x.com", "twitter.com"),
        "cookie_file": GDL_CONFIG_DIR / "x-cookies.txt",
        "required_keys": ("auth_token", "ct0"),
    },
    "bilibili": {
        "label": "B站 (Bilibili)",
        "domains": ("bilibili.com", "bilivideo.com"),
        "cookie_file": VIDEO_SUBS_CONFIG_DIR / "bili-cookies.txt",
        "required_keys": ("SESSDATA",),
    },
    "youtube": {
        "label": "YouTube",
        "domains": ("youtube.com", "google.com"),
        "cookie_file": VIDEO_SUBS_CONFIG_DIR / "yt-cookies.txt",
        "required_keys": ("SAPISID", "SID"),
    },
    "weibo": {
        "label": "微博",
        "domains": ("weibo.com", "weibo.cn", "sina.com.cn"),
        "cookie_file": WEIBO_CONFIG_DIR / "weibo-cookies.txt",
        "required_keys": ("SUB",),
    },
}

DEFAULT_ALL_TARGETS = ["douyin", "gallery_dl", "bilibili", "youtube", "weibo"]


def _evp_bytes_to_key(passphrase: bytes, salt: bytes, output: int = 48) -> bytes:
    """按 CryptoJS OpenSSL EVP_BytesToKey (MD5) 规则派生 AES 密钥与 IV。"""
    if len(salt) != 8:
        raise ValueError("加密盐值长度必须为 8 字节")
    data = passphrase + salt
    digest = hashlib.md5(data).digest()
    derived = digest
    while len(derived) < output:
        digest = hashlib.md5(digest + data).digest()
        derived += digest
    return derived[:output]


def decrypt_cookiecloud_payload(encrypted_b64: str, uuid: str, password: str) -> dict[str, Any]:
    """解密 CookieCloud 返回的 CryptoJS AES-256-CBC Base64 密文并解析为 JSON 字典。"""
    import json

    raw_b64 = (encrypted_b64 or "").strip()
    if not raw_b64:
        raise ValueError("CookieCloud 返回的 encrypted 数据为空")
    uid = (uuid or "").strip()
    pwd = (password or "").strip()
    if not uid or not pwd:
        raise ValueError("CookieCloud UUID 与端对端加密密码不能为空")

    raw = base64.b64decode(raw_b64)
    if not raw.startswith(b"Salted__") or len(raw) < 32:
        raise ValueError("CookieCloud 密文格式无效（缺少 Salted__ 头）")

    salt = raw[8:16]
    ciphertext = raw[16:]
    passphrase = hashlib.md5(f"{uid}-{pwd}".encode("utf-8")).hexdigest()[:16].encode("utf-8")
    key_iv = _evp_bytes_to_key(passphrase, salt, 48)
    cipher = AES.new(key_iv[:32], AES.MODE_CBC, key_iv[32:])
    decrypted_padded = cipher.decrypt(ciphertext)
    try:
        plaintext = unpad(decrypted_padded, AES.block_size, style="pkcs7")
    except ValueError as exc:
        raise ValueError("CookieCloud 解密失败：端对端加密密码或 UUID 不正确") from exc

    try:
        data = json.loads(plaintext.decode("utf-8"))
    except Exception as exc:
        raise ValueError("CookieCloud 解密成功但内容不是有效 JSON，请检查密码是否正确") from exc

    if not isinstance(data, dict):
        raise ValueError("CookieCloud 解密数据结构异常")
    return data


def _domain_matches(domain: str, targets: tuple[str, ...]) -> bool:
    d = (domain or "").strip().lower().lstrip(".")
    if not d:
        return False
    return any(d == t or d.endswith("." + t) for t in targets)


def _iter_domain_cookies(cookie_data: dict[str, Any], targets: tuple[str, ...]) -> list[dict[str, Any]]:
    matched: list[dict[str, Any]] = []
    for key, items in cookie_data.items():
        if not isinstance(items, list):
            continue
        key_matches = _domain_matches(str(key), targets)
        for item in items:
            if not isinstance(item, dict):
                continue
            item_domain = str(item.get("domain") or key or "").strip()
            if key_matches or _domain_matches(item_domain, targets):
                name = str(item.get("name") or "").strip()
                if name:
                    matched.append(item)
    return matched


def extract_header_cookie(cookie_data: dict[str, Any], targets: tuple[str, ...]) -> tuple[str, int]:
    """将指定域名的 Cookie 列表拼接为 HTTP Cookie 请求头格式，返回 (header_str, count)。"""
    items = _iter_domain_cookies(cookie_data, targets)
    ordered: dict[str, str] = {}
    for item in items:
        name = str(item.get("name") or "").strip()
        value = str(item.get("value") or "")
        if name:
            ordered[name] = value
    if not ordered:
        return "", 0
    return "; ".join(f"{k}={v}" for k, v in ordered.items()), len(ordered)


def format_netscape_cookies(
    cookie_data: dict[str, Any],
    targets: tuple[str, ...] = ("x.com", "twitter.com"),
    required_keys: tuple[str, ...] = ("auth_token", "ct0"),
) -> tuple[str, int, dict[str, bool]]:
    """将指定域名的 Cookie 转换为 Netscape HTTP Cookie File 文本格式。"""
    items = _iter_domain_cookies(cookie_data, targets)
    dedup: dict[tuple[str, str, str], dict[str, Any]] = {}
    for item in items:
        domain = str(item.get("domain") or "").strip()
        path = str(item.get("path") or "/").strip() or "/"
        name = str(item.get("name") or "").strip()
        if domain and name:
            dedup[(domain.lower(), path, name)] = item

    lines = [
        "# Netscape HTTP Cookie File",
        "# Synced from CookieCloud by media-downloader",
        "",
    ]
    now_ts = int(time.time())
    found_keys: dict[str, bool] = {k: False for k in required_keys}
    count = 0

    for (_, path, name), item in dedup.items():
        domain = str(item.get("domain") or "").strip()
        if not domain.startswith(".") and not bool(item.get("hostOnly", False)):
            domain = "." + domain
        include_subdomains = "TRUE" if domain.startswith(".") else "FALSE"
        secure = "TRUE" if bool(item.get("secure", False)) else "FALSE"
        exp_raw = item.get("expirationDate")
        try:
            expires = int(float(exp_raw)) if exp_raw not in (None, "") else 0
        except (TypeError, ValueError):
            expires = 0
        if expires <= 0:
            expires = now_ts + 365 * 86400
        value = str(item.get("value") or "").replace("\r", "").replace("\n", "")
        if name in found_keys and value:
            found_keys[name] = True
        lines.append(f"{domain}\t{include_subdomains}\t{path}\t{secure}\t{expires}\t{name}\t{value}")
        count += 1

    return "\n".join(lines) + "\n", count, found_keys


def write_netscape_cookie_file(path: Path, content: str) -> None:
    text = (content or "").strip()
    if not text:
        raise ValueError("Cookie 内容不能为空")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n", encoding="utf-8")


def check_netscape_cookie_file(path: Path, required_keys: tuple[str, ...]) -> dict[str, Any]:
    if not path.exists():
        return {"ok": False, "updated_at": "", "message": "未配置 Cookie（可从 CookieCloud 一键同步）"}
    txt = path.read_text(encoding="utf-8", errors="replace")
    mtime = time.strftime("%Y-%m-%d %H:%M", time.localtime(path.stat().st_mtime))
    flags = {k: (f"\t{k}\t" in txt) for k in required_keys}
    ok = any(flags.values()) if len(required_keys) == 1 else all(flags.values())
    if ok:
        return {"ok": True, "updated_at": mtime, "flags": flags, "message": f"Cookie 就绪（更新于 {mtime}）"}
    missing = [k for k, v in flags.items() if not v]
    return {
        "ok": False,
        "updated_at": mtime,
        "flags": flags,
        "message": f"Cookie 缺少关键字段: {', '.join(missing) or '无有效内容'}",
    }


def fetch_cookiecloud_data(url: str, uuid: str, password: str) -> dict[str, Any]:
    """向 CookieCloud 服务端拉取并解密 cookie_data。"""
    base_url = (url or "").strip().rstrip("/")
    uid = (uuid or "").strip()
    pwd = (password or "").strip()
    if not base_url:
        raise ValueError("请先在系统设置中填写 CookieCloud 服务器地址")
    if not uid:
        raise ValueError("请先在系统设置中填写 CookieCloud 用户 KEY (UUID)")
    if not pwd:
        raise ValueError("请先在系统设置中填写 CookieCloud 端对端加密密码")

    endpoint = base_url if base_url.endswith(f"/get/{uid}") else f"{base_url}/get/{uid}"
    with httpx.Client(timeout=20.0, follow_redirects=True) as client:
        resp = client.get(endpoint)
        resp.raise_for_status()
        body = resp.json()

    encrypted = body.get("encrypted") if isinstance(body, dict) else None
    if not encrypted:
        raise ValueError("CookieCloud 接口未返回 encrypted 字段，请检查服务地址与 UUID")

    decrypted = decrypt_cookiecloud_payload(str(encrypted), uid, pwd)
    cookie_data = decrypted.get("cookie_data")
    if isinstance(cookie_data, dict):
        return cookie_data
    return decrypted


def sync_from_cookiecloud(
    targets: list[str] | None = None,
    url: str | None = None,
    uuid: str | None = None,
    password: str | None = None,
) -> dict[str, Any]:
    """从 CookieCloud 拉取 Cookie 并按映射表统一写入各引擎。"""
    from app.engines.douyin import service as dy_service
    from app.engines.gallery_dl import service as gdl_service

    settings = load_global_settings(include_secrets=True)
    use_url = (url if url is not None and url.strip() else settings.get("cookiecloud_url") or "").strip()
    use_uuid = (uuid if uuid is not None and uuid.strip() else settings.get("cookiecloud_uuid") or "").strip()
    use_pwd = (password if password is not None and password.strip() else settings.get("cookiecloud_password") or "").strip()

    raw_targets = [t.strip().lower() for t in (targets or DEFAULT_ALL_TARGETS) if t and t.strip()]
    normalized_targets: list[str] = []
    for t in raw_targets:
        mapped = "gallery_dl" if t == "x" else t
        if mapped == "video_subs":
            for sub in ("bilibili", "youtube"):
                if sub not in normalized_targets:
                    normalized_targets.append(sub)
        elif mapped not in normalized_targets:
            normalized_targets.append(mapped)

    cookie_data = fetch_cookiecloud_data(use_url, use_uuid, use_pwd)

    results: dict[str, Any] = {}
    summary_msgs: list[str] = []

    if "douyin" in normalized_targets:
        dy_header, dy_count = extract_header_cookie(cookie_data, DOUYIN_DOMAINS)
        tt_header, tt_count = extract_header_cookie(cookie_data, TIKTOK_DOMAINS)
        if dy_header or tt_header:
            dy_res = dy_service.update_cookies(dy_cookie=dy_header, tt_cookie=tt_header)
            msg = f"抖音 Cookie {dy_count} 项" + (f" / TikTok {tt_count} 项" if tt_count else "")
            results["douyin"] = {
                "ok": True,
                "douyin_count": dy_count,
                "tiktok_count": tt_count,
                "synced_to_tiktok_downloader": bool(dy_res.get("synced_to_tiktok_downloader")),
                "message": f"已同步{msg}",
            }
            summary_msgs.append(results["douyin"]["message"])
        else:
            msg = "CookieCloud 未找到 douyin.com / tiktok.com Cookie"
            results["douyin"] = {"ok": False, "douyin_count": 0, "tiktok_count": 0, "message": msg}
            summary_msgs.append(msg)

    for key in normalized_targets:
        spec = NETSCAPE_TARGET_SPECS.get(key)
        if not spec:
            continue
        req_keys: tuple[str, ...] = spec["required_keys"]
        netscape_text, cnt, flags = format_netscape_cookies(cookie_data, spec["domains"], req_keys)
        if cnt > 0:
            if key == "gallery_dl":
                gdl_service.update_cookies_text(netscape_text)
            else:
                write_netscape_cookie_file(spec["cookie_file"], netscape_text)
            missing = [k for k, ok in flags.items() if not ok]
            warn = f"（缺 {', '.join(missing)}，可能未登录）" if missing else "（登录态有效）"
            msg = f"已同步 {spec['label']} Cookie（{cnt} 项）{warn}"
            results[key] = {"ok": True, "count": cnt, "flags": flags, "message": msg}
            summary_msgs.append(msg)
        else:
            msg = f"CookieCloud 未找到 {spec['label']} Cookie"
            results[key] = {"ok": False, "count": 0, "message": msg}
            summary_msgs.append(msg)

    any_ok = any(bool(v.get("ok")) for v in results.values())
    return {
        "ok": any_ok,
        "results": results,
        "message": "；".join(summary_msgs) if summary_msgs else "未匹配到对应平台的 Cookie",
    }


def auto_sync_target(target: str) -> tuple[bool, str]:
    """追更调度前按全局设置自动刷新指定引擎 Cookie；未配置或失败时不阻断追更。"""
    settings = load_global_settings(include_secrets=True)
    if not settings.get("cookiecloud_auto_sync", True):
        return False, "未开启自动同步"
    url = str(settings.get("cookiecloud_url") or "").strip()
    uid = str(settings.get("cookiecloud_uuid") or "").strip()
    pwd = str(settings.get("cookiecloud_password") or "").strip()
    if not (url and uid and pwd):
        return False, "未配置完整 CookieCloud 凭据，跳过自动刷新"
    try:
        res = sync_from_cookiecloud(targets=[target], url=url, uuid=uid, password=pwd)
        item = res.get("results", {}).get(target) or {}
        if target == "video_subs":
            b_ok = bool((res.get("results", {}).get("bilibili") or {}).get("ok"))
            y_ok = bool((res.get("results", {}).get("youtube") or {}).get("ok"))
            return (b_ok or y_ok), str(res.get("message") or "")
        return bool(item.get("ok")), str(item.get("message") or res.get("message") or "")
    except Exception as exc:
        return False, f"CookieCloud 自动同步失败（已继续使用现有 Cookie）: {exc}"
