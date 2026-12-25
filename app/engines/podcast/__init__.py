from app.core.config import get_podcast_download_dir
from app.core.registry import EngineDescriptor

from .router import get_summary, get_unified_tasks, router
from .service import start_engine

ENGINE = EngineDescriptor(
    engine_id="podcast",
    title="有声书 / 播客",
    description="小宇宙、Podcast RSS 与 B站/YouTube 长视频一键转有声书直出 Audiobookshelf",
    default_dir=str(get_podcast_download_dir()),
    router=router,
    startup=start_engine,
    get_summary=get_summary,
    get_unified_tasks=get_unified_tasks,
)
