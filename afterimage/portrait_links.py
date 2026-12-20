"""Cache motion between adjacent samples in a single visual record, without any identities."""
from __future__ import annotations

import hashlib
import json
import math

import numpy as np

from . import library as lib, portrait_index as index


def profile(kind):
    return "motion-2-" + index.PROFILES[kind][0]


def adjacent(left, right):
    if (not left or left["ref"] != right["ref"]
            or not 0 < right["at"] - left["at"] <= 2):
        return False
    try:
        cuts = json.loads(right["cuts"] or "[]")
        return isinstance(cuts, list) and not any(
            type(t) not in (float, int) or not math.isfinite(t) or left["at"] < t <= right["at"] for t in cuts)
    except (ValueError, TypeError, OverflowError):
        return False


def _key(left, right, a, b):
    # A changed file, new intervening sample or re-ordered set of boxes invalidates this pair.
    return lib.key(left["at"], left["file"], right["at"], right["file"],
                   hashlib.sha256(a[:, :4].tobytes()).hexdigest(),
                   hashlib.sha256(b[:, :4].tobytes()).hexdigest())


def unpack(blob, left, right, a, b):
    """Return None for a stale or damaged pair. Never trust cached offsets into another frame."""
    if not blob or not adjacent(left, right):
        return None
    try:
        payload = json.loads(blob)
        if not isinstance(payload, list):
            return None
        key, evidence = payload
        if key != _key(left, right, a, b):
            return None
        if evidence is None:
            # A veto is a completed check. Do not join its endpoints by clothing.
            return ()
        if not isinstance(evidence, list):
            return None
        pairs, estimates = evidence
        if not isinstance(pairs, list) or not isinstance(estimates, list):
            return None
        seen_a, seen_b = set(), set()
        for i, j, strength in pairs:
            if not (type(i) is type(j) is int and type(strength) in (int, float)
                    and 0 <= i < len(a) and 0 <= j < len(b)
                    and i not in seen_a and j not in seen_b and 0 < strength <= 1):
                return None
            seen_a.add(i)
            seen_b.add(j)
        for dest, i, box, strength in estimates:
            x, y, r, d = box
            if not (type(dest) is type(i) is int and dest in (0, 1) and isinstance(box, list)
                    and all(type(t) in (int, float) for t in (*box, strength))
                    and 0 <= i < (len(a) if dest else len(b))
                    and i not in (seen_a if dest else seen_b)
                    and 0 <= x < r <= 1 and 0 <= y < d <= 1 and 0 < strength <= 1):
                return None
            (seen_a if dest else seen_b).add(i)
        return pairs, estimates
    except (TypeError, ValueError, RecursionError):
        return None


def build(db, scope, kind, **filters):
    from . import portrait_motion
    code, dim = index.PROFILES[kind]
    ready = index.available(db)
    name = profile(kind)
    cv = previous = a = last_image = None
    batch = []
    indexed = reused = missing = 0

    def flush():
        if batch:
            with lib.transaction(db):
                index.save_batch(db, scope, name, batch)
            batch.clear()

    def decode(row):
        return cv.imdecode(np.frombuffer(index.image_bytes(db, row), np.uint8), cv.IMREAD_COLOR)

    for row in index.frames(db, scope, cuts=True, **filters):
        blob = index.cached(db, row, code) if ready else None
        if blob is None:
            previous = last_image = None
            missing += 1
            continue
        try:
            b = index.unpack(blob, dim)
        except (TypeError, ValueError):
            previous = last_image = None
            missing += 1
            continue
        current = None
        if adjacent(previous, row):
            saved = index.cached(db, row, name)
            if unpack(saved, previous, row, a, b) is not None:
                reused += 1
            else:
                if cv is None:
                    try:
                        import cv2 as cv
                    except ImportError as exc:
                        raise ValueError("建立运动线索需要装有 OpenCV 的角色索引环境") from exc
                    cv.setNumThreads(3)
                try:
                    current = decode(row)
                    if last_image is None:
                        last_image = decode(previous)
                except (OSError, ValueError):
                    last_image = None
                if last_image is None or current is None:
                    missing += 1
                else:
                    evidence = portrait_motion.evidence(
                        cv, last_image, current, a[:, :4], b[:, :4], row["at"] - previous["at"])
                    batch.append((row, lib.pack([_key(previous, row, a, b), evidence]).encode()))
                    indexed += 1
                    if len(batch) >= 24:
                        flush()
        previous, a, last_image = row, b, current
    flush()
    return dict(indexed=indexed, reused=reused, unreadable=missing, complete=not missing)
