from app.core.config import TG_DOWNLOAD_DIR
from app.core.registry import EngineDescriptor

from .router import get_summary, get_unified_tasks, router
from .service import shutdown_engine, start_engine

ENGINE = EngineDescriptor(
    engine_id="telegram",
    title="Telegram",
    description="Telegram 频道/群组媒体增量归档（支持代理、大视频及前端验证码登录）",
    default_dir=str(TG_DOWNLOAD_DIR),
    router=router,
    startup=start_engine,
    shutdown=shutdown_engine,
    get_summary=get_summary,
    get_unified_tasks=get_unified_tasks,
)
