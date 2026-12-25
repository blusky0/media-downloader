"""抖音 / TikTok 引擎注册入口（联动 TikTokDownloader Web API）。"""
from app.core.registry import EngineDescriptor

from .router import get_summary, get_unified_tasks, router
from .service import DOWNLOAD_DIR, start_engine

ENGINE = EngineDescriptor(
    engine_id="douyin",
    title="抖音 / TikTok",
    description="支持抖音口令自动提取、单视频免Cookie兜底、博主主页全量及增量追更下载",
    default_dir=str(DOWNLOAD_DIR),
    router=router,
    startup=start_engine,
    get_summary=get_summary,
    get_unified_tasks=get_unified_tasks,
)
