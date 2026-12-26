"""Separate what is uncertain from what another look could actually resolve."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from itertools import pairwise

from .observations import in_literal, review_text, shot_after_question

FORMAT = 2

_HEADER = re.compile(r"(?<![无不])需复核[」】* \t]*[：:]?[ \t*]*\n?")
_VISUAL_DOUBT = re.compile(r"看不清|无法辨认|无法辨识|模糊不清")
_DECLINED = re.compile(r"^(?:不需要|不必|无需|无须)(?:再|进一步)?(?:复核|核对|确认|核实|复查)[。.!！\s*]*$")
_NEGATED = re.compile(r"(?:没有|并无|无|未发现|不|不存在|未见|未出现)(?:任何|其他|特别|明显|重要|额外|的|再|进一步|[ \t])*\Z")
_STOP = re.compile(r"\n\s*[#*「【-]*\s*(?:画面|标签)")
_HEADING = re.compile(r"^[#*「【 -]*镜头[一二三四五六七八九十\d]+(?=[（(:：】*\s]|$)")
_QUESTION = re.compile(r"不清|模糊|无法|疑|难以|辨认|不能|不可|不明|不确定|不详|是否|[？?]")
_EMPTY = re.compile(r"^(?:无|否|没有|无须复核|无需|暂无|无疑点|不需要|(?:暂无|无|没有)(?:明显|其他|重要|需|需要|的|可见|模糊|特别|进一步|复核|疑点|细节|内容|问题|不清晰|项目)+)[。.!！\s*]*$")
_TEXT = re.compile(r"文字|字迹|字符|字样|小字|字幕|标语|招牌|标识|标牌|数字|编号|指针|时刻|刻度|写着|写的|辨读|读出|抄录|台词")
_MOTION = re.compile(r"动作|手势|手指|手部|手持|手中|手里|握|接触|碰到|交接|触碰|拿起|递给|放下|抬起|张开|掉落|移动|离开|短暂|瞬间|转身|变化|先后")
_FACE = re.compile(r"表情|神态|目光|视线|眼神|眼睛|眨眼|闭眼|睁眼|眼泪|嘴部|嘴角|口型|嘴型|面部反应")
_HIDDEN = re.compile(r"完全被.{0,10}遮|完全遮|全程被.{0,10}遮|始终被.{0,10}遮|未入[镜画]|画面外|画外|镜头外|画面之外|未出现在|未在画面中|不在画面中")
_SPECULATIVE = re.compile(r"人物身份|真实身份|角色身份|具体身份|心理|动机|内心|因果|是否为同一|关系如何|声音来源")
_VISUAL_FLAGS = {"辨识疑点", "输出未完", "人物称谓仅限本镜头，身份未核实", "有推测，仅保留在模型原文中"}
_NUM = r"[一二三四五六七八九十\d]+"
_SHOT = re.compile(rf"镜头\s*({_NUM})|第\s*({_NUM})\s*个?镜头")
_IMG = re.compile(rf"第?\s*({_NUM})\s*(?:张图|幅图|张图片|帧)|图\s*({_NUM})|第\s*({_NUM})\s*图")
_TIME = re.compile(r"(?<![\d:])(\d+(?:\.\d+)?)\s*(?:秒|s\b)")
_DURATION = re.compile(r"(?:持续|长达|时长|用时|历时|总共|长约|仅有|停留|一共|不到|不足|超过|短短)(?:了|为|有|约|大约|近|仅|[：: \t])*$")
_RANGE = re.compile(rf"{_NUM}(?:\.\d+)?\s*(?:秒|s|图|张|帧)?\s*(?:[-~—–至到]|、(?=\s*{_NUM}))\s*(?:第|图|镜头)?\s*{_NUM}")
TOPICS = {"text": "画面文字", "action": "动作细节", "face": "表情视线",
          "detail": "物件细节", "incomplete": "记录中断", "audio": "原声疑点"}


def _matches(pattern, raw, current):
    return (m for m in pattern.finditer(raw) if not current or not in_literal(raw, m.start()))


def _empty(text, current):
    return not text or _EMPTY.fullmatch(text) or current and _DECLINED.fullmatch(text)


def questions(raw, *, current=False):
    """Read only the doubt section, never the description of the following shot."""
    matches = list(_matches(_HEADER, raw, current))
    for i, header in enumerate(matches):
        if _NEGATED.search(raw[max(0, header.start()-30):header.start()]):
            continue
        end = matches[i + 1].start() if i + 1 < len(matches) else len(raw)
        text = _STOP.split(raw[header.end():end].strip(), maxsplit=1)[0].strip()
        lines = []
        for line in text.split("\n\n")[0].splitlines():
            if lines and shot_after_question(line, current=current):
                break
            if lines and _HEADING.match(line) and not (_HEADING.match(lines[0]) and _QUESTION.search(line)):
                break
            lines.append(line)
        text = "\n".join(lines).strip()
        if not _empty(text, current):
            yield text, header.start()


def _topic(text):
    if _TEXT.search(text):
        return "text"
    if _MOTION.search(text):
        return "action"
    if _FACE.search(text):
        return "face"
    return "detail"


@dataclass(frozen=True)
class Issue:
    topic: str
    text: str
    offset: int

    @property
    def actionable(self):
        return not (_HIDDEN.search(self.text) or
                    self.topic == "detail" and _SPECULATIVE.search(self.text))


def _source(result):
    # A queued follow-up must use the same parser as its first pass, even after an upgrade.
    raw = result.get("raw", "")
    return review_text(raw) if result.get("review_format") == FORMAT else raw


def _visual_issues(raw, *, current):
    found = False
    for text, offset in questions(raw, current=current):
        found = True
        for line in re.split(r"\n|[；;]", text):
            if not _empty(line.strip(), current):
                yield Issue(_topic(line), line.strip(), offset)
    if not found:
        for line in raw.splitlines():
            if any(_matches(_VISUAL_DOUBT, line, current)) and not any(_matches(_HEADER, line, current)):
                yield Issue(_topic(line), line, -1)


def has_doubt(kind, raw):
    """Use the planner's actual visual issues for the queue gate."""
    if kind == "visual":
        return any(_visual_issues(review_text(raw), current=True))
    if kind == "audio":
        raw = review_text(raw)
    return any(questions(raw, current=kind == "audio")) or bool(re.search(r"看不清|听不清|无法辨认", raw))


def audio_questions(result):
    return questions(_source(result), current=result.get("review_format") == FORMAT)


def issues(result):
    if "输出未完" in result.get("flags", ()):
        yield Issue("incomplete", "上一次的回答没有写完", -1)
    yield from _visual_issues(_source(result), current=result.get("review_format") == FORMAT)


def _numbers(pattern, text):
    for match in pattern.finditer(text):
        value = next(part for part in match.groups() if part)
        if value.isdecimal() and len(value) < 4:
            yield int(value)
        elif len(value) == 1 and value in "一二三四五六七八九十":
            yield "一二三四五六七八九十".index(value) + 1


def _locate(issue, raw, edges, times):
    def shot(t):
        return next((i for i, (a, b) in enumerate(pairwise(edges)) if a <= t < b), None)
    if _RANGE.search(issue.text):
        # "图1至图4" may span cuts with no explicit mention of the middle shots.
        return set()
    indices = [i - 1 for i in _numbers(_IMG, issue.text)]
    if indices and all(0 <= i < len(times) for i in indices):
        return {shot(times[i]) for i in indices}
    points = [float(m[1]) + edges[0] for m in _TIME.finditer(issue.text)
              if not _DURATION.search(issue.text[:m.start()])]
    if points and all(edges[0] <= t < edges[-1] for t in points):
        return {shot(t) for t in points}
    shots = [j - 1 for j in _numbers(_SHOT, issue.text)]
    if not shots and issue.offset >= 0:
        # A per-shot question before the next shot heading belongs to its own shot.
        before = list(_numbers(_SHOT, raw[:issue.offset]))
        if before and _SHOT.search(raw, issue.offset + 3):
            shots = [before[-1] - 1]
    if shots and all(0 <= j < len(edges) - 1 for j in shots):
        return set(shots)
    return set()


def plan(result, mode, start, end, times):
    """Always keep first-pass evidence. Only return ranges for an independent second look."""
    candidates = [i for i in issues(result) if i.actionable and (mode == "deep" or i.topic != "detail")]
    if not candidates:
        return None
    edges = [start, *sorted({t for t in result.get("cuts", []) if start < t < end}), end]
    selected = set()
    raw = _source(result)
    for issue in candidates:
        hits = _locate(issue, raw, edges, times)
        if not hits or None in hits:
            selected = set(range(len(edges) - 1))
            break
        selected.update(hits)
    return {"ranges": [[edges[i], edges[i+1]] for i in sorted(selected)],
            "topics": list(dict.fromkeys(i.topic for i in candidates))}


def is_automatic(item):
    reason = item["reason"] or ""
    return bool(item["parent"] and item["layer"] == "visual" and
                (reason.startswith("自动复核 · ") or reason and set(reason.split("、")) <= _VISUAL_FLAGS))


def pending_plan(db, item):
    row = db.execute("SELECT n,body FROM notes WHERE version=? AND start=? AND end=?",
                     (item["parent"], item["lo"], item["hi"])).fetchone()
    if not row:
        return {"ranges": [[item["lo"], item["hi"]]], "topics": ["incomplete"]}
    times = [r[0] for r in db.execute("SELECT at FROM frames WHERE version=? AND n=? ORDER BY at",
                                      (item["parent"], row["n"]))]
    return plan(json.loads(row["body"]), item["mode"], item["lo"], item["hi"], times)
