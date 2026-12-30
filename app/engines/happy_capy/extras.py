"""专项扩展组件适配器：黄果短剧 (huangguo_ai) 与 MissAV (missav)。"""
from __future__ import annotations

import html as html_lib
import re
import time
from typing import Any
from urllib.parse import quote, urljoin

import httpx

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)

HUANGGUO_ID = "huangguo_ai"
HUANGGUO_TITLE = "黄果短剧"
HUANGGUO_CATEGORIES: list[dict[str, str]] = [
    {"id": "recommend", "title": "热门精选"},
    {"id": "newest", "title": "最近上新"},
    {"id": "ai-duanju", "title": "AI成人短剧"},
    {"id": "ai-manju", "title": "AI成人漫剧"},
    {"id": "rank-hot", "title": "热播榜"},
    {"id": "rank-recommend", "title": "推荐榜"},
    {"id": "rank-potential", "title": "潜力榜"},
]

MISSAV_ID = "missav"
MISSAV_TITLE = "MissAV"

# 部分后端组件的 /api/v1/providers 返回分类不完整，按播放器 JS 定义补全
CATEGORY_OVERRIDES: dict[str, list[dict[str, str]]] = {
    "hongguo": [
        {"id": "rank-hot", "title": "热播榜"},
        {"id": "rank-live", "title": "真人剧榜"},
        {"id": "rank-comic", "title": "漫剧榜"},
        {"id": "rank-ai", "title": "AI 剧榜"},
        {"id": "short", "title": "短剧·全部"},
        {"id": "short-new", "title": "短剧·新剧"},
        {"id": "comic", "title": "漫剧·全部"},
        {"id": "short-male", "title": "男频短剧"},
        {"id": "short-female", "title": "女频短剧"},
        {"id": "short-urban", "title": "都市现代"},
        {"id": "short-ancient", "title": "古装宫廷"},
        {"id": "short-fantasy", "title": "玄幻脑洞"},
        {"id": "rank", "title": "榜单汇总"},
    ],
    "x5x5": [
        {"id": "/category/1/", "title": "大陆视频"},
        {"id": "/category/2/", "title": "日韩精选"},
        {"id": "/category/3/", "title": "欧美高清"},
        {"id": "/category/4/", "title": "动漫精品"},
        {"id": "/category/5/", "title": "三级经典"},
        {"id": "/tags/%e7%83%ad%e9%97%a8%e9%bb%91%e6%96%99/", "title": "热门黑料"},
        {"id": "/tags/%e4%b8%ad%e6%96%87%e5%ad%97%e5%b9%95/", "title": "中文字幕"},
        {"id": "/tags/%e7%bd%91%e7%ba%a2%e4%b8%bb%e6%92%ad/", "title": "网红主播"},
        {"id": "/tags/%e9%ab%98%e6%b8%85%e6%97%a0%e7%a0%81/", "title": "高清无码"},
    ],
    "x8x8": [
        {"id": "1", "title": "国产精品"},
        {"id": "2", "title": "日韩精选"},
        {"id": "3", "title": "欧美高清"},
        {"id": "4", "title": "动漫二次元"},
        {"id": "5", "title": "三级伦理"},
        {"id": "all_tags", "title": "热门标签"},
    ],
}


def apply_category_overrides(providers: list[dict[str, Any]]) -> None:
    """用完整分类覆盖后端精简/缺失的 categories。"""
    for p in providers:
        pid = str(p.get("id") or "")
        override = CATEGORY_OVERRIDES.get(pid)
        if override and len(override) > len(p.get("categories") or []):
            p["categories"] = [dict(c) for c in override]

_ROUTE_CACHE: dict[str, Any] = {"base": "", "routes": [], "ts": 0.0}

_CARD_LINK_RE = re.compile(
    r'<a\b[^>]*href=["\']([^"\']*?/(?:video|detail)/(\d+)/?[^"\']*)["\'][^>]*>([\s\S]*?)</a>',
    re.IGNORECASE,
)
_IMG_LAZY_RE = re.compile(r'(?:data-original|data-src|data-lazy-src)=["\']([^"\']+\.(?:jpg|jpeg|png|webp)[^"\']*)["\']', re.IGNORECASE)
_IMG_SRC_RE = re.compile(r'\bsrc=["\']([^"\']+\.(?:jpg|jpeg|png|webp)[^"\']*)["\']', re.IGNORECASE)
_IMG_PLACEHOLDER_KEYS = ("cover-placeholder", "placeholder.", "logo-huangguo", "default-cover", "loading.gif")
_TITLE_ATTR_RE = re.compile(r'(?:title|alt)=["\']([^"\']{2,160})["\']', re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")


def get_extra_providers_meta(base_providers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """构造需要补充进组件列表的专项组件元数据（黄果短剧 + MissAV）。"""
    existing_ids = {p["id"] for p in base_providers}
    extras: list[dict[str, Any]] = []

    if HUANGGUO_ID not in existing_ids:
        extras.append(
            {
                "id": HUANGGUO_ID,
                "title": HUANGGUO_TITLE,
                "version": "adapter",
                "capabilities": ["browse", "detail", "home", "playback", "search"],
                "categories": HUANGGUO_CATEGORIES,
                "is_live": False,
            }
        )

    if MISSAV_ID not in existing_ids:
        # 复用 missav-official 的分类元数据（走后端通道更稳定，避免镜像站证书过期）
        official = next((p for p in base_providers if p["id"] == "missav-official"), None)
        cats = list(official.get("categories") or []) if official else []
        extras.append(
            {
                "id": MISSAV_ID,
                "title": MISSAV_TITLE,
                "version": "backend-bridge",
                "capabilities": ["browse", "detail", "home", "playback", "search"],
                "categories": cats,
                "is_live": False,
            }
        )
    return extras


async def _get_huangguo_routes(base_url: str, timeout: float = 10.0) -> list[str]:
    """从 Happy Capy 后端拉取黄果短剧可用镜像，按延迟从低到高排序并缓存 10 分钟。"""
    now = time.time()
    if (
        _ROUTE_CACHE["base"] == base_url
        and _ROUTE_CACHE["routes"]
        and now - float(_ROUTE_CACHE["ts"]) < 600
    ):
        return list(_ROUTE_CACHE["routes"])

    routes: list[str] = []
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout), trust_env=False) as client:
            resp = await client.get(f"{base_url}/api/v1/huangguo/routes")
            resp.raise_for_status()
            data = resp.json()
        statuses = data.get("statuses") or {}
        scored: list[tuple[float, str]] = []
        for r in data.get("routes") or []:
            st = statuses.get(r) or {}
            lat = float(st.get("latency") or 99.0)
            if st.get("verified"):
                scored.append((lat, str(r).rstrip("/")))
            else:
                scored.append((lat + 100.0, str(r).rstrip("/")))
        scored.sort(key=lambda x: x[0])
        routes = [r for _, r in scored]
        primary = str(data.get("primary") or "").rstrip("/")
        if primary and primary not in routes:
            routes.append(primary)
    except Exception:
        pass

    if not routes:
        routes = ["https://huangguoai.com"]

    _ROUTE_CACHE["base"] = base_url
    _ROUTE_CACHE["routes"] = routes
    _ROUTE_CACHE["ts"] = now
    return routes


async def _fetch_huangguo_html(
    base_url: str,
    path: str,
    timeout: float = 5.0,
    proxy_url: str | None = None,
) -> tuple[str, str]:
    """按历史实测速度排序后并发竞速抓取黄果镜像 HTML，并自动记录每条线路延迟与成败。"""
    import asyncio
    from .route_stats import rank_routes, record_route_result
    routes = await _get_huangguo_routes(base_url, timeout=4.0)
    ordered = rank_routes(HUANGGUO_ID, routes)[:4]
    if not ordered:
        ordered = ["https://huangguoai.com"]

    headers = {"User-Agent": DEFAULT_UA, "Accept-Language": "zh-CN,zh;q=0.9"}
    client_kwargs: dict[str, Any] = {
        "timeout": httpx.Timeout(timeout, connect=3.5),
        "follow_redirects": True,
        "trust_env": False,
    }
    if proxy_url:
        client_kwargs["proxy"] = proxy_url

    rel_path = path if path.startswith("/") else "/" + path
    last_err: Exception | None = None
    gone_status: int | None = None

    async with httpx.AsyncClient(**client_kwargs) as client:
        async def _try_one(origin: str) -> tuple[str, str, int, int]:
            t0 = time.time()
            url = origin + rel_path
            try:
                resp = await client.get(url, headers={**headers, "Referer": origin + "/"})
                ms = int((time.time() - t0) * 1000)
                if resp.status_code == 200 and len(resp.text) > 1000:
                    record_route_result(HUANGGUO_ID, origin, True, ms)
                    return origin, resp.text, 200, ms
                record_route_result(HUANGGUO_ID, origin, False, ms)
                return origin, "", resp.status_code, ms
            except asyncio.CancelledError:
                raise
            except Exception:
                ms = int((time.time() - t0) * 1000)
                record_route_result(HUANGGUO_ID, origin, False, ms)
                raise

        # 优先对历史最快的 3 条线路并发竞速，谁先返回有效 HTML 就立即采用
        race = [asyncio.create_task(_try_one(o)) for o in ordered[:3]]
        try:
            for coro in asyncio.as_completed(race):
                try:
                    origin, text, code, _ = await coro
                    if code == 200 and text:
                        for t in race:
                            if not t.done():
                                t.cancel()
                        return origin, text
                    if code in (404, 410):
                        gone_status = code
                except Exception as exc:
                    last_err = exc
        finally:
            for t in race:
                if not t.done():
                    t.cancel()

        # 兜底尝试第 4 条（若有）
        for origin in ordered[3:]:
            try:
                o, text, code, _ = await _try_one(origin)
                if code == 200 and text:
                    return o, text
                if code in (404, 410):
                    gone_status = code
            except Exception as exc:
                last_err = exc

    if gone_status in (404, 410):
        raise RuntimeError(f"原站该分类已下线或不存在 (HTTP {gone_status}): {path}")
    raise RuntimeError(f"黄果镜像站访问失败: {last_err or '无可用线路'}")


def _slice_search_results_html(raw_html: str) -> str:
    """在黄果搜索页中截取真正的 hg-search-results 区域，避开顶部热搜推荐弹窗污染。"""
    m = re.search(r'<div\b[^>]*class=["\'][^"\']*hg-search-results[^"\']*["\'][^>]*>', raw_html, re.IGNORECASE)
    if not m:
        return raw_html
    start = m.start()
    end = len(raw_html)
    # 截止到页脚或分页后的无关推荐区域
    tail = re.search(r'<(?:footer)\b|class=["\'][^"\']*(?:hg-footer|hg-site-footer|hg-recommend-section)[^"\']*["\']', raw_html[m.end():], re.IGNORECASE)
    if tail:
        end = m.end() + tail.start()
    return raw_html[start:end]


def _slice_browse_html(raw_html: str) -> str:
    """截取黄果浏览页当前激活列表区域，排除顶部搜索弹窗“猜你喜欢”、隐藏排序 tab 与页脚推荐。"""
    # 1. 优先精准截取激活中的 hg-card-grid.is-active（如 /ai-duanju/、/ai-manju/）
    active_m = re.search(
        r'<div\b[^>]*class=["\'][^"\']*\bhg-card-grid\b[^"\']*\bis-active\b[^"\']*["\'][^>]*>'
        r'|<div\b[^>]*class=["\'][^"\']*\bis-active\b[^"\']*\bhg-card-grid\b[^"\']*["\'][^>]*>',
        raw_html,
        re.IGNORECASE,
    )
    if active_m:
        start = active_m.start()
        tail = re.search(
            r'<div\b[^>]*class=["\'][^"\']*\bhg-(?:card-grid|channel-pager|faq|footer)\b[^"\']*["\']|<(?:footer)\b',
            raw_html[active_m.end():],
            re.IGNORECASE,
        )
        end = (active_m.end() + tail.start()) if tail else len(raw_html)
        return raw_html[start:end]

    # 2. 次优截取主列表容器（如 /newest/、/ranks/），避开 header 搜索建议弹窗
    main_m = re.search(
        r'<section\b[^>]*class=["\'][^"\']*\bhg-(?:list-page|channel-page)\b[^"\']*["\'][^>]*>|<main\b[^>]*>',
        raw_html,
        re.IGNORECASE,
    )
    if main_m:
        start = main_m.start()
        tail = re.search(r'<(?:footer)\b|class=["\'][^"\']*\bhg-(?:footer|site-footer|faq)\b[^"\']*["\']', raw_html[main_m.end():], re.IGNORECASE)
        end = (main_m.end() + tail.start()) if tail else len(raw_html)
        return raw_html[start:end]

    # 3. 首页兜底：剔除顶部 hg-search-suggest 弹窗与页脚
    cleaned = raw_html
    sug_m = re.search(r'<div\b[^>]*class=["\'][^"\']*\bhg-search-suggest\b[^"\']*["\'][^>]*>', cleaned, re.IGNORECASE)
    if sug_m:
        auth_m = re.search(r'class=["\'][^"\']*\bhg-header__auth\b[^"\']*["\']|<aside\b|<main\b', cleaned[sug_m.end():], re.IGNORECASE)
        if auth_m:
            cleaned = cleaned[:sug_m.start()] + cleaned[sug_m.end() + auth_m.start():]
    foot_m = re.search(r'<(?:footer)\b|class=["\'][^"\']*\bhg-(?:footer|site-footer)\b[^"\']*["\']', cleaned, re.IGNORECASE)
    if foot_m:
        cleaned = cleaned[:foot_m.start()]
    return cleaned


def _parse_huangguo_cards(
    base_url: str,
    origin: str,
    raw_html: str,
    category_title: str,
) -> list[dict[str, Any]]:
    """从黄果 HTML 中提取去重后的视频卡片列表（搜索页排除热搜弹窗，浏览页仅保留当前激活列表）。"""
    if category_title.startswith("搜索:"):
        raw_html = _slice_search_results_html(raw_html)
    else:
        raw_html = _slice_browse_html(raw_html)
    by_id: dict[str, dict[str, Any]] = {}
    for m in _CARD_LINK_RE.finditer(raw_html):
        _, vid, inner = m.group(1), m.group(2), m.group(3)
        full_tag = m.group(0)
        # 跳过顶部搜索下拉热搜建议链接（如 class="hg-search-suggest__hot-title"）
        tag_head = full_tag.split(">", 1)[0].lower()
        if "search-suggest" in tag_head or "hot-title" in tag_head:
            continue

        # 提取封面（严格优先懒加载 data-original/data-src，并跳过占位图）
        cover = ""
        for _rx in (_IMG_LAZY_RE, _IMG_SRC_RE):
            for _m in _rx.finditer(inner):
                raw_cover = html_lib.unescape(_m.group(1)).strip()
                if not raw_cover or raw_cover.startswith("data:"):
                    continue
                low_c = raw_cover.lower()
                if any(bad in low_c for bad in _IMG_PLACEHOLDER_KEYS):
                    continue
                abs_cover = urljoin(origin + "/", raw_cover)
                cover = f"{base_url}/api/v1/huangguo/cover?url={quote(abs_cover, safe='')}"
                break
            if cover:
                break

        # 提取标题
        title = ""
        tm = _TITLE_ATTR_RE.search(full_tag)
        if tm:
            title = html_lib.unescape(tm.group(1)).strip()
        if not title or len(title) < 2:
            txt = html_lib.unescape(_TAG_RE.sub(" ", inner))
            txt = re.sub(r"\s+", " ", txt).strip()
            if txt:
                title = txt[:100]

        if not title or title in ("立即观看", "马上观看", "开始观看", "查看详情", "点击观看"):
            continue

        # 提取集数/角标信息：优先卡片自身 <a> 内部，其次截断到下一张卡片边界前查找，避免串卡
        remark = ""
        ep_pat = re.compile(
            r'class=["\'][^"\']*hg-drama-card__episode[^"\']*["\'][^>]*>([\s\S]*?)</span>',
            re.IGNORECASE,
        )
        ep_text_pat = re.compile(r"(?:更新至|全|共|已更新至|完结)?\s*\d{1,4}\s*集(?:全|完)?")
        ep_m = ep_pat.search(inner)
        if not ep_m:
            # 限制在当前卡片尾部边界内（遇到下一个 href="/video/" 或 </article> 即停止，防串到相邻卡片）
            tail = raw_html[m.end():m.end() + 600]
            stop_m = re.search(r'<a\b[^>]*href=["\'][^"\']*/video/|</article>', tail, re.IGNORECASE)
            if stop_m:
                tail = tail[:stop_m.start()]
            ep_m = ep_pat.search(tail)
        if ep_m:
            remark = html_lib.unescape(_TAG_RE.sub(" ", ep_m.group(1)))
            remark = re.sub(r"\s+", " ", remark).strip()[:40]
        if not remark:
            inner_txt = re.sub(r"\s+", " ", html_lib.unescape(_TAG_RE.sub(" ", inner))).strip()
            tm_ep = ep_text_pat.search(inner_txt)
            if tm_ep:
                remark = tm_ep.group(0).strip()[:40]
        if not remark:
            tail = raw_html[m.end():m.end() + 600]
            stop_m = re.search(r'<a\b[^>]*href=["\'][^"\']*/video/|</article>', tail, re.IGNORECASE)
            if stop_m:
                tail = tail[:stop_m.start()]
            tail_txt = re.sub(r"\s+", " ", html_lib.unescape(_TAG_RE.sub(" ", tail))).strip()
            tm_ep = ep_text_pat.search(tail_txt)
            if tm_ep:
                remark = tm_ep.group(0).strip()[:40]

        prev = by_id.get(vid)
        # 优先保留带封面、标题更完整的卡片（跳过纯热搜文字链接）
        if prev is None or (not prev["poster_url"] and cover) or (len(prev["title"]) < 4 and len(title) >= 4):
            by_id[vid] = {
                "provider_id": HUANGGUO_ID,
                "provider_title": HUANGGUO_TITLE,
                "item_id": vid,
                "title": title,
                "poster_url": cover or (prev["poster_url"] if prev else ""),
                "description": "",
                "remark": remark or (prev["remark"] if prev else ""),
                "media_type": "movie",
                "category_title": category_title,
            }
    cards = list(by_id.values())
    # 若页面存在正常带封面卡片，剔除既无封面又无集数的纯文字幽灵链接
    if any(c["poster_url"] for c in cards):
        cards = [c for c in cards if c["poster_url"] or c["remark"]]
    return cards


def _build_huangguo_path(category_id: str, page: int) -> str:
    p = max(1, page)
    if not category_id or category_id == "__home__":
        return "/" if p == 1 else f"/newest/{p}/"
    if category_id == "recommend":
        return "/recommend" if p == 1 else f"/recommend/{p}/"
    if category_id == "newest":
        return "/newest" if p == 1 else f"/newest/{p}/"
    if category_id == "rank-hot":
        return "/ranks/hot/" if p == 1 else f"/ranks/hot/{p}/"
    if category_id == "rank-recommend":
        return "/ranks/recommend/" if p == 1 else f"/ranks/recommend/{p}/"
    if category_id == "rank-potential":
        return "/ranks/potential/" if p == 1 else f"/ranks/potential/{p}/"
    slug = category_id.strip("/")
    return f"/{slug}/" if p == 1 else f"/{slug}/{p}/"


def _parse_huangguo_page_count(raw_html: str, page: int) -> int:
    """从黄果短剧 HTML 分页组件中解析真实总页数，避免瞎猜 page+5。"""
    m = re.search(r'data-pages=["\'](\d+)["\']', raw_html, re.IGNORECASE)
    if m:
        return max(page, int(m.group(1)))
    nums = [int(x) for x in re.findall(r'class=["\']hg-pager__[^"\']*["\'][^>]*>\s*(\d+)\s*<', raw_html, re.IGNORECASE)]
    if nums:
        return max(page, max(nums))
    if re.search(r'rel=["\']next["\']', raw_html, re.IGNORECASE):
        return page + 1
    return page


async def huangguo_browse(
    base_url: str,
    category_id: str = "__home__",
    category_title: str = "",
    page: int = 1,
    proxy_url: str | None = None,
) -> dict[str, Any]:
    path = _build_huangguo_path(category_id, page)
    try:
        origin, raw_html = await _fetch_huangguo_html(base_url, path, proxy_url=proxy_url)
    except RuntimeError as exc:
        if page > 1 and ("HTTP 404" in str(exc) or "HTTP 410" in str(exc)):
            return {
                "provider_id": HUANGGUO_ID,
                "category_id": category_id,
                "category_title": category_title or "推荐/最新",
                "items": [],
                "page": max(1, page - 1),
                "page_count": max(1, page - 1),
                "total": 0,
            }
        raise
    cat_label = category_title or "推荐/最新"
    items = _parse_huangguo_cards(base_url, origin, raw_html, cat_label)
    page_count = _parse_huangguo_page_count(raw_html, page)
    return {
        "items": items,
        "page": page,
        "page_count": page_count,
        "total": len(items),
    }


async def huangguo_search(
    base_url: str,
    keyword: str,
    page: int = 1,
    timeout: float = 12.0,
    proxy_url: str | None = None,
) -> dict[str, Any]:
    kw = quote(keyword, safe="")
    paths = [
        f"/search/?keyword={kw}" + (f"&page={page}" if page > 1 else ""),
        f"/search/video/{kw}/" + (f"page/{page}/" if page > 1 else ""),
    ]
    last_err: Exception | None = None
    for path in paths:
        try:
            origin, raw_html = await _fetch_huangguo_html(base_url, path, timeout=timeout, proxy_url=proxy_url)
            items = _parse_huangguo_cards(base_url, origin, raw_html, f"搜索:{keyword}")
            if items:
                return {
                    "provider_id": HUANGGUO_ID,
                    "provider_title": HUANGGUO_TITLE,
                    "items": items,
                    "error": None,
                }
        except Exception as exc:
            last_err = exc
    return {
        "provider_id": HUANGGUO_ID,
        "provider_title": HUANGGUO_TITLE,
        "items": [],
        "error": str(last_err)[:180] if last_err else None,
    }


async def huangguo_get_episode_count(
    base_url: str,
    item_id: str,
    proxy_url: str | None = None,
) -> int:
    """读取黄果详情页 HTML 中的真实分集链接数，避免探测不存在的集数触发 502 超时。"""
    try:
        _, raw_html = await _fetch_huangguo_html(
            base_url, f"/video/{item_id}/", timeout=10.0, proxy_url=proxy_url
        )
        ep_nums = [
            int(x)
            for x in re.findall(rf"/video/{re.escape(str(item_id))}/ep-(\d+)/?", raw_html)
        ]
        if ep_nums:
            return max(max(ep_nums), 1)
        return 1
    except Exception:
        return 0


async def huangguo_resolve_stream(
    base_url: str,
    item_id: str,
    episode_index: int = 1,
) -> dict[str, Any]:
    """调用 Happy Capy 后端 /api/v1/huangguo/playback 获取指定集数的播放地址与请求头。"""
    params: dict[str, str] = {"detail_id": str(item_id)}
    if episode_index > 1:
        params["ep"] = str(episode_index)
    async with httpx.AsyncClient(timeout=httpx.Timeout(20.0), trust_env=False) as client:
        resp = await client.get(
            f"{base_url}/api/v1/huangguo/playback",
            params=params,
        )
        if resp.status_code in (404, 410, 502):
            raise FileNotFoundError(f"第 {episode_index} 集不存在 (HTTP {resp.status_code})")
        resp.raise_for_status()
        data = resp.json()
    if not data.get("ok") or not data.get("url"):
        raise FileNotFoundError(f"第 {episode_index} 集无播放地址: {data.get('error') or ''}")
    headers = dict(data.get("headers") or {})
    if data.get("referer") and "Referer" not in headers and "referer" not in headers:
        headers["Referer"] = str(data["referer"])
    return {
        "url": str(data["url"]),
        "resolve_url": "",
        "headers": headers,
        "title": str(data.get("title") or item_id),
        "episode_title": f"第{episode_index}集",
        "episode_number": episode_index,
        "episode_count": 1,
    }
