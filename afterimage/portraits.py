"""Find pictures worth asking about. Similarity never confers a character identity."""
from __future__ import annotations

import math
import re
from collections import defaultdict
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

from . import library as lib
from . import portrait_index as index
from . import reader
from .observations import brief

# Cosine similarity thresholds, not probabilities. Low-confidence hits need opt-in.
LEVELS = {"animation": (.60, .50), "live": (.36, .30)}
MARGIN = .05
_LINE = re.compile(r"^[-* \[【]*图\s*(\d{1,5})(?:\s*[-—–至~]\s*图?\s*(\d{1,5}))?(?!\d)")


def _excerpt(text, pick):
    """A model's frame numbers are hints. Do not attribute the whole note to one region."""
    for line in text.splitlines():
        hit = _LINE.match(line)
        if hit and int(hit[1]) <= pick <= int(hit[2] or hit[1]):
            return "numbered", brief(line)
    return "record", brief(text)


def _inside(point, region):
    return region[0] <= point["x"] <= region[2] and region[1] <= point["y"] <= region[3]


def _collect(db, scope, kind, marks, filters):
    # A mark is usable only if its point selects exactly one region on that exact image.
    # Ignore ambiguous points and contradictory names. Never snap to the nearest head.
    gallery = defaultdict(list)
    targets = []
    counts = {"frames": 0, "indexed": 0, "damaged": 0}
    modes = [mode for mode in index.PROFILES if not kind or kind == mode] if index.available(db) else []
    profiles = [index.PROFILES[mode][0] for mode in modes]
    for frame in index.frames(db, scope, marked=marks, profiles=profiles, **filters):
        ref, at = frame["ref"], frame["at"]
        labels = marks.get(ref, {}).get(at, ())
        if frame["target"]:
            counts["frames"] += 1
        found = False
        for pos, mode in enumerate(modes):
            data = frame.pop(f"data{pos}")
            if data is None:
                continue
            try:
                regions = index.unpack(data, index.PROFILES[mode][1])
            except ValueError:
                counts["damaged"] += int(frame["target"])
                continue
            found = True
            occupied = defaultdict(set)
            for mark in labels:
                matches = [i for i, box in enumerate(regions) if _inside(mark, box)]
                if len(matches) == 1:
                    occupied[matches[0]].add(mark["name"])
            for i, names in occupied.items():
                if len(names) == 1:
                    gallery[mode, next(iter(names))].append(regions[i, 5:])
            if frame["target"]:
                targets.append((frame, mode, regions, occupied, labels))
        counts["indexed"] += int(found and frame["target"])
    return {k: np.stack(v) for k, v in gallery.items()}, targets, counts


def _scores(regions, gallery, mode, name):
    """Compare all confirmed angles. Runner-up names compete even for a single-name search."""
    other = np.full(len(regions), -1.)
    chosen = None
    for (profile, role), examples in gallery.items():
        if profile != mode:
            continue
        sims = regions[:, 5:] @ examples.T
        if len(examples) == 1:
            score = sims[:, 0]
        else:
            score = .8 * sims.max(axis=1) + .2 * sims.mean(axis=1)
        if role == name:
            chosen = score
        else:
            other = np.maximum(other, score)
    return chosen, other


def _matches(mode, regions, gallery, occupied, labels, name, wider):
    if not len(regions):
        return
    if not name:
        for i, box in enumerate(regions):
            if i not in occupied:
                # Favour a clear, well-framed portrait over tiny heads and extreme crops.
                size = math.sqrt(float((box[2]-box[0])*(box[3]-box[1])))
                quality = float(box[4]) * min(1., size/.23, .55/size)
                yield i, quality, "unlabelled"
        return
    if any(mark["name"] == name for mark in labels):
        return
    scores, other = _scores(regions, gallery, mode, name)
    if scores is None:
        return
    best = int(scores.argmax())
    score = float(scores[best])
    high, low = LEVELS[mode]
    if best in occupied or score < (low if wider else high) or score - other[best] < MARGIN:
        return
    if len(scores) > 1 and score - np.partition(scores, -2)[-2] < MARGIN:
        return
    yield best, score, "similar" if score >= high else "weak"


def _cues(db, scope, cue, filters):
    # This ranks places to look. Even an apparent introduction may be off screen.
    term = re.escape(cue)
    introduction = re.compile(r"(?:我叫|我名叫|我的名字是|我是|\bmy name is\b|\bi am\b|\bi['’]m\b)\s*" + term, re.IGNORECASE)
    greeting = re.compile(r"(?:你好|早安|再见|再見|\bhi\b|\bhello\b|\bhey\b)[,，、!\s]*" + term, re.IGNORECASE)
    hits = defaultdict(list)
    for item in reader.query(db, scope, stream=True, layer="subtitles", notes=True, search=cue, **filters):
        if not item.get("gap") and cue.casefold() in item["text"].casefold():
            evidence = {k: item[k] for k in ("ref", "start", "end", "source", "overlaps_edge") if k in item}
            evidence["text"] = brief(item["text"])
            boost = .6 if introduction.search(item["text"]) else .25 if greeting.search(item["text"]) else 0.
            hits[item["id"]].append((evidence, boost))
    return hits


def _nearby(frame, cues):
    match, best = None, 0.
    for row, boost in cues.get(frame["id"], ()):
        distance = max(row["start"]-frame["at"], frame["at"]-row["end"], 0.)
        weight = (.35+boost)/(1+distance)
        if distance <= 4 and weight > best:
            match, best = row, weight
    return match, best


def _diverse(candidates, stop):
    """Spread the first choices over different views. No clusters, links or persistent IDs."""
    if not candidates:
        return []
    values = np.array([row[0] for row in candidates])
    selected = []
    previous = {}
    for _ in range(min(stop, len(candidates))):
        i = int(values.argmax())
        if values[i] == -np.inf:
            break
        choice = candidates[i]
        selected.append(choice)
        values[i] = -np.inf
        _, _, mode, region, *_ = choice
        if mode not in previous:
            ids = np.array([j for j, c in enumerate(candidates) if c[2] == mode])
            previous[mode] = ids, np.stack([candidates[j][3][5:] for j in ids])
        ids, matrix = previous[mode]
        sims = np.einsum("ij,j->i", matrix, region[5:])
        values[ids] -= np.maximum(0., sims - LEVELS[mode][1]) * 1.8
    return selected


def find(db, scope, *, name=None, kind=None, episodes=(), mid=None, start=0., end=None, words=None, cue=None,
         limit=8, offset=0, wider=False, all_frames=False, out=None):
    if (limit < 1 or offset < 0 or kind and kind not in LEVELS or wider and not name
            or any(v is not None and not v.strip() for v in (name, cue, words))):
        raise ValueError("请检查名字、检索词、类型和分页。扩大范围需要提供角色名。")
    filters = {"episodes": episodes, "mid": mid, "start": start, "end": end}
    marks = index.references(db, scope)
    gallery, targets, counts = _collect(db, scope, kind, marks, filters)
    cues = _cues(db, scope, cue, filters) if cue else {}
    ranks = {}
    if words:
        from .cinema import find as shots
        ranks = {item["ref"]: i for i, item in enumerate(
            shots(db, scope, words, limit=None, **filters)["items"])}
    best = {}
    for frame, mode, regions, occupied, labels in targets:
        ref = frame["ref"]
        if words and ref not in ranks:
            continue
        nearby, weight = _nearby(frame, cues) if cue else (None, 0.)
        if cue and not nearby:
            continue
        for i, value, status in _matches(mode, regions, gallery, occupied, labels, name, wider):
            rank = value + weight + (.35/(1+ranks[ref]/4) if words else 0.)
            # A discussion needs distinct moments, not a page of consecutive stills.
            key = ref if name and not all_frames else (ref, frame["at"], mode, i)
            if key not in best or rank > best[key][0]:
                best[key] = (rank, frame, mode, regions[i], status, value, nearby)
    stop = offset + limit
    if name:
        choices = sorted(best.values(), key=lambda c: -c[0])[:stop]
    else:
        choices = _diverse(list(best.values()), stop)
    items = []
    for _, frame, mode, region, status, value, nearby in choices[offset:]:
        record = reader.visual_record(db, scope, frame["ref"])
        box = [round(float(v), 6) for v in region[:4]]
        point = [round((box[i]+box[i+2])/2, 6) for i in (0, 1)]
        pick = next(i for i, f in enumerate(record["frames"], 1) if f["at"] == frame["at"])
        excerpt, text = _excerpt(record["evidence"]["visible"], pick)
        item = {"ref": frame["ref"], "id": frame["id"], "episode": frame["ep"], "at": frame["at"],
                "pick": pick, "point": point, "box": box, "kind": mode, "status": status,
                "excerpt": excerpt, "text": text}
        if record.get("flags"):
            item["flags"] = record["flags"]
        if "user_check" in record:
            item["user_check"] = record["user_check"]
        if record["start"] < start or end is not None and record["end"] > end:
            item["overlaps_edge"] = True
        if name:
            item["similarity"] = round(value, 4)
        if nearby:
            item["subtitle"] = nearby
        items.append(item)
    result = dict(items=items, next_offset=stop if len(best) > stop else None, **counts,
                  notice="只供定位，未确认身份。优先摘录对应图号，否则摘录整条开头。图号可能有误，动作未必属于框中对象。字幕可能指向画外。")
    if name:
        result["references"] = sum(len(v) for (_, key), v in gallery.items() if key == name)
    if out is not None and items:
        jpeg = sheet(db, scope, items)
        with Path(out).open("xb") as file:
            file.write(jpeg)
        result["path"] = str(Path(out).resolve())
    return result


def picture(db, scope, item):
    """Resolve again at display time. A missing or replaced disk cannot supply a new reference."""
    record = reader.visual_record(db, scope, item["ref"])
    frame = db.execute("SELECT file FROM frames WHERE version=? AND n=? AND at=?",
                       (*reader._ref(item["ref"]), item["at"])).fetchone()
    if not frame or record["id"] != item["id"] or record["episode"] != item["episode"]:
        raise ValueError(reader.UNAVAILABLE)
    data = index.image_bytes(db, {"id": record["id"], "file": frame["file"]})
    return Image.open(BytesIO(data)).convert("RGB")


def sheet(db, scope, items):
    width, height = 308, 212
    cols = min(4, len(items))
    rows = math.ceil(len(items)/cols)
    if height * rows > 65500:
        raise ValueError("图片太高，请分几页查看")
    result = Image.new("RGB", (width*cols, height*rows), "#132435")
    draw = ImageDraw.Draw(result)
    font = ImageFont.load_default(size=17)
    for i, item in enumerate(items):
        photo = picture(db, scope, item)
        photo = ImageOps.contain(photo, (width-6, height-34))
        x, y = i % cols * width, i // cols * height
        left, top = x+(width-photo.width)//2, y+(height-30-photo.height)//2
        result.paste(photo, (left, top))
        a, b, c, d = item["box"]
        draw.rectangle((left+a*photo.width, top+b*photo.height, left+c*photo.width, top+d*photo.height),
                       width=2, outline="#ffda75")
        draw.text((x+10, y+height-26), f'{i+1}    EP {item["episode"]}    {lib.stamp(item["at"])}',
                  font=font, fill="#f3faf9")
    buf = BytesIO()
    result.save(buf, "JPEG", quality=92)
    return buf.getvalue()
