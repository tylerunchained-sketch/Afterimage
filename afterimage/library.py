"""Small on-disk catalogue. Only the worker writes observations."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path

HOME = Path(os.environ.get("AFTERIMAGE_HOME") or
            Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Afterimage")
CONFIG = HOME / "models.json"
LAYERS = ("subtitles", "visual", "audio")


def pack(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def key(*items):
    return hashlib.sha256(pack(items).encode()).hexdigest()[:24]


def signature(source):
    p = Path(source)
    s = p.stat()
    return [str(p.resolve()), s.st_size, s.st_mtime_ns]


def settings():
    return json.loads(CONFIG.read_text("utf-8-sig")) if CONFIG.exists() else {}


def connect(home=HOME, *, readonly=False):
    path = home / "library.sqlite3"
    if readonly:
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=8, isolation_level=None)
    else:
        home.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path, timeout=8, isolation_level=None)
    db.row_factory = sqlite3.Row
    if not readonly:
        db.executescript("""
        PRAGMA foreign_keys=ON;
        CREATE TABLE IF NOT EXISTS media (
            id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE COLLATE NOCASE,
            title TEXT NOT NULL, ep INTEGER NOT NULL, track TEXT, subs TEXT NOT NULL,
            info TEXT NOT NULL, duration REAL DEFAULT 0, pos INTEGER, urgent INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS tasks (
            media INTEGER REFERENCES media(id), layer TEXT, state TEXT DEFAULT 'pending',
            done INTEGER DEFAULT 0, total INTEGER DEFAULT 0, elapsed REAL DEFAULT 0,
            version TEXT, error TEXT DEFAULT '', PRIMARY KEY(media,layer)
        );
        CREATE TABLE IF NOT EXISTS runs (
            version TEXT PRIMARY KEY, media INTEGER, layer TEXT, source TEXT,
            provenance TEXT, created REAL
        );
        CREATE TABLE IF NOT EXISTS notes (
            version TEXT, n INTEGER, start REAL, end REAL, summary TEXT,
            detail TEXT, PRIMARY KEY(version,n)
        );
        CREATE INDEX IF NOT EXISTS timeline ON notes(version,start,end);
        CREATE TABLE IF NOT EXISTS corrections (
            version TEXT, n INTEGER, stamp REAL, body TEXT, author TEXT, PRIMARY KEY(version,n,stamp)
        );
        CREATE TABLE IF NOT EXISTS control (name TEXT PRIMARY KEY, value TEXT);
        CREATE VIEW IF NOT EXISTS current_notes AS
            SELECT t.media,t.layer,n.* FROM tasks t JOIN notes n USING(version);
        """)
    return db


def get(db, name, default=""):
    row = db.execute("SELECT value FROM control WHERE name=?", (name,)).fetchone()
    return row[0] if row else default


def put(db, name, value):
    db.execute("INSERT OR REPLACE INTO control VALUES(?,?)", (name, str(value)))


def task(db, media, layer, **fields):
    db.execute("UPDATE tasks SET " + ",".join(f"{k}=?" for k in fields)
               + " WHERE media=? AND layer=?", (*fields.values(), media, layer))


def enqueue(db, path, title, ep, track=None, subs=None, info=None):
    path = str(Path(path).resolve())
    db.execute("BEGIN IMMEDIATE")
    try:
        row = db.execute("SELECT * FROM media WHERE path=?", (path,)).fetchone()
        if not row:
            cur = db.execute("""INSERT INTO media(path,title,ep,track,subs,info,pos)
                VALUES(?,?,?,?,?,?,(SELECT coalesce(max(pos),0)+1 FROM media))""",
                             (path, title, ep, track, pack(subs or []), pack(info or {})))
            mid = cur.lastrowid
            db.executemany("INSERT INTO tasks(media,layer) VALUES(?,?)",
                           [(mid, layer) for layer in LAYERS])
        else:
            mid = row["id"]
            if row["pos"] is None:
                db.execute("UPDATE media SET pos=(SELECT coalesce(max(pos),0)+1 FROM media) WHERE id=?", (mid,))
                db.execute("UPDATE tasks SET state='pending',error='' WHERE media=? AND state!='done'", (mid,))
        db.commit()
        return mid
    except BaseException:
        db.rollback()
        raise


def reset(db, mid, layer=None, force=False):
    """A rerun keeps old evidence and annotations, including partial runs."""
    for name in (layer,) if layer else LAYERS:
        if force:
            put(db, f"revision:{mid}:{name}", time.time_ns())
        task(db, mid, name, state="pending", done=0, total=0, elapsed=0, version=None, error="")


def next_task(db):
    return db.execute("""
        SELECT m.*, t.layer FROM media m JOIN tasks t ON m.id=t.media
        WHERE m.pos IS NOT NULL AND t.state='pending'
        ORDER BY m.urgent DESC, CASE WHEN m.urgent THEN m.pos ELSE 0 END,
            CASE WHEN t.layer='subtitles' AND m.subs='["@asr"]' THEN 3
                WHEN t.layer='subtitles' THEN 0 WHEN t.layer='visual' THEN 1 ELSE 2 END,
            m.pos,m.id LIMIT 1
    """).fetchone()


def begin_run(db, item, provenance):
    mid, layer = item["id"], item["layer"]
    source = signature(item["path"])
    version = key(mid, layer, source, provenance, get(db, f"revision:{mid}:{layer}"))
    db.execute("INSERT OR IGNORE INTO runs VALUES(?,?,?,?,?,?)",
               (version, mid, layer, pack(source), pack(provenance), time.time()))
    previous = {r[0] for r in db.execute("SELECT n FROM notes WHERE version=?", (version,))}
    task(db, mid, layer, version=version, done=len(previous), state="running", error="")
    return version, previous


def record(db, version, n, start, end, summary, **detail):
    if end <= start:
        raise ValueError(f"无效的时间范围 {start}–{end}")
    db.execute("INSERT INTO notes VALUES(?,?,?,?,?,?)",
               (version, n, round(start, 6), round(end, 6), summary, pack(detail)))


def stamp(seconds):
    m, s = divmod(round(float(seconds) * 1000), 60000)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s / 1000:06.3f}"


def seconds(value):
    parts = str(value).strip().replace(",", ".").split(":")
    result = 0.0
    for part in parts:
        result = result * 60 + float(part)
    if not 0 <= result < float("inf"):
        raise ValueError("时间必须是非负数")
    return result
