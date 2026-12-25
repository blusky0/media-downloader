from app.core.config import BILI_DOWNLOAD_DIR, YT_DOWNLOAD_DIR
from app.core.registry import EngineDescriptor

from .router import get_summary, get_unified_tasks, router
from .service import start_engine

ENGINE = EngineDescriptor(
    engine_id="video_subs",
    title="B站 / YouTube",
    description="B站 UP主/合集与 YouTube 频道专线下载、字幕提取及定时追更",
    default_dir=f"{BILI_DOWNLOAD_DIR} & {YT_DOWNLOAD_DIR}",
    router=router,
    startup=start_engine,
    get_summary=get_summary,
    get_unified_tasks=get_unified_tasks,
)
