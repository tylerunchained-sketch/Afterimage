"""Find pictures worth asking about. Similarity never confers a character identity."""
from __future__ import annotations

import math
import re
from collections import defaultdict
from io import BytesIO
from itertools import islice
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

from . import library as lib
from . import portrait_index as index
from . import portrait_choices, portrait_match, reader, subtitle_names
from .portrait_match import Hit, LEVELS
from .observations import brief

_LINE = re.compile(r"^[-* \[【]*图\s*(\d{1,5})(?:\s*[-—–至~]\s*图?\s*(\d{1,5}))?(?!\d)")


def _excerpt(text, pick):
    """A model's frame numbers are hints. Do not attribute the whole note to one region."""
    for line in text.splitlines():
        hit = _LINE.match(line)
        if hit and int(hit[1]) <= pick <= int(hit[2] or hit[1]):
            return "numbered", brief(line)
    return "record", brief(text)


def _cues(db, scope, cue, filters, *, exact=False):
    # This ranks places to look. Even an apparent introduction may be off screen.
    align = not exact and subtitle_names.can_align(cue)
    rows = reader.query(db, scope, stream=True, layer="subtitles", notes=True,
                        search=None if align else cue, **filters)
    match = None
    if align:
        rows = list(rows)
        match = subtitle_names.aligned_name(rows, cue)
    term = re.escape(cue)
    if match:
        term = f"(?:{term}|{re.escape(match['term'])})"
    introduction = re.compile(r"(?:我叫|我名叫|我的名字是|我是|\bmy name is\b|\bi am\b|\bi['’]m\b)\s*" + term, re.IGNORECASE)
    greeting = re.compile(r"(?:你好|早安|再见|再見|\bhi\b|\bhello\b|\bhey\b)[,，、!\s]*" + term, re.IGNORECASE)
    hits = defaultdict(list)
    for item in rows:
        if item.get("gap"):
            continue
        direct = cue.casefold() in item["text"].casefold()
        if not direct and not (match and item.get("source") == "text" and match["term"] in item["text"]):
            continue
        evidence = {k: item[k] for k in ("ref", "start", "end", "source", "overlaps_edge") if k in item}
        evidence["text"] = brief(item["text"])
        if not direct:
            evidence["matched_term"] = match["term"]
        boost = .6 if introduction.search(item["text"]) else .25 if greeting.search(item["text"]) else 0.
        hits[item["id"]].append((evidence, boost))
    return hits, match


def _nearby(frame, cues):
    match, best = None, 0.
    for row, boost in cues.get(frame["id"], ()):
        distance = max(row["start"]-frame["at"], frame["at"]-row["end"], 0.)
        weight = (.35+boost)/(1+distance)
        prefer_direct = weight == best and match and "matched_term" in match and "matched_term" not in row
        if distance <= 4 and (weight > best or prefer_direct):
            match, best = row, weight
    return match, best


def _diverse(candidates, stop):
    """Spread the first choices over different views. No clusters, links or persistent IDs."""
    if not candidates:
        return []
    values = np.array([row[0] for row in candidates])
    # Mix close calls with unfamiliar views. A crowd of similar rivals should
    # not fill the entire first batch just because it occurs in many scenes.
    priorities = np.array([hit.details.get("priority", "") for _, hit, _ in candidates])
    selected = []
    previous = {}
    for _ in range(min(stop, len(candidates))):
        i = int(values.argmax())
        if values[i] == -np.inf:
            break
        choice = candidates[i]
        selected.append(choice)
        values[i] = -np.inf
        _, hit, _ = choice
        mode, region = hit.view.mode, hit.region
        if mode not in previous:
            ids = np.array([j for j, c in enumerate(candidates) if c[1].view.mode == mode])
            previous[mode] = ids, np.stack([candidates[j][1].region[5:] for j in ids])
        ids, matrix = previous[mode]
        sims = np.einsum("ij,j->i", matrix, region[5:])
        values[ids] -= np.maximum(0., sims - LEVELS[mode][1]) * 1.8
        if priorities[i]:
            values[priorities == priorities[i]] -= .65
            values[ids[sims >= .90]] -= 2.
    return selected


def _browse(pictures):
    # Favour a clear, well-framed portrait over tiny heads and extreme crops.
    for pic in pictures:
        for view in (pic.head, pic.body):
            if view is None:
                continue
            for i, box in enumerate(view.regions):
                if i in view.marked or i in view.ambiguous or view is pic.body and i in view.partners:
                    continue
                size = math.sqrt(float((box[2]-box[0])*(box[3]-box[1])))
                quality = float(box[4]) * min(1., size/.23, .55/size)
                if view is pic.body:
                    quality *= .60
                yield quality, Hit(view, i, quality, "unlabelled")


def _matches(pictures, name):
    """Preserve each detector's motion sequence through a partial model change."""
    if not any(pic.alternatives for pic in pictures):
        hits = [portrait_match.direct(pic, name) for pic in pictures]
        portrait_choices.continuity(pictures, hits, name)
        return pictures, hits
    groups = defaultdict(list)
    for pos, pic in enumerate(pictures):
        for item in (pic, *pic.alternatives):
            groups[item.head.mode].append((pos, item))
    chosen, matches = pictures.copy(), [None] * len(pictures)
    for group in groups.values():
        series = [pic for _, pic in group]
        hits = [portrait_match.direct(pic, name) for pic in series]
        portrait_choices.continuity(series, hits, name)
        for (pos, pic), hit in zip(group, hits, strict=True):
            if not hit:
                continue
            old = matches[pos]
            if old is None or (_priority(hit), pic is pictures[pos]) > (_priority(old), chosen[pos] is pictures[pos]):
                chosen[pos], matches[pos] = pic, hit
    return chosen, matches


def _named(pictures, name, wider, suggest, leads):
    pictures, hits = _matches(pictures, name)
    if suggest:
        yield from portrait_choices.suggest(pictures, hits, name)
        return
    for hit in hits:
        if hit is None:
            continue
        if leads:
            if hit.primary:
                continue
        elif not hit.primary and not (wider and hit.status == "weak"):
            continue
        yield hit.value, hit


def _priority(hit):
    """Pick a clear anchor over a nearby guess in the same record."""
    if hit.details.get("strength") == "strong":
        return 5
    if hit.status == "similar":
        return 4
    if hit.primary:
        return 3
    if hit.status == "weak":
        return 2
    return int(hit.i >= 0)


def _reading_order(records, best):
    """Alternate a named lead and the next text result, with one shared cursor per list."""
    direct = (r for r in records if r["ref"] in best and best[r["ref"]][1] != "lead")
    text = iter(records)
    seen = set()
    while True:
        for source in (direct, text):
            record = next((r for r in source if r["ref"] not in seen), None)
            if record is None:
                if source is text:
                    return
                continue
            seen.add(record["ref"])
            yield record


def _scan(pictures, marks, name, records, start, end, offset, limit):
    """One reading budget for appearance matches, weak leads and action-only evidence."""
    _, hits = _matches(pictures, name)
    best = {}
    for hit in hits:
        if hit is None:
            continue
        frame = hit.view.frame
        ref = frame["ref"]
        priority = _priority(hit)
        if ref not in best or priority > best[ref][0]:
            status = hit.status if hit.primary else "lead"
            if hit.details.get("strength") == "strong":
                status = "strong"
            best[ref] = priority, status, frame["at"]
    # Confirmed points need no detector. Filter by search time as well as
    # viewing scope, including when the containing record straddles a filter.
    for ref, times in marks.items():
        for at, labels in sorted(times.items()):
            if at < start or end is not None and at >= end:
                continue
            yes, no = set(), set()
            for m in labels:
                if m["name"] == name:
                    (no if m.get("excluded") else yes).add((m["x"], m["y"]))
            if yes - no:
                best[ref] = 6, "confirmed", at
                break

    # Paginate after merging. Weak visual evidence never pushes a better
    # text-only clue further down the text list.
    items = []
    stop = offset + limit
    for record in islice(_reading_order(records, best), min(offset, len(records)), min(stop, len(records))):
        clue = best.get(record["ref"])
        item = {k: record[k] for k in ("ref", "episode", "text", "flags", "user_check", "overlaps_edge",
                                       "review", "superseded")
                if k in record}
        if clue is None:
            item.update(status="unresolved", start=record["start"])
        else:
            item.update(status=clue[1], portrait_at=clue[2])
        items.append(item)
    return dict(items=items, next_offset=stop if stop < len(records) else None,
                notice="摘录可能跨镜头。portrait_at 只定位人物线索，动作可能是别人做的。仅 confirmed 已标记，"
                       "lead 是弱线索，unresolved 仅匹配画面词。没认出不代表缺席。用 board 核对主体。")


def _candidate_key(hit):
    # A still can recur in a review. Keep different faces in that still distinct.
    frame = hit.view.frame
    return frame["id"], frame["file"], tuple(round(float(v), 6) for v in hit.region[:4])


def find(db, scope, *, name=None, kind=None, episodes=(), mid=None, start=0., end=None, words=None, cue=None,
         limit=8, offset=0, wider=False, all_frames=False, out=None, suggest=False, leads=False, neighbors=False,
         scan=False, exact_cue=False, seen=None):
    if scan and (not name or not words or cue or wider or suggest or leads
                 or all_frames or out is not None or neighbors):
        raise ValueError("--scan 需要 --name 和 --words，只返回短摘录。查字幕、补图或制作图片请分开执行。")
    if neighbors and out is None:
        raise ValueError("--neighbors 需要和 --out 一起使用")
    if (limit < 1 or offset < 0 or kind and kind not in index.PROFILES
            or sum((wider, suggest, leads)) > 1 or (wider or suggest or leads) and not name
            or any(v is not None and not v.strip() for v in (name, cue, words))):
        raise ValueError("请检查名字、检索词、类型和分页。扩大、补图、找弱线索需指定名字，三者只选一种。")
    filters = {"episodes": episodes, "mid": mid, "start": start, "end": end}
    marks = index.references(db, scope)
    pictures, positive, negative, refs, counts = portrait_match.collect(
        db, scope, kind, marks, filters, motion=bool(name), name=name)
    if name:
        portrait_match.compare(pictures, positive, negative, name)
    cues, alignment = _cues(db, scope, cue, filters, exact=exact_cue) if cue else ({}, None)
    ranks, word_hits = {}, []
    if words:
        from .cinema import find as shots
        word_hits = shots(db, scope, words, limit=None, scan=scan, **filters)["items"]
        if scan:
            page = _scan(pictures, marks, name, word_hits, start, end, offset, limit)
            return dict(page, references=len(refs.get(name, ())), **counts)
        ranks = {item["ref"]: i for i, item in enumerate(word_hits)}
    best = {}
    results = _named(pictures, name, wider, suggest, leads) if name else _browse(pictures)
    for score, hit in results:
        frame = hit.view.frame
        ref = frame["ref"]
        if words and ref not in ranks:
            continue
        nearby, weight = _nearby(frame, cues) if cue else (None, 0.)
        if cue and not nearby:
            continue
        # Filter only the output candidates. Earlier frames still provide references,
        # motion anchors and evidence for scoring the remaining pictures.
        if seen is not None:
            candidate = _candidate_key(hit)
            if candidate in seen:
                continue
        relevance = weight + (.35/(1+ranks[ref]/4) if words else 0.)
        # Cue and word relevance come first when explicitly requested. Motion
        # scores and face cosine values must never compete on a common scale.
        rank = (relevance, _priority(hit), score) if name and not suggest else score + relevance
        key = ref if name and not all_frames else (ref, frame["at"], hit.view.mode, hit.i)
        if seen is not None and not name:
            key = candidate
        if key not in best or rank > best[key][0]:
            best[key] = (rank, hit, nearby)
    stop = offset + limit
    if name and not suggest:
        choices = sorted(best.values(), key=lambda c: c[0], reverse=True)[:stop]
    else:
        choices = _diverse(list(best.values()), stop)
    items = []
    for _, hit, nearby in choices[offset:]:
        frame, mode, region = hit.view.frame, hit.view.mode, hit.region
        record = reader.visual_record(db, scope, frame["ref"])
        box = [round(float(v), 6) for v in region[:4]]
        point = [round((box[i]+box[i+2])/2, 6) for i in (0, 1)]
        pick = next(i for i, f in enumerate(record["frames"], 1) if f["at"] == frame["at"])
        excerpt, text = _excerpt(record["evidence"]["visible"], pick)
        item = {"ref": frame["ref"], "id": frame["id"], "episode": frame["ep"], "at": frame["at"],
                "pick": pick, "point": point, "box": box, "kind": mode, "status": hit.status,
                "excerpt": excerpt, "text": text}
        if seen is not None:
            item["_candidate"] = _candidate_key(hit)
        if record.get("flags"):
            item["flags"] = record["flags"]
        if "user_check" in record:
            item["user_check"] = record["user_check"]
        if record["start"] < start or end is not None and record["end"] > end:
            item["overlaps_edge"] = True
        if name:
            item.update({k: v for k, v in hit.details.items() if k != "estimate"})
            if "anchor" in item:
                anchor = item["anchor"]
                anchor["pick"] = next(i for i, f in enumerate(record["frames"], 1) if f["at"] == anchor["at"])
            if hit.status != "continuity" and hit.view.scores is not None:
                item["similarity"] = round(hit.value, 4)
        if nearby:
            item["subtitle"] = nearby
        items.append(item)
    result = dict(items=items, next_offset=stop if len(best) > stop else None, **counts,
                  notice="只供定位。外观称呼可能仍指同一人，未命中不能证明缺席。摘录可能跨图，须核对动作主体与切镜。字幕可能指向画外。")
    if alignment:
        result["cue_match"] = alignment
    if name:
        result["references"] = len(refs.get(name, ()))
        result["reference_use"] = portrait_match.reference_use(name, marks, refs, positive)
        if result["references"] and len(refs) == 1:
            result["notice"] += " 当前只有一个角色可比对，留意相似造型。可先核对一张建议补图。"
        if suggest:
            result["notice"] += " 补图收益是估计值。只保存明确确认或明确排除的位置，未勾选的不处理。"
        if leads:
            result["notice"] += " 此页仅列需回看的弱线索，不能据此点名。"
        if words and not cue and not suggest and not leads:
            # Preserve an independent route to the action when the actor was not recognised.
            # Never attach a name, box, or artificial point to a text-only observation.
            taken = {hit.view.frame["ref"] for _, hit, _ in best.values()}
            taken.update(ref for ref, frames in marks.items() for at, labels in frames.items()
                         if at >= start and (end is None or at < end)
                         if any(not m.get("excluded") and m["name"] == name for m in labels))
            other = [x for x in word_hits if x["ref"] not in taken]
            keys = ("ref", "id", "episode", "start", "end", "text", "flags", "user_check", "overlaps_edge")
            result["unresolved"] = [{k: x[k] for k in keys if k in x} for x in other[offset:stop]]
            result["unresolved_next_offset"] = stop if len(other) > stop else None
            if result["unresolved"]:
                result["notice"] += " unresolved 仅匹配画面词，身份未知。必要时看图，不能凭称呼判为另一人。"

    if out is not None and items:
        jpeg = sheet(db, scope, items, neighbors=neighbors, start=start, end=end)
        if neighbors:
            result["notice"] += " 每行只核对中间编号框。左右是同一记录内未见切镜提示的前后取样，不保证同人。"
        with Path(out).open("xb") as file:
            file.write(jpeg)
        result["path"] = str(Path(out).resolve())
    return result


def picture_bytes(db, scope, item):
    """Resolve again at display time. A missing or replaced disk cannot supply a new reference."""
    record = reader.visual_record(db, scope, item["ref"])
    frame = db.execute("SELECT file FROM frames WHERE version=? AND n=? AND at=?",
                       (*reader._ref(item["ref"]), item["at"])).fetchone()
    if not frame or record["id"] != item["id"] or record["episode"] != item["episode"]:
        raise ValueError(reader.UNAVAILABLE)
    return index.image_bytes(db, {"id": record["id"], "file": frame["file"]})


def picture(db, scope, item):
    return Image.open(BytesIO(picture_bytes(db, scope, item))).convert("RGB")


def _cells(db, scope, items, neighbors, start, end):
    for i, item in enumerate(items):
        if not neighbors:
            yield i, item, i+1
            continue
        record = reader.visual_record(db, scope, item["ref"])
        for delta in (-1, 0, 1):
            cell = i*3+1+delta
            if delta == 0:
                yield cell, item, i+1
                continue
            j = item["pick"]-1 + delta
            if not 0 <= j < len(record["frames"]):
                continue
            at = record["frames"][j]["at"]
            lo, hi = sorted((item["at"], at))
            if (lo < max(start, record["start"]) or hi >= record["end"] or end is not None and hi >= end
                    or any(lo < t <= hi for t in record["evidence"].get("cuts", ()))):
                continue
            yield cell, {**item, "at": at}, None


def sheet(db, scope, items, *, neighbors=False, start=0., end=None):
    width, height = 308, 212
    cols = 3 if neighbors else min(4, len(items))
    rows = len(items) if neighbors else math.ceil(len(items)/cols)
    if height * rows > 65500:
        raise ValueError("图片太高，请分几页查看")
    result = Image.new("RGB", (width*cols, height*rows), "#132435")
    draw = ImageDraw.Draw(result)
    font = ImageFont.load_default(size=17)
    for i, item, number in _cells(db, scope, items, neighbors, start, end):
        try:
            photo = picture(db, scope, item)
        except (OSError, ValueError):
            if number is not None:
                raise
            continue
        photo = ImageOps.contain(photo, (width-6, height-34))
        x, y = i % cols * width, i // cols * height
        left, top = x+(width-photo.width)//2, y+(height-30-photo.height)//2
        result.paste(photo, (left, top))
        if number is not None:
            a, b, c, d = item["box"]
            draw.rectangle((left+a*photo.width, top+b*photo.height, left+c*photo.width, top+d*photo.height),
                           width=2, outline="#ffda75")
        caption = f'{number}    EP {item["episode"]}    ' if number else ""
        draw.text((x+10, y+height-26), caption + lib.stamp(item["at"]),
                  font=font, fill="#ffda75" if number else "#bbcad8")
    buf = BytesIO()
    result.save(buf, "JPEG", quality=92)
    return buf.getvalue()
