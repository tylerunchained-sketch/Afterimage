"""Shared, data-only file format for per-model observation instructions."""
from __future__ import annotations

import json
from pathlib import Path

from . import library as lib


def check_paths(paths):
    if not isinstance(paths, dict) or any(not isinstance(k, str) or not k.strip() for k in paths):
        raise ValueError("prompt_files 需要按模型 ID 填写提示词文件路径")
    for name in paths.values():
        if (not isinstance(name, str) or not Path(name).is_absolute() or "\0" in name
                or name.replace("\\", "/").startswith("//") or Path(name).suffix.lower() != ".json"):
            raise ValueError("prompt_files 需要本机 JSON 提示词文件的绝对路径")


def selected(spec):
    return spec.get("prompt_files", {}).get(spec.get("model"))


def _unique(pairs):
    obj = {}
    for name, value in pairs:
        if name in obj:
            raise ValueError("提示词文件有重复字段")
        obj[name] = value
    return obj


def check_text(kind, key, value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{lib.LABELS[kind]}提示词 {key} 需要非空文本")
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise ValueError(f"{lib.LABELS[kind]}提示词 {key} 含无效字符") from None


def read(path, kind):
    try:
        data = json.loads(Path(path).read_text("utf-8-sig"), object_pairs_hook=_unique)
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError):
        raise ValueError(f"无法读取{lib.LABELS[kind]}提示词文件，请检查路径、UTF-8 编码和 JSON 格式") from None
    if not isinstance(data, dict) or type(data.get("version")) is not int or data.pop("version") != 1:
        raise ValueError(f"{lib.LABELS[kind]}提示词文件需要 version 1")
    return data
