from app.core.config import WEIBO_DOWNLOAD_DIR
from app.core.registry import EngineDescriptor

from .router import get_summary, get_unified_tasks, router
from .service import start_engine

ENGINE = EngineDescriptor(
    engine_id="weibo",
    title="微博",
    description="微博博主与单条帖子下载（支持选择仅图片 / 仅视频 / 全部 + CookieCloud 同步）",
    default_dir=str(WEIBO_DOWNLOAD_DIR),
    router=router,
    startup=start_engine,
    get_summary=get_summary,
    get_unified_tasks=get_unified_tasks,
)
