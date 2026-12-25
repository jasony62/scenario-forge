#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""paths.py — 数据根解析单点。

数据根（存放 projects/<项目>/、_agents.json、_agent_events.jsonl、_runs.json、
_agent_prompts.json 等的目录）由环境变量 SF_PROJECTS_DIR 决定，缺省为仓库内
`projects/`。测试套件把它指向临时目录即可完全隔离，不再往版本库里的
`projects/` 写测试项目登记与事件。

约定：所有读写数据根的地方（forge.py / agents.py / prompts.py / server.py）
都必须经此模块取路径，不在别处硬编码 `ROOT / "projects"`。
"""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_VAR = "SF_PROJECTS_DIR"


def projects_dir():
    """返回数据根（不保证存在；写之前调用方自己 mkdir）。"""
    raw = os.environ.get(ENV_VAR, "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    return ROOT / "projects"
