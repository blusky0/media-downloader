"""无黑框静默启动 PC 核显硬编节点（双击即可运行）。"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "pc_qsv_worker.py"
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
CREATE_NO_WINDOW = 0x08000000

if __name__ == "__main__":
    subprocess.Popen(
        [sys.executable, str(SCRIPT)],
        cwd=str(HERE),
        creationflags=BELOW_NORMAL_PRIORITY_CLASS | CREATE_NO_WINDOW,
        close_fds=True,
    )
