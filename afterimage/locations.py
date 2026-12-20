"""Managed work folders. The catalogue remains the shared index and queue."""
import hashlib
import json
import os
import re
import stat
import tempfile
import uuid
from pathlib import Path

from . import library as lib

MARKER = ".afterimage-work"
MISSING = "找不到作品资料目录"
MISMATCH = "作品资料目录的归属标记缺失或不匹配"
ROOT = "default_work_root"
TOKEN = re.compile("[0-9a-f]{32}")
FILE = re.compile(r"(frames|records)/([a-f0-9]{2})/(\2[a-f0-9]{62})\.(jpg|json)")


def default(db):
    return Path(lib.get(db, ROOT) or lib.home_of(db) / "作品")


def token(db, mid):
    return lib.get(db, f"place/{mid}")


def folder(db, key):
    if not key:
        return lib.home_of(db)
    path = Path(lib.get(db, "folder/" + key))
    if not TOKEN.fullmatch(key) or not path.is_absolute():
        raise ValueError("找不到作品资料目录，请检查索引")
    return path


def path_for(db, mid):
    return folder(db, token(db, mid))


def existing(db, title, exclude=-1):
    return [r[0] for r in db.execute("""SELECT c.value FROM media m JOIN control c
        ON c.name='place/'||m.id WHERE m.title=? AND m.id<>? ORDER BY m.id DESC""", (title, exclude))]


def directories(db, title):
    return list(dict.fromkeys(path_for(db, r[0]) for r in db.execute(
        "SELECT id FROM media WHERE title=? ORDER BY id DESC", (title,))))


def _clean(title):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", title).strip(" .")[:64].rstrip(" .") or "作品"
    return "_" + name if os.path.isreserved(name) else name


def parent_dir(db, path):
    if not str(path).strip() or not Path(path).is_absolute() or str(path).startswith(("\\\\", "//")):
        raise ValueError("请选择本机的绝对目录")
    root = Path(path)
    resolved = root.resolve(strict=True) if root.is_dir() else None
    if resolved != root:
        raise ValueError(f"目录不可用或有重定向，请确认磁盘已连接并选择实际目录。\n{root}")
    if root.is_relative_to(lib.home_of(db) / "frames") or any(
            (p / MARKER).exists() for p in (root, *root.parents)):
        raise ValueError("请选择上层目录，不要选在资料文件夹内部")
    return resolved


def _owner(db, key):
    return lib.pack([key, lib.key(os.path.normcase(lib.home_of(db)))]).encode()


def create(db, parent, title):
    parent = parent_dir(db, parent)
    name = _clean(title)
    key = uuid.uuid4().hex
    dest = parent / name
    if dest in (lib.home_of(db) / "frames", lib.home_of(db) / "作品"):
        dest = parent / (name + " · " + key[:8])
    try:
        dest.mkdir()
    except FileExistsError:
        dest = parent / (name + " · " + key[:8])
        dest.mkdir()
    with (dest / MARKER).open("xb") as out:
        out.write(_owner(db, key))
        out.flush()
        os.fsync(out.fileno())
    return key, dest


def check(db, key, dest=None):
    path = dest if dest is not None else folder(db, key)
    if key:
        marker = path / MARKER
        if not path.is_dir():
            raise ValueError(f"{MISSING}。目录可能已改名、移动，或磁盘未连接。\n{path}")
        if (not marker.is_file() or marker.resolve(strict=True) != marker or
                marker.stat().st_size > 4096 or marker.read_bytes() != _owner(db, key)):
            raise ValueError(f"{MISMATCH}。请检查是否为原来的作品目录。\n{path}")
    return path


def assign(db, mid, title, parent, *, remember=False):
    keys = existing(db, title, mid)
    if remember:
        parent = parent_dir(db, parent)
        keys = [k for k in keys if folder(db, k).parent == parent]
    if keys:
        key = keys[0]
        check(db, key)
    else:
        if parent == lib.home_of(db) / "作品" and not remember:
            parent.mkdir(exist_ok=True)
        key, dest = create(db, parent, title)
        lib.put(db, "folder/" + key, dest)
    lib.put(db, f"place/{mid}", key)
    if remember:
        lib.put(db, ROOT, parent)


def file_path(base, name):
    match = FILE.fullmatch(name)
    if not match or (match[1] == "frames") != (match[4] == "jpg"):
        raise ValueError("资料文件名不合法")
    return base / name


def verify_dirs(base, path):
    for entry in (path.parent.parent, path.parent, path):
        try:
            s = entry.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(s.st_mode) or getattr(s, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("资料目录或文件有重定向")
    if path.resolve() != path or not path.is_relative_to(base):
        raise ValueError("资料文件路径已改变")


def store(base, data, *, image=False):
    """Content-addressed publication. Never overwrite an existing file."""
    digest = hashlib.sha256(data).hexdigest()
    prefix, ext = ("frames", "jpg") if image else ("records", "json")
    name = f"{prefix}/{digest[:2]}/{digest}.{ext}"
    path = file_path(base, name)
    verify_dirs(base, path)
    if not path.exists():
        path.parent.parent.mkdir(exist_ok=True)
        path.parent.mkdir(exist_ok=True)
        verify_dirs(base, path)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete_on_close=False) as temp:
            temp.write(data)
            temp.flush()
            os.fsync(temp.fileno())
            temp.close()
            # Windows rename refuses to replace another writer's file.
            if os.name == "nt":
                os.rename(temp.name, path)
            else:
                os.link(temp.name, path)
    verify_dirs(base, path)
    if path.stat().st_nlink != 1 or lib.digest(path) != digest:
        raise ValueError(f"资料文件校验失败，未覆盖同名文件。\n{path}")
    return name


def document(db, mid, version=None):
    """Portable observations, separately from the private application configuration."""
    m = lib.medium(db, mid)
    doc = {"format": 1, "id": mid, "title": m["title"], "episode": m["ep"]}
    if version is None:
        doc.update(annotations=json.loads(m["info"]).get("annotations", {}), mode=m["mode"])
    else:
        run = db.execute("SELECT * FROM runs WHERE version=? AND media=?", (version, mid)).fetchone()
        doc.update(version=version, layer=run["layer"], parent=run["parent"], created=run["created"],
                   complete=bool(run["complete"]), interval=[run["lo"], run["hi"]],
                   reason=run["reason"], provenance=json.loads(run["provenance"]), observations=[])
        frames = {}
        for i, at, file in db.execute("SELECT n,at,file FROM frames WHERE version=? ORDER BY n,at", (version,)):
            frames.setdefault(i, []).append({"at": at, "file": file})
        for row in db.execute("SELECT * FROM notes WHERE version=? ORDER BY n", (version,)):
            doc["observations"].append({"n": row["n"], "start": row["start"], "end": row["end"],
                                        "text": row["brief"], "body": json.loads(row["body"]),
                                        "frames": frames.get(row["n"], [])})
    return lib.pack(doc).encode("utf8")


def publish(db, mid, version=None):
    key = token(db, mid)
    if key:
        name = store(check(db, key), document(db, mid, version))
        lib.put(db, f"document/{mid}/{Path(name).stem}", name)
