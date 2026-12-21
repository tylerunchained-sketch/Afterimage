"""Local catalogue. Short SQLite transactions serialize edits, a single worker writes evidence."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from decimal import Decimal, DecimalException
from pathlib import Path

HOME = Path(os.environ.get("AFTERIMAGE_HOME") or
            Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Afterimage").resolve()
LAYERS = ("subtitles", "visual", "audio")
MODES = ("standard", "deep")
STORY_TYPES = ("storyboard", "live_storyboard")
VISUAL_TYPES = ("general", "animation", "live", *STORY_TYPES)
ASR = ["@asr"]
SKIP = ["@missing"]
_CODE = r"(?:\d+(?![\d人名个位岁秒分米])|[A-ZＡ-Ｚ])(?![a-zA-Z0-9Ａ-Ｚ])"
PERSON_CODE = re.compile(
    r"(?P<noun>人物|角色|[男女][生子性孩人]|人影|人|[男女](?=[A-ZＡ-Ｚ]))[ #_\-]*" + _CODE
    + r"(?P<others>(?:[、和与及] *(?:人物|角色)?" + _CODE + r")*)")
_PAREN_CODE = re.compile(r"[（(]" + PERSON_CODE.pattern + r"[)）]")
BAD_CLOCK = "模型标注时间越界，请以原片时间为准"
LABELS = {"portraits": "角色索引", "subtitles": "字幕", "audio": "声音", "visual": "画面",
          "standard": "标准", "deep": "深度", "pending": "排队中", "running": "处理中",
          "done": "已完成", "failed": "失败", "missing": "缺失", "blocked": "待选字幕", "deferred": "暂缓",
          "paused": "已暂停", "stopped": "已停止", "idle": "空闲", "noted": "已留疑",
          "general": "通用", "animation": "动画", "live": "真人",
          "storyboard": "动画 · 分镜", "live_storyboard": "真人 · 分镜"}


def pack(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def local_people(text):
    """Keep invented person codes out of indexes while retaining the original model record."""
    def describe(match):
        # Use only the noun already attached to this mention. Never resolve aliases across shots.
        if match["others"]:
            return "几人"
        noun = match["noun"]
        if noun in ("男", "女"):
            return noun + "子"
        return "本镜头人物" if noun in ("人物", "角色", "人") else noun

    return PERSON_CODE.sub(describe, _PAREN_CODE.sub("", text))


def outside_clip(text, span):
    """Detect model-supplied timing claims, without changing the original text."""
    for value in re.findall(r"(?<![\d:])(?:\d+:)?\d{1,2}:\d\d(?:[.,]\d+)?(?=\s|[：:–—-]|$)", text):
        try:
            if seconds(value) > span + .01:
                return True
        except ValueError:
            return True
    return False


def key(*items):
    return hashlib.sha256(pack(items).encode()).hexdigest()[:24]


def stamp(value, *, precise=False):
    """Compact for browsing. Keep source precision in fields used for seeking."""
    scale = 1_000_000 if precise else 1000
    m, s = divmod(round(float(value) * scale), 60 * scale)
    h, m = divmod(m, 60)
    if precise and s % 1000:
        return f"{h:02d}:{m:02d}:{s / scale:09.6f}".rstrip("0")
    return f"{h:02d}:{m:02d}:{s / scale:06.3f}"


def seconds(value):
    parts = str(value).strip().replace(",", ".").split(":")
    if not 1 <= len(parts) <= 3 or any(not part.isdigit() for part in parts[:-1]):
        raise ValueError("请输入秒数或时:分:秒")
    # Convert once, after adding minutes. A second float rounding can cross
    # a frame boundary (e.g. 01:08.960 used to exceed 68.960).
    total = Decimal(0)
    try:
        for i, part in enumerate(parts):
            v = Decimal(part)
            if not v.is_finite() or v < 0 or (i and v >= 60):
                raise ValueError("时间范围无效")
            total = total * 60 + v
    except DecimalException as exc:
        raise ValueError("请输入秒数或时:分:秒") from exc
    result = float(total)
    if not 0 <= result < float("inf"):
        raise ValueError("时间必须是非负数")
    return result


def signature(path):
    s = Path(path).stat()
    return pack([s.st_size, s.st_mtime_ns])


def sample_id(path):
    """Give items moved before first processing a cheap identity. Evidence uses a full digest."""
    size = Path(path).stat().st_size
    h = hashlib.sha256(str(size).encode())
    with open(path, "rb") as f:
        for index in range(5):
            f.seek(max(0, size - 65536) * index // 4)
            h.update(f.read(65536))
    return h.hexdigest()


def digest(path, check=lambda: None):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(4 << 20):
            check()
            h.update(block)
    return h.hexdigest()


def connect(home=HOME, *, readonly=False):
    path = Path(home).resolve() / "catalog.sqlite3"
    if readonly:
        if not path.exists():
            raise FileNotFoundError("尚未建立资料库，请先导入影片")
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=8, isolation_level=None)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path, timeout=8, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    if not readonly and db.execute("PRAGMA user_version").fetchone()[0] < 2:
        db.executescript("""
        PRAGMA journal_mode=WAL;
        BEGIN IMMEDIATE;
        CREATE TABLE IF NOT EXISTS media (
            id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE COLLATE NOCASE,
            title TEXT NOT NULL, ep INTEGER NOT NULL, mode TEXT NOT NULL, track TEXT,
            subs TEXT NOT NULL, info TEXT NOT NULL, duration REAL NOT NULL,
            stat TEXT NOT NULL, sha TEXT, pos INTEGER, urgent INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS jobs (
            id INTEGER PRIMARY KEY, media INTEGER NOT NULL REFERENCES media(id), layer TEXT NOT NULL,
            parent TEXT, lo REAL, hi REAL, reason TEXT, revision INTEGER DEFAULT 0,
            state TEXT NOT NULL, version TEXT, done INTEGER DEFAULT 0, cursor REAL DEFAULT 0,
            elapsed REAL DEFAULT 0, error TEXT DEFAULT ''
        );
        CREATE UNIQUE INDEX IF NOT EXISTS primary_job ON jobs(media,layer) WHERE parent IS NULL;
        CREATE INDEX IF NOT EXISTS by_title ON media(title,ep);
        CREATE INDEX IF NOT EXISTS by_job ON jobs(version);
        CREATE INDEX IF NOT EXISTS schedule ON jobs(state,media);
        CREATE TABLE IF NOT EXISTS runs (
            version TEXT PRIMARY KEY, media INTEGER NOT NULL REFERENCES media(id), layer TEXT,
            source TEXT, provenance TEXT, created REAL, parent TEXT, lo REAL, hi REAL, reason TEXT,
            complete INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS notes (
            version TEXT REFERENCES runs(version), n INTEGER, start REAL, end REAL,
            brief TEXT, body TEXT, PRIMARY KEY(version,n), CHECK(end>start)
        );
        CREATE INDEX IF NOT EXISTS timeline ON notes(version,start,end);
        CREATE TABLE IF NOT EXISTS frames (
            version TEXT, n INTEGER, at REAL, file TEXT,
            PRIMARY KEY(version,n,at), FOREIGN KEY(version,n) REFERENCES notes(version,n)
        );
        CREATE TABLE IF NOT EXISTS control (name TEXT PRIMARY KEY, value TEXT);
        CREATE INDEX IF NOT EXISTS by_source ON runs(media,layer,version);
        PRAGMA user_version=2;
        COMMIT;
        """)
    return db


def home_of(db):
    return Path(db.execute("PRAGMA database_list").fetchone()["file"]).parent


@contextmanager
def transaction(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def get(db, name, default=""):
    row = db.execute("SELECT value FROM control WHERE name=?", (name,)).fetchone()
    return row[0] if row else default


def put(db, name, value):
    db.execute("INSERT OR REPLACE INTO control VALUES(?,?)", (name, str(value)))


def clear_unused_through(db, title):
    db.execute("DELETE FROM control WHERE name=?", ("roster_view/" + title,))
    if not db.execute("SELECT 1 FROM media WHERE title=? LIMIT 1", (title,)).fetchone():
        db.execute("DELETE FROM control WHERE name IN (?,?)", ("through/" + title, "roster/" + title))


def medium(db, mid):
    row = db.execute("SELECT * FROM media WHERE id=?", (mid,)).fetchone()
    if not row:
        raise ValueError("资料库中没有这一项")
    return dict(row)


def next_id(db, table):
    # An old window, an Agent or a cached reference must never address a replacement item.
    largest = db.execute(f"SELECT max(id) FROM {table}").fetchone()[0] or 0
    return max(largest, int(get(db, "retired_" + table, 0))) + 1


def _state(layer, track, subs):
    if layer == "audio" and track is None or layer == "subtitles" and subs == SKIP:
        return "missing"
    if layer == "subtitles" and not subs:
        return "blocked"
    return "pending"


def _validate(title, ep, mode, track, subs, info):
    if not title.strip() or not isinstance(ep, int) or ep < 0 or mode not in MODES:
        raise ValueError("请填写作品名、非负集数并选择标准或深度")
    if track is not None and track not in info["audio"]:
        raise ValueError("所选音轨不存在")
    if track is None and subs == ASR:
        raise ValueError("没有可供听写的音轨，请补选字幕或标为缺失")
    if subs not in (ASR, SKIP):
        for source in subs:
            if source.startswith("#"):
                if source not in info["subtitles"]:
                    raise ValueError("所选内嵌字幕不存在")
            elif not Path(source).is_file():
                raise ValueError(f"找不到字幕 {source}")


def enqueue(db, path, title, ep, info, *, track=None, subs=None, mode="standard", visual_type="general",
            save_to=None, managed=False, portrait_kind=None):
    if portrait_kind not in (None, "animation", "live"):
        raise ValueError("请选择动画或真人角色索引")
    from . import locations
    if visual_type not in VISUAL_TYPES:
        raise ValueError("画面类型可选" + "、".join(LABELS[v] for v in VISUAL_TYPES))
    path = str(Path(path).resolve(strict=True))
    track = info["track"] if track is None else str(track)
    subs = list(dict.fromkeys(info["subs"] if subs is None else subs))
    _validate(title, ep, mode, track, subs, info)
    stat = signature(path)
    info = {**info, "sample_id": sample_id(path), "visual_type": visual_type}
    if portrait_kind:
        info["portrait_kind"] = portrait_kind
    with transaction(db):
        row = db.execute("SELECT * FROM media WHERE path=?", (path,)).fetchone()
        if row:
            if row["stat"] != stat:
                raise ValueError("同名文件已变化，请先核实并重连原片")
            if save_to is not None:
                put(db, locations.ROOT, locations.parent_dir(db, save_to))
            _restore_position(db, row["id"])
            return row["id"]
        mid = next_id(db, "media")
        db.execute("""INSERT INTO media(id,path,title,ep,mode,track,subs,info,duration,stat,pos)
            VALUES(?,?,?,?,?,?,?,?,?,?,(SELECT coalesce(max(pos),0)+1 FROM media))""",
            (mid, path, title.strip(), ep, mode, track, pack(subs), pack(info), info["duration"], stat))
        db.executemany("INSERT INTO jobs(id,media,layer,state) VALUES(?,?,?,?)",
                       [(i, mid, layer, _state(layer, track, subs))
                        for i, layer in enumerate(LAYERS, next_id(db, "jobs"))])
        if managed or save_to is not None or get(db, locations.ROOT):
            locations.assign(db, mid, title.strip(), save_to or locations.default(db), remember=save_to is not None)
    return mid


def _reset(db, row, layers, force):
    # The run and all of its records stay accessible, even for an interrupted revision.
    for layer in layers:
        if layer not in LAYERS:
            raise ValueError("未知分析层")
        state = _state(layer, row["track"], json.loads(row["subs"]))
        db.execute("""UPDATE jobs SET state=?,done=0,cursor=0,elapsed=0,version=NULL,
                   revision=revision+?,error='' WHERE media=? AND layer=? AND parent IS NULL""",
                   (state, int(force), row["id"], layer))


def edit(db, mid, *, title=None, ep=None, mode=None, track=None, subs=None, visual_type=None, expected=None):
    with transaction(db):
        _edit(db, mid, title, ep, mode, track, subs, visual_type, expected)


def _edit(db, mid, title=None, ep=None, mode=None, track=None, subs=None, visual_type=None, expected=None):
    row = medium(db, mid)
    info = json.loads(row["info"])
    if expected is not None:
        current = {**row, "subs": json.loads(row["subs"]), "visual_type": info.get("visual_type", "general")}
        if any(current[k] != v for k, v in expected.items()):
            raise ValueError("其他窗口或 Agent 已修改此项，本次没有覆盖。请重新打开核对。")
    new = {**row, **{k: v for k, v in dict(title=title, ep=ep, mode=mode, track=track).items()
                     if v is not None}}
    new["title"] = new["title"].strip()
    if subs is not None:
        new["subs"] = pack(list(dict.fromkeys(subs)))
    # Renaming an offline film must not require any of its old sidecars.
    selected = json.loads(new["subs"])
    _validate(new["title"], new["ep"], new["mode"], new["track"],
              selected if subs is not None or selected == ASR else [], info)
    layers = set()
    if visual_type is not None and visual_type != info.get("visual_type", "general"):
        if visual_type not in VISUAL_TYPES:
            raise ValueError("画面类型可选" + "、".join(LABELS[v] for v in VISUAL_TYPES))
        info["visual_type"] = visual_type
        new["info"] = pack(info)
        layers.add("visual")
    if row["mode"] != new["mode"]:
        layers.update(("visual", "audio"))
    if row["track"] != new["track"]:
        layers.add("audio")
    if row["subs"] != new["subs"] or new["subs"] == pack(ASR) and "audio" in layers:
        layers.add("subtitles")
    db.execute("""UPDATE media SET title=:title, ep=:ep, mode=:mode, track=:track, subs=:subs, info=:info
                  WHERE id=:id""", new)
    if new["title"] != row["title"]:
        clear_unused_through(db, row["title"])
    _reset(db, new, layers, False)
    from . import locations
    if locations.token(db, mid):
        if new["title"] != row["title"] and not db.execute(
                "SELECT 1 FROM runs WHERE media=? UNION ALL SELECT 1 FROM control WHERE name GLOB ?",
                (mid, f"document/{mid}/*")).fetchone():
            locations.assign(db, mid, new["title"], locations.path_for(db, mid).parent)
        elif (new["title"], new["ep"], new["mode"]) != (row["title"], row["ep"], row["mode"]):
            locations.publish(db, mid)


def _portrait_job(db, mid, kind, *, changed=False):
    job = db.execute("SELECT id,state FROM jobs WHERE media=? AND layer='portraits'", (mid,)).fetchone()
    if job:
        if changed or job["state"] in ("failed", "done", "missing"):
            db.execute("""UPDATE jobs SET state=?,reason=?,revision=revision+1,error='',done=0,cursor=0,elapsed=0
                          WHERE id=?""", ("pending" if kind else "missing", kind, job["id"]))
    elif kind:
        db.execute("""INSERT INTO jobs(id,media,layer,state,reason)
                      VALUES(?,?,'portraits','pending',?)""", (next_id(db, "jobs"), mid, kind))


def apply_presets(db, rows, *, mode=None, visual_type=None, portrait_kind=None):
    """Apply only explicit changes to the original selection, in one existing writer transaction."""
    if portrait_kind not in (None, "", "animation", "live"):
        raise ValueError("请选择动画或真人角色索引")
    with transaction(db):
        for row in rows:
            mid = row["id"]
            current = medium(db, mid)
            info = json.loads(current["info"])
            if (current["pos"] is None or any(current[k] != row[k] for k in ("title", "ep", "mode", "track"))
                    or info.get("visual_type", "general") != row["visual_type"]
                    or info.get("portrait_kind") != row["portrait_kind"]
                    or (json.loads(current["subs"]) == ASR) != row["asr"]):
                raise ValueError("选中的条目已经变化，请刷新后重新选择。本批未修改。")
            if mode is not None or visual_type is not None:
                _edit(db, mid, mode=mode, visual_type=visual_type)
            if portrait_kind is None or (portrait_kind or None) == row["portrait_kind"]:
                continue
            info = json.loads(medium(db, mid)["info"])
            if portrait_kind:
                info["portrait_kind"] = portrait_kind
            else:
                info.pop("portrait_kind", None)
            db.execute("UPDATE media SET info=? WHERE id=?", (pack(info), mid))
            if not portrait_kind or db.execute("""SELECT 1 FROM runs r JOIN frames f USING(version)
                    WHERE r.media=? AND r.layer='visual' LIMIT 1""", (mid,)).fetchone():
                _portrait_job(db, mid, portrait_kind, changed=True)


def _restore_position(db, mid):
    db.execute("""UPDATE media SET pos=(SELECT coalesce(max(pos),0)+1 FROM media)
                  WHERE id=? AND pos IS NULL""", (mid,))


def choose_waiting_subtitles(db, rows, choice):
    """An open dialog must not overwrite a later choice made by another panel or agent."""
    if not choice or not rows or len(rows) > 1 and choice not in (SKIP, ASR):
        raise ValueError("请逐集补选字幕，或批量选择是否听写")
    with transaction(db):
        for expected in rows:
            row = medium(db, expected["id"])
            if (row["subs"] != "[]" or row["pos"] is None
                    or any(row[k] != expected[k] for k in ("title", "ep", "track"))):
                raise ValueError("队列或选轨已有变化，未应用这次选择。请重新核对。")
            _validate(row["title"], row["ep"], row["mode"], row["track"], choice, json.loads(row["info"]))
            row["subs"] = pack(list(dict.fromkeys(choice)))
            db.execute("UPDATE media SET subs=? WHERE id=?", (row["subs"], row["id"]))
            _reset(db, row, ["subtitles"], False)


def reset(db, mid, layer=None, *, force=True):
    with transaction(db):
        _restore_position(db, mid)
        _reset(db, medium(db, mid), (layer,) if layer else LAYERS, force)


def _retry(db, mid=None, selection=None):
    return db.execute("""UPDATE jobs SET state='pending',error='' WHERE state='failed'
        AND media IN (SELECT id FROM media WHERE pos IS NOT NULL)
        AND (parent IS NULL OR parent IN (SELECT version FROM jobs WHERE parent IS NULL))
        AND (? IS NULL OR media=?)
        AND (? IS NULL OR (media,id) IN (
            SELECT json_extract(value,'$[0]'),json_extract(value,'$[1]') FROM json_each(?)
        ))""", (mid, mid, selection, selection)).rowcount


def retry_selected(db, failures):
    """Retry only the displayed (media, job) pairs still in the queue."""
    with transaction(db):
        return _retry(db, selection=pack(list(failures)))


def retry(db, mid=None):
    with transaction(db):
        if mid is not None:
            _restore_position(db, mid)
        return _retry(db, mid)


def rearrange(db, mid, action, position=None):
    with transaction(db):
        medium(db, mid)
        if action in ("first", "normal"):
            db.execute("UPDATE media SET urgent=? WHERE id=?", (int(action == "first"), mid))
        elif action == "archive":
            db.execute("UPDATE media SET pos=NULL,urgent=0 WHERE id=?", (mid,))
        elif action == "move":
            ids = [r[0] for r in db.execute("SELECT id FROM media WHERE pos IS NOT NULL AND id!=? ORDER BY pos,id",
                                             (mid,))]
            ids.insert(max(0, position - 1), mid)
            db.executemany("UPDATE media SET pos=? WHERE id=?", enumerate(ids, 1))
        else:
            raise ValueError("未知队列操作")


def relink(db, mid, path, check=lambda: None):
    row = medium(db, mid)
    path = str(Path(path).resolve(strict=True))
    before = signature(path)
    expected = row["sha"]
    if not expected:
        if Path(row["path"]).is_file() and signature(row["path"]) == row["stat"]:
            expected = digest(row["path"], check)
        elif sample_id(path) != json.loads(row["info"]).get("sample_id"):
            raise ValueError("文件与导入时的样本不一致，未改变关联")
    actual = digest(path, check)
    if (expected and actual != expected) or signature(path) != before:
        raise ValueError("内容与原片不同，未改变关联。不同剪辑请单独导入。")
    with transaction(db):
        if medium(db, mid)["path"] != row["path"]:
            raise ValueError("关联已被修改，请刷新")
        db.execute("UPDATE media SET path=?,stat=?,sha=? WHERE id=?", (path, before, actual, mid))


def schedule_review(db, mid, layer, lo, hi, reason="manual", *, parent=None):
    if layer not in ("visual", "audio"):
        raise ValueError("可复核画面或声音")
    with transaction(db):
        row = medium(db, mid)
        if not 0 <= lo < hi <= row["duration"]:
            raise ValueError("复核时间不在影片范围内")
        if not parent:
            parent = db.execute("SELECT version FROM jobs WHERE media=? AND layer=? AND parent IS NULL",
                                (mid, layer)).fetchone()[0]
        if not db.execute("""SELECT 1 FROM runs r JOIN notes n USING(version) WHERE version=?
                AND media=? AND layer=? AND parent IS NULL AND n.end>? AND n.start<?""",
                (parent, mid, layer, lo, hi)).fetchone():
            raise ValueError("请先完成这一段的首次观察")
        _restore_position(db, mid)
        previous = db.execute("SELECT id FROM jobs WHERE parent=? AND lo=? AND hi=? AND reason=? AND state IN ('pending','running')",
                              (parent, lo, hi, reason)).fetchone()
        if previous:
            return previous[0]
        return db.execute("""INSERT INTO jobs(id,media,layer,parent,lo,hi,reason,state,cursor)
            VALUES(?,?,?,?,?,?,?,'pending',?)""", (next_id(db, "jobs"), mid, layer, parent, lo, hi, reason, lo)).lastrowid


def next_task(db, deferred=()):
    # Priority episodes finish all layers first. Otherwise amortize model loads over a season.
    return db.execute("""SELECT m.*,j.id AS job,j.layer,j.parent,j.lo,j.hi,j.reason,j.revision,j.version
        FROM media m JOIN jobs j ON m.id=j.media
        WHERE m.pos IS NOT NULL AND j.state='pending'
          AND (CASE WHEN j.layer='subtitles' AND m.subs='["@asr"]' THEN 'asr' ELSE j.layer END)
              NOT IN (SELECT value FROM json_each(?))
          AND NOT EXISTS(SELECT 1 FROM jobs b WHERE b.media=m.id AND b.state='blocked')
          AND (j.parent IS NULL OR EXISTS(SELECT 1 FROM jobs p WHERE p.media=m.id AND p.version=j.parent))
        ORDER BY m.urgent DESC, CASE WHEN m.urgent THEN m.pos ELSE 0 END,
            CASE WHEN j.layer='subtitles' AND m.subs='["@asr"]' THEN 3
                 WHEN j.layer='subtitles' THEN 0 WHEN j.layer='visual' THEN 1 WHEN j.layer='portraits' THEN 4 ELSE 2 END,
            m.pos,j.id LIMIT 1""", (pack(deferred),)).fetchone()


def claim(db, deferred=()):
    with transaction(db):
        if get(db, "intent") != "run":
            return None
        row = next_task(db, deferred)
        if not row:
            put(db, "intent", "idle")
            return None
        db.execute("UPDATE jobs SET state='running',error='' WHERE id=?", (row["job"],))
        return dict(row)


def active(db, item):
    return db.execute("""SELECT 1 FROM jobs j JOIN media m ON m.id=j.media
        WHERE j.id=? AND j.state='running' AND j.revision=? AND m.pos IS NOT NULL AND m.path=?
        AND (j.parent IS NULL OR EXISTS(SELECT 1 FROM jobs p WHERE p.version=j.parent))""",
        (item["job"], item["revision"], item["path"])).fetchone() is not None


class Interrupted(Exception):
    """Current work was paused, superseded, or removed from the queue."""


def begin_run(db, item, provenance):
    source = item["sha"]
    version = key(item["job"], item["revision"], source, provenance)
    with transaction(db):
        if not active(db, item):
            raise Interrupted
        db.execute("""INSERT OR IGNORE INTO runs(version,media,layer,source,provenance,created,parent,lo,hi,reason)
                      VALUES(?,?,?,?,?,?,?,?,?,?)""",
                   (version, item["id"], item["layer"], source, pack(provenance), time.time(),
                    item["parent"], item["lo"], item["hi"], item["reason"]))
        count, last = db.execute("SELECT count(*),max(end) FROM notes WHERE version=?", (version,)).fetchone()
        cursor = last or item["lo"] or 0.0
        db.execute("""UPDATE jobs SET done=?,cursor=?,elapsed=CASE WHEN version=? THEN elapsed ELSE 0 END,
                      version=? WHERE id=?""", (count, cursor, version, version, item["job"]))
    item["version"] = version
    return count, cursor


def record(db, item, n, start, end, brief, body, elapsed=0, frames=(), review=None):
    if not active(db, item):
        raise Interrupted
    version = item["version"]
    db.execute("INSERT INTO notes VALUES(?,?,?,?,?,?)",
               (version, n, start, end, brief, pack(body)))
    db.executemany("INSERT INTO frames VALUES(?,?,?,?)", ((version, n, t, f) for t, f in frames))
    db.execute("UPDATE jobs SET done=done+1,cursor=max(cursor,?),elapsed=elapsed+? WHERE id=?",
               (end, elapsed, item["job"]))
    # The first committed sample schedules a pass. Later reviews and reruns
    # reopen it without altering any evidence job or duplicating a request.
    if frames and item["layer"] == "visual":
        kind = db.execute("SELECT json_extract(info,'$.portrait_kind') FROM media WHERE id=?",
                          (item["id"],)).fetchone()[0]
        if kind:
            _portrait_job(db, item["id"], kind)
    if review:
        db.execute("""INSERT INTO jobs(id,media,layer,parent,lo,hi,reason,state,cursor)
                      VALUES(?,?,?,?,?,?,?,'pending',?)""",
                   (next_id(db, "jobs"), item["id"], item["layer"], version, start, end, review, start))


def finish(db, item, state, error=""):
    with transaction(db):
        if not active(db, item):
            state = "pending"
        if state == "done" and item["layer"] != "portraits":
            db.execute("UPDATE runs SET complete=1 WHERE version=?", (item["version"],))
            if item["layer"] == "subtitles" and not item["parent"]:
                from . import roster
                roster.seed(db, item["id"], item["version"])
            from . import locations
            locations.publish(db, item["id"], item["version"])
        db.execute("UPDATE jobs SET state=?,error=? WHERE id=? AND state='running'",
                   (state, error, item["job"]))
