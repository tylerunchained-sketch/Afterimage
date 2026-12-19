"""Probe media and preserve subtitle source ranges on the playback clock."""
import html
import json
import re
import subprocess as sp
from pathlib import Path

from .library import seconds

HIDDEN = getattr(sp, "CREATE_NO_WINDOW", 0)
VIDEO = {".mkv", ".mp4", ".m4v", ".mov", ".avi", ".ts", ".m2ts", ".webm", ".wmv", ".mpg", ".mpeg", ".flv", ".ogv"}
TEXT = {".ass", ".ssa", ".vtt", ".srt"}
ASR = ["@asr"]


def command(argv, timeout=120):
    p = sp.run(argv, stdout=sp.PIPE, stderr=sp.PIPE, creationflags=HIDDEN, timeout=timeout)
    if p.returncode:
        raise RuntimeError(p.stderr.decode("utf8", "replace")[-600:] or f"{argv[0]} 失败 {p.returncode}")
    return p.stdout


def ffmpeg(*args, timeout=120):
    return command(["ffmpeg", "-nostdin", "-loglevel", "error", "-xerror", *map(str, args)], timeout)


def inspect(path):
    p = Path(path)
    data = json.loads(command(["ffprobe", "-v", "error", "-show_entries",
        "format=start_time,duration:stream=index,codec_type,codec_name,duration,width,height:stream_tags=language,title:stream_disposition=default,attached_pic",
        "-of", "json", str(p)], 40))
    info = {"audio": {}, "subtitles": {}, "images": [], "track": None, "subs": []}
    fmt = data.get("format", {})
    info["duration"] = float(fmt.get("duration", 0))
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
    if "video" not in info or not info["duration"]:
        raise ValueError("找不到可读视频或时长")
    for other in sorted(p.parent.iterdir()):
        if other.suffix.lower() in TEXT and re.match(re.escape(p.stem) + r"(?:[. _\-\[]|$)", other.stem, re.I):
            info["subtitles"][str(other.resolve())] = other.name
    info["subs"] = list(info["subtitles"])
    return info


def identify(path):
    p = Path(path)
    clean = re.sub(r"^(?:\[[^]]+\]\s*)+(?=\D)", "", p.stem)
    episode = re.search(r"(?i)(?:S(\d+)[ ._-]*E|EP?\.?\s*|第\s*|[\[(])(\d{1,4})(?=[\])集话話._\s-]|$)", clean)
    if not episode:
        episode = re.search(r"()(?<!\d)(\d{1,3})$", clean)
    ep = 1
    if episode and int(episode[2]) < 1900 and int(episode[2]) not in (480, 720, 1080):
        ep = int(episode[2])
        clean = clean[:episode.start()].strip(" -_.") or p.parent.name
        if episode[1]:
            clean += f" S{int(episode[1]):02d}"
    return clean.strip() or p.stem, ep


def videos(paths):
    for name in paths:
        p = Path(name).resolve()
        if p.is_dir():
            yield from sorted((f for f in p.rglob("*") if f.suffix.lower() in VIDEO and f.is_file()),
                              key=lambda f: (*identify(f), str(f)))
        elif p.suffix.lower() not in TEXT:
            yield p


def decode_text(raw):
    for enc in (["utf-16"] if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else []) + ["utf-8-sig", "gb18030", "cp932", "cp1252"]:
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    raise ValueError("字幕编码无法识别，请另存为 UTF-8")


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
            if re.search(r"\\p[1-9]", raw):
                continue
            value = re.sub(r"\{[^}]*\}", "", raw).replace(r"\N", "\n").replace(r"\n", "\n").replace(r"\h", " ").strip()
            if value:
                yield seconds(start), seconds(end), value, style, raw
    else:
        for block in re.split(r"\n[ \t]*\n", text.strip()):
            match = re.search(r"(?m)^([\d:.,]+)\s*-->\s*([\d:.,]+)[^\n]*\n(.+)", block, re.S)
            if match:
                raw = match[3].strip()
                yield seconds(match[1]), seconds(match[2]), html.unescape(re.sub(r"<[^>]+>", "", raw)), "", raw


def read_subs(path, source):
    if source.startswith("#"):
        raw = ffmpeg("-i", path, "-map", "0:" + source[1:], "-f", "ass", "pipe:1", timeout=300)
    else:
        raw = Path(source).read_bytes()
    lines = list(parse_subs(decode_text(raw)))
    if not lines:
        raise ValueError(f"未读到文本字幕 {source}，可另选字幕或明确启用听写")
    return lines
