"""Derive searchable excerpts without changing what the model actually returned."""
import re

from .library import local_people

_HEADER = re.compile(r"^[#*「【\s-]*(画面文字|画面|标签|需复核|推测|猜测)[」】* \t]*(?:[：:][ \t*]*|$|(?<=[」】]))")
_SHOT = re.compile(r"^(?:[-* ]*镜头[一二三四五六七八九十\d]|[-* \[【]*图\d+|[\[【]?\d+(?:[.:]\d+)*(?:秒|s| *[-–—]))")
_NUMBERED = re.compile(r"^[-* \[【]*图\s*\d+(?:\s*[-—–至~]\s*图?\d+)?[\]】* ]*[｜|]")
_NEXT_SHOT = re.compile(r"^[-*# \[【]*(?:图\s*\d+(?:\s*[-—–至~]\s*图?\d+)?|镜头[一二三四五六七八九十\d]+"
                        r"|第[一二三四五六七八九十\d]+个?镜头)"
                        r"[\]】* ]*[：:｜|]")
_TEXT_QUESTION = re.compile(r"(?:小字|文字|字幕|标牌|招牌|字样)的?(?:内容|原文|写法)[。.]?")
_DOUBT_TITLE = re.compile(
    r"(?m)(?:^|(?<=[。！？]))[ \t#*「【\[-]*"
    r"(?:(?:需要?|待)(?:复核|核对|确认|核实|复查)|建议复核|复核建议)"
    r"(?:[ \t*」】\]]*[：:—–][ \t*]*|[」】\]][ \t*]*|[ \t*]*$)")
_SCREEN_TEXT = re.compile(r"^[#*「【 \t-]*画面文字(?:[」】]|[* \t]*[：:])")
_REFERS_BACK = re.compile(r"同前|同上|与(?:前|上).{0,4}(?:一致|相同)|构图不变")
_GUESS = re.compile(r"可能是|疑似|似乎是|好像是|看起来像|推测|猜测|应该是|或许是|无法确认是否|不确定是否")
UNCERTAIN = "有推测，仅保留在模型原文中"


def in_literal(raw, offset):
    """A sign can itself say '需复核'. Keep quoted words out of the review queue."""
    prefix = raw[raw.rfind("\n", 0, offset) + 1:offset]
    return (bool(_SCREEN_TEXT.match(prefix)) or prefix.count('"') % 2 == 1
            or any(prefix.rfind(left) > prefix.rfind(right) for left, right in ("“”", "‘’", "「」", "『』")))


def review_text(raw):
    """Canonicalise explicit review headings only in a working copy of a new reply."""
    raw = raw.replace("\r\n", "\n")

    def heading(match):
        if in_literal(raw, match.start()):
            return match[0]
        inline = match.start() and raw[match.start() - 1] != "\n"
        return ("\n" if inline else "") + "需复核："

    return _DOUBT_TITLE.sub(heading, raw)


def shot_after_question(line, *, current=False):
    """A doubt can itself start with a frame number. Only a new shot row ends it."""
    if current:
        shot = _NEXT_SHOT.match(line)
        # In a review list, a bare text label still asks what was written.
        # A line that actually supplies the wording starts a new observation.
        if not shot or _TEXT_QUESTION.fullmatch(line[shot.end():].strip()):
            return False
        return not re.search(
            r"[？?]|是否|能否|为何物|是什么|需确认|待核|疑点|不清|模糊|无法|难以|不明|不确定|不详", line)
    return _NUMBERED.match(line) and not re.search(r"[？?]|是否|能否|为何物|是什么|需确认|待核|疑点", line)


def visual_text(raw, *, current=False):
    """Keep legible text verbatim. Tags cannot supply a new object or location."""
    if current:
        raw = review_text(raw)
    sections = []
    mode = "画面"
    guessed = False
    has_question = False
    raw = re.sub(r"</(画面文字|画面|标签|需复核)>", "\n", raw)
    raw = re.sub(r"<(画面文字|画面|标签|需复核)>", r"\n\1：", raw)
    # New headings are already separated above, except when inside screen text.
    inline = r"(?<=[。！？])\s*(标签[：:])" if current else r"(?<=[。！？])\s*(标签[：:]|需复核[：:])"
    raw = re.sub(inline, r"\n\1", raw)
    for line in raw.splitlines():
        line = line.strip()
        if heading := _HEADER.match(line):
            mode, line = heading[1], line[heading.end():].strip()
            has_question = False
            if mode != "标签":
                sections.append((mode, []))
        elif (mode in ("标签", "画面文字") and _SHOT.match(line)
              or mode == "需复核" and (not current or has_question)
              and shot_after_question(line, current=current)):
            mode = "画面"
            sections.append((mode, []))
        if mode == "需复核" and line:
            has_question = True
        if not line or mode in ("标签", "需复核"):
            continue
        if mode in ("猜测", "推测"):
            guessed = True
            continue
        if mode == "画面":
            kept = []
            for part in re.split(r"(?<=[。！？])", line):
                if match := _GUESS.search(part):
                    guessed = True
                    stop = max(part.rfind(mark, 0, match.start()) for mark in "，,；;")
                    if stop > 0:
                        kept.append(part[:stop] + "。")
                else:
                    kept.append(part)
            line = "".join(kept).strip()
        if line:
            if not sections:
                sections.append((mode, []))
            sections[-1][1].append(line)
    blocks = []
    for title, lines in sections:
        if not lines:
            continue
        body = "\n".join(lines)
        block = "画面文字：" + body if title == "画面文字" else local_people(body)
        if not blocks or block != blocks[-1]:
            blocks.append(block)
    return "\n".join(blocks) or "没有可直接摘录的画面描述，请核对关键帧", guessed


def brief(text):
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= 120 else text[:119] + "…"


def bookends(text):
    """Fit two separate quotations in a normal preview. Never complete a missing action."""
    lines = [" ".join(s.split()) for s in text.splitlines() if s.strip()]
    flat = " ".join(lines)
    if len(flat) <= 120:
        return flat
    sep = "…〔中略〕"
    shots = [i for i, s in enumerate(lines) if _SHOT.match(s.lstrip("* "))]
    if len(shots) >= 2:
        # “Same as above” can refer to a new subject after a cut. Keep its nearest
        # descriptive row separate from the opening, even after several repetitions.
        anchor = shots[-1]
        for i in reversed(shots):
            anchor = i
            if not _REFERS_BACK.search(lines[i][:18]):
                break
        if anchor == shots[0]:
            anchor = shots[-1]
        head = " ".join(lines[:anchor])
        tail = " ".join(lines[anchor:])
        if anchor != shots[-1] and len(tail) > 74:
            final = " ".join(lines[shots[-1]:])
            room = 74 - len(sep) - min(38, len(final))
            prior = " ".join(lines[anchor:shots[-1]])
            if len(prior) > room:
                tail = lines[anchor][:room].rstrip() + sep + final
        if len(tail) > 74:
            tail = tail[:73] + "…"
    else:
        # With unnumbered prose don't begin the suffix in the middle of a claim.
        boundary = re.search(r"(?<=[。；！？]) *(?=.{12,74}$)", flat)
        if not boundary or "画面文字" in flat[:boundary.start()]:
            return brief(text)
        head, tail = flat[:boundary.start()], flat[boundary.end():]
    room = 120 - len(sep) - len(tail)
    if len(head) <= room:
        return brief(text)
    return head[:room].rstrip() + sep + tail
