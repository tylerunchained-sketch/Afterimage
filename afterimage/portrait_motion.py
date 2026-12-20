"""Short-range pixel continuity, never identity. Only pass adjacent samples of one shot.

Both public functions use normalized xyxy boxes and BGR uint8 frames. The caller
must split at cuts. A pair of stills cannot rule out a cut to a similar view.
"""
from __future__ import annotations

import numpy as np


def _frames(cv, before, after, elapsed):
    if (not isinstance(elapsed, (int, float, np.integer, np.floating)) or isinstance(elapsed, bool)
            or not 0 < elapsed <= 2):
        return
    if (not isinstance(before, np.ndarray) or not isinstance(after, np.ndarray)
            or before.dtype != np.uint8 or after.dtype != np.uint8
            or before.shape != after.shape or before.ndim != 3 or before.shape[2] != 3
            or min(before.shape[:2]) < 24):
        return
    h, w = before.shape[:2]
    if max(h, w) > 768:
        scale = 768 / max(h, w)
        size = round(w * scale), round(h * scale)
        if min(size) < 24:
            return
        before, after = (cv.resize(im, size, interpolation=cv.INTER_AREA) for im in (before, after))

    # Correct a common exposure step, but veto widespread changes in the scene.
    delta = cv.subtract(after[::5, ::5], before[::5, ::5], dtype=cv.CV_16S)
    shift = round(float(np.median(delta)))
    stable = cv.inRange(delta, (shift-40,)*3, (shift+40,)*3)
    if abs(shift) > 55 or cv.countNonZero(stable) < stable.size * .52:
        return
    a, b = (cv.cvtColor(im, cv.COLOR_BGR2GRAY) for im in (before, after))
    if shift > 0:
        a = cv.add(a, shift)
    elif shift < 0:
        b = cv.add(b, -shift)
    return (before, a), (after, b), shift


def _boxes(rows):
    try:
        boxes = np.asarray(rows)
    except (TypeError, ValueError):
        return {}
    if boxes.ndim != 2 or boxes.shape[1] != 4 or boxes.dtype.kind not in 'iuf':
        return {}
    valid = ((boxes >= 0).all(1) & (boxes <= 1).all(1) & (boxes[:, :2] < boxes[:, 2:]).all(1))
    return {int(i): boxes[i].astype(float) for i in np.flatnonzero(valid)}


def _corners(cv, gray, box):
    # Stay inside the head. Silhouette edges often follow a stationary backdrop.
    size = box[2:] - box[:2]
    if min(size) < 18:
        return
    x, y, r, b = np.rint(box + np.r_[size, -size] * .10).astype(int)
    pts = cv.goodFeaturesToTrack(gray[y:b, x:r], 40, .015, max(3., min(size) / 12))
    if pts is not None and len(pts) >= 5:
        return pts.reshape(-1, 2) + np.array([x, y], np.float32)


def _appearance(cv, before, after, box, moved, shift):
    # Compare aligned tiles. An occluder may spoil part of the head. Require
    # surviving *texture*, including near the centre, not just similar colours.
    def tiles(image, bounds):
        center = tuple((bounds[:2] + bounds[2:]) / 2 - .5)
        size = tuple(np.rint((bounds[2:] - bounds[:2]) * .86).astype(int))
        crop = cv.getRectSubPix(image, size, center)
        small = cv.resize(crop, (36, 36), interpolation=cv.INTER_AREA)
        grid = small.astype(np.float32).reshape(4, 9, 4, 9, 3)
        return grid.transpose(0, 2, 4, 1, 3).reshape(4, 4, 3, 81)

    a, b = tiles(before, box), tiles(after, moved)
    residual = np.abs(b - a - shift).mean(axis=(2, 3))
    a -= a.mean(axis=3, keepdims=True)
    b -= b.mean(axis=3, keepdims=True)
    energy = np.sqrt((a*a).mean(axis=(2, 3)) * (b*b).mean(axis=(2, 3)))
    same = ((a*b).mean(axis=(2, 3)) > .6 * np.maximum(energy, 25)) & (residual < 30)
    if same.sum() >= 4 and same[1:3, 1:3].any() and (residual < 30).sum() >= 9:
        return min(1., float(same.sum() / max(8, (energy >= 15).sum())))


def _translation(pts, valid, motion, size):
    """Require coherent motion spread over both axes, even after occlusion."""
    if valid.sum() < 5:
        return
    flow = motion[valid]
    delta = np.median(flow, axis=0)
    inliers = np.linalg.norm(flow - delta, axis=1) < max(2.5, min(size)*.07)
    support = pts[valid][inliers]
    ratio = len(support) / len(pts)
    if len(support) < 5 or ratio < .36 or (np.ptp(support, axis=0) < size*.25).any():
        return
    delta = np.median(flow[inliers], axis=0)
    if (np.abs(delta) <= size*.85).all():
        return delta, ratio


def _track(cv, first, second, boxes, shift, elapsed):
    before, gray = first
    after, other = second
    h, w = gray.shape
    scale = np.array([w, h, w, h])
    groups = {}
    for i, box in boxes.items():
        pts = _corners(cv, gray, box * scale)
        if pts is not None:
            groups[i] = pts
    if not groups:
        return {}

    # Share the image pyramids across heads, and reject points that drift
    # when tracked back. A round trip alone can still match a different head.
    src = np.concatenate(list(groups.values()))
    opts = dict(winSize=(17, 17), maxLevel=3)
    dst, ok, err = cv.calcOpticalFlowPyrLK(gray, other, src, None, **opts)
    back, rev, _ = cv.calcOpticalFlowPyrLK(other, gray, dst, None, **opts)
    good = ((ok & rev).ravel().astype(bool) & (err.ravel() < 26)
            & (np.linalg.norm(back - src, axis=1) < 1.75))
    motion = dst - src
    result = {}
    start = 0
    for i, pts in groups.items():
        region = slice(start, start + len(pts))
        start += len(pts)
        box = boxes[i] * scale
        size = box[2:] - box[:2]
        estimate = _translation(pts, good[region], motion[region], size)
        if estimate is None:
            continue
        delta, ratio = estimate
        moved = box + np.tile(delta, 2)
        if (moved[:2] < -size*.10).any() or (moved[2:] > scale[2:] + size*.10).any():
            continue
        match = _appearance(cv, before, after, box, moved, shift)
        if match:
            score = (.55 * ratio + .45 * match) / (1 + .15 * elapsed)
            result[i] = (np.clip(moved / scale, 0, 1), float(score))
    return result


def project(cv, before, after, box, elapsed) -> tuple[tuple[float, float, float, float], float] | None:
    """Estimate one translated box even if the destination detector missed it."""
    boxes = _boxes([box])
    if boxes and (frames := _frames(cv, before, after, elapsed)):
        first, second, shift = frames
        if hit := _track(cv, first, second, boxes, shift, elapsed).get(0):
            return tuple(hit[0].tolist()), hit[1]


def _unique(predicted, boxes):
    matches = {}
    for i, (moved, _) in predicted.items():
        size = moved[2:] - moved[:2]
        choices = []
        for j, box in boxes.items():
            overlap = np.maximum(0, np.minimum(moved[2:], box[2:]) - np.maximum(moved[:2], box[:2]))
            area = overlap.prod()
            iou = area / (size.prod() + (box[2:] - box[:2]).prod() - area)
            if iou > .30:
                choices.append((j, iou))
        if len(choices) == 1 and choices[0][1] >= .48:
            matches[i] = choices[0]
    return matches


def links(cv, before, after, left, right, elapsed) -> list[tuple[int, int, float]]:
    """Return mutually unique (left index, right index, strength) in left order.

    Strength is supporting evidence in [0, 1], not a probability of identity.
    Reject gaps over two seconds and ambiguous overlaps, including duplicates.
    """
    if not _boxes(left) or not _boxes(right):
        return []
    result = evidence(cv, before, after, left, right, elapsed)
    return result[0] if result else []


def _uncovered(predicted, boxes, destination):
    """One step only. Never manufacture a detection on top of someone else."""
    for i, (moved, strength) in predicted.items():
        if strength < .45:
            continue
        if any((np.minimum(moved[2:], box[2:]) > np.maximum(moved[:2], box[:2])).all()
               for box in boxes.values()):
            continue
        yield destination, i, moved.tolist(), strength


def evidence(cv, before, after, left, right, elapsed):
    """None vetoes the pair. Empty lists allow other cues in a stable scene."""
    left, right = _boxes(left), _boxes(right)
    if not (left or right) or not (frames := _frames(cv, before, after, elapsed)):
        return None
    first, second, shift = frames
    forward = _track(cv, first, second, left, shift, elapsed)
    out = _unique(forward, right)
    backward = _track(cv, second, first, right, -shift, elapsed)
    back = _unique(backward, left)
    result = []
    for i, (j, iou) in out.items():
        if j in back and back[j][0] == i:
            strength = min(forward[i][1], backward[j][1]) * min(iou, back[j][1])**.5
            result.append((i, j, float(strength)))
    estimates = [*_uncovered(forward, right, 1), *_uncovered(backward, left, 0)]
    return result, estimates
