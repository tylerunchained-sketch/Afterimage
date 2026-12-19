"""Optional reading suggestions. The worker never consumes or waits on this list."""
from __future__ import annotations

import json
import re
from collections import defaultdict

from . import annotations as user, library as lib, reader, recheck

PER_EPISODE = 15
_PRIORITY = {"incomplete": 7, "text": 6, "action": 6, "face": 6, "audio": 5, "detail": 3}
_SIGNIFICANT = re.compile("信件|纸条|图案|标志|物品|徽章|伤痕|伤口|信号|照片|符号|标记")


def _issues(row):
    body = json.loads(row["body"])
    if row["layer"] == "audio":
        if "样本非零，模型判断无声" in body.get("flags", ()):
            yield "audio", "采样有信号，模型判断为无声"
        elif "输出未完" in body.get("flags", ()):
            yield "incomplete", "原声记录未写完"
        else:
            for text, _ in recheck.questions(body.get("raw", "")):
                yield "audio", text
    else:
        for issue in recheck.issues(body):
            if issue.actionable and (issue.topic != "detail" or _SIGNIFICANT.search(issue.text)):
                yield issue.topic, issue.text


def _candidates(db, scope):
    # Establish the boundary before counting, ranking or joining either pass.
    bound = (scope.title, scope.episode, scope.episode, scope.at, scope.at)
    reviews = defaultdict(list)
    for j in db.execute("""SELECT j.* FROM media m JOIN jobs j ON m.id=j.media
            JOIN jobs p ON p.version=j.parent AND p.media=j.media
            WHERE m.title=? AND m.ep<=? AND (m.ep<? OR ? IS NULL OR j.hi<=?)""", bound):
        if (j["layer"] == "audio" and j["reason"] != "manual") or recheck.is_automatic(j):
            reviews[j["parent"], j["lo"], j["hi"]].append(j)
    raw = db.execute(f"""SELECT m.ep,m.id,j.layer,n.* FROM media m JOIN jobs j ON j.media=m.id
            JOIN notes n ON n.version=j.version WHERE j.parent IS NULL AND j.layer IN ('visual','audio')
            AND m.title=? AND m.ep<=? AND (m.ep<? OR ? IS NULL OR n.end<=?)
            AND (json_array_length(n.body,'$.flags')>0 OR instr(n.body,'需复核')>0)
            AND NOT {reader._REPLACED} ORDER BY m.ep,m.id,n.start""", bound)
    for row in raw:
        issues = dict(_issues(row))
        if not issues:
            continue
        checks = reviews[row["version"], row["start"], row["end"]]
        if any(j["state"] in ("pending", "running") for j in checks):
            continue
        finished = [j for j in checks if j["state"] == "done"]
        choices = []
        if finished:
            for job in finished:
                for part in db.execute("""SELECT n.*,r.layer FROM notes n JOIN runs r USING(version)
                        WHERE n.version=? AND n.start>=? AND n.end<=? ORDER BY n.start""",
                                       (job["version"], row["start"], row["end"])):
                    choices.extend((topic, text, part) for topic, text in _issues(part)
                                   if topic in issues or topic == "incomplete")
        else:
            choices = [(topic, text, row) for topic, text in issues.items()]
        if choices:
            topic, text, part = max(choices, key=lambda choice: _PRIORITY[choice[0]])
            yield {"id": row["id"], "episode": row["ep"], "layer": row["layer"], "topic": topic,
                   "question": lib.local_people(text), "start": part["start"], "end": part["end"],
                   "ref": f'{part["version"]}/{part["n"]}', "review": bool(finished),
                   "first_ref": f'{row["version"]}/{row["n"]}'}


def suggestions(db, scope, *, ids=None):
    marks = user.visible(db, scope)
    episodes, recent = defaultdict(list), {}
    for item in _candidates(db, scope):
        key = item["id"], item["topic"]
        if key in recent and item["start"] - recent[key] < 20.:
            continue
        recent[key] = item["start"]
        episodes[item["episode"]].append(item)
    output = []
    for rows in episodes.values():
        # Prefer repeated questions and distribute across the episode before taking a second
        # from the same minute. Dismissing one must not keep refilling the list.
        def priority(item):
            return _PRIORITY[item["topic"]] + 2 * item["review"]
        minutes = set()
        picks, rest = [], []
        for item in sorted(rows, key=priority, reverse=True):
            minute = item["start"] // 60
            (rest if minute in minutes else picks).append(item)
            minutes.add(minute)
        ordered = picks + rest
        handled = {r["ref"] for r in ordered
                   if any("user_check" in marks.get(r[key], {}) for key in ("ref", "first_ref"))}
        limit = max(0, PER_EPISODE - len(handled))
        for item in [r for r in ordered if r["ref"] not in handled][:limit]:
            if ids is not None and item["id"] not in ids:
                continue
            output.append(item)
    return sorted(output, key=lambda x: (x["episode"], x["start"]))
