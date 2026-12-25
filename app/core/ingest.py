"""统一智能投递与分流入口（供 iOS 快捷指令、浏览器插件与前端一键投递使用）。"""
from __future__ import annotations

import re
from typing import Any

URL_RE = re.compile(r"https?://[^\s<>\"'\]）)】，,]+", re.IGNORECASE)


def extract_all_urls(raw_text: str) -> list[str]:
    out: list[str] = []
    seen = set()
    for line in re.split(r"[\r\n]+", raw_text or ""):
        for u in URL_RE.findall(line.strip()):
            if u not in seen:
                seen.add(u)
                out.append(u)
    return out


def route_url(url: str, target_hint: str = "auto") -> str:
    hint = (target_hint or "auto").strip().lower()
    if hint in {"douyin", "gallery_dl", "video_subs", "podcast", "weibo", "generic"}:
        return hint
    low = url.lower()
    if any(h in low for h in ("douyin.com", "iesdouyin.com", "tiktok.com")):
        return "douyin"
    if any(h in low for h in ("xiaoyuzhoufm.com", ".xml", ".rss")):
        return "podcast"
    if any(h in low for h in ("weibo.com", "weibo.cn", "m.weibo.cn", "sinaimg.cn")):
        return "weibo"
    if any(h in low for h in ("x.com/", "twitter.com/")):
        return "gallery_dl"
    if any(h in low for h in ("bilibili.com", "b23.tv", "youtube.com", "youtu.be")):
        return "video_subs"
    return "generic"


def ingest_text(
    text: str,
    target_hint: str = "auto",
    media_filter: str = "all",
    book_name: str = "",
) -> dict[str, Any]:
    """解析分享文本或链接列表，并自动分发至最匹配的下载引擎队列。"""
    from app.engines.douyin import service as dy_svc
    from app.engines.gallery_dl import service as gdl_svc
    from app.engines.generic import service as gen_svc
    from app.engines.podcast import service as pod_svc
    from app.engines.video_subs import service as vs_svc
    from app.engines.weibo import service as wb_svc

    urls = extract_all_urls(text)
    if not urls:
        raise ValueError("未在文本中识别到有效 URL 链接")

    buckets: dict[str, list[str]] = {}
    for u in urls:
        eng = route_url(u, target_hint=target_hint)
        buckets.setdefault(eng, []).append(u)

    results: dict[str, Any] = {}
    msgs: list[str] = []

    if "douyin" in buckets:
        r = dy_svc.enqueue_inputs("\n".join(buckets["douyin"]), source="ingest")
        results["douyin"] = r
        msgs.append(f"抖音/TikTok 入队 {r.get('added', 0)} 项")

    if "video_subs" in buckets:
        r = vs_svc.enqueue_inputs("\n".join(buckets["video_subs"]), source="ingest")
        results["video_subs"] = r
        msgs.append(f"B站/YouTube 入队 {r.get('added', 0)} 项")

    if "podcast" in buckets:
        r = pod_svc.enqueue_inputs("\n".join(buckets["podcast"]), book_name=book_name, source="ingest")
        results["podcast"] = r
        msgs.append(f"有声书/播客 入队 {r.get('added', 0)} 项")

    if "weibo" in buckets:
        r = wb_svc.enqueue_inputs("\n".join(buckets["weibo"]), media_filter=media_filter, source="ingest")
        results["weibo"] = r
        msgs.append(f"微博 入队 {r.get('added', 0)} 项")

    if "gallery_dl" in buckets:
        r = gdl_svc.enqueue_urls(buckets["gallery_dl"], mode="auto", source="ingest")
        results["gallery_dl"] = r
        msgs.append(f"X/Gallery-DL 入队 {r.get('added', 0)} 项")

    if "generic" in buckets:
        added_gen = 0
        for u in buckets["generic"]:
            try:
                gen_svc.add_task(u)
                added_gen += 1
            except Exception:
                pass
        results["generic"] = {"added": added_gen}
        msgs.append(f"通用下载 入队 {added_gen} 项")

    return {
        "ok": True,
        "count": len(urls),
        "routed": results,
        "message": "；".join(msgs) if msgs else "未匹配到可入队链接",
    }
