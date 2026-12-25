#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""_env.py — 测试数据根隔离。

每个测试套件在 import 时调用 isolate("<suite>")：
  - 若外部已给 SF_PROJECTS_DIR，沿用它（run_tests 已设则多套件共享一次临时根）；
  - 否则为本进程建一次性目录 .temp/test-projects/<suite>-<pid>/，退出时删除。

隔离根里只有骨架：一个空的 `default` 项目（缺 default 会让跨项目/缺省项目的
用例走到 NOT_FOUND 而不是预期的 403 / 200）。测试套件不会再往仓库内 projects/
写项目登记、智能体、事件与提示词覆盖，因此跑完 git status 保持干净。
"""

import atexit
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FORGE = ROOT / "scripts" / "forge.py"


def isolate(suite):
    raw = os.environ.get("SF_PROJECTS_DIR", "").strip()
    own = not raw
    if own:
        root = ROOT / ".temp" / "test-projects" / f"{suite}-{os.getpid()}"
        shutil.rmtree(root, ignore_errors=True)
        root.mkdir(parents=True, exist_ok=True)
        os.environ["SF_PROJECTS_DIR"] = str(root)
        atexit.register(shutil.rmtree, root, True)
    else:
        root = Path(raw).expanduser().resolve()
        root.mkdir(parents=True, exist_ok=True)
    if not (root / "default" / "grid.json").exists():
        subprocess.run([sys.executable, str(FORGE), "new-project", "--name", "default"],
                       capture_output=True, text=True, timeout=60)
    return root
