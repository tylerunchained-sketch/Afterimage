"""Select useful questions and locate possible omissions without growing the gallery."""
from __future__ import annotations

from collections import defaultdict

import numpy as np

from .portrait_match import Hit, LEVELS, MARGIN, _banned, _eligible


def _gain(choices, missed):
    """Count distinct *other* records a hypothetical new angle might retrieve.

    Only use unresolved plausible locations, never results beyond this query's scope.
    Chunk the cosine products. No all-pairs matrix is kept for the season.
    """
    if not missed:
        return np.zeros(len(choices), dtype=int)
    ids = {}
    groups = np.array([ids.setdefault(v.frame["ref"], len(ids)) for v, i in missed])
    candidates = np.stack([h.region[5:] for h in choices])
    vectors = np.stack([v.regions[i, 5:] for v, i in missed])
    mode = choices[0].view.mode
    threshold = LEVELS[mode][0]
    if not np.isfinite(threshold):
        threshold = LEVELS[mode][1]
    cutoffs = np.array([max(threshold, float(v.rivals[i]) + MARGIN if v.rivals is not None else -1.,
                            float(v.negatives[i]) + MARGIN if v.negatives is not None else -1.)
                        for v, i in missed], dtype=np.float32)
    result = []
    for start in range(0, len(candidates), 64):
        block = candidates[start:start+64]
        covered = np.zeros((len(block), len(ids)), dtype=bool)
        for left in range(0, len(vectors), 2048):
            part = slice(left, left+2048)
            i, j = np.nonzero(block @ vectors[part].T >= cutoffs[part])
            covered[i, groups[part][j]] = True
        for i in range(len(block)):
            ref = choices[start+i].view.frame["ref"]
            if ref in ids:
                covered[i, ids[ref]] = False
        result.extend(covered.sum(axis=1))
    return np.array(result)


def _close_call(pic, name):
    """A tie is a question for the user, never a match or a motion anchor."""
    view = pic.head
    if view.scores is None or not len(view.regions):
        return None
    scores = _eligible(pic, view, name)
    i = int(scores.argmax())
    value = float(scores[i])
    if value < LEVELS[view.mode][1] or _banned(pic, view, i, name):
        return None
    rival = float(view.rivals[i]) if view.rivals is not None else -1.
    if rival > value + MARGIN:
        return None
    if rival >= value - MARGIN:
        reason = "这个位置也像另一个已标角色，请对照发型、五官和服装。"
    elif len(scores) > 1 and np.partition(scores, -2)[-2] >= value - MARGIN:
        reason = "同一画面有两处相似度接近，请核对金圈，必要时点图调整。"
    else:
        return None
    return Hit(view, i, value, "suggestion", {"priority": "conflict", "reason": reason})


def suggest(pictures, hits, name):
    """Score the likely incremental benefit, including views we cannot yet recognise."""
    candidates, missed = defaultdict(list), defaultdict(list)
    covered = {h.view.frame["ref"] for h in hits if h and h.primary}
    covered.update(pic.head.frame["ref"] for pic in pictures
                   if any(x["name"] == name and not x.get("excluded") for x in pic.labels))
    for pic, hit in zip(pictures, hits, strict=True):
        if any(x["name"] == name and not x.get("excluded") for x in pic.labels):
            continue
        if pic.head.frame["ref"] not in covered:
            for view in (pic.head, pic.body):
                if view is None or view.scores is None:
                    continue
                for i, value in enumerate(view.scores):
                    if (value >= LEVELS[view.mode][1] - .12 and not _banned(pic, view, i, name)
                            and (view.rivals is None or value >= view.rivals[i])):
                        missed[view.mode].append((view, i))
        if hit is None or hit.view is pic.body:
            question = _close_call(pic, name)
            if question:
                candidates[question.view.mode].append(question)
                continue
        if hit is None or hit.i < 0:
            continue
        view, i = hit.view, hit.i
        if view.scores is None:
            continue
        if view is pic.head and view.scores[i] >= LEVELS[view.mode][2]:
            # Clear matches remain available in the ordinary similarity search.
            continue
        extra = {k: v for k, v in hit.details.items() if k in ("anchor", "appearance")}
        if view is pic.body:
            if len(view.regions) != 1 or i in view.ambiguous:
                continue
            if i in view.partners:
                # A click on a coat cannot label a face. If that is all we have,
                # ask about the visible head itself, without inventing a face score.
                j = view.partners[i]
                if pic.head.scores is None and not _banned(pic, pic.head, j, name):
                    extra.update(appearance=round(float(view.scores[i]), 4),
                                 reason="目前只有身体可比较。衣着相近，请核对框中的头部是否属于该角色")
                    yield float(view.scores[i]) + .7, Hit(pic.head, j, 0., "suggestion", extra)
                continue
        candidates[view.mode].append(Hit(view, i, float(view.scores[i]), "suggestion", extra))

    for mode, choices in candidates.items():
        normal, low, _ = LEVELS[mode]
        if not np.isfinite(normal):
            normal = low + .10
        for hit, count in zip(choices, _gain(choices, missed[mode]), strict=True):
            conflict = hit.details.get("priority") == "conflict"
            if conflict:
                reason = hit.details["reason"]
            elif count:
                reason = "其他画面也有相似外观，请确认这个角度是否仍是同一人"
            elif "anchor" in hit.details:
                reason = "相邻画面提供了位置线索，请确认这个新角度"
            else:
                reason = "这个角度与现有参考有差异，请核对是否同一人"
            if mode.endswith("-body"):
                reason = "核对衣着和身体位置。" + reason
            if not conflict:
                hit.details["priority"] = "borderline" if hit.value < normal else "angle"
            hit.details.update(gain=int(count), reason=reason)
            # Prefer the boundary of the normal search over another easy match.
            proximity = max(0., 1. - abs(hit.value-normal) / (normal-low))
            corroborated = "anchor" in hit.details or "appearance" in hit.details
            # Weight different views by how much evidence the user will have to judge them.
            x, y, r, b, detection = hit.region[:5]
            size = min(1., float(np.sqrt((r-x)*(b-y))) / .13)
            rank = float(np.log1p(count)) * .55 + .35*corroborated
            rank += .95*proximity + .45*size + .35*float(detection) + .65*conflict
            if mode.endswith("-body"):
                rank -= .35
            yield rank, hit


def _connected(view, i, name):
    if view.blocked(i, name) or view.veto(i):
        return False
    if view.rivals is not None:
        rival = view.rivals[i]
        if rival >= LEVELS[view.mode][1] and (view.scores is None or rival >= view.scores[i] - MARGIN):
            return False
    return True


def _near_body(source, dest, i, name):
    """Test a single step by clothing and position, never across records or via an inferred view."""
    if i not in source.head.partners or dest.body is None or not len(dest.body.regions):
        return
    src = source.head.partners[i]
    before, after = source.body.regions, dest.body.regions
    scores = after[:, 5:] @ before[src, 5:]
    j = int(scores.argmax())
    score = float(scores[j])
    if score < .72 or _banned(dest, dest.body, j, name) or not _connected(dest.body, j, name):
        return
    # Require the same unique choice looking back. Two similar uniforms are a reason to abstain.
    reverse = before[:, 5:] @ after[j, 5:]
    if any(len(row) > 1 and score - np.max(np.delete(row, best)) < .08
           for row, best in ((scores, j), (reverse, src))):
        return
    a, b = before[src, :4], after[j, :4]
    overlap = np.maximum(0., np.minimum(a[2:], b[2:]) - np.maximum(a[:2], b[:2])).prod()
    union = (a[2:]-a[:2]).prod() + (b[2:]-b[:2]).prod() - overlap
    if overlap < .30 * union:
        return
    if j in dest.body.partners:
        k = dest.body.partners[j]
        if not _connected(dest.head, k, name) or _banned(dest, dest.head, k, name):
            return
        return dest.head, k, score
    return dest.body, j, score


def _retain(options, key, hit):
    """Two directions may agree on the location but have different evidence."""
    def priority(value):
        return value.primary, "appearance" not in value.details, value.value

    if key not in options or priority(hit) > priority(options[key]):
        options[key] = hit


def _corroborates(seed, prior):
    """Only two independently located heads can support a borderline neighbour.

    Each score still uses the best confirmed angle. Across the two frames,
    the direct match must at least make up the neighbour's shortfall.
    """
    if not seed or not prior or prior.status != "weak":
        return False
    threshold = LEVELS[seed.view.mode][0]
    return seed.value + prior.value >= 2 * threshold


def _extend(chain, hits, name):
    """Walk the same adjacent links in both directions from direct evidence only."""
    known = {}
    for pos, (pic, hit) in enumerate(zip(chain, hits, strict=True)):
        confirmed = [i for i, names in pic.head.marked.items()
                     if names == {name} and name not in pic.head.excluded.get(i, ())]
        if len(confirmed) == 1:
            known[pos] = confirmed[0]
        if hit and hit.view is pic.head and hit.status == "similar":
            known[pos] = hit.i
    found = defaultdict(dict)
    for origin, start in known.items():
        anchor = chain[origin].head.frame
        seed = hits[origin]
        reliable = seed is None or seed.details.get("strength") == "strong"
        for step in (-1, 1):
            i = start
            evidence = 1.
            for pos in range(origin+step, len(chain) if step == 1 else -1, step):
                pic = chain[pos]
                view = pic.head
                delta = abs(view.frame["at"] - anchor["at"])
                motion = chain[max(pos, pos-step)].head.motion
                if (not motion or delta > 4 or pos in known
                        or any(m["name"] == name and not m.get("excluded") for m in pic.labels)):
                    break
                pairs, projections = motion
                src = int(step < 0)
                dst = 1-src
                connection = next((p for p in pairs if p[src] == i), None)
                extra = {"anchor": {"ref": anchor["ref"], "at": anchor["at"],
                                    "box": [round(float(v), 6) for v in chain[origin].head.regions[start, :4]]},
                         "strength": "candidate",
                         "reason": "同一记录内有双向运动线索，仍须核对切镜和动作主体"}
                prior = hits[pos]
                compare_heads = not reliable and _corroborates(seed, prior)
                if abs(pos-origin) == 1 and (connection is None or compare_heads):
                    local = _near_body(chain[origin], pic, start, name)
                    # A different head already tracked to this position takes
                    # precedence over clothing, in either direction.
                    if local and local[0] is view and any(p[dst] == local[1] and p[src] != start for p in pairs):
                        local = None
                    if local is not None:
                        target, j, similarity = local
                        if connection is None or (target is view and j == connection[dst]):
                            extra.update(reason="相邻画面中人物位置和身体外观相近，需排除换人、相同衣着和切镜",
                                         appearance=round(similarity, 4))
                            if reliable and similarity >= .80:
                                extra["strength"] = "supported"
                            if compare_heads and similarity >= .80 and prior.view is target and prior.i == j:
                                extra.update(strength="supported", head_similarity=round(prior.value, 4),
                                             reason="本帧头部相似较弱，与相邻头部候选的位置和身体外观一致，仍需核图")
                            if connection is None:
                                key = j if target is pic.head else ("body", j)
                                _retain(found[pos], key, Hit(target, j, similarity, "continuity", extra))
                                break
                if connection is None:
                    # Never chain an estimated point, or bridge a gap with a timestamp alone.
                    for end, source, box, confidence in projections:
                        if end == dst and source == i and not pic.labels:
                            extra.update(estimate=box, projected=True, reason="仅按运动估计位置，目标处未检出头部")
                            found[pos]["estimate", origin] = Hit(view, -1, confidence, "continuity", extra)
                    break
                i = connection[dst]
                if not _connected(view, i, name) or _banned(pic, view, i, name):
                    break
                evidence = min(evidence, connection[2])
                # Only checked or strong anchors can extend by motion alone.
                if reliable and evidence >= .45:
                    extra["strength"] = "supported"
                score = evidence / (1+delta/4)
                _retain(found[pos], i, Hit(view, i, score, "continuity", extra))
    for pos, options in found.items():
        if len(options) == 1 and (hits[pos] is None or not hits[pos].primary):
            new, = options.values()
            prior = hits[pos]
            if prior:
                if prior.view is new.view and prior.i != new.i:
                    continue
                if prior.view is not new.view and prior.view.partners.get(prior.i) != new.i:
                    continue
                if prior.status == "weak" and not new.primary:
                    # Preserve the directly comparable box and score in --wider.
                    prior.details.update(anchor=new.details["anchor"], reason=new.details["reason"])
                    continue
            yield pos, new


def continuity(pictures, hits, name):
    start = 0
    for j in range(1, len(pictures)+1):
        if (j == len(pictures) or not pictures[j].head.motion
                or pictures[j].head.mode != pictures[j-1].head.mode):
            if j > start+1:
                for pos, hit in _extend(pictures[start:j], hits[start:j], name):
                    hits[start+pos] = hit
            start = j
