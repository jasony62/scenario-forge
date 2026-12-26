#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""paths.py — 数据根解析单点。

数据根（存放 projects/<项目>/、_agents.json、_agent_events.jsonl、_events/、
_runs.json、_agent_prompts.json 等的目录）由环境变量 SF_PROJECTS_DIR 决定，
缺省为仓库内 `projects/`。测试套件把它指向临时目录即可完全隔离，不再往
版本库里的 `projects/` 写测试项目登记与事件。

约定：所有读写数据根的地方（forge.py / agents.py / prompts.py / server.py）
都必须经此模块取路径，不在别处硬编码 `ROOT / "projects"`。
"""

import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_VAR = "SF_PROJECTS_DIR"
EVENTS_DIR_NAME = "_events"
LEGACY_EVENTS_NAME = "_agent_events.jsonl"
FRICTION_STATE_NAME = "_offbook_state.json"
BENCHES_DIR_NAME = "_benches"
BENCH_DIR_NAME = "bench"
_ARCHIVE_NAME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:-(\d+))?\.jsonl$")


def projects_dir():
    """返回数据根（不保证存在；写之前调用方自己 mkdir）。"""
    raw = os.environ.get(ENV_VAR, "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    return ROOT / "projects"


def events_dir():
    """事件按日归档目录（运行时数据，位于数据根下 `_events/`）。"""
    return projects_dir() / EVENTS_DIR_NAME


def legacy_events_files():
    """旧版轮转日志（旧在前：.1 然后当前文件）；只为兼容读取，不再写入。"""
    root = projects_dir()
    return [root / (LEGACY_EVENTS_NAME + ".1"), root / LEGACY_EVENTS_NAME]


def events_day_file(day, shard=1, base_dir=None):
    """某日某分片的归档文件路径：YYYY-MM-DD.jsonl / YYYY-MM-DD-02.jsonl。"""
    base = Path(base_dir) if base_dir is not None else events_dir()
    n = int(shard)
    suffix = "" if n <= 1 else f"-{n:02d}"
    return base / f"{day}{suffix}.jsonl"


def events_lock_file(base_dir=None):
    """事件归档互斥锁文件（点文件，不参与归档扫描与清理）。"""
    base = Path(base_dir) if base_dir is not None else events_dir()
    return base / ".lock"


def friction_state_file():
    """绕行巡检基线水位状态文件（运行时数据，位于数据根下）。"""
    return projects_dir() / FRICTION_STATE_NAME


def benches_dir():
    """标尺卷只读快照根目录（运行时数据，位于数据根下 `_benches/`）。"""
    return projects_dir() / BENCHES_DIR_NAME


def project_bench_dir(project):
    """活项目的标尺卷清单/评分台账目录：`<数据根>/<活项目>/bench/`。"""
    return projects_dir() / str(project) / BENCH_DIR_NAME


def bench_manifest_file(project, bench_id):
    """标尺卷冻结清单：`<数据根>/<活项目>/bench/BENCH-xxx.json`。"""
    return project_bench_dir(project) / f"{bench_id}.json"


def bench_scores_file(project, bench_id):
    """标尺卷评分记录（追加写 JSONL，预留给 bench-score）：`BENCH-xxx.scores.jsonl`。"""
    return project_bench_dir(project) / f"{bench_id}.scores.jsonl"


def bench_snapshot_dir(bench_id, base_project):
    """标尺卷只读快照副本目录：`<数据根>/_benches/<bench_id>-<base_project>/`。"""
    return benches_dir() / f"{bench_id}-{base_project}"


def parse_events_filename(name):
    """解析归档文件名 → (day, shard) 或 None。"""
    m = _ARCHIVE_NAME_RE.match(str(name))
    if not m:
        return None
    return m.group(1), int(m.group(2) or 1)


def events_archive_files(base_dir=None):
    """按日期、分片升序返回已存在的归档文件（不保证目录存在）。"""
    base = Path(base_dir) if base_dir is not None else events_dir()
    if not base.is_dir():
        return []
    found = []
    try:
        entries = list(base.iterdir())
    except OSError:
        return []
    for p in entries:
        if not p.is_file():
            continue
        parsed = parse_events_filename(p.name)
        if parsed is None:
            continue
        day, shard = parsed
        found.append((day, shard, p))
    found.sort(key=lambda item: (item[0], item[1]))
    return [p for _, _, p in found]
