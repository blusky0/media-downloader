from app.core.config import GENERIC_DOWNLOAD_DIR
from app.core.registry import EngineDescriptor

from .router import get_summary, get_unified_tasks, manager, router, shutdown, startup

ENGINE = EngineDescriptor(
    engine_id="generic",
    title="通用测试",
    description="粘贴任意 URL 自动识别：直链 MP4 / .m3u8 (N_m3u8DL-RE) / yt-dlp",
    default_dir=str(GENERIC_DOWNLOAD_DIR),
    router=router,
    startup=startup,
    shutdown=shutdown,
    get_summary=get_summary,
    get_unified_tasks=get_unified_tasks,
)
