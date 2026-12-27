"""Build local release candidates from a clean checkout. Never contacts GitHub."""
import hashlib
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
from importlib import metadata
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from windows import ROOT, __version__, freeze

FILES = ("afterimage", "docs", "packaging", "prompts", "skills", "tests", "Afterimage.cmd",
         "requirements.txt", "LICENSE", "README.md", ".gitignore", ".gitattributes")


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def check_source(archive):
    names = archive.namelist()
    for name in names:
        if name.endswith("/") or name in ("docs/progress.png", "docs/model-setup.png", "docs/library.png",
                                          "docs/queue.png", "docs/board.png"):
            continue
        prompt = posixpath.dirname(name) in ("prompts", "prompts/audio") and name.endswith(".json")
        if not prompt and name != "LICENSE" and not name.endswith((".md", ".py", ".yaml", ".cmd", ".spec",
                                                    ".txt", ".gitignore", ".gitattributes")):
            raise ValueError(f"Unexpected source file: {name}")
        text = archive.read(name).decode("utf8")
        if name.endswith(".md"):
            for link in re.findall(r"\]\(([^)]+)\)", text):
                if link.startswith(("https://", "http://", "#")):
                    continue
                target = posixpath.normpath(posixpath.join(posixpath.dirname(name), link.split("#")[0]))
                if target not in names and target + "/" not in names:
                    raise ValueError(f"Broken link: {name} -> {target}")


def notices(app):
    folder = app / "licenses"
    shutil.copytree(ROOT / "packaging/licenses", folder)
    shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", folder / "Python.txt")
    for name in ("av", "numpy", "Pillow", "PySide6-Essentials", "shiboken6"):
        dist = metadata.distribution(name)
        for file in dist.files:
            if file.parts[1:2] == ("licenses",) and name in ("av", "numpy", "Pillow"):
                dest = folder / name / Path(*file.parts[2:])
            elif file.name.endswith(".spdx.json") and not file.name.startswith("pyside6-tools"):
                dest = folder / file.name
            else:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file.locate(), dest)
    for name in ("av/LICENSE.txt", "numpy/LICENSE.txt", "Pillow/LICENSE"):
        if not (folder / name).is_file():
            raise ValueError(f"Missing dependency notice {name}")


def main():
    if git("status", "--porcelain"):
        raise RuntimeError("Build from a clean checkout")
    revision = git("rev-parse", "HEAD").decode().strip()
    tag = f"Afterimage-{__version__}"
    output = ROOT / "dist" / (tag + "-" + revision[:8])
    if output.exists():
        raise FileExistsError(output)
    app = freeze()
    artifacts = app.parent / "assets"
    artifacts.mkdir()
    source = artifacts / f"{tag}-source.zip"
    source.write_bytes(git("archive", "--format=zip", revision, "--", *FILES))
    skill = artifacts / f"Afterimage-Skill-{__version__}.zip"
    with ZipFile(source) as archive, ZipFile(skill, "x", ZIP_DEFLATED) as bundle:
        check_source(archive)
        bundle.comment = revision.encode()
        bundle.writestr("afterimage/LICENSE", archive.read("LICENSE"))
        for member in archive.namelist():
            if member.endswith("/"):
                continue
            if member.startswith("skills/afterimage/"):
                bundle.writestr(member.removeprefix("skills/"), archive.read(member))
            if member.startswith(("docs/", "prompts/", "skills/", "afterimage/", "packaging/")) or member in (
                    "LICENSE", "README.md", "requirements.txt"):
                archive.extract(member, app)
    shutil.copyfile(source, app / source.name)
    shutil.copyfile(ROOT / "packaging/launcher.cmd", app / "Afterimage.cmd")
    notices(app)
    windows = artifacts / f"{tag}-windows-x64.zip"
    with ZipFile(windows, "x", ZIP_DEFLATED) as archive:
        archive.comment = revision.encode()
        for path in sorted(app.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(app))
    hashes = []
    for file in (windows, source, skill):
        with ZipFile(file) as archive:
            if archive.testzip() or archive.comment != revision.encode():
                raise ValueError(file)
        with file.open("rb") as stream:
            hashes.append(hashlib.file_digest(stream, "sha256").hexdigest() + "  " + file.name)
    (artifacts / "SHA256SUMS.txt").write_text("\n".join(hashes) + "\n", encoding="ascii")
    with tempfile.TemporaryDirectory(prefix="解压 验证 ") as temp:
        with ZipFile(windows) as archive:
            archive.extractall(temp)
        subprocess.run([sys.executable, ROOT / "packaging/smoke.py", temp], check=True, cwd=ROOT)
    if git("status", "--porcelain") or git("rev-parse", "HEAD").decode().strip() != revision:
        raise RuntimeError("Checkout changed during build")
    shutil.copytree(artifacts, output)
    print(output)


if __name__ == "__main__":
    main()
