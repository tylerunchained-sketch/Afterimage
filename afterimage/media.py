"""Probe media and preserve subtitle source ranges on the playback clock."""
import html
import json
import re
import subprocess as sp
from pathlib import Path

from .library import ASR, SKIP, seconds

HIDDEN = getattr(sp, "CREATE_NO_WINDOW", 0)
VIDEO = {".mkv", ".mp4", ".m4v", ".mov", ".avi", ".ts", ".m2ts", ".webm", ".wmv", ".mpg", ".mpeg", ".flv", ".ogv"}
TEXT = {".ass", ".ssa", ".vtt", ".srt"}


def command(argv, timeout=120):
    p = sp.run(argv, stdout=sp.PIPE, stderr=sp.PIPE, creationflags=HIDDEN, timeout=timeout)
    if p.returncode:
        raise RuntimeError(p.stderr.decode("utf8", "replace")[-600:] or f"{argv[0]} 失败 {p.returncode}")
    return p.stdout


def ffmpeg(*args, timeout=120):
    return command(["ffmpeg", "-nostdin", "-loglevel", "error", "-xerror", *map(str, args)], timeout)


def inspect(path):
    p = Path(path).resolve(strict=True)
    data = json.loads(command(["ffprobe", "-v", "error", "-show_entries",
        "format=start_time,duration:stream=index,codec_type,codec_name,duration,width,height:stream_tags=language,title:stream_disposition=default,attached_pic",
        "-of", "json", str(p)], 40))
    info = {"audio": {}, "subtitles": {}, "images": [], "track": None, "subs": []}
    fmt = data.get("format", {})
    info["duration"] = float(fmt.get("duration", 0))
    info["start"] = float(fmt.get("start_time", 0))
    for stream in data["streams"]:
        typ = stream["codec_type"]
        idx = str(stream["index"])
        disp = stream.get("disposition", {})
        tags = stream.get("tags", {})
        codec = stream.get("codec_name", "?")
        label = " · ".join(filter(None, [f"#{idx}", tags.get("language"), tags.get("title"), codec]))
        if typ == "video" and not disp.get("attached_pic") and "video" not in info:
            info["video"] = int(idx)
            info["size"] = f'{stream["width"]} × {stream["height"]}'
            info["duration"] = info["duration"] or float(stream.get("duration", 0))
        if typ == "audio":
            info["audio"][idx] = label
            if info["track"] is None or disp.get("default"):
                info["track"] = idx
        if typ == "subtitle":
            if codec in ("hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub"):
                info["images"].append(label)
            else:
                info["subtitles"]["#" + idx] = label
    if "video" not in info or info["duration"] <= 0:
        raise ValueError("找不到可读视频或时长")
    for other in sorted(p.parent.iterdir()):
        if (other.suffix.lower() in TEXT and other.is_file()
                and re.match(re.escape(p.stem) + r"(?:[. _\-\[]|$)", other.stem, re.I)):
            info["subtitles"][str(other.resolve())] = other.name
    info["subs"] = list(info["subtitles"])
    return info


def identify(path):
    p = Path(path)
    clean = re.sub(r"^\[(?!\d+\])[^]]+\]\s*", "", p.stem)
    if clean.startswith("[") and not re.match(r"\[\d+\]", clean):
        clean = re.sub(r"^\[([^\]]+)\]", r"\1 ", clean)
    episode = re.search(r"(?i)(?:S(\d+)[ ._-]*E|(?<![a-z])EP?\.?\s*|第\s*|[\[(]| - )(\d{1,4})(?=[\])集话話._\s-]|$)", clean)
    if not episode:
        episode = re.search(r"()(?<!\d)(\d{1,3})(?=$|[ ._-]*[\[(])", clean)
    ep = 1
    if episode and int(episode[2]) < 1900 and int(episode[2]) not in (480, 720, 1080):
        ep = int(episode[2])
        clean = clean[:episode.start()].strip(" -_.") or p.parent.name
        if episode[1]:
            clean += f" S{int(episode[1]):02d}"
    clean = re.split(r"(?i)[. _-]+(?:(?:19|20)\d\d[. _-]+)?(?:BluRay|BDRip|WEB-?DL|[0-9]{3,4}p)\b|(?=\[(?:\d{3,4}p|BD|x26[45]|HEVC|FLAC))", clean)[0]
    return re.sub(r"[._]+", " ", clean.strip()).strip() or p.stem, ep


def videos(paths):
    seen = set()
    for name in paths:
        p = Path(name).resolve()
        if p.is_dir():
            files = sorted((f for f in p.rglob("*") if f.suffix.lower() in VIDEO and f.is_file()),
                           key=lambda f: (*identify(f), str(f)))
        else:
            files = [] if p.suffix.lower() in TEXT else [p]
        for f in files:
            if f not in seen:
                seen.add(f)
                yield f


def sources(values, info):
    """A missing track needs a decision, never an implicit transcription."""
    if values is None:
        return info["subs"]
    if values == ["missing"]:
        return SKIP
    if values == ["asr"]:
        return ASR
    if any(v in ("missing", "asr") for v in values):
        raise ValueError("请在提供字幕、标为缺失和听写中选择一项")
    return [v if v.startswith("#") else str(Path(v).resolve()) for v in values]


def decode_text(raw):
    for enc in (["utf-16"] if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else []) + ["utf-8-sig", "gb18030", "cp932", "cp1252"]:
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    raise ValueError("字幕编码无法识别，请另存为 UTF-8")


def clean_ass(raw):
    # ASS vector drawing commands aren't OCR text. Preserve any following spoken line.
    drawing = False
    parts = []
    for part in re.split(r"(\{[^}]*\})", raw):
        if part.startswith("{"):
            for value in re.findall(r"\\p(\d+)", part):
                drawing = int(value) > 0
        elif not drawing:
            parts.append(part)
    return "".join(parts).replace(r"\N", "\n").replace(r"\n", "\n").replace(r"\h", " ").strip()


def clean_text(raw):
    return html.unescape(re.sub(r"<[^>]+>", "", raw)).strip()


def parse_subs(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if re.search(r"(?im)^Dialogue:", text):
        for line in text.splitlines():
            if not line.lower().startswith("dialogue:"):
                continue
            fields = line.split(",", 9)
            if len(fields) != 10:
                raise ValueError("ASS 字幕行不完整")
            _, start, end, style, *_, raw = fields
            value = clean_ass(raw)
            if value:
                yield seconds(start), seconds(end), value, style, raw
    else:
        for block in re.split(r"\n[ \t]*\n", text.strip()):
            match = re.search(r"(?m)^[ \t]*([\d:.,]+)\s*-->\s*([\d:.,]+)[^\n]*\n(.+)", block, re.S)
            if match:
                raw = match[3].strip()
                yield seconds(match[1]), seconds(match[2]), clean_text(raw), "", raw
            elif "-->" in block:
                raise ValueError("字幕时间格式不完整，请核对原文")


def embedded(path, index, check):
    # Retain packet timestamps. Converting a millisecond track to ASS would round to centiseconds.
    import av
    with av.open(path) as movie:
        stream = movie.streams[index]
        base = (movie.start_time or 0) / 1e6
        if stream.name not in ("ass", "ssa", "subrip", "srt", "mov_text", "webvtt", "text"):
            raw = ffmpeg("-i", path, "-map", f"0:{index}", "-f", "srt", "pipe:1", timeout=300)
            yield from parse_subs(decode_text(raw))
            return
        for packet in movie.demux(stream):
            check()
            if packet.pts is None or not packet.size:
                continue
            data = bytes(packet)
            style = ""
            if stream.name == "mov_text":
                data = data[2:2 + int.from_bytes(data[:2], "big")]
            raw = decode_text(data)
            if stream.name in ("ass", "ssa"):
                fields = raw.split(",", 8)
                if len(fields) != 9:
                    raise ValueError("内嵌 ASS 字幕格式不完整")
                raw, style = fields[-1], fields[2]
                value = clean_ass(raw)
            else:
                value = clean_text(raw)
            if value:
                start = float(packet.pts * packet.time_base) - base
                end = start + float(packet.duration * packet.time_base)
                yield round(start, 6), round(end, 6), value, style, raw


def read_subs(path, source, check=lambda: None):
    if source.startswith("#"):
        lines = list(embedded(path, int(source[1:]), check))
    else:
        lines = list(parse_subs(decode_text(Path(source).read_bytes())))
    lines = [line for line in lines if line[2].strip() and line[1] > line[0]]
    if not lines:
        raise ValueError(f"未读到文本字幕 {source}，可另选字幕或明确启用听写")
    return sorted(lines, key=lambda line: line[:2])
