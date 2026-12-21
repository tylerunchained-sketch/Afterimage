"""The standalone CLI, desktop and native skill share one installed document."""
from hashlib import sha256
from pathlib import Path
import re
import sys


def installation():
    frozen = getattr(sys, "frozen", False)
    root = Path(sys.executable).parent if frozen else Path(__file__).resolve().parent.parent
    return root, root / ("Afterimage-CLI.exe" if frozen else "Afterimage.cmd")


def document(*, info=False, known=None):
    root, _ = installation()
    path = root / "skills" / "afterimage" / "SKILL.md"
    try:
        if path.resolve(strict=True) != path.absolute() or not path.is_file():
            raise ValueError
        body = path.read_text(encoding="utf-8-sig")
        if not body.strip():
            raise ValueError
    except (OSError, RuntimeError, ValueError):
        raise ValueError("无法读取随附的 skills/afterimage/SKILL.md，请检查安装文件。") from None
    # Exclude the self-referential version line. CRLF and LF copies are equivalent.
    content = re.sub(r"^Skill 版本 `[0-9a-f]{12}`\n", "", body, count=1, flags=re.M)
    revision = sha256(content.encode()).hexdigest()[:12]
    result = {"name": "afterimage", "revision": revision}
    if known == revision:
        result["unchanged"] = True
    elif not info:
        result["skill"] = body
    return result


def agent_prompt(home):
    root, launcher = installation()
    def quote(path):
        return "'" + str(path).replace("'", "''") + "'"

    try:
        revision = document(info=True)["revision"]
        instructions = (f"本机 Afterimage Skill 版本 {revision}。原生 Skill 或当前上下文已有同版正文时直接复用。"
                        "仅有名称和简介不算已读。缺少正文或版本不同时，任选下面一种方式读取一次。\n"
                        f"读取 {root / 'skills/afterimage/SKILL.md'}\n"
                        f"或运行 & {quote(launcher)} skill\n"
                        "以后核对更新可用 skill --known 已读版本号，同版只返回确认。\n")
    except ValueError as exc:
        instructions = f"{exc}\n"
    return (instructions + f"用以下 PowerShell 命令前缀查询本机资料库，后接 works 等子命令。\n"
            f"& {quote(launcher)} --home {quote(home)}\n"
            "讨论作品之前，以本次对话明确给出的观看进度为准，未提供时先问我。")
