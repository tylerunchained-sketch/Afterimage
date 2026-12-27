"""Plain-text visual prompt packs. Read once when a job or probe selects its model."""
from __future__ import annotations

import json
from dataclasses import dataclass, fields
from pathlib import Path

from . import library as lib


@dataclass(frozen=True)
class Pack:
    tasks: dict[str, str]
    common: str = ""
    first_pass: str = ""
    review: str = ""
    motion: str = ""
    detail: str = ""
    concise: str = ""
    numbered: bool = False

    def template(self, task, *, review=False, focus=None, style=None):
        # Keep the selected preset even on a close look at a still or a moving subject.
        if task in ("motion", "detail"):
            task, focus = ("animation" if task == "motion" else "general"), task
        if task == "legacy":
            task = "general"
        extra = {"detail": self.detail, "motion": self.motion, None: ""}[focus]
        parts = (self.common, self.tasks[task], extra, self.review if review else self.first_pass,
                 self.concise if style == "concise" else "")
        return "\n".join(text for text in parts if text)

    def fingerprint(self, task=None, *, review=False, style=None):
        """An edit to another preset or phase must not discard useful progress."""
        if task is None:
            return lib.key(vars(self))
        variants = [None]
        if not review and task not in lib.STORY_TYPES:
            variants.append("detail")
            if task == "animation":
                variants.append("motion")
        return lib.key(self.numbered or task in lib.STORY_TYPES,
                       [self.template(task, review=review, focus=f, style=style) for f in variants])


def check_paths(paths):
    if not isinstance(paths, dict) or any(not isinstance(k, str) or not k.strip() for k in paths):
        raise ValueError("visual.prompt_files 需要按模型 ID 填写提示词文件路径")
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


def load(path):
    """Only validated text can enter a request. No interpolation of paths, options or environment."""
    try:
        data = json.loads(Path(path).read_text("utf-8-sig"), object_pairs_hook=_unique)
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError):
        raise ValueError("无法读取画面提示词文件，请检查路径、UTF-8 编码和 JSON 格式") from None
    if not isinstance(data, dict) or type(data.get("version")) is not int or data.pop("version") != 1:
        raise ValueError("画面提示词文件需要 version 1")
    if data.keys() - {f.name for f in fields(Pack)} or type(data.get("numbered", False)) is not bool:
        raise ValueError("画面提示词文件含未知字段，或 numbered 不是布尔值")
    tasks = data.get("tasks")
    if not isinstance(tasks, dict) or set(tasks) != set(lib.VISUAL_TYPES):
        raise ValueError("画面提示词 tasks 需要 " + "、".join(lib.VISUAL_TYPES))
    for key, value in (*tasks.items(), *data.items()):
        if key in ("tasks", "numbered"):
            continue
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"画面提示词 {key} 需要非空文本")
        try:
            value.encode("utf-8")
        except UnicodeError:
            raise ValueError(f"画面提示词 {key} 含无效字符") from None
    return Pack(**data)
