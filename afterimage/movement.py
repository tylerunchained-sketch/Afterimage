"""Find shared displacement in saved image regions, without inferring camera motion."""
import re
from pathlib import Path

import numpy as np
from PIL import Image

from . import board, reader
from . import locations

CREDITS = re.compile(r"演职员|职员表|制作人员|名单|片尾.{0,6}字幕|滚动.{0,5}(?:字幕|文字)|(?:字幕|文字).{0,6}滚动|黑底白字")
_W, _H = 128, 80


def _thumbnail(path):
    with Image.open(path, formats=("JPEG",)) as im:
        im.draft("L", (_W, _H))
        a = np.asarray(im.convert("L").resize((_W, _H), Image.Resampling.BILINEAR), dtype=np.float32)
    # Emphasize edges to reduce the effect of slow lighting changes.
    edges = a[1:-1, 2:] + a[1:-1, :-2] + a[2:, 1:-1] + a[:-2, 1:-1] - 4*a[1:-1, 1:-1]
    return a, np.fft.rfft2(edges)


def _shift(first, second, live):
    a, before = first
    b, after = second
    cross = after * before.conjugate()
    peaks = np.fft.irfft2(cross / np.maximum(np.abs(cross), 1.))
    y, x = (int(v) for v in np.unravel_index(peaks.argmax(), peaks.shape))
    if round(float(peaks[y, x]), 3) < .065:
        return
    if y > peaks.shape[0]//2:
        y -= peaks.shape[0]
    if x > peaks.shape[1]//2:
        x -= peaks.shape[1]
    dx, dy = round(x*100/_W, 1), round(y*100/_H, 1)
    if max(abs(dx), abs(dy)) < 3:
        return
    # Verify the proposed offset in separate parts of the common visible area.
    w, h = (_W-abs(x))//4*4, (_H-abs(y))//4*4

    def tiles(image, i, j):
        blocks = image[j:j+h, i:i+w].reshape(4, h//4, 4, w//4).transpose(0, 2, 1, 3).reshape(4, 4, -1)
        blocks = blocks - blocks.mean(-1, keepdims=True)
        return blocks / np.maximum(blocks.std(-1, keepdims=True), 5.)

    i, j = max(0, -x), max(0, -y)
    source = tiles(a, i, j)
    same = (source * tiles(b, i, j)).mean(-1)
    moved = (source * tiles(b, i+x, j+y)).mean(-1)
    hits = (moved > .74) & (moved > same + .18)
    if hits.sum() < 4 or hits.reshape(2, 2, 2, 2).any((1, 3)).sum() < 3:
        return
    horizontal = abs(dx) > abs(dy)
    spans_x = hits[:, 0].any() and hits[:, -1].any()
    spans_y = hits[0].any() and hits[-1].any()
    if not (spans_x or spans_y):
        return
    direction = ("right" if x > 0 else "left") if horizontal else ("down" if y > 0 else "up")
    result = {"direction": direction, "dx_percent": dx, "dy_percent": dy}
    if not live:
        # Central moving cels and titles can dominate. Keep weaker matches available.
        outer = hits.sum() - hits[1:3, 1:3].sum()
        stationary = ((same > .75) & (same > moved + .12)).sum()
        if outer < 5 or stationary > 1 or not (spans_y if horizontal else spans_x):
            result["weak"] = True
    return result


def select(db, scope, candidates, direction, offset, limit, *, start, end, cancel):
    """Return one matching pair per record. Never compare across cuts or missing frames."""
    items, weaker, unreadable = [], [], 0
    stop = None if limit is None else offset + limit
    for item in candidates:
        if cancel and cancel():
            break
        record = reader.visual_record(db, scope, item["ref"])
        root = locations.check(db, locations.token(db, record["id"])) / "frames"
        frames = [f for f in board._frames(record) if start <= f["at"] and (end is None or f["at"] < end)]
        if all(f["cut_hint"] for f in frames[1:]):
            continue
        live = record["origin"].get("visual_type") in ("live", "live_storyboard")
        previous = last = found = None
        for frame in frames:
            path = Path(frame["path"])
            try:
                if not path.resolve().is_relative_to(root):
                    raise ValueError("关键帧不在本资料库图片目录内")
                now = _thumbnail(path)
            except (OSError, Image.DecompressionBombError):
                previous = last = None
                unreadable += 1
                continue
            if previous is not None and not frame["cut_hint"]:
                delta = _shift(last, now, live)
                if delta and (not found or not delta.get("weak")):
                    axis = "horizontal" if delta["direction"] in ("left", "right") else "vertical"
                    if direction in ("any", axis, delta["direction"]):
                        found = {**delta, "pick": [previous["index"], frame["index"]],
                                 "at": [previous["at"], frame["at"]]}
                        if not delta.get("weak"):
                            break
            last, previous = now, frame
        if found:
            item["shift"] = found
            (weaker if found.get("weak") else items).append(item)
            if stop is not None and len(items) > stop:
                break
    items.extend(weaker)
    return {"items": items[offset:stop], "next_offset": stop if stop is not None and len(items) > stop else None,
            "unreadable": unreadable,
            "notice": ("shift 是两张取样中多处内容的估计位移，向右、向下为正，按画幅百分比。"
                       "人物、文字或切换也可能造成位移。weak 为较弱线索，排在后面。"
                       "摘录仅供定位。用 board --pick 核实，不能据此判定运镜。位移筛选会漏掉镜头，也请保留普通检索结果。")}
