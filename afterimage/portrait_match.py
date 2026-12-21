"""Compare a scoped set of reference points to independent image regions.

There is no identity index. The positive and negative examples, motion evidence and
scores below live for one query only. A result never becomes a new example.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np

from . import portrait_index as index, portrait_links

# Default, wider and strong direct matches. Scores are cosine similarities, not probabilities.
LEVELS = {"animation": (.60, .50, .72), "live": (.36, .30, .52), "live-arc": (.28, .21, .48),
          "anime-body": (.60, .52, np.inf), "live-body": (np.inf, .60, np.inf)}
MARGIN = .05


@dataclass(slots=True)
class View:
    frame: dict
    mode: str
    regions: np.ndarray
    marked: dict = field(default_factory=dict)
    excluded: dict = field(default_factory=dict)
    partners: dict = field(default_factory=dict)
    ambiguous: set = field(default_factory=set)
    motion: tuple | None = None
    scores: np.ndarray | None = None
    rivals: np.ndarray | None = None
    negatives: np.ndarray | None = None

    def blocked(self, i, name):
        return i in self.marked or name in self.excluded.get(i, ())

    def veto(self, i):
        return self.negatives is not None and (self.scores is None or
                self.negatives[i] >= self.scores[i] - MARGIN) and self.negatives[i] >= LEVELS[self.mode][1]


@dataclass(slots=True)
class Picture:
    head: View
    body: View | None
    labels: list
    alternatives: tuple = ()


@dataclass(slots=True)
class Hit:
    view: View
    i: int
    value: float
    status: str
    details: dict = field(default_factory=dict)

    @property
    def region(self):
        if self.i < 0:
            return self.details["estimate"]
        return self.view.regions[self.i]

    @property
    def primary(self):
        return self.status == "similar" or self.details.get("strength") == "supported"


def _inside(point, box):
    return box[0] <= point["x"] <= box[2] and box[1] <= point["y"] <= box[3]


def _pair(head, body):
    """Only use the body under a uniquely placed head. No nearest-neighbour guessing."""
    options = defaultdict(list)
    for i, (x, y, r, b) in enumerate(head.regions[:, :4]):
        cx, cy = (x+r)/2, (y+b)/2
        for j, (l, t, right, bottom) in enumerate(body.regions[:, :4]):
            if not (l <= cx <= right and t <= cy <= bottom):
                continue
            # A second head inside the same torso can be a child or a foreground passer-by.
            options[j].append(i)
    proposed = defaultdict(list)
    for j, heads in options.items():
        if len(heads) != 1:
            continue
        i, = heads
        x, y, r, b = head.regions[i, :4]
        l, t, right, bottom = body.regions[j, :4]
        overlap = max(0, min(r, right)-max(x, l)) * max(0, min(b, bottom)-max(y, t))
        if (y+b)/2 < t+.63*(bottom-t) and overlap >= .55*(r-x)*(b-y):
            proposed[i].append(j)
    head.partners = {i: ids[0] for i, ids in proposed.items() if len(ids) == 1}
    body.partners = {j: i for i, j in head.partners.items()}
    body.ambiguous = options.keys() - body.partners.keys()


def _bind(pic):
    for mark in pic.labels:
        head, body = pic.head, pic.body
        hits = [i for i, box in enumerate(head.regions) if _inside(mark, box)]
        selected = []
        if len(hits) == 1:
            i, = hits
            selected.append((head, i))
            if i in head.partners:
                selected.append((body, head.partners[i]))
        elif not hits and body is not None:
            ids = [j for j, box in enumerate(body.regions) if _inside(mark, box)]
            if len(ids) == 1 and ids[0] not in body.ambiguous:
                selected.append((body, ids[0]))
                # Do not silently promote a click on clothing to a face reference.
                if mark.get("excluded") and ids[0] in body.partners:
                    selected.append((head, body.partners[ids[0]]))
        for view, i in selected:
            dest = view.excluded if mark.get("excluded") else view.marked
            dest.setdefault(i, set()).add(mark["name"])


def _extract(view, positive, negative, refs):
    for i, names in view.marked.items():
        if len(names) == 1:
            name, = names
            if name not in view.excluded.get(i, ()):
                positive[view.mode, name].append(view.regions[i, 5:])
                refs[name][view.frame["ref"], view.frame["at"]].add(view.mode)
    for i, names in view.excluded.items():
        for name in names:
            if name not in view.marked.get(i, ()):
                negative[view.mode, name].append(view.regions[i, 5:])


def collect(db, scope, kind, marks, filters, *, motion=False, name=None):
    """Filter before matching. Old references are useful, but are never targets or motion anchors."""
    counts = {"frames": 0, "indexed": 0, "damaged": 0}
    modes = [kind] if kind else ["animation", "live-arc", "live"]
    profiles = []
    available = index.profiles_in_scope(db, scope)
    if available:
        for mode in modes:
            if index.PROFILES[mode][0] not in available:
                continue
            for key in (mode, index.body_kind(mode)):
                p, _ = (index.PROFILES if key == mode else index.BODIES)[key]
                if p in available and p not in profiles:
                    profiles.append(p)
            if motion and portrait_links.profile(mode) in available:
                profiles.append(portrait_links.profile(mode))
    positive, negative = defaultdict(list), defaultdict(list)
    refs = defaultdict(lambda: defaultdict(set))
    targets = []
    alternatives = {}
    prev = {}
    for frame in index.frames(db, scope, marked=marks, profiles=profiles, cuts=motion, **filters):
        blobs = {p: frame.pop(f"data{j}") for j, p in enumerate(profiles)}
        labels = marks.get(frame["ref"], {}).get(frame["at"], ())
        found = damaged = False
        bodies = {}
        for mode in modes:
            code, dim = index.PROFILES[mode]
            body_mode = index.body_kind(mode)
            body_code, size = index.BODIES[body_mode]
            if blobs.get(code) is None:
                if frame["target"]:
                    prev.pop(mode, None)
                continue
            try:
                head = View(frame, mode, index.unpack(blobs[code], dim))
            except (TypeError, ValueError):
                damaged = True
                if frame["target"]:
                    prev.pop(mode, None)
                continue
            body = None
            if blobs.get(body_code) is not None:
                try:
                    # Two face detectors can share one set of body boxes. Pool
                    # explicit marks on those boxes, never the face associations.
                    if body_mode in bodies:
                        other = bodies[body_mode]
                        body = View(frame, body_mode, other.regions, other.marked, other.excluded)
                    else:
                        body = bodies[body_mode] = View(frame, body_mode, index.unpack(blobs[body_code], size))
                    _pair(head, body)
                except (TypeError, ValueError):
                    damaged = True
            pic = Picture(head, body, labels)
            if labels:
                _bind(pic)
                _extract(head, positive, negative, refs)
            if frame["target"]:
                if motion and (old := prev.get(mode)) is not None:
                    blob = blobs.get(portrait_links.profile(mode))
                    if blob is not None and portrait_links.adjacent(old.frame, frame):
                        head.motion = portrait_links.unpack(blob, old.frame, frame, old.regions, head.regions)
                        damaged |= head.motion is None
                if not found:
                    targets.append(pic)
                else:
                    alternatives.setdefault(len(targets)-1, []).append(pic)
                prev[mode] = head
            found = True
            if not name:
                break
        if labels:
            for body in bodies.values():
                _extract(body, positive, negative, refs)
        if frame["target"]:
            counts["frames"] += 1
            counts["indexed"] += int(found)
            counts["damaged"] += int(damaged)
    # A partial upgrade can leave the reference and target with different models.
    # Keep old matches usable without comparing distinct feature spaces.
    for pos, other in alternatives.items():
        variants = [targets[pos], *other]
        targets[pos] = max(variants, key=lambda pic: (
            bool(positive.get((pic.head.mode, name))) and bool(len(pic.head.regions)),
            bool(positive.get((pic.head.mode, name))), bool(len(pic.head.regions))))
        targets[pos].alternatives = tuple(p for p in variants if p is not targets[pos])
    return targets, positive, negative, refs, counts


def reference_use(name, marks, refs, positive):
    """An indexed still can have a usable torso but no face. Make this visible to the reader."""
    usable = refs.get(name, {})
    annotated = {(ref, at) for ref, frames in marks.items() for at, labels in frames.items()
                 if any(m["name"] == name and not m.get("excluded") for m in labels)}
    head = sum(not set(index.PROFILES).isdisjoint(modes) for modes in usable.values())
    result = {"head": head, "body_only": len(usable)-head, "unused": len(annotated-usable.keys())}
    # Only summarise comparable head embeddings. Keep all originals for matching,
    # even if several examples are nearly identical in this feature space.
    comparable = sum(len(positive.get((mode, name), ())) for mode in index.PROFILES) == head
    for mode in index.PROFILES:
        current = positive.get((mode, name), ())
        if len(current) < 2:
            continue
        # Flag a disconnected angle without rejecting it or deciding these are different people.
        vectors = np.stack(current)
        keep = np.ones(head, dtype=bool) if comparable and len(current) == head else None
        floor = {"animation": .32, "live": .15, "live-arc": .09}[mode]
        for start in range(0, len(current), 128):
            scores = vectors[start:start+128] @ vectors.T
            if keep is not None:
                for i, row in enumerate(scores, start):
                    if keep[i]:
                        keep[i+1:] &= row[i+1:] < .90
            np.fill_diagonal(scores[:, start:], -1.)
            if (scores.max(axis=1) < floor).any():
                result["check_angles"] = True
                if keep is None:
                    break
        if keep is not None:
            result["groups"] = int(keep.sum())
    return result


def _best(vectors, refs):
    if not refs:
        return None
    peaks = np.full(len(vectors), -1., np.float32)
    for j in range(0, len(refs), 128):
        scores = vectors @ np.stack(refs[j:j+128]).T
        np.maximum(peaks, scores.max(axis=1), out=peaks)
    return peaks


def compare(targets, positive, negative, name):
    """One matrix per feature space. An unrelated new angle cannot lower an existing score."""
    groups = defaultdict(list)
    for target in targets:
        for pic in (target, *target.alternatives):
            for view in (pic.head, pic.body):
                if view is not None and len(view.regions):
                    groups[view.mode].append(view)
    for mode, views in groups.items():
        same = positive.get((mode, name))
        others = [v for (m, role), examples in positive.items() if m == mode and role != name for v in examples]
        excluded = negative.get((mode, name))
        # Bound working memory on long series, without cutting off later episodes or angles.
        for start in range(0, len(views), 1024):
            group = views[start:start+1024]
            vectors = np.vstack([v.regions[:, 5:] for v in group])
            chosen, rivals, veto = (_best(vectors, examples) for examples in (same, others, excluded))
            offset = 0
            for view in group:
                part = slice(offset, offset+len(view.regions))
                view.scores = chosen[part] if chosen is not None else None
                view.rivals = rivals[part] if rivals is not None else None
                view.negatives = veto[part] if veto is not None else None
                offset = part.stop


def _fixed(pic, view, i, name):
    if i in view.ambiguous or view.blocked(i, name):
        return True
    if any(m.get("excluded") and m["name"] == name and _inside(m, view.regions[i]) for m in pic.labels):
        return True
    if i in view.partners:
        other = pic.body if view is pic.head else pic.head
        j = view.partners[i]
        if other.blocked(j, name):
            return True
        if any(m.get("excluded") and m["name"] == name and _inside(m, other.regions[j]) for m in pic.labels):
            return True
    return False


def _eligible(pic, view, name):
    # An explicitly ruled-out lookalike cannot win or block another position.
    # Unlabelled close calls still compete even when their identity is uncertain.
    if not pic.labels and not view.ambiguous:
        return view.scores
    scores = view.scores.copy()
    for i in range(len(scores)):
        if _fixed(pic, view, i, name):
            scores[i] = -1.
    return scores


def _margin(view, i, scores):
    runner = float(view.rivals[i]) if view.rivals is not None else -1.
    if len(scores) > 1:
        runner = max(runner, float(np.partition(scores, -2)[-2]))
    return float(scores[i]) - runner


def _banned(pic, view, i, name):
    if _fixed(pic, view, i, name) or view.veto(i):
        return True
    if i in view.partners:
        other = pic.body if view is pic.head else pic.head
        j = view.partners[i]
        if other is pic.head and (other.veto(j) or (other.rivals is not None
                and other.rivals[j] >= LEVELS[other.mode][0]
                and (other.scores is None or other.rivals[j] + MARGIN >= other.scores[j]))):
            return True
    return False


def direct(pic, name):
    """One location per image. Clothing can corroborate a view but never veto a clear face."""
    head, body = pic.head, pic.body
    if any(x["name"] == name and not x.get("excluded") for x in pic.labels):
        return None
    possible = []
    for view in (head, body):
        if view is None or view.scores is None:
            continue
        eligible = _eligible(pic, view, name)
        i = int(eligible.argmax())
        gap = _margin(view, i, eligible)
        if gap < MARGIN or _banned(pic, view, i, name):
            continue
        value = float(view.scores[i])
        usual, low, strong = LEVELS[view.mode]
        if view is head:
            status = "similar" if value >= usual else "weak"
            details = {"strength": "strong" if value >= strong and gap >= .09 else "candidate"}
            if i in head.partners and body.scores is not None:
                j = head.partners[i]
                aux = float(body.scores[j])
                if not body.veto(j) and _margin(body, j, _eligible(pic, body, name)) >= MARGIN:
                    if (value >= low and aux >= (.54 if head.mode == "animation" else .59)
                            and gap >= .07):
                        status = "similar"
                        details.update(reason="头部与独立人物框均相似，需核对动作主体", appearance=round(aux, 4))
            if value >= low:
                possible.append(Hit(head, i, value, status, details))
        elif value >= low and gap >= .08:
            status = "appearance"
            details = {"strength": "candidate", "reason": "人物外观相似，衣着可能重复或变化"}
            if value >= usual and gap >= .10 and i not in body.partners:
                details["strength"] = "supported"
            possible.append(Hit(body, i, value, status, details))
    if not possible:
        return None
    # Preserve the exact face box if both cues point there. Body-only hits stay separate.
    return possible[0]
