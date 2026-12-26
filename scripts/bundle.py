#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""bundle.py — 项目包（.sfproj.json）导出与导入。

边界（v0.16）：
- `projects/` 是**运行时数据根**，不进版本库；可复用的项目内容以项目包形式
  存放/传递（示例放 examples/，团队内传单文件）。
- 一个包 = 一个 JSON 文件：manifest（格式/版本/来源/范围/计数）+ files 列表
  （相对路径、字节数、sha256、UTF-8 文本正文）。只收文本（.json/.jsonl/.md），
  不收二进制与运行时产物。
- 两种范围：
  - `content`（默认）：grid / suite-rules / approval-policy / personas / scenarios /
    rubrics / suites —— 可直接复用的项目内容；
  - `full`：再加 pending / tasks / reports / ledger.jsonl —— 完整快照，用于迁移。
- 导入先写临时目录、校验通过后整体改名，失败不留半成品；路径做越界与白名单校验，
  不信任包内的相对路径。

仅用 Python 标准库。
"""

import hashlib
import json
import os
import shutil
import uuid
from datetime import datetime
from pathlib import Path, PurePosixPath

import clock  # noqa: E402  当前时间单点（SF_NOW 可冻结）

FORMAT = "scenario-forge/project"
FORMAT_VERSION = 1
MAX_FILES = 3000
MAX_TOTAL_BYTES = 32 * 1024 * 1024
TEXT_SUFFIXES = {".json", ".jsonl", ".md"}

# 范围 → 允许的顶层条目（文件或目录名）
SCOPES = {
    "content": ["grid.json", "suite-rules.json", "approval-policy.json",
                "personas", "scenarios", "rubrics", "suites"],
    "full": ["grid.json", "suite-rules.json", "approval-policy.json",
             "personas", "scenarios", "rubrics", "suites",
             "pending", "tasks", "reports", "ledger.jsonl"],
}

REQUIRED_FILES = ("grid.json", "suite-rules.json")


class BundleError(Exception):
    """包校验/导入失败（forge 捕获后转统一错误码）。"""

    def __init__(self, message, code="VALIDATION", details=None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.details = details or {}


def _now_iso():
    return clock.now().isoformat(timespec="seconds")


def _sha(text):
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _scope_roots(scope):
    if scope not in SCOPES:
        raise BundleError(f"未知导出范围 {scope!r}", details={"allowed": list(SCOPES)})
    return SCOPES[scope]


def _iter_files(root, names):
    """按白名单顺序产出 (相对路径, 绝对路径)；目录只取文本文件。"""
    for name in names:
        p = root / name
        if p.is_file():
            yield PurePosixPath(name), p
        elif p.is_dir():
            for f in sorted(p.rglob("*")):
                if not f.is_file() or f.name.startswith("."):
                    continue
                yield PurePosixPath(f.relative_to(root).as_posix()), f


def export_project(root, name, scope="content", server_version=""):
    """把一个项目目录打成包（dict）。只读，不修改项目。"""
    root = Path(root)
    if not (root / "grid.json").is_file():
        raise BundleError(f"项目 {name} 缺少 grid.json，无法导出", "NOT_FOUND")
    files, total = [], 0
    for rel, path in _iter_files(root, _scope_roots(scope)):
        if path.suffix not in TEXT_SUFFIXES:
            raise BundleError(f"项目内含非文本文件，无法打包：{rel}",
                              details={"path": str(rel)})
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            raise BundleError(f"读取失败：{rel}（{e}）", details={"path": str(rel)})
        size = len(text.encode("utf-8"))
        total += size
        if len(files) + 1 > MAX_FILES or total > MAX_TOTAL_BYTES:
            raise BundleError("项目过大，超出单包上限（3000 文件 / 32 MB）",
                              details={"max_files": MAX_FILES, "max_bytes": MAX_TOTAL_BYTES})
        entry = {"path": rel.as_posix(), "bytes": size, "sha256": _sha(text), "content": text}
        files.append(entry)
    counts = {
        "files": len(files),
        "bytes": total,
        "personas": sum(1 for f in files if f["path"].startswith("personas/")),
        "scenarios": sum(1 for f in files if f["path"].startswith("scenarios/")),
        "rubrics": sum(1 for f in files if f["path"].startswith("rubrics/")),
        "suites": sum(1 for f in files if f["path"].startswith("suites/")),
        "tasks": sum(1 for f in files if f["path"].startswith("tasks/")),
        "reports": sum(1 for f in files if f["path"].startswith("reports/")),
        "pending": sum(1 for f in files if f["path"].startswith("pending/")),
    }
    return {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "exported_at": _now_iso(),
        "server_version": server_version,
        "source_project": name,
        "scope": scope,
        "counts": counts,
        "files": files,
    }


def _check_rel(raw):
    """包内相对路径校验：不许绝对路径、..、隐藏文件、非白名单顶层。"""
    if not isinstance(raw, str) or not raw or "\\" in raw:
        raise BundleError(f"非法文件路径：{raw!r}")
    pure = PurePosixPath(raw)
    if pure.is_absolute() or any(part in ("", ".", "..") for part in pure.parts):
        raise BundleError(f"非法文件路径（越界）：{raw}")
    if any(part.startswith(".") for part in pure.parts):
        raise BundleError(f"非法文件路径（隐藏文件）：{raw}")
    if pure.parts[0] not in SCOPES["full"]:
        raise BundleError(f"非法文件路径（不在项目白名单）：{raw}")
    if pure.suffix not in TEXT_SUFFIXES:
        raise BundleError(f"不支持的文件类型：{raw}")
    return pure


def validate_bundle(data):
    """校验包结构并返回规范化后的 {files:[{path,content}], scope, source_project}。"""
    if not isinstance(data, dict):
        raise BundleError("项目包必须是 JSON 对象")
    if data.get("format") != FORMAT:
        raise BundleError(f"不是 Scenario Forge 项目包（format={data.get('format')!r}）")
    if int(data.get("format_version") or 0) != FORMAT_VERSION:
        raise BundleError(f"包格式版本不支持：{data.get('format_version')!r}",
                          details={"supported": FORMAT_VERSION})
    raw_files = data.get("files")
    if not isinstance(raw_files, list) or not raw_files:
        raise BundleError("项目包缺少 files 列表")
    if len(raw_files) > MAX_FILES:
        raise BundleError("项目包文件数超上限", details={"max_files": MAX_FILES})
    files, seen, total = [], set(), 0
    for item in raw_files:
        if not isinstance(item, dict):
            raise BundleError("files 条目必须是对象")
        rel = _check_rel(item.get("path"))
        key = rel.as_posix()
        if key in seen:
            raise BundleError(f"项目包内路径重复：{key}")
        seen.add(key)
        content = item.get("content")
        if not isinstance(content, str):
            raise BundleError(f"文件正文必须是字符串：{key}")
        total += len(content.encode("utf-8"))
        if total > MAX_TOTAL_BYTES:
            raise BundleError("项目包体积超上限", details={"max_bytes": MAX_TOTAL_BYTES})
        if rel.suffix == ".json":
            try:
                json.loads(content)
            except json.JSONDecodeError as e:
                raise BundleError(f"JSON 解析失败：{key}（{e}）")
        files.append({"path": key, "content": content})
    for req in REQUIRED_FILES:
        if req not in seen:
            raise BundleError(f"项目包缺少必需文件：{req}", details={"missing": [req]})
    grid = json.loads(next(f["content"] for f in files if f["path"] == "grid.json"))
    for k in ("persona_axis", "task_axis", "cells"):
        if k not in grid:
            raise BundleError(f"grid.json 缺少字段 {k}", details={"field": k})
    rules = json.loads(next(f["content"] for f in files if f["path"] == "suite-rules.json"))
    for k in ("max_suite_size", "task_axis_ratio"):
        if k not in rules:
            raise BundleError(f"suite-rules.json 缺少字段 {k}", details={"field": k})
    scope = data.get("scope") if data.get("scope") in SCOPES else "full"
    return {"files": files, "scope": scope,
            "source_project": str(data.get("source_project") or ""),
            "format_version": FORMAT_VERSION}


def import_project(data, projects_dir, name):
    """把包导入为 projects_dir/name；已存在则冲突。返回摘要。"""
    projects_dir = Path(projects_dir)
    norm = validate_bundle(data)
    target = projects_dir / name
    if target.exists():
        raise BundleError(f"项目 {name} 已存在（导入不会覆盖；请换名或先删除）", "CONFLICT",
                          {"project": name})
    projects_dir.mkdir(parents=True, exist_ok=True)
    staging = projects_dir / f".import-{name}-{uuid.uuid4().hex[:8]}"
    try:
        staging.mkdir()
        for f in norm["files"]:
            dest = staging / f["path"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(f["content"], encoding="utf-8")
        for d in ("scenarios", "personas", "pending", "suites", "tasks", "reports"):
            (staging / d).mkdir(exist_ok=True)
        if target.exists():
            raise BundleError(f"项目 {name} 已存在", "CONFLICT", {"project": name})
        os.replace(staging, target)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    return {
        "ok": True,
        "project": name,
        "source_project": norm["source_project"],
        "scope": norm["scope"],
        "imported": {"files": len(norm["files"]),
                     "scenarios": sum(1 for f in norm["files"] if f["path"].startswith("scenarios/")),
                     "personas": sum(1 for f in norm["files"] if f["path"].startswith("personas/")),
                     "suites": sum(1 for f in norm["files"] if f["path"].startswith("suites/"))},
    }
