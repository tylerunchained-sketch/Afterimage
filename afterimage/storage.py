"""Preview, optionally copy, and then remove one exact library selection.

The catalogue commit records consent for specific unreferenced file identities.
A crash can leave extra bytes on disk, never a deliberately unlinked live frame.
"""
from __future__ import annotations

import hashlib
import json
import os
from contextlib import closing
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import tempfile

from . import library as lib
from .runtime import busy

_TABLES = {
    "media": ("id", "id"),
    "jobs": ("media", "id"),
    "runs": ("media", "version"),
    "notes": ("version", "version,n"),
    "frames": ("version", "version,n,at"),
}
_CHANGED = "资料在预览后已变化，未删除。请重新核对范围。"
_FRAME = re.compile(r"frames/([a-f0-9]{2})/(\1[a-f0-9]{62})\.jpg")
_JOURNAL = "reclaim/"


def choices(db, title):
    return [dict(r) for r in db.execute("SELECT id,ep FROM media WHERE title=? ORDER BY ep,id", (title,))]


def _where(table):
    column = _TABLES[table][0]
    ids = "SELECT value FROM json_each(?)"
    if column == "version":
        ids = f"SELECT version FROM runs WHERE media IN ({ids})"
    return f"{column} IN ({ids})"


def _rows(db, table, selection):
    return db.execute(f"SELECT * FROM {table} WHERE {_where(table)} ORDER BY {_TABLES[table][1]}", (selection,))


def _fingerprint(db, selection):
    counts, files = {"user_checks": 0, "character_marks": 0}, set()
    digest = hashlib.sha256()
    for table in _TABLES:
        counts[table] = 0
        digest.update(table.encode())
        for row in _rows(db, table, selection):
            digest.update(lib.pack(tuple(row)).encode())
            counts[table] += 1
            if table == "frames":
                files.add(row["file"])
            elif table == "media":
                for entry in json.loads(row["info"]).get("annotations", {}).values():
                    counts["user_checks"] += len(entry.get("checks", ()))
                    counts["character_marks"] += len(entry.get("characters", ()))
    return digest.hexdigest(), counts, files


def _sources(db):
    protected = set()
    for path, subs, info in db.execute("SELECT path,subs,info FROM media"):
        for name in [path, *json.loads(subs), *json.loads(info).get("subs", [])]:
            if not name.startswith(("#", "@")):
                source = Path(name)
                protected.add(source.absolute())
                if not str(source).startswith("\\\\"):
                    protected.add(source.resolve())
    return protected


def _identity(s):
    # On Windows stat(path) and fstat(handle) can disagree about ctime after a rename.
    born = getattr(s, "st_birthtime_ns", s.st_ctime_ns)
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, born]


def _frame(home, relative):
    if not _FRAME.fullmatch(relative):
        raise ValueError("关键帧路径不属于本资料库")
    path = home / relative
    for entry in (path.parent.parent, path.parent, path):
        s = entry.lstat()
        if stat.S_ISLNK(s.st_mode) or getattr(s, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("关键帧目录或文件有重定向")
    if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or path.resolve(strict=True) != path:
        raise ValueError("关键帧文件异常或有其他链接")
    return path, _identity(s)


def _referenced(db, home, files, exclude=None):
    """Use the same alias rules at preview, commit and every retry."""
    # Bound the working set by this selection even when the rest of the library is large.
    query = "SELECT file FROM frames"
    if exclude:
        query += f" WHERE NOT ({_where('frames')})"
    shared = set()
    for (name,) in db.execute(query, (exclude,) if exclude else ()):
        if name not in files and not _FRAME.fullmatch(name):
            alias = Path(os.path.normpath(home / name))
            if alias.is_relative_to(home):
                name = alias.relative_to(home).as_posix().lower()
        if name in files:
            shared.add(name)
    return shared


def _inventory(db, title, ids):
    home = lib.home_of(db)
    rows = choices(db, title)
    if ids is not None:
        rows = [r for r in rows if r["id"] in ids]
        if len(rows) != len(ids):
            raise ValueError(_CHANGED)
    if not rows:
        raise ValueError("请先选择要管理的作品和集数")
    selection = lib.pack([r["id"] for r in rows])
    fingerprint, counts, files = _fingerprint(db, selection)
    shared = _referenced(db, home, files, selection)
    protected = _sources(db)
    candidates, kept, missing, unsafe = {}, 0, 0, 0
    for relative in sorted(files):
        if relative in shared:
            kept += 1
            continue
        try:
            path, signature = _frame(home, relative)
            if path in protected:
                unsafe += 1
                continue
            candidates[relative] = signature
        except FileNotFoundError:
            missing += 1
        except (OSError, ValueError):
            unsafe += 1
    plan = {"title": title, "entries": rows, "whole_work": ids is None, "counts": counts,
            "unique_frames": len(candidates), "estimated_frame_bytes": sum(s[2] for s in candidates.values()),
            "shared": kept, "missing": missing, "protected": unsafe}
    plan["preview_id"] = "remove-" + lib.key(str(home), plan, fingerprint, candidates)
    return plan, selection, fingerprint, files, candidates


def preview(db, title, ids=None):
    with db:
        db.execute("BEGIN")
        return _inventory(db, title, ids)[0]


def _backup(db, parent, selection, fingerprint, files):
    home = lib.home_of(db)
    parent = Path(parent).resolve(strict=True)
    if parent.is_relative_to(home):
        raise ValueError("请把备份另存到资料库之外的文件夹")
    dest = Path(tempfile.mkdtemp(prefix="Afterimage-backup-", dir=parent))
    try:
        with closing(lib.connect(dest)) as copy:
            with lib.transaction(copy):
                for table in _TABLES:
                    rows = _rows(db, table, selection)
                    marks = ",".join("?" for _ in rows.description)
                    copy.executemany(f"INSERT INTO {table} VALUES({marks})", rows)
            if (copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
                    or copy.execute("PRAGMA foreign_key_check").fetchone()
                    or _fingerprint(copy, selection)[0] != fingerprint):
                raise ValueError("备份资料校验不一致")
        for relative in sorted(files):
            path, _ = _frame(home, relative)
            out = dest / relative
            out.parent.mkdir(parents=True, exist_ok=True)
            with path.open("rb") as source, out.open("xb") as target:
                shutil.copyfileobj(source, target)
                target.flush()
                os.fsync(target.fileno())
            if lib.digest(out) != path.stem:
                raise ValueError("备份关键帧校验不一致")
    except (OSError, ValueError, sqlite3.Error) as exc:
        raise ValueError(f"备份未完成，未删除资料。请检查 {dest}\n{exc}") from exc
    return str(dest)


def _unlink(path, expected):
    """On Windows verify and delete through the same handle. Deny writes and renames while checking."""
    if os.name != "nt":
        if lib.digest(path) != path.stem or _identity(path.lstat()) != expected:
            raise ValueError("文件已变化")
        path.unlink()
        return
    import ctypes as ct
    import msvcrt
    from ctypes import wintypes as wt

    kernel = ct.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE]
    kernel.CreateFileW.restype = wt.HANDLE
    kernel.SetFileInformationByHandle.argtypes = [wt.HANDLE, ct.c_int, wt.LPVOID, wt.DWORD]
    # GENERIC_READ | DELETE, FILE_SHARE_READ, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT.
    handle = kernel.CreateFileW(str(path), 0x80010000, 1, None, 3, 0x00200000, None)
    if handle == wt.HANDLE(-1).value:
        raise ct.WinError(ct.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        kernel.CloseHandle(wt.HANDLE(handle))
        raise
    with os.fdopen(fd, "rb") as source:
        s = os.fstat(fd)
        if (_identity(s) != expected or s.st_nlink != 1 or path.resolve(strict=True) != path
                or hashlib.file_digest(source, "sha256").hexdigest() != path.stem):
            raise ValueError("文件已变化")
        disposition = ct.c_ubyte(1)
        if not kernel.SetFileInformationByHandle(handle, 4, ct.byref(disposition), ct.sizeof(disposition)):
            raise ct.WinError(ct.get_last_error())


def pending(db):
    return db.execute("SELECT count(*) FROM control WHERE name GLOB 'reclaim/*'").fetchone()[0]


def retry(db, *, confirm=None):
    records = [tuple(r) for r in db.execute("SELECT name,value FROM control WHERE name GLOB 'reclaim/*' ORDER BY name")]
    preview_id = "reclaim-" + lib.key(str(lib.home_of(db)), records)
    if confirm is None:
        return {"pending": len(records), "preview_id": preview_id}
    if confirm != preview_id:
        raise ValueError(_CHANGED)
    return _reclaim(db, records)


def _reclaim(db, records):
    """Retry only files in a previously confirmed operation. Never sweep directories."""
    home = lib.home_of(db)
    freed = skipped = failed = 0
    previous = None
    files = {}
    for key, _ in records:
        name = key.rsplit("/", 1)[-1]
        files[key] = f"frames/{name[:2]}/{name}.jpg"
    candidates = set(files.values())
    for offset in range(0, len(records), 64):
        with lib.transaction(db):
            # Between batches another connection can publish new references. A write
            # transaction prevents a change between this check and the handle operation.
            revision = db.execute("PRAGMA data_version").fetchone()[0]
            if revision != previous:
                protected = _sources(db)
                shared = _referenced(db, home, candidates)
                previous = revision
            for key, value in records[offset:offset + 64]:
                if not value or lib.get(db, key) != value:
                    continue
                relative = files[key]
                try:
                    path, current = _frame(home, relative)
                    if relative not in shared and path not in protected and current == json.loads(value):
                        _unlink(path, current)
                        freed += current[2]
                    else:
                        skipped += 1
                except FileNotFoundError:
                    pass
                except ValueError:
                    skipped += 1
                except OSError:
                    failed += 1
                    continue
                db.execute("DELETE FROM control WHERE name=?", (key,))
    return {"removed_frame_bytes": freed, "kept": skipped, "retry": failed}


def _confirmed(db, title, ids, preview_id):
    plan, selection, fingerprint, files, candidates = _inventory(db, title, ids)
    if plan["preview_id"] != preview_id:
        raise ValueError(_CHANGED)
    if (db.execute(f"SELECT 1 FROM jobs WHERE {_where('jobs')} AND state='running'", (selection,)).fetchone()
            and busy(lib.home_of(db))):
        raise ValueError("所选资料正在处理，请等这项完成或暂停处理后再试")
    return plan, selection, fingerprint, files, candidates


def remove(db, title, ids, preview_id, *, backup=None, no_backup=False):
    if bool(backup) == bool(no_backup):
        raise ValueError("请选择另存备份的位置，或明确选择不保留备份")
    saved = None
    if backup:
        with db:
            db.execute("BEGIN")
            _, selection, fingerprint, files, _ = _confirmed(db, title, ids, preview_id)
            saved = _backup(db, backup, selection, fingerprint, files)
    with lib.transaction(db):
        try:
            plan, selection, _, _, candidates = _confirmed(db, title, ids, preview_id)
        except ValueError as exc:
            if saved:
                raise ValueError(f"{exc} 已保存备份 {saved}") from exc
            raise
        for table in ("media", "jobs"):
            lib.put(db, "retired_" + table, lib.next_id(db, table) - 1)
        lib.put(db, "last_removal", preview_id)
        for table in ("frames", "notes", "runs", "jobs", "media"):
            db.execute(f"DELETE FROM {table} WHERE {_where(table)}", (selection,))
        entries = [(_JOURNAL + preview_id + "/" + Path(path).stem, lib.pack(identity))
                   for path, identity in candidates.items()]
        db.executemany("INSERT INTO control VALUES(?,?)", entries)
    result = {"removed": plan["entries"], "backup": saved, "protected": plan["protected"]}
    try:
        result.update(_reclaim(db, entries))
        db.execute("VACUUM")
        if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
            result["warning"] = "记录已删除，资料库仍被占用，部分数据库空间稍后释放。"
    except (sqlite3.Error, OSError, ValueError) as exc:
        result["warning"] = f"记录已删除，部分空间尚未回收。{exc}"
    return result
