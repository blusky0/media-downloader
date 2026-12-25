from app.core.registry import EngineDescriptor

from .config import DOWNLOAD_DIR
from .router import get_summary, get_unified_tasks, router, shutdown, startup

ENGINE = EngineDescriptor(
    engine_id="happy_capy",
    title="Happy Capy",
    description="96 个组件浏览、跨组件流式搜索、状态检测与批量下载",
    default_dir=str(DOWNLOAD_DIR),
    router=router,
    startup=startup,
    shutdown=shutdown,
    get_summary=get_summary,
    get_unified_tasks=get_unified_tasks,
)
