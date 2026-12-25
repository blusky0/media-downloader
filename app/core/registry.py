"""统一引擎注册中心：方便未来继续扩展新下载器插件。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from fastapi import APIRouter


@dataclass
class EngineDescriptor:
    engine_id: str
    title: str
    description: str
    default_dir: str
    router: APIRouter
    startup: Callable[[], Awaitable[None] | None] | None = None
    shutdown: Callable[[], Awaitable[None] | None] | None = None
    get_summary: Callable[[], dict[str, Any]] | None = None
    get_unified_tasks: Callable[[], list[dict[str, Any]]] | None = None


_ENGINES: list[EngineDescriptor] = []


def register_engine(desc: EngineDescriptor) -> None:
    _ENGINES.append(desc)


def list_engines() -> list[EngineDescriptor]:
    return list(_ENGINES)
