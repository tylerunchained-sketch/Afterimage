"""Offline, progress-bounded reading. The caller supplies a fresh scope, never a stored cursor."""
from __future__ import annotations

import json
import math
import re
from array import array
from bisect import bisect_left
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

from . import annotations, library as lib, locations
from .observations import UNCERTAIN, bookends, brief, visual_text

UNAVAILABLE = "指定范围内没有可用记录"
AUDIO_QUOTE = "疑似引语，台词请核对字幕或原声"
_QUOTE = re.compile(r'[“「『][^”」』\n]{2,}|[ぁ-んァ-ン]{2}|[说喊念问答][了着道出句]*[：:]?\s*["“「『]'
                    r'|"[^"\s:：][^"\n]+"(?!\s*[:：])')


@dataclass(frozen=True)
class Scope:
    title: str
    episode: int
    at: float | None = None

    @classmethod
    def parse(cls, title, through):
        if not title or through is None:
            raise ValueError("本次对话看到哪一集、哪个时间？请先确认观看范围。")
        through = str(through).strip()
        if through in ("end", "看完", "已看完", "全部看完"):
            return cls(title, 2**63 - 1)
        episode, _, time = through.partition("@")
        if not episode.isdecimal() or "@" in through and not time:
            raise ValueError("观看范围格式为 已看完集数 或 集数@时:分:秒")
        return cls(title, int(episode), lib.seconds(time) if time else None)

    def description(self):
        if self.episode == 2**63 - 1:
            return "整部看完后"
        suffix = "看完后" if self.at is None else " " + lib.stamp(self.at)
        return f"第 {self.episode} 集" + suffix

    def limit(self, row):
        if row["title"] != self.title or row["ep"] > self.episode:
            raise ValueError(UNAVAILABLE)
        return self.at if row["ep"] == self.episode and self.at is not None else math.inf

    def bound(self, row, start, end=None):
        edge = min(self.limit(row), row["duration"])
        if not 0 <= start < edge or end is not None and not start < end <= edge:
            raise ValueError("所选时间超出本次观看范围或影片时长")


def works(db):
    return [{"title": r[0], "notes_key": lib.key("work", r[0])}
            for r in db.execute("SELECT DISTINCT title FROM media ORDER BY title")]


def coverage(db, scope):
    items = []
    for row in db.execute("SELECT * FROM media WHERE title=? AND ep<=? ORDER BY ep,id",
                          (scope.title, scope.episode)):
        edge = scope.limit(row)
        item = {"id": row["id"], "episode": row["ep"], "until": min(row["duration"], edge),
                "layers": {}, "original": Path(row["path"]).is_file()}
        for j in db.execute("""SELECT layer,state,version FROM jobs WHERE media=? AND parent IS NULL AND layer!='portraits'""",
                            (row["id"],)):
            # Don't expose filenames, error messages or counts beyond the requested boundary.
            visible = db.execute("SELECT count(*),max(end) FROM notes WHERE version=? AND end<=?",
                                 (j["version"], edge)).fetchone()
            item["layers"][j["layer"]] = {"state": j["state"], "visible": visible[0], "last": visible[1]}
        items.append(item)
    return items


def versions(db, scope, mid):
    edge = scope.limit(lib.medium(db, mid))
    return [dict(r) for r in db.execute("""SELECT r.version,r.layer,r.parent,r.created,
            json_extract(r.provenance,'$.kind') kind,json_extract(r.provenance,'$.model') model,
            r.complete,count(*) visible FROM runs r JOIN notes n USING(version)
            WHERE r.media=? AND n.end<=? GROUP BY r.version ORDER BY r.created DESC""", (mid, edge))]


_CURRENT = """EXISTS(SELECT 1 FROM jobs j WHERE j.version=r.version AND
             (r.parent IS NULL OR EXISTS(SELECT 1 FROM jobs p WHERE p.version=r.parent)))"""

# Only an explicitly selected, completed review covering the exact original window
# can replace a first pass in ordinary browsing. Automatic reviews remain side by side.
_REPLACED = """n.rowid IN (
    SELECT original.rowid FROM runs second
    JOIN jobs j ON j.version=second.version AND j.state='done'
    JOIN runs first ON first.version=second.parent AND first.media=second.media AND first.layer=second.layer
    JOIN notes original ON original.version=first.version AND original.start=second.lo AND original.end=second.hi
    WHERE second.complete=1 AND json_extract(second.provenance,'$.preferred')=1
    AND EXISTS(SELECT 1 FROM notes piece WHERE piece.version=second.version GROUP BY piece.version
               HAVING min(piece.start)=second.lo AND max(piece.end)=second.hi
               AND abs(sum(piece.end-piece.start)-(second.hi-second.lo))<0.000001))"""


def _ref(value):
    version, _, n = value.partition("/")
    if not re.fullmatch(r"[a-f0-9]{24}", version) or not n.isdigit():
        raise ValueError("记录编号格式应为 版本/序号")
    return version, int(n)


def _present(db, row, detail, low=0., high=math.inf, *, notes=False, ends=False):
    result = {"ref": f'{row["version"]}/{row["n"]}', "id": row["media"], "episode": row["ep"],
              "layer": row["layer"], "start": row["start"], "end": row["end"], "text": row["brief"]}
    if row["parent"]:
        result.update(review=True, first_version=row["parent"],
                      reason=row["reason"] if row["whole_review"] else "独立复核")
    flags = json.loads(row["flags"]) if row["flags"] else []
    if row["replaced"]:
        result["superseded"] = True
        flags.append("已有优先复核，首次描述请勿作为事实引用")
    if row["layer"] == "visual":
        visible = row["visible"]
        if visible is None:
            visible, guessed = visual_text(row["unfiltered"] or row["brief"])
            if guessed and UNCERTAIN not in flags:
                flags.append(UNCERTAIN)
        result["text"] = visible if notes else (bookends if ends else brief)(visible)
        if notes:
            for field in ("cuts", "changes"):
                if row[field] and row[field] != "[]":
                    result[field] = json.loads(row[field])
    elif notes:
        result["text"] = row["full_text"] or result["text"]
        if row["layer"] == "audio" and row["rises"] and row["rises"] != "[]":
            result["level_rises_relative"] = json.loads(row["rises"])
    if row["start"] < low or row["end"] > high:
        result["overlaps_edge"] = True
    if row["gap"]:
        result["gap"] = True
    elif row["kind"] in ("asr", "text"):
        result["source"] = row["kind"]
        result["track"] = row["track"]
        if row["style"]:
            result["style"] = row["style"]
    # Listening sometimes strays into invented dialogue. Warn on read, including old libraries,
    # without changing evidence, treating it as a transcript or scheduling more work.
    raw = row["full_text"] or row["brief"]
    if row["layer"] == "audio":
        if _QUOTE.search(raw):
            flags.append(AUDIO_QUOTE)
        if "输出未完" in flags:
            flags.append("听音回答中断，重复和时间点请回听核实")
    if (row["kind"] in ("audio", "asr") and lib.BAD_CLOCK not in flags
            and lib.outside_clip(raw, row["end"] - row["start"])):
        flags.append(lib.BAD_CLOCK)
    if flags:
        result["flags"] = flags
    if detail:
        result["evidence"] = json.loads(row["body"])
        result["origin"] = json.loads(row["provenance"])
        if row["parent"] and not row["whole_review"]:
            result["origin"].pop("focus", None)
        if row["layer"] == "visual":
            result["evidence"]["visible"] = visible
            root = locations.path_for(db, row["media"])
            result["frames"] = [{"at": f["at"], "path": str(root / f["file"])}
                                for f in db.execute("SELECT at,file FROM frames WHERE version=? AND n=? ORDER BY at",
                                                    (row["version"], row["n"]))]
    return result


def _landmarks(db, sql, params, order, offset, limit):
    """Sample visible playback time, without loading complete records or favoring dense subtitles."""
    ids, times = array("q"), array("d")
    previous = None
    shift = 0.
    rows = db.execute(f"SELECT m.id,n.rowid,n.start {sql} ORDER BY {order} LIMIT -1 OFFSET ?",
                      [*params, offset])
    for mid, row_id, start in rows:
        if mid != previous:
            shift = (times[-1] + 1. if times else 0.) - start
            previous = mid
        ids.append(row_id)
        times.append(shift + start)
    if len(ids) <= limit:
        return None
    chosen = [ids[0]]
    last = 0
    for index in range(1, limit):
        target = times[-1] * index / (limit - 1)
        pos = bisect_left(times, target, last + 1)
        last = min(pos, len(ids) - (limit - index))
        chosen.append(ids[last])
    return chosen


def page_ranges(rows, limit):
    """A clock range for each page in the exact filtered order, including overlapping cues."""
    pages = []
    for i, row in enumerate(rows):
        ep, a, b = row["episode"], row["start"], row["end"]
        if i % limit == 0:
            pages.append([ep, a, ep, b])
        else:
            page = pages[-1]
            if ep == page[0]:
                page[1] = min(page[1], a)
            page[2], page[3] = ep, max(b, page[3]) if ep == page[2] else b
    return pages


def query(db, scope, *, episodes=(), mid=None, layer=None, start=0., end=None, search=None,
          version=None, ref=None, detail=False, limit=24, offset=0, overview=False, reviews=None,
          strict=False, notes=False, ends=False, page_index=False, stream=False, focus=None):
    """Apply progress before search or pagination. A streaming reader gets all matches in one pass."""
    if limit <= 0 or offset < 0 or start < 0 or end is not None and not start < end:
        raise ValueError("检查时间范围、起始位置和每页数量")
    predicates = ["m.title=?", "m.ep<=?", "(m.ep<? OR n.end<=?)"]
    params = [scope.title, scope.episode, scope.episode, math.inf if scope.at is None else scope.at]
    if ref:
        version, number = _ref(ref)
        predicates.append("n.n=?")
        params.append(number)
        detail = True
    if version:
        predicates.append("r.version=?")
        params.append(version)
    else:
        predicates.append(_CURRENT)
        if reviews is None:
            predicates.append("NOT " + _REPLACED)
    if mid is not None:
        predicates.append("r.media=?")
        params.append(mid)
    if episodes:
        predicates.append("m.ep IN (" + ",".join("?" for _ in episodes) + ")")
        params.extend(episodes)
    if layer:
        predicates.append("r.layer=?")
        params.append(layer)
    if isinstance(reviews, bool):
        predicates.append("r.parent IS NOT NULL" if reviews else "r.parent IS NULL")
    if start > 0 or strict:
        predicates.append("n.start>=?" if strict else "n.end>?")
        params.append(start)
    if end is not None:
        predicates.append("n.end<=?" if strict else "n.start<?")
        params.append(end)
    marks = annotations.visible(db, scope, mid)
    if search:
        # Old libraries retain their original responses. Filter them on read, without a migration.
        db.create_function("visual_excerpt", 1, lambda value: visual_text(value)[0], deterministic=True)
        predicates.append("""CASE WHEN r.layer='visual' THEN
            instr(lower(coalesce(json_extract(n.body,'$.visible'),
                         visual_excerpt(coalesce(json_extract(n.body,'$.raw'),n.brief)))),lower(?))>0
            ELSE instr(lower(n.brief),lower(?))>0 OR instr(lower(json_extract(n.body,'$.raw')),lower(?))>0 END""")
        params.extend((search, search, search))
        marked = list(annotations.matches(marks, search))
        if marked:
            predicates[-1] = "(" + predicates[-1] + " OR n.version||'/'||n.n IN (SELECT value FROM json_each(?)))"
            params.append(lib.pack(marked))
    sql = """ FROM media m JOIN runs r ON r.media=m.id JOIN notes n ON n.version=r.version WHERE """ + \
          " AND ".join(predicates)
    fields = """m.ep,r.media,r.layer,r.parent,r.reason,n.version,n.n,n.start,n.end,n.brief,
        (m.ep<? OR ? IS NULL OR r.hi<=?) whole_review,
        json_extract(r.provenance,'$.kind') kind,json_extract(n.body,'$.style') style,
        json_extract(n.body,'$.track') track,json_extract(n.body,'$.flags') flags,
        json_extract(n.body,'$.visible') visible,json_extract(n.body,'$.gap') gap,
        CASE WHEN r.layer='audio' OR json_extract(r.provenance,'$.kind')='asr'
             THEN json_extract(n.body,'$.raw') END full_text,
        CASE WHEN r.layer='visual' AND json_extract(n.body,'$.visible') IS NULL
             THEN json_extract(n.body,'$.raw') END unfiltered"""
    if detail:
        fields += ",n.body,r.provenance"
    if notes:
        fields += """,json_extract(n.body,'$.cuts') cuts,json_extract(n.body,'$.changes') changes,
            json_extract(n.body,'$.level_rises_relative') rises"""
    fields += "," + (_REPLACED if version or reviews is not None else "0") + " AS replaced"
    order = "m.ep,m.id,n.start,n.end,r.layer,r.created,n.n"
    picks = _landmarks(db, sql, params, order, offset, limit) if overview else None
    if picks:
        sql += " AND n.rowid IN (SELECT value FROM json_each(?))"
        params.append(lib.pack(picks))
        offset = 0
    if page_index:
        extra = ",n.version||'/'||n.n AS ref" if focus else ""
        times = db.execute(f"SELECT m.ep AS episode,n.start,n.end{extra} {sql} ORDER BY {order}", params)
        if focus:
            times = times.fetchall()
            offset = next((i//limit*limit for i, row in enumerate(times) if row["ref"] == focus), offset)
        pages = page_ranges(times, limit)
        offset = min(offset, max(0, len(pages) - 1) * limit)
    statement = f"SELECT {fields} {sql} ORDER BY {order} LIMIT ? OFFSET ?"
    rows = db.execute(statement, [scope.episode, scope.at, scope.at, *params, -1 if stream else limit+1, offset])

    def present(row):
        item = _present(db, row, detail, start, end if end is not None else math.inf, notes=notes, ends=ends)
        item.update(marks.get(item["ref"], {}))
        return item

    if stream:
        return map(present, rows)
    rows = rows.fetchall()
    result = [present(row) for row in rows[:limit]]
    data = {"items": result, "next_offset": offset + limit if len(rows) > limit else None,
            "sampled": bool(picks)}
    if page_index:
        data.update(pages=pages, offset=offset)
    return data


def visual_record(db, scope, ref):
    data = query(db, scope, ref=ref)["items"]
    if not data or data[0]["layer"] != "visual" or data[0].get("gap"):
        raise ValueError(UNAVAILABLE)
    return data[0]


def compare(db, scope, ref, at=None):
    """Select a short evidence sequence. A cut suggestion is never a character link."""
    item = visual_record(db, scope, ref)
    start, end = item["start"], item["end"]
    if at is not None and not start <= at < end:
        raise ValueError("对照时间须在本条画面记录内")
    edges = [start, *sorted({c for c in item["evidence"].get("cuts", ()) if start < c < end}), end]
    groups = []
    for a, b in pairwise(edges):
        if at is not None and not a <= at < b:
            continue
        frames = [f for f in item["frames"] if a <= f["at"] < b]
        if not frames:
            continue
        last = len(frames)-1
        center = last // 2 if at is None else min(range(len(frames)), key=lambda i: abs(frames[i]["at"]-at))
        # At a requested instant include its nearest neighbours, otherwise the start, middle and end.
        indices = {0, center, last} if at is None else {max(0, center-1), center, min(last, center+1)}
        groups.append({"start": a, "end": b, "available": len(frames),
                       "frames": [frames[i] for i in sorted(indices)]})
    return {"ref": ref, "groups": groups, "superseded": bool(item.get("superseded"))}


def context(db, scope, ref, radius=5., **kwargs):
    anchor = query(db, scope, ref=ref)["items"]
    if not anchor:
        raise ValueError(UNAVAILABLE)
    item = anchor[0]
    if radius < 0:
        raise ValueError("前后时间不能为负数")
    return query(db, scope, mid=item["id"], start=max(0., item["start"] - radius),
                 end=item["end"] + radius, **kwargs)


def _original(row):
    if not Path(row["path"]).is_file():
        raise FileNotFoundError("原片已离线，可查看已保存的图文，或重连原片")
    if lib.signature(row["path"]) != row["stat"]:
        raise ValueError("原片已变化，请先核实并重连原片")


def frame(db, scope, mid, at, *, hd=False, version=None):
    """At a cut-off inside a window only individually visible frames may be returned."""
    m = lib.medium(db, mid)
    scope.bound(m, at)
    if hd:
        from .sampling import original_frame
        _original(m)
        time, data = original_frame(m["path"], json.loads(m["info"]), at)
        return time, data
    predicate = "r.version=?" if version else _CURRENT
    args = [mid, at] + ([version] if version else [])
    row = db.execute(f"""SELECT f.at,f.file FROM frames f JOIN runs r USING(version)
                  WHERE r.media=? AND f.at<=? AND {predicate} ORDER BY f.at DESC,r.created DESC LIMIT 1""",
                     args).fetchone()
    if not row:
        raise ValueError("此时间之前还没有保存的关键帧")
    return row["at"], locations.path_for(db, mid) / row["file"]


def listen(db, scope, mid, start, end, *, version=None):
    from .sampling import original_audio
    m = lib.medium(db, mid)
    scope.bound(m, start, end)
    _original(m)
    track = m["track"]
    if version:
        r = db.execute("""SELECT json_extract(provenance,'$.track') FROM runs
                       WHERE version=? AND media=? AND layer='audio'""", (version, mid)).fetchone()
        if not r:
            raise ValueError(UNAVAILABLE)
        track = r[0]
    return original_audio(m["path"], track, start, end)


def review(db, scope, mid, layer, start, end):
    m = lib.medium(db, mid)
    scope.bound(m, start, end)
    _original(m)
    return lib.schedule_review(db, mid, layer, start, end)
