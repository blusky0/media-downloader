"""Happy Capy 后端 API 客户端。"""
from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncIterator
from urllib.parse import quote

import httpx

from .config import derive_backend_base
from .extras import (
    HUANGGUO_ID,
    MISSAV_ID,
    apply_category_overrides,
    get_extra_providers_meta,
    huangguo_browse,
    huangguo_resolve_stream,
    huangguo_search,
)

LIVE_KEYWORDS = ("直播", "stripchat", "chaturbate", "pandalive", "bainianzb", "bantangzb", "yuhuozb", "sezhibo")


def is_live_provider(provider_id: str, title: str) -> bool:
    """粗略识别直播类组件（直播录屏除外，因为录屏是点播文件）。"""
    pid = (provider_id or "").lower()
    t = (title or "").lower()
    if "录屏" in t or "zhibolp" in pid:
        return False
    return any(k in pid or k in t for k in LIVE_KEYWORDS)


class HappyCapyClient:
    """封装 Happy Capy 统一 REST API。"""

    def __init__(self, widgets_or_base_url: str, timeout: float = 15.0) -> None:
        self.base_url = derive_backend_base(widgets_or_base_url)
        self.timeout = timeout

    def _make_client(self, timeout: float | None = None) -> httpx.AsyncClient:
        # 代理跟随后端：直接访问局域网内的 Happy Capy 容器，不强制叠加外部代理
        return httpx.AsyncClient(
            timeout=httpx.Timeout(timeout or self.timeout),
            follow_redirects=True,
            trust_env=False,
            headers={"User-Agent": "HappyCapyDownloader/1.0"},
        )

    async def fetch_providers(self) -> list[dict[str, Any]]:
        """获取全部后端组件及其展开分类。"""
        async with self._make_client() as client:
            resp = await client.get(f"{self.base_url}/api/v1/providers")
            resp.raise_for_status()
            payload = resp.json()
        raw_list = payload.get("providers") or []
        providers: list[dict[str, Any]] = []
        for p in raw_list:
            pid = str(p.get("id") or "").strip()
            if not pid:
                continue
            title = str(p.get("title") or pid).strip()
            cats_raw = p.get("categories") or []
            categories = [
                {
                    "id": str(c.get("id") or "").strip(),
                    "title": str(c.get("title") or c.get("id") or "").strip(),
                }
                for c in cats_raw
                if str(c.get("id") or "").strip()
            ]
            providers.append(
                {
                    "id": pid,
                    "title": title,
                    "version": str(p.get("version") or ""),
                    "capabilities": list(p.get("capabilities") or []),
                    "categories": categories,
                    "is_live": is_live_provider(pid, title),
                }
            )
        # 补全部分组件缺失的分类（红果短剧、5x5x、8X8X）
        apply_category_overrides(providers)
        # 补充专项组件：黄果短剧 (huangguo_ai) 与 MissAV (missav)
        providers.extend(get_extra_providers_meta(providers))
        return providers

    def _normalize_item(
        self,
        raw: dict[str, Any],
        provider_id: str,
        provider_title: str,
        category_title: str = "",
    ) -> dict[str, Any]:
        poster = str(raw.get("posterUrl") or raw.get("posterPath") or "")
        if poster.startswith("/"):
            poster = f"{self.base_url}{poster}"
        return {
            "provider_id": provider_id,
            "provider_title": provider_title,
            "item_id": str(raw.get("id") or ""),
            "title": str(raw.get("title") or raw.get("id") or "未命名资源").strip(),
            "poster_url": poster,
            "description": str(raw.get("description") or "").strip(),
            "remark": str(raw.get("remark") or "").strip(),
            "media_type": str(raw.get("mediaType") or "tv"),
            "category_title": category_title,
        }

    async def browse(
        self,
        provider_id: str,
        provider_title: str,
        category_id: str = "",
        category_title: str = "",
        page: int = 1,
        proxy_url: str | None = None,
    ) -> dict[str, Any]:
        """获取组件首页或指定分类列表。"""
        if provider_id == HUANGGUO_ID:
            return await huangguo_browse(
                self.base_url, category_id, category_title, page, proxy_url=proxy_url
            )
        if provider_id == MISSAV_ID:
            res = await self.browse(
                "missav-official",
                provider_title or "MissAV",
                category_id,
                category_title,
                page,
                proxy_url=proxy_url,
            )
            for it in res.get("items") or []:
                it["provider_id"] = MISSAV_ID
                it["provider_title"] = provider_title or "MissAV"
            return res

        pid = quote(provider_id, safe="")
        if category_id and category_id != "__home__":
            url = f"{self.base_url}/api/v1/providers/{pid}/browse?category={quote(category_id, safe='')}&page={page}"
        else:
            url = f"{self.base_url}/api/v1/providers/{pid}/home?page={page}"
            category_title = category_title or "推荐/最新"

        async with self._make_client() as client:
            resp = await client.get(url)
            resp.raise_for_status()
            payload = resp.json()

        raw_items = payload.get("items") or []
        items = [
            self._normalize_item(r, provider_id, provider_title, category_title)
            for r in raw_items
            if r.get("id") is not None
        ]
        return {
            "items": items,
            "page": int(payload.get("page") or page),
            "page_count": int(payload.get("pageCount") or 1),
            "total": int(payload.get("total") or len(items)),
        }

    async def search_one(
        self,
        provider_id: str,
        provider_title: str,
        keyword: str,
        page: int = 1,
        timeout: float = 10.0,
        proxy_url: str | None = None,
    ) -> dict[str, Any]:
        """在单个组件内搜索影片名。"""
        if provider_id == HUANGGUO_ID:
            return await huangguo_search(
                self.base_url, keyword, page=page, timeout=timeout, proxy_url=proxy_url
            )
        if provider_id == MISSAV_ID:
            res = await self.search_one(
                "missav-official",
                provider_title or "MissAV",
                keyword,
                page=page,
                timeout=timeout,
                proxy_url=proxy_url,
            )
            res["provider_id"] = MISSAV_ID
            for it in res.get("items") or []:
                it["provider_id"] = MISSAV_ID
                it["provider_title"] = provider_title or "MissAV"
            return res

        pid = quote(provider_id, safe="")
        url = f"{self.base_url}/api/v1/providers/{pid}/search?q={quote(keyword, safe='')}&page={page}"
        try:
            async with self._make_client(timeout=timeout) as client:
                resp = await client.get(url)
                resp.raise_for_status()
                payload = resp.json()
            raw_items = payload.get("items") or []
            items = [
                self._normalize_item(r, provider_id, provider_title, f"搜索:{keyword}")
                for r in raw_items
                if r.get("id") is not None
            ]
            return {
                "provider_id": provider_id,
                "provider_title": provider_title,
                "items": items,
                "error": None,
            }
        except Exception as exc:
            return {
                "provider_id": provider_id,
                "provider_title": provider_title,
                "items": [],
                "error": str(exc)[:180],
            }

    async def stream_search(
        self,
        providers: list[dict[str, Any]],
        keyword: str,
        page: int = 1,
        concurrency: int = 6,
        timeout: float = 10.0,
    ) -> AsyncIterator[str]:
        """并发池搜索多个/全部组件，以 NDJSON 行流式返回（先回来的先展示）。"""
        sem = asyncio.Semaphore(max(1, min(concurrency, 16)))

        async def _worker(p: dict[str, Any]) -> dict[str, Any]:
            async with sem:
                return await self.search_one(
                    p["id"], p["title"], keyword, page=page, timeout=timeout
                )

        tasks = [asyncio.create_task(_worker(p)) for p in providers]
        total = len(tasks)
        done_cnt = 0
        yield json.dumps({"type": "start", "total": total}, ensure_ascii=False) + "\n"
        for coro in asyncio.as_completed(tasks):
            res = await coro
            done_cnt += 1
            res["type"] = "result"
            res["done"] = done_cnt
            res["total"] = total
            yield json.dumps(res, ensure_ascii=False) + "\n"
        yield json.dumps({"type": "done", "total": total}, ensure_ascii=False) + "\n"

    async def get_detail(self, provider_id: str, item_id: str) -> dict[str, Any]:
        """获取资源详情与剧集播放链接（对后端冷启动 Worker 的 502/503/504 与超时自动重试）。"""
        pid = quote(provider_id, safe="")
        iid = quote(str(item_id), safe="")
        url = f"{self.base_url}/api/v1/providers/{pid}/items/{iid}"
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                async with self._make_client(timeout=25.0) as client:
                    resp = await client.get(url)
                    if resp.status_code in (502, 503, 504) and attempt < 2:
                        last_exc = httpx.HTTPStatusError(
                            f"HTTP {resp.status_code}", request=resp.request, response=resp
                        )
                        await asyncio.sleep(1.5)
                        continue
                    resp.raise_for_status()
                    return resp.json()
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                if attempt < 2:
                    await asyncio.sleep(1.5)
                    continue
                raise
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("详情接口重试后仍失败")

    async def resolve_stream_info(
        self,
        provider_id: str,
        item_id: str,
        episode_index: int = 1,
    ) -> dict[str, Any]:
        """解析出目标剧集的最终播放 URL 与 customHeaders。"""
        if provider_id == HUANGGUO_ID:
            return await huangguo_resolve_stream(self.base_url, item_id, episode_index)
        if provider_id == MISSAV_ID:
            return await self.resolve_stream_info("missav-official", item_id, episode_index)

        eps = await self.get_all_episodes(provider_id, item_id)
        if not eps:
            raise RuntimeError("详情接口未返回任何可播放分集")
        target = eps[min(max(episode_index - 1, 0), len(eps) - 1)]
        target["episode_count"] = len(eps)
        return target

    async def get_all_episodes(
        self,
        provider_id: str,
        item_id: str,
    ) -> list[dict[str, Any]]:
        """获取标准后端组件的全部剧集列表（黄果短剧需动态按 ep 探测）。"""
        if provider_id == MISSAV_ID:
            return await self.get_all_episodes("missav-official", item_id)
        detail = await self.get_detail(provider_id, item_id)
        title = str(detail.get("title") or item_id).strip()
        results: list[dict[str, Any]] = []
        seq = 0
        for season in detail.get("seasons") or []:
            s_num = int(season.get("seasonNumber") or 1)
            for ep in season.get("episodes") or []:
                play_url = str(
                    ep.get("mediaUrl")
                    or ep.get("streamUrl")
                    or ep.get("videoUrl")
                    or ep.get("resolveUrl")
                    or ""
                ).strip()
                if play_url.startswith("/"):
                    play_url = f"{self.base_url}{play_url}"
                if not play_url:
                    continue
                seq += 1
                ep_num = int(ep.get("episodeNumber") or seq)
                results.append(
                    {
                        "url": play_url,
                        "resolve_url": str(ep.get("resolveUrl") or ""),
                        "headers": dict(ep.get("customHeaders") or ep.get("headers") or {}),
                        "title": title,
                        "season_number": s_num,
                        "episode_number": ep_num,
                        "episode_title": str(ep.get("title") or f"第{ep_num}集").strip(),
                    }
                )
        return results
