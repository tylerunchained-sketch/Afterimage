"""Independent listening instructions. Transcription never uses this pack."""
from __future__ import annotations

from dataclasses import dataclass, fields

from . import library as lib
from . import prompt_files


@dataclass(frozen=True)
class Pack:
    common: str = ""
    first_pass: str = ""
    review: str = ""
    concise: str = ""
    system: str = ""

    def recipe(self, *, review=False, style=None):
        parts = (self.common, self.review if review else self.first_pass,
                 self.concise if style == "concise" else "")
        return self.system or None, "\n".join(text for text in parts if text)

    def fingerprint(self):
        return lib.key(vars(self))


def load(path):
    data = prompt_files.read(path, "audio")
    if data.keys() - {f.name for f in fields(Pack)}:
        raise ValueError("声音提示词文件含未知字段，请检查是否误选了画面提示词")
    for key, value in data.items():
        prompt_files.check_text("audio", key, value)
    if "common" not in data and not {"first_pass", "review"} <= data.keys():
        raise ValueError("声音提示词需要 common，或同时提供 first_pass 和 review")
    return Pack(**data)
