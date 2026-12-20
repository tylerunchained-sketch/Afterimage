"""Small, time-labelled contact sheets from existing evidence, with no inference or original required."""
from __future__ import annotations

from io import BytesIO
from math import ceil
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from . import library as lib, reader


def _frames(record):
    cuts = record["evidence"].get("cuts", ())
    last = record["start"]
    for i, frame in enumerate(record["frames"], 1):
        at = frame["at"]
        if record["start"] <= at < record["end"]:
            yield {**frame, "index": i, "ref": record["ref"], "cut_hint": any(last < t <= at for t in cuts)}
            last = at


def _sequence(db, scope, ref, at, neighbors, pick):
    item = reader.visual_record(db, scope, ref)
    frames = list(_frames(item))
    if not frames:
        raise ValueError("这条记录没有可用关键帧")
    if pick:
        # Numbers always refer to the saved inputs, never to a model's claimed frame count.
        ids = {str(f["index"]) for f in frames}
        wanted = {str(frames[-1]["index"]) if n == "last" else str(n) for n in pick}
        if not wanted <= ids:
            raise ValueError("记录中没有该图号。请从 1 开始，最后一张可用 last。")
        frames = [f for f in frames if str(f["index"]) in wanted]
    if at is not None:
        if not item["start"] <= at < item["end"]:
            raise ValueError("对照时间须在本条画面记录内")
        index = min(range(len(frames)), key=lambda i: abs(frames[i]["at"] - at))
        frames[index]["nearest"] = True
    if neighbors:
        version, number = reader._ref(ref)
        for n in (number - 1, number + 1):
            if n < 0:
                continue
            rows = reader.query(db, scope, ref=f"{version}/{n}")["items"]
            if not rows:
                continue
            adjacent = rows[0]
            before = n < number
            a, b = (adjacent, item) if before else (item, adjacent)
            # Focused reviews may skip a stretch of film even between consecutive record numbers.
            if abs(a["end"] - b["start"]) > .0001:
                continue
            nearby = list(_frames(adjacent))
            if nearby:
                frame = nearby[-1 if before else 0]
                frame["context"] = "before" if before else "after"
                frames.insert(0 if before else len(frames), frame)
    if at is not None:
        i = next(i for i, f in enumerate(frames) if f.get("nearest"))
        frames = frames[max(0, i-1):i+2]
    return {"ref": ref, "episode": item["episode"], "frames": frames,
            "superseded": bool(item.get("superseded"))}


def build(db, scope, refs, *, at=None, neighbors=False, interactive=False, pick=()):
    """Each candidate starts a new row. Frame numbers refer to the saved input order."""
    if at is not None and pick:
        raise ValueError("请按图号或按原片时间选择其一")
    if not refs or at is not None and len(refs) != 1:
        raise ValueError("请选择画面记录。指定时刻时只能选择一条记录。")
    groups = [_sequence(db, scope, ref, at, neighbors, pick) for ref in refs]
    count = max(len(g["frames"]) for g in groups)
    single = len(groups) == 1
    cols = min(count, (3 if count <= 6 else 4) if single else 6)
    rows = sum(ceil(len(g["frames"]) / cols) for g in groups)
    w = 384 if single else 256
    h, gap, bar = w * 9 // 16, 4, 27
    if rows * (h + bar + gap) + gap > 65500:
        raise ValueError("超过 JPEG 单图高度，请把记录分成几组导出")
    sheet = Image.new("RGB", ((w+gap)*cols + gap, (h+bar+gap)*rows + gap), "#101921")
    draw = ImageDraw.Draw(sheet)
    compact = interactive and not single
    font = ImageFont.load_default(size=20 if compact else (15 if single else 14))
    root = lib.home_of(db) / "frames"
    line = 0
    for no, group in enumerate(groups, 1):
        for i, f in enumerate(group["frames"]):
            y, x = divmod(i, cols)
            x, y = gap+x*(w+gap), gap+(line+y)*(h+bar+gap)
            if interactive:
                f["bounds"] = (x, y, x+w, y+h+bar)
            path = Path(f.pop("path"))
            try:
                if not path.resolve().is_relative_to(root):
                    raise ValueError("关键帧不在本资料库图片目录内")
                with Image.open(path, formats=("JPEG",)) as image:
                    image.thumbnail((w, h), Image.Resampling.LANCZOS)
                    sheet.paste(image, (x + (w-image.width)//2, y + (h-image.height)//2))
            except OSError:
                f["missing"] = True
                draw.text((x+12, y+h//2), "Image unavailable", font=font, fill="#ffd69f")
            tag = {"before": "PRE", "after": "NEXT"}.get(f.get("context"), f'#{f["index"]:02}')
            color = "#2a3848" if "context" in f else ("#14554e" if no % 2 else "#344e75")
            draw.rectangle((x, y+h, x+w-1, y+h+bar-1), fill=color)
            time = lib.stamp(f["at"]).removeprefix("00:")
            label = f'{no:02}    {time}    {tag}' if compact else f'{no:02}   E{group["episode"]:02}   {time}   {tag}'
            draw.text((x+8, y+h+bar//2), label, font=font, fill="#f3faf9", anchor="lm")
            if f["cut_hint"]:
                draw.rectangle((x, y+h, x+3, y+h+bar-1), fill="#ffc571")
            if f.get("nearest"):
                draw.rectangle((x-2, y-2, x+w+1, y+h+bar+1), outline="#82efcf", width=2)
        line += ceil(len(group["frames"]) / cols)
    out = BytesIO()
    sheet.save(out, format="JPEG", quality=90, subsampling=0)
    notice = "按记录分行，图号对应保存顺序。黄线只表示可能发生切换。取样间隔不等，请按原片时间核对。"
    if pick:
        notice += "已按图号选取，格子之间可能省略其他取样。"
    return out.getvalue(), {"type": "image/jpeg", "groups": groups, "notice": notice}
