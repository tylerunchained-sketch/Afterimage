"""Copy a frozen work, verify it, then switch its index before retiring any old files."""
import hashlib
import json
import shutil
import sqlite3
from pathlib import Path

from . import library as lib
from . import locations, runtime, storage


def _plan(db, title, parent):
    root = locations.parent_dir(db, parent)
    plan, selection, _, files, candidates = storage._inventory(db, title, None)
    if plan["missing"] or plan["protected"]:
        raise ValueError("有缺失、受保护或无法核实的资料。请接回原盘或修复文件再迁移。")
    if db.execute(f"SELECT 1 FROM jobs WHERE {storage._where('jobs')} AND state='running'",
                  (selection,)).fetchone() and runtime.busy(lib.home_of(db)):
        raise ValueError("这部作品正在处理，请先暂停并等当前步骤停下，再迁移。")
    keys = [locations.token(db, e["id"]) for e in plan["entries"]]
    if len(set(keys)) == 1 and keys[0] and locations.folder(db, keys[0]).parent == root:
        raise ValueError("这部作品已经保存在所选目录下。")
    sizes = {}
    for rel in files:
        attr = candidates.get(rel) or storage._asset(db, rel)[1]
        sizes[rel.split("|", 1)[1]] = attr[2]
    # Bind confirmation to the actual directory, not only a drive letter.
    identity = root.stat()
    proof = "relocate-" + lib.key(plan["preview_id"], keys, str(root), identity.st_dev, identity.st_ino)
    result = {"title": title, "entries": plan["entries"], "from": plan["locations"], "parent": str(root),
              "files": len(sizes), "bytes": sum(sizes.values()), "shared": plan["shared"],
              "records": plan["counts"]["notes"], "preview_id": proof}
    return result, files, candidates


def _staged(db, plan):
    saved = lib.get(db, "staging/" + plan["preview_id"])
    if not saved:
        return None
    key, path = json.loads(saved)
    dest = Path(path)
    if dest.parent != Path(plan["parent"]):
        raise ValueError("临时目录不符，请重新核对")
    try:
        dest.lstat()
    except FileNotFoundError:
        # Only an absent directory can be replaced. Never adopt a different occupant.
        return None
    locations.check(db, key, dest)
    return key, dest


def preview(db, title, parent):
    with db:
        db.execute("BEGIN")
        plan = _plan(db, title, parent)[0]
        plan["resuming"] = bool(_staged(db, plan))
        plan["free"] = shutil.disk_usage(plan["parent"]).free
        return plan


def _stage(db, plan):
    marker = "staging/" + plan["preview_id"]
    with lib.transaction(db):
        saved = _staged(db, plan)
        if saved:
            key, dest = saved
        else:
            if shutil.disk_usage(plan["parent"]).free < plan["bytes"]:
                raise ValueError("目标磁盘可用空间不足，未迁移。")
            key, dest = locations.create(db, plan["parent"], plan["title"])
            lib.put(db, marker, lib.pack([key, str(dest)]))
    return marker, key, dest


def _copy(db, files, entries, key, dest, progress):
    verified = {}
    docs = {}
    for i, rel in enumerate(sorted(files), 1):
        source, identity = storage._asset(db, rel)
        data = source.read_bytes()
        if storage._identity(source.lstat()) != identity:
            raise ValueError("源文件在复制时发生变化")
        name = rel.split("|", 1)[1]
        if hashlib.sha256(data).hexdigest() != source.stem:
            raise ValueError("源文件内容与记录不一致")
        locations.check(db, key, dest)
        locations.store(dest, data, image=name.startswith("frames/"))
        verified[name] = storage._identity((dest / name).lstat())
        progress(i, len(files))
    for entry in entries:
        mid = entry["id"]
        versions = [None] + [r[0] for r in db.execute("SELECT version FROM runs WHERE media=?", (mid,))]
        for version in versions:
            data = locations.document(db, mid, version)
            locations.check(db, key, dest)
            name = locations.store(dest, data)
            verified[name] = storage._identity((dest / name).lstat())
            docs[f"document/{mid}/{Path(name).stem}"] = name
    return verified, docs


def move(db, title, parent, confirm, progress=lambda done, total: None):
    with runtime.exclusive(lib.home_of(db), "relocate"):
        with db:
            db.execute("BEGIN")
            plan, files, _ = _plan(db, title, parent)
        if confirm != plan["preview_id"]:
            raise ValueError("作品或目标位置已变化，请重新预览")
        stage, key, dest = _stage(db, plan)
        try:
            with db:
                db.execute("BEGIN")
                verified, docs = _copy(db, files, plan["entries"], key, dest, progress)
            with lib.transaction(db):
                current, _, candidates = _plan(db, title, parent)
                if current["preview_id"] != confirm or lib.get(db, stage) != lib.pack([key, str(dest)]):
                    raise ValueError("复制期间作品发生变化，请重新预览")
                locations.check(db, key, dest)
                lib.put(db, "folder/" + key, dest)
                for name, expected in verified.items():
                    if storage._asset(db, key + "|" + name, roots={key: dest})[1] != expected:
                        raise ValueError("新资料在校验后已改变")
                locations.check(db, key, dest)
                for entry in plan["entries"]:
                    lib.put(db, f'place/{entry["id"]}', key)
                for k, v in docs.items():
                    lib.put(db, k, v)
                db.execute("DELETE FROM control WHERE name=?", (stage,))
                journal = storage._journal(db, confirm, candidates, key)
                lib.put(db, "last_removal", confirm)
        except (OSError, ValueError, sqlite3.Error) as exc:
            raise ValueError(f"未完成迁移，未清理源文件。范围未变时重试可复用已复制文件。\n{dest}\n{exc}") from exc
        result = {"title": title, "directory": str(dest), "moved": len(plan["entries"]), "shared": plan["shared"]}
        try:
            result.update(storage._reclaim(db, journal))
        except (OSError, ValueError, sqlite3.Error) as exc:
            result["warning"] = f"新位置已启用。原目录仍有待清理的文件。{exc}"
        return result
