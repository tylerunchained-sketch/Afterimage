"""Plain-text visual prompt packs. Read once when a job or probe selects its model."""
from __future__ import annotations

from dataclasses import dataclass, field, fields

from . import library as lib
from . import prompt_files

# Keep the helpers available to agents using the original visual module.
check_paths = prompt_files.check_paths
selected = prompt_files.selected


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
    first_pass_overrides: dict[str, dict] = field(default_factory=dict)

    def recipe(self, task, *, review=False, focus=None, style=None):
        # Keep the selected preset even on a close look at a still or a moving subject.
        if task in ("motion", "detail"):
            task, focus = ("animation" if task == "motion" else "general"), task
        if task == "legacy":
            task = "general"
        # A measured instruction can stand on its own for one first-pass route.
        # In particular, a normal shot need not use the layout for a motion study.
        override = None if review else self.first_pass_overrides.get(focus or task)
        numbered = self.numbered
        if override:
            parts = (override["text"],)
            numbered = override.get("numbered", numbered)
        else:
            extra = {"detail": self.detail, "motion": self.motion, None: ""}[focus]
            parts = (self.common, self.tasks[task], extra, self.review if review else self.first_pass)
        if style == "concise":
            parts += (self.concise,)
        return "\n".join(text for text in parts if text), numbered or task in lib.STORY_TYPES

    def fingerprint(self, task=None, *, review=False, style=None):
        """An edit to another preset or phase must not discard useful progress."""
        if task is None:
            return lib.key(vars(self))
        variants = [None]
        if not review and task not in lib.STORY_TYPES:
            variants.append("detail")
            if task == "animation":
                variants.append("motion")
        return lib.key([self.recipe(task, review=review, focus=f, style=style) for f in variants])


def load(path):
    """Only validated text can enter a request. No interpolation of paths, options or environment."""
    data = prompt_files.read(path, "visual")
    if data.keys() - {f.name for f in fields(Pack)} or type(data.get("numbered", False)) is not bool:
        raise ValueError("画面提示词文件含未知字段，或 numbered 不是布尔值")
    tasks = data.get("tasks")
    if not isinstance(tasks, dict) or set(tasks) != set(lib.VISUAL_TYPES):
        raise ValueError("画面提示词 tasks 需要 " + "、".join(lib.VISUAL_TYPES))
    overrides = data.get("first_pass_overrides", {})
    if not isinstance(overrides, dict) or overrides.keys() - {*lib.VISUAL_TYPES, "motion", "detail"}:
        raise ValueError("first_pass_overrides 仅接受画面类型、motion 或 detail")
    for key, value in overrides.items():
        if (not isinstance(value, dict) or value.keys() - {"text", "numbered"}
                or type(value.get("numbered", False)) is not bool):
            raise ValueError(f"首遍指令 {key} 只接受 text 和可选的布尔值 numbered")
        prompt_files.check_text("visual", key, value.get("text"))
    for key, value in tasks.items():
        prompt_files.check_text("visual", key, value)
    for key in data.keys() - {"tasks", "numbered", "first_pass_overrides"}:
        prompt_files.check_text("visual", key, data[key])
    return Pack(**data)
