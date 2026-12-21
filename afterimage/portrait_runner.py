"""Run the optional extractors in a local Python environment. Only the caller owns SQLite."""
from __future__ import annotations

import base64
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess as sp
import sys
import tempfile
import time

from . import library as lib, portrait_index as index, reader, runtime

KINDS = ("animation", "live")
SETTINGS = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Afterimage-settings"
HELP = "请在「角色索引设置」中选择独立 Python、检测和特征文件，详见 docs/characters.md。"


def settings(kind):
    if kind not in KINDS:
        raise ValueError("请选择动画或真人")
    file = SETTINGS / f"portraits-{kind}.json"
    if not file.exists():
        return {}
    cfg = json.loads(file.read_text(encoding="utf8"))
    if not isinstance(cfg, dict) or not all(isinstance(v, str) for v in cfg.values()):
        raise ValueError(HELP)
    return cfg


def interpreters(cfg):
    """The active path also works with settings from before per-device paths."""
    paths = {d: cfg[f"python_{d}"] for d in ("cpu", "cuda") if cfg.get(f"python_{d}")}
    if cfg.get("device") in ("cpu", "cuda") and cfg.get("python"):
        paths[cfg["device"]] = cfg["python"]
    return paths


def _root():
    return Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]


def probe(kind, device, python):
    """Return a short actionable problem or an empty string. Never load weights."""
    path = Path(python)
    if not path.is_absolute() or not path.is_file() or (os.name == "nt" and path.name.lower() != "python.exe"):
        return f"请选择 {device.upper()} 对应的独立环境 python.exe。"
    script = _root() / "afterimage" / "portrait_probe.py"
    if not script.is_file():
        return "缺少环境检查程序。请完整解压 Afterimage，保留 afterimage 目录。"
    try:
        result = sp.run([str(path), "-I", "-B", str(script), kind, device], cwd=script.parent,
                        creationflags=runtime.HIDDEN, stdin=sp.DEVNULL, capture_output=True,
                        timeout=20, check=True)
        # Native libraries may write diagnostic lines before the final JSON reply.
        problem = json.loads(result.stdout.splitlines()[-1])
        if isinstance(problem, str):
            return problem
    except sp.TimeoutExpired:
        return "检查超时。请检查独立环境，或点「重新检查」再试。"
    except OSError as exc:
        return f"无法启动所选 Python。请检查路径和权限。{exc}"
    except (sp.CalledProcessError, ValueError, IndexError):
        pass
    return "独立 Python 检查失败。请检查解释器、依赖和运行权限，或更换环境。"


def validate(kind, cfg):
    if kind not in KINDS or cfg.get("device") not in (("cpu",) if kind == "live" else ("cpu", "cuda")):
        raise ValueError(HELP)
    for key, label in (("python", "Python 解释器"), ("detector", "检测模型"), ("encoder", "特征模型")):
        path = Path(cfg.get(key) or "")
        if not path.is_absolute() or not path.is_file():
            raise ValueError(f"{lib.LABELS[kind]}角色索引缺少{label}。{HELP}")
        if key == "python" and os.name == "nt" and path.name.lower() != "python.exe":
            raise ValueError("请选择独立环境的 python.exe。")


def save(kind, cfg):
    validate(kind, cfg)
    cfg = {**cfg, "python_" + cfg["device"]: cfg["python"]}
    SETTINGS.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=SETTINGS, delete=False, mode="w", encoding="utf8") as f:
        f.write(lib.pack(cfg))
    Path(f.name).replace(SETTINGS / f"portraits-{kind}.json")


def _serve():
    """One request per batch. The helper never receives a catalogue path, name or episode."""
    try:
        from . import portrait_models
        kind, detector, encoder, device = sys.argv[1:]
        model = portrait_models.load(kind, detector, encoder, device)
        print("true", flush=True)
        for line in sys.stdin.buffer:
            images = [base64.b64decode(data) for data in json.loads(line)]
            output = index.extract(model, images, index.PROFILES[kind][1])
            print(json.dumps([base64.b64encode(b).decode() if b is not None else None for b in output]),
                  flush=True)
    except Exception as exc:
        print(json.dumps({"error": str(exc) or type(exc).__name__}), flush=True)


def _launch(kind, cfg):
    validate(kind, cfg)
    root = _root()
    if not (root / "afterimage" / "portrait_runner.py").is_file():
        raise ValueError("请完整解压 Afterimage，保留随附的 afterimage 源码目录。")
    code = ("import sys; sys.path.insert(0,sys.argv.pop(1)); "
            "from afterimage.portrait_runner import _serve; _serve()")
    return runtime.Child([cfg["python"], "-I", "-B", "-c", code, str(root), kind,
                          cfg["detector"], cfg["encoder"], cfg["device"]], cwd=root, pipes=True)


def _reply(proc):
    try:
        reply = json.loads(proc.stdout.readline())
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"角色索引环境未能运行，请检查 NumPy、Pillow、OpenCV 和 ONNX Runtime。{HELP}") from exc
    if isinstance(reply, dict):
        raise ValueError(f'{reply["error"]}。{HELP}')
    return reply


def _request(proc, images):
    proc.stdin.write(json.dumps([base64.b64encode(b).decode() for b in images]).encode() + b"\n")
    proc.stdin.flush()
    return [base64.b64decode(data, validate=True) if data is not None else None for data in _reply(proc)]


def process(db, scope, kind, *, check=lambda: None, report=lambda done, total: None, **filters):
    """Caller holds the engine lock. No helper is started for fully cached frames."""
    with ExitStack() as stack:
        proc = None

        def infer(images):
            nonlocal proc
            if proc is None:
                child = _launch(kind, settings(kind))
                proc = child.proc
                stack.callback(proc.stdout.close)
                stack.callback(proc.stdin.close)
                stack.callback(child.close)
                if _reply(proc) is not True:
                    raise ValueError(HELP)
                check()
            return _request(proc, images)

        result = index._features(db, scope, kind, None, check=check, report=report, infer=infer, **filters)
        if result["unreadable"]:
            raise ValueError(f'有 {result["unreadable"]} 张取样图不可读，请检查资料盘后补建。已建部分会保留。')
        return result


def queued(db, item, check):
    started = time.monotonic()

    def report(done, total):
        nonlocal started
        check(force=True)
        now = time.monotonic()
        db.execute("""UPDATE jobs SET done=?,cursor=?,elapsed=elapsed+?
                      WHERE id=? AND state='running' AND revision=?""",
                   (done, item["duration"] * done / max(1, total), now - started,
                    item["job"], item["revision"]))
        started = now

    scope = reader.Scope(item["title"], item["ep"])
    process(db, scope, item["reason"], mid=item["id"], check=check, report=report)
