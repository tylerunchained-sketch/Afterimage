"""Find possible spellings in visible, time-aligned subtitles. No translation or identity links."""
from collections import Counter
from itertools import groupby
import re
import unicodedata

_HAN = r"[一-鿿㐀-䶿々]"
_KANA = re.compile("[ぁ-ゖァ-ヺ]")
_WORD = re.compile(_HAN + r"+|[ァ-ヺー]+")
_ADDRESS = re.compile(r"(?:^|[\s「『、])([ぁ-ゖ]{2,}?)(?=くん|さん|ちゃん|さま)")
_SUFFIXES = ("くん", "さん", "ちゃん", "さま", "君", "様")
_JP = re.compile(r"(?:^|[^a-z])(?:jp|jpn|ja)(?:$|[^a-z])|日文|日语", re.I)
_CN = re.compile(r"(?:^|[^a-z])(?:cn|zh|chs|cht|sc|tc)(?:$|[^a-z])|中文|简体|繁体", re.I)
_OTHER = re.compile(r"sign|staff|credit|lyric|^(?:op|ed)(?:cn|jp)?\b|特效|歌词", re.I)


def _lines(row):
    style = row.get("style", "")
    if row.get("source") != "text" or _OTHER.search(style) or row.get("gap"):
        return
    lines = [s.strip() for s in row["text"].splitlines() if s.strip()]
    # An ASS style can apply to both lines of a bilingual event.
    mixed = any(_KANA.search(s) for s in lines) and any(not _KANA.search(s) for s in lines)
    tagged = not mixed and (_JP.search(style) or _CN.search(style))
    for line in lines:
        japanese = bool(_JP.search(style)) if tagged else bool(_KANA.search(line))
        yield japanese, line


def can_align(cue):
    return bool(re.fullmatch(_HAN + "+", cue))


def _intervals(rows):
    for _, group in groupby(rows, lambda r: (r["id"], r["start"], r["end"])):
        cn, jp = {}, {}
        for row in group:
            for is_jp, line in _lines(row):
                (jp if is_jp else cn)[line] = row
        yield cn, jp


def _fold(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    return "".join(chr(ord(c) - 96) if "ァ" <= c <= "ヶ" else c for c in text)


def cast_hints(rows, cue, names):
    """Compare two supplied spellings in either direction, never assign an identity."""
    key = _fold(cue.strip())
    labels = {name: _fold(name) for name in names}
    same = [name for name, spelling in labels.items() if spelling == key]
    if same:
        return [dict(name=name, reason="normalized") for name in same]
    if len(key) < 2 or not labels:
        return []
    pairs = {}
    for cn, jp in _intervals(rows):
        if len(cn) != 1 or len(jp) != 1:
            continue
        left, right = next(iter(cn)), next(iter(jp))
        a, b = _fold(left), _fold(right)
        if (key in a) == (key in b):
            continue
        source, target = (a, b) if key in a else (b, a)
        row = cn[left]
        pairs[source, target] = dict(episode=row["episode"], start=row["start"], end=row["end"],
                                     cn=left, jp=right, refs=[row["ref"], jp[right]["ref"]])
    ranked = []
    for name, spelling in labels.items():
        hits = [(s, t) for s, t in pairs if spelling not in s and
                (spelling in t if len(spelling) > 1 else spelling == t)]
        if len(hits) * 2 <= len(pairs) or len({s for s, _ in hits}) < 2 or len({t for _, t in hits}) < 2:
            continue
        ranked.append(dict(name=name, reason="parallel_subtitles", pairs=len(hits), example=pairs[hits[0]]))
    ranked.sort(key=lambda r: -r["pairs"])
    if len(ranked) > 1 and ranked[0]["pairs"] == ranked[1]["pairs"]:
        return []
    return ranked[:1]


def aligned_name(rows, cue):
    """Use one unambiguous pair per source interval. Keep the original text and refs for inspection."""
    pairs = {}
    japanese = []
    for cn, jp in _intervals(rows):
        japanese.extend(jp)
        if len(cn) != 1 or len(jp) != 1:
            continue
        source, target = next(iter(cn)), next(iter(jp))
        if cue not in source:
            continue
        row = cn[source]
        pairs[source, target] = {"episode": row["episode"], "start": row["start"], "end": row["end"],
                                 "source": source, "target": target, "refs": [row["ref"], jp[target]["ref"]]}
    if not pairs:
        return None

    # Count a word only once per distinct pair. A name may adjoin a kanji verb
    # in some lines, so check the original lines again after finding candidates.
    counts = Counter(word for _, target in pairs
                     for word in set(_WORD.findall(target) + _ADDRESS.findall(target)))
    choices = []
    for word, count in counts.items():
        if cue in word or word in cue or len(word) < 2:
            continue
        shared = not set(cue).isdisjoint(word)
        if count < 2 and not shared:
            continue
        support = [pair for pair in pairs.values() if word in pair["target"] and cue not in pair["target"]]
        if len(support) < 2 or len(support) * 2 <= len(pairs):
            continue
        if len({p["target"] for p in support}) < 2:
            continue
        # Avoid frequent words which also occur throughout unrelated dialogue.
        if sum(word in line for line in japanese) > 3 * len(support):
            continue
        choices.append((len(support), word, support))
    if not choices:
        return None
    choices.sort(reverse=True)
    count, word, support = choices[0]
    if len(choices) > 1 and count == choices[1][0]:
        return None
    if set(cue).isdisjoint(word) and not _KANA.search(word) and not any(
            word + suffix in p["target"] for suffix in _SUFFIXES for p in support):
        return None
    return {"cue": cue, "term": word, "pairs": count, "example": support[0]}
