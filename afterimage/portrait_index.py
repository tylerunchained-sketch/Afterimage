"""Incremental, rebuildable per-image features. Never stores names or cross-shot links."""
from __future__ import annotations

import hashlib
import math

import numpy as np

from . import annotations, locations, reader, runtime
from . import library as lib

# Bump the profile when weights or preprocessing change. Coordinates are fractions
# of the original image. A zero-length blob records a completed empty detection.
PROFILES = {"animation": ("anime-head-aar-1", 1024), "live": ("yunet-sface-1", 128)}
SCHEMA = """CREATE TABLE IF NOT EXISTS portrait_cache (
    version TEXT, n INTEGER, at REAL, file TEXT NOT NULL, profile TEXT, data BLOB NOT NULL,
    PRIMARY KEY (version,n,at,profile),
    FOREIGN KEY (version,n,at) REFERENCES frames(version,n,at) ON DELETE CASCADE
) WITHOUT ROWID"""


def available(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='portrait_cache'").fetchone())


def frames(db, scope, *, episodes=(), mid=None, start=0., end=None, marked=(), profiles=()):
    """Current frames plus explicitly visible older references, even outside the search interval."""
    if start < 0 or not math.isfinite(start) or end is not None and not start < end < math.inf:
        raise ValueError("请检查角色检索的时间范围")
    # Split the filter for references out of the usual episode/time restrictions,
    # but never out of the viewing boundary. Source versions are not episode ids.
    where = f"""m.title=? AND m.ep<=? AND (m.ep<? OR n.end<=?) AND r.layer='visual'
        AND n.start<=f.at AND f.at<n.end AND (
          ({reader._CURRENT} AND NOT {reader._REPLACED}
           AND (? OR m.ep IN (SELECT value FROM json_each(?))) AND (? IS NULL OR m.id=?)
           AND f.at>=? AND f.at<?)
          OR (f.version||'/'||f.n) IN (SELECT value FROM json_each(?)))"""
    params = (scope.title, scope.episode, scope.episode, math.inf if scope.at is None else scope.at,
              not episodes, lib.pack(episodes), mid, mid, start, math.inf if end is None else end, lib.pack(list(marked)))
    sql = f"""SELECT f.*,m.id,m.ep,n.start,n.end,
                {reader._CURRENT} AND NOT {reader._REPLACED} AS active
              FROM media m JOIN runs r ON m.id=r.media JOIN notes n USING(version)
              JOIN frames f USING(version,n) WHERE {where} ORDER BY m.ep,m.id,f.at,r.created,f.n,f.version"""
    if profiles:
        # Sort only the small keys. Read each profile after the viewing filter,
        # in the same snapshot, without a Python/SQLite round trip per frame.
        fields = [f"""(SELECT data FROM portrait_cache p WHERE p.version=s.version AND p.n=s.n
            AND p.at=s.at AND p.file=s.file AND p.profile=?) AS data{i}""" for i in range(len(profiles))]
        sql = f"SELECT s.*, {','.join(fields)} FROM ({sql} LIMIT -1 OFFSET 0) s"
        params = (*profiles, *params)
    for row in db.execute(sql, params):
        ref = f'{row["version"]}/{row["n"]}'
        target = (row["active"] and (not episodes or row["ep"] in episodes) and (mid is None or row["id"] == mid) and
                  row["at"] >= start and (end is None or row["at"] < end))
        if target or (ref in marked and row["at"] in marked[ref]):
            yield {**row, "ref": ref, "target": bool(target)}


def references(db, scope):
    marks = {}
    for ref, row in annotations.visible(db, scope).items():
        for mark in row.get("characters", ()):
            marks.setdefault(ref, {}).setdefault(mark["at"], []).append(mark)
    return marks


def path_for(db, row):
    base = locations.check(db, locations.token(db, row["id"]))
    path = locations.file_path(base, row["file"])
    locations.verify_dirs(base, path)
    return path


def image_bytes(db, row):
    path = path_for(db, row)
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != path.stem:
        raise ValueError("关键帧校验不一致")
    return data


def pack(rows, dim):
    data = np.empty((len(rows), dim+5), dtype="<f4")
    for out, (box, score, vector) in zip(data, rows, strict=True):
        out[:4] = np.clip(box, 0., 1.)
        out[4] = score
        vector = np.asarray(vector, np.float32)
        norm = np.linalg.norm(vector)
        if vector.shape != (dim,) or not norm > 0:
            raise ValueError("角色特征长度或数值异常")
        out[5:] = vector / norm
    blob = data.tobytes()
    unpack(blob, dim)
    return blob


def unpack(blob, dim):
    rows = np.frombuffer(blob, dtype="<f4").reshape(-1, dim+5)
    for row in rows:
        left, top, right, bottom, score = row[:5].tolist()
        length_sq = float(row[5:] @ row[5:])
        if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1 and 0 <= score <= 1
                and .999**2 <= length_sq <= 1.001**2):
            raise ValueError("角色特征损坏，请重建这部分索引")
    return rows


def cached(db, row, profile):
    data = db.execute("""SELECT data FROM portrait_cache
        WHERE version=? AND n=? AND at=? AND file=? AND profile=?""",
                      (row["version"], row["n"], row["at"], row["file"], profile)).fetchone()
    return data[0] if data else None


def build(db, scope, kind, load, *, episodes=(), start=0., end=None):
    """Keep inference outside transactions. Repeating a command fills only gaps."""
    home = lib.home_of(db)
    with runtime.exclusive(home, "engine"):
        profile, dim = PROFILES[kind]
        ready = available(db)
        marks = references(db, scope)
        queue = []
        reused = missing = indexed = boxes = 0
        for row in frames(db, scope, episodes=episodes, start=start, end=end, marked=marks):
            if (episodes and row["ep"] not in episodes or row["at"] < start
                    or end is not None and row["at"] >= end):
                continue
            blob = cached(db, row, profile) if ready else None
            if blob is not None:
                try:
                    boxes += len(unpack(blob, dim))
                    reused += 1
                    continue
                except ValueError:
                    pass
            queue.append(row)
        model = None
        for offset in range(0, len(queue), 12):
            groups = {}
            for row in queue[offset:offset+12]:
                try:
                    data = image_bytes(db, row)
                except (OSError, ValueError):
                    missing += 1
                    continue
                if model is None:
                    model = load()
                image = model.cv.imdecode(np.frombuffer(data, np.uint8), model.cv.IMREAD_COLOR)
                if image is None:
                    missing += 1
                    continue
                groups.setdefault(image.shape, []).append((row, image))
            batch = []
            for group in groups.values():
                output = model([image for _, image in group])
                for (row, _), results in zip(group, output, strict=True):
                    batch.append((row, pack(results, dim)))
                    boxes += len(results)
            if not batch:
                continue
            with lib.transaction(db):
                if not ready:
                    db.execute(SCHEMA)
                    ready = True
                for row, data in batch:
                    # A stale read cannot recreate a deleted frame or target a new source.
                    saved = db.execute("""INSERT OR REPLACE INTO portrait_cache
                        SELECT f.version,f.n,f.at,f.file,?,? FROM frames f JOIN runs r USING(version)
                        JOIN media m ON m.id=r.media WHERE f.version=? AND f.n=? AND f.at=? AND f.file=?
                        AND m.id=? AND m.title=? AND m.ep=?""",
                                       (profile, data, row["version"], row["n"], row["at"], row["file"],
                                        row["id"], scope.title, row["ep"]))
                    if not saved.rowcount:
                        raise ValueError("资料已变化，请按当前范围继续建立索引")
            indexed += len(batch)
        return {"kind": kind, "indexed": indexed, "reused": reused, "unreadable": missing,
                "regions": boxes, "complete": not missing}
