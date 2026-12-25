from app.core.registry import EngineDescriptor

from .router import get_summary, get_unified_tasks, router
from .service import DOWNLOAD_DIR, start_engine

ENGINE = EngineDescriptor(
    engine_id="gallery_dl",
    title="X / Gallery-DL",
    description="严格单线程串行下载、X 列表展开、22~27h 随机追更与 Cookie 管理",
    default_dir=str(DOWNLOAD_DIR),
    router=router,
    startup=start_engine,
    get_summary=get_summary,
    get_unified_tasks=get_unified_tasks,
)
