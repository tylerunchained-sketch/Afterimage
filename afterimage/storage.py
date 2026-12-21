"""Preview, optionally copy, and then remove one exact library selection.

The catalogue commit records consent for specific unreferenced file identities.
A crash can leave extra bytes on disk, never a deliberately unlinked live frame.
"""
from __future__ import annotations

import hashlib
import json
import os
from contextlib import closing, contextmanager
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import tempfile

from . import library as lib, locations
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
                    counts["character_marks"] += len(entry.get("exclusions", ()))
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


def _asset(db, relative, *, roots=None):
    key, name = relative.split("|", 1)
    base = roots[key] if roots is not None else locations.check(db, key)
    if not key or name.startswith("frames/"):
        return _frame(base, name)
    path = locations.file_path(base, name)
    locations.verify_dirs(base, path)
    s = path.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1:
        raise ValueError("资料文件异常或有其他链接")
    return path, _identity(s)


def _assets(db, selection=None, *, exclude=False):
    operator = "NOT IN" if exclude else "IN"
    condition = f"WHERE r.media {operator} (SELECT value FROM json_each(?))" if selection else ""
    places = {int(k.split("/")[-1]): v for k, v in db.execute(
        "SELECT name,value FROM control WHERE name GLOB 'place/*'")}
    files = set()
    for mid, name in db.execute(
            "SELECT r.media,f.file FROM frames f JOIN runs r USING(version) " + condition,
            (selection,) if selection else ()):
        if name.startswith("records/"):
            raise ValueError("关键帧误指向文字资料，请检查索引")
        files.add(places.get(mid, "") + "|" + name)
    ids = set(json.loads(selection)) if selection else set()
    for k, name in db.execute("SELECT name,value FROM control WHERE name GLOB 'document/*'"):
        mid = int(k.split("/")[1])
        if selection is None or (mid in ids) != exclude:
            if not name.startswith("records/") or k != f"document/{mid}/{Path(name).stem}":
                raise ValueError("资料记录路径不符，请检查索引")
            files.add(places.get(mid, "") + "|" + name)
    return files


def _referenced(db, home, files, exclude=None):
    shared = set()
    for relative in _assets(db, exclude, exclude=True):
        if relative in files:
            shared.add(relative)
        else:
            key, name = relative.split("|", 1)
            if not locations.FILE.fullmatch(name):
                base = locations.folder(db, key)
                alias = Path(os.path.normpath(base / name))
                if alias.is_relative_to(base):
                    shared.add(key + "|" + alias.relative_to(base).as_posix().lower())
    return shared


def _journal(db, preview_id, candidates, target=None):
    entries = [(_JOURNAL + preview_id + "/" + Path(name).stem + "-" + lib.key(name), lib.pack([name, identity, target]))
               for name, identity in candidates.items()]
    db.executemany("INSERT INTO control VALUES(?,?)", entries)
    return entries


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
    tags = {locations.token(db, row["id"]) for row in rows}
    roots = {tag: locations.check(db, tag) for tag in tags}
    fingerprint, counts, _ = _fingerprint(db, selection)
    files = _assets(db, selection)
    shared = _referenced(db, home, files, selection)
    # A previous migration may still need this exact copy to verify an old
    # file before reclaiming it. Check again inside the committing transaction.
    for (value,) in db.execute("SELECT value FROM control WHERE name GLOB 'reclaim/*'"):
        entry = json.loads(value)
        if len(entry) == 3 and entry[2] in tags:
            required = entry[2] + "|" + entry[0].split("|", 1)[1]
            if required in files and required not in shared:
                raise ValueError("上次迁移还有旧文件待清理。请接回原盘，关闭占用文件的程序，"
                                 "在影视资料中点“继续清理”后再操作。")
    protected = _sources(db)
    candidates, kept, missing, unsafe = {}, 0, 0, 0
    for relative in sorted(files):
        if relative in shared:
            kept += 1
            continue
        try:
            path, signature = _asset(db, relative, roots=roots)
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
    plan["locations"] = sorted(map(str, roots.values()))
    plan["preview_id"] = "remove-" + lib.key(str(home), plan, fingerprint, sorted(files), candidates)
    return plan, selection, fingerprint, files, candidates


def preview(db, title, ids=None):
    with db:
        db.execute("BEGIN")
        return _inventory(db, title, ids)[0]


def _backup(db, parent, selection, fingerprint, files):
    home = lib.home_of(db)
    parent = Path(parent).resolve(strict=True)
    if parent.is_relative_to(home) or any((p / locations.MARKER).exists() for p in (parent, *parent.parents)):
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
            tag, name = relative.split("|", 1)
            if name.startswith("records/"):
                continue  # The backup already contains the original rows, not a link to the export.
            path, _ = _asset(db, relative)
            out = dest / name
            if out.exists() and lib.digest(out) == path.stem == lib.digest(path):
                continue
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


@contextmanager
def _locked(path, expected, *, delete=False):
    """Windows denies writes and renames through verification and reclamation."""
    if os.name != "nt":
        if lib.digest(path) != path.stem or _identity(path.lstat()) != expected:
            raise ValueError("文件已变化")
        yield
        if delete:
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
    handle = kernel.CreateFileW(str(path), 0x80010000 if delete else 0x80000000, 1, None, 3, 0x00200000, None)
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
        yield
        if not delete:
            return
        disposition = ct.c_ubyte(1)
        if not kernel.SetFileInformationByHandle(handle, 4, ct.byref(disposition), ct.sizeof(disposition)):
            raise ct.WinError(ct.get_last_error())


def _unlink(path, expected):
    with _locked(path, expected, delete=True):
        pass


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
    for key, value in records:
        data = json.loads(value)
        if len(data) == 5:  # 0.4.1 journal
            name = key.rsplit("/", 1)[-1]
            data = [f"|frames/{name[:2]}/{name}.jpg", data, None]
        files[key] = data
    candidates = {v[0] for v in files.values()}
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
                relative, expected, target = files[key]
                try:
                    locations.check(db, relative.split("|", 1)[0])
                except (ValueError, OSError):
                    failed += 1
                    continue
                try:
                    path, current = _asset(db, relative)
                    if relative not in shared and path not in protected and current == expected:
                        if target:
                            try:
                                new, identity = _asset(db, target + "|" + relative.split("|", 1)[1])
                                with _locked(new, identity):
                                    _unlink(path, current)
                            except (ValueError, OSError):
                                failed += 1
                                continue
                        else:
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
        lib.clear_unused_through(db, title)
        for entry in plan["entries"]:
            prefix = f'document/{entry["id"]}/'
            db.execute("DELETE FROM control WHERE name=? OR name GLOB ?", (f'place/{entry["id"]}', prefix + "*"))
        entries = _journal(db, preview_id, candidates)
    result = {"removed": plan["entries"], "backup": saved, "protected": plan["protected"]}
    try:
        result.update(_reclaim(db, entries))
        db.execute("VACUUM")
        if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
            result["warning"] = "记录已删除，资料库仍被占用，部分数据库空间稍后释放。"
    except (sqlite3.Error, OSError, ValueError) as exc:
        result["warning"] = f"记录已删除，部分空间尚未回收。{exc}"
    return result
