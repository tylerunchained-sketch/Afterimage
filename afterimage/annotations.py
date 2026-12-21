"""User judgements belong to a specific saved record, never to a model response."""
from __future__ import annotations

import json
import math
from collections import defaultdict

from . import library as lib, locations

STATES = {"seen": "已看过", "unclear": "仍看不清", "correction": "用户补充", "open": "重新提醒"}


def _allowed(scope, mark):
    ep, at = mark["requires"]
    return ep < scope.episode or ep == scope.episode and (
        scope.at is None or at is not None and at <= scope.at)


def _latest(entry, scope, boundary=None):
    """At the latest visible point prefer the most recent decision, including withdrawal."""
    eligible = (x for x in reversed(entry.get("checks", []))
                if _allowed(scope, x) and (boundary is None or x["requires"] == boundary))
    return max(eligible, key=lambda x: (x["requires"][0], math.inf if x["requires"][1] is None
                                        else x["requires"][1]), default=None)


def visible(db, scope, mid=None, *, include_exclusions=False):
    """Filter before search, totals and name suggestions. No saved viewing cursor is consulted."""
    rows = db.execute("""SELECT ep,json_extract(info,'$.annotations') FROM media
        WHERE title=? AND ep<=? AND (? IS NULL OR id=?) AND json_type(info,'$.annotations')='object'""",
                      (scope.title, scope.episode, mid, mid))
    fields = ("characters", "exclusions") if include_exclusions else ("characters",)
    result = {}
    for ep, payload in rows:
        for ref, entry in json.loads(payload).items():
            if scope.at is not None and ep == scope.episode and entry["end"] > scope.at:
                continue
            check = _latest(entry, scope)
            info = {}
            if check and check["state"] != "open":
                info["user_check"] = check
            for field in fields:
                roles = [x for x in entry.get(field, ()) if _allowed(scope, x) and not x.get("withdrawn")]
                if roles:
                    info[field] = roles
            if info:
                result[ref] = info
    return result


def matches(marks, search):
    for ref, data in marks.items():
        names = [r["name"] for r in data.get("characters", ())]
        check = data.get("user_check", {})
        names.extend((check.get("comment", ""), check.get("question", "")))
        if any(search.casefold() in text.casefold() for text in names):
            yield ref


def _append(db, scope, ref, update):
    from .reader import UNAVAILABLE, _ref
    version, n = _ref(ref)
    with lib.transaction(db):
        row = db.execute("""SELECT m.id,m.title,m.ep,m.info,r.layer,n.end FROM runs r
            JOIN media m ON m.id=r.media JOIN notes n USING(version) WHERE r.version=? AND n.n=?""",
                         (version, n)).fetchone()
        if not row or row["end"] > scope.limit(row):
            raise ValueError(UNAVAILABLE)
        info = json.loads(row["info"])
        entry = info.setdefault("annotations", {}).setdefault(f"{version}/{n}", {"end": row["end"]})
        result = update(entry, row["layer"], version, n)
        db.execute("UPDATE media SET info=? WHERE id=?", (lib.pack(info), row["id"]))
        locations.publish(db, row["id"])
        return result


def visibility(scope, visible_from):
    # The imported episodes may only be a small subset of the work. A missing last episode
    # must never turn a name revealed in the finale into an episode-one fact.
    value = type(scope).parse(scope.title, visible_from) if visible_from else scope
    required = [value.episode, value.at]
    if not _allowed(scope, {"requires": required}):
        raise ValueError("最早可见时间超出了“本次看到”。请留空或填写已看范围内的进度。")
    return required


def check(db, scope, ref, state, comment="", *, visible_from=None, expected=None, question=None):
    comment = comment.strip()
    if question is not None and (state != "correction" or not question.strip() or not comment):
        raise ValueError("请填写对这条问题的回答。")
    if state not in STATES or (state == "correction") != bool(comment):
        raise ValueError("补充时请写明看到或听到的内容。其他选项不需要文字。")

    def save(entry, *_):
        reviews = entry.setdefault("checks", [])
        mark = {"state": state, "requires": visibility(scope, visible_from)}
        if state == "open":
            current = _latest(entry, scope, mark["requires"] if visible_from else None)
            if current is None or expected is not None and current != expected:
                raise ValueError("原核对结果已变化或不在本次范围内，请刷新后再试。")
            if current["state"] == "open":
                return current
            # Undo the original decision at its own boundary, even when viewing farther ahead.
            mark["requires"] = current["requires"]
        if comment:
            mark["comment"] = comment
        if question is not None:
            # Keep the existing check format readable by earlier desktop releases.
            mark["question"] = question
        if not reviews or reviews[-1] != mark:
            reviews.append(mark)
        return mark
    return _append(db, scope, ref, save)


def mark(db, scope, ref, name, at, x, y, *, visible_from=None, exclude=False):
    """An explicit user label for this image and point only. Never transfer it to another frame."""
    name = name.strip()
    if not name or not (0 <= x <= 1 and 0 <= y <= 1):
        raise ValueError("请填写角色名称，并在图片内指明位置")

    def save(entry, layer, version, n):
        if layer != "visual" or not db.execute(
                "SELECT 1 FROM frames WHERE version=? AND n=? AND at=?", (version, n, at)).fetchone():
            raise ValueError("只能标记这条画面观察所用的关键帧")
        roles = entry.setdefault("exclusions" if exclude else "characters", [])
        role = {"name": name, "at": at, "x": x, "y": y, "requires": visibility(scope, visible_from)}
        if exclude:
            role["excluded"] = True
        for existing in roles:
            if not existing.get("withdrawn") and all(existing[k] == v for k, v in role.items()):
                return existing
        role["key"] = lib.key(ref, role, len(roles))
        roles.append(role)
        return role
    return _append(db, scope, ref, save)


def withdraw(db, scope, ref, key):
    def undo(entry, *_):
        for field in ("characters", "exclusions"):
            for role in entry.get(field, ()):
                if role["key"] == key and _allowed(scope, role) and not role.get("withdrawn"):
                    role["withdrawn"] = True
                    return {"withdrawn": key}
        raise ValueError("当前范围内找不到这条标记")
    return _append(db, scope, ref, undo)


def lookup_cast(db, scope, name):
    """Keep suggested names separate from the exact, user-confirmed gallery."""
    from . import reader, subtitle_names
    if not name or not name.strip():
        raise ValueError("用 --name 指定要找的角色名")
    matches = gallery(db, scope, name)
    if matches:
        return {"matches": matches}
    names = sorted({role["name"] for data in visible(db, scope).values()
                    for role in data.get("characters", ())})
    rows = reader.query(db, scope, stream=True, layer="subtitles", notes=True)
    return {"matches": {}, "names": names, "hints": subtitle_names.cast_hints(rows, name, names)}


def gallery(db, scope, name=None, *, excluded=False):
    """Show one kind of judgement at a time, including stills from older analyses."""
    from .reader import _ref
    out = defaultdict(list)
    for ref, data in visible(db, scope, include_exclusions=excluded).items():
        for role in data.get("exclusions" if excluded else "characters", ()):
            if name and name != role["name"]:
                continue
            row = db.execute("""SELECT f.file,m.id,m.ep FROM frames f JOIN runs r USING(version)
                JOIN media m ON m.id=r.media JOIN notes n USING(version,n)
                WHERE f.version=? AND f.n=? AND f.at=? AND m.title=? AND m.ep<=?
                AND (m.ep<? OR ? IS NULL OR n.end<=?)""",
                             (*_ref(ref), role["at"], scope.title, scope.episode,
                              scope.episode, scope.at, scope.at)).fetchone()
            if row:
                out[role["name"]].append({**role, "ref": ref, "id": row["id"], "episode": row["ep"],
                                          "path": str(locations.path_for(db, row["id"]) / row["file"])})
    return {k: sorted(v, key=lambda x: (x["episode"], x["at"])) for k, v in sorted(out.items())}
