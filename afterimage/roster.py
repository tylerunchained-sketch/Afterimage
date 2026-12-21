"""Frozen per-episode subtitle hints, independent of confirmed portrait labels."""
from collections import Counter, defaultdict
from itertools import groupby
import json
import re

from . import library as lib, subtitle_names


_HAN = r"[一-鿿㐀-䶿]"
_WORD = re.compile(_HAN + r"{1,5}|[ァ-ヺー]{2,12}|[A-Za-z][A-Za-z'-]+")
_TITLE = re.compile(r"^(" + _HAN + r"{1,4}?)(?:同学|老师|学长|学姐|先生|小姐|队长|医生|君|酱)")
_INTRO = re.compile(r"^(?:我叫|我名叫|我的名字是|你好啊?|再见|谢谢|喂)\s*(" + _HAN + r"{1,4})$")
_JP_NAME = re.compile(r"([一-鿿々ァ-ヺー]{1,10}?)(?:くん|さん|ちゃん|さま|先輩|先生)")
_EN_NAME = re.compile(r"(?:^|[ ,])(?:[Hh]i|[Hh]ey|[Hh]ello|[Tt]hanks|[Mm]y name is|[Ii]'m)[ ,]+([A-Z][a-z'-]+)\b")
_STOP = set("""什么 为什么 怎么 怎么了 怎么样 那个 这个 这样 那样 这里 那里 这个人 那个人
但是 然而 不过 那么 没错 对了 是啊 等等 不知道 对吧 对不起 是吗 是么 不行 没有 没事
谢谢你 因为 其实 真的 真的吗 好吧 好的 好了 可以 当然 抱歉 再见 而且 不要 果然 还有
没关系 然后 不是 不是吧 是的 总之 谢谢 可恶 闭嘴 大家 朋友 今天 明天 昨天 现在 以后
我们 你们 他们 她们 自己 老师 同学 学校 世界 能力 漂流 希望 未来 走吧 加油 你好 等一下
仅此而已 就是 好烫 好球 好啦 不对 奇怪 真厉害 所以 就算如此 看来 确实 看样子 嗯嗯 没办法
放马过来 对啦 多谢 喂 厉害 住手 混账 好想想 注 年 有 也 只 说 叫 是 那 时 我在 各位
就算 如果 听说 只有 只要 或许 反正 话说 不跟 说到底 不管 此时此地 谁叫 谁说 所有 要是
因为 所以 既然 虽然 可是 难道 还有 只因 不是 还是 像是 以为 怎么办 到底 拜托 这次 知道
please thanks thank hello hey hi good yes no okay ok you we he she it they what who why how the i""".split())


def _signals(cn, jp):
    """One vote per interval. Require stronger context than mere word frequency."""
    votes = {}

    def add(word, strength):
        if word and word.casefold() not in _STOP and not re.search(r"[的了着吗么呢啊吧呀我你他她它这那]", word):
            votes[word] = max(votes.get(word, 0), strength)

    for line in cn:
        speaker = re.match(r"^[【\[]?([\w·'-]{1,14})(?:[】\]]|[:：])", line)
        if speaker and not speaker[1].isnumeric():
            add(speaker[1], 3)
        for match in _EN_NAME.finditer(line):
            add(match[1], 3)
        for piece in re.split(r"[\s，,、！!？?。…：:「」]+", line):
            if match := _INTRO.match(piece) or _TITLE.match(piece):
                add(match[1], 3 if match.re is _INTRO else 2)
                continue
            if match := re.match(r"^([小阿老][一-鿿])(?:[你他她在来去说有要和的]|$)", piece):
                add(match[1], 2)
            if match := re.match(r"^([一-鿿]{2,3}?)(?:说过|说了|去了|来了|回来|在哪|你看|同学)", piece):
                add(match[1], 2)
            if not _WORD.fullmatch(piece):
                continue
            if piece.isascii():
                if re.fullmatch(r"[A-Z][a-z'-]+", piece) and (piece != line.split()[0] or piece == line):
                    add(piece, 1)
                continue
            if len(piece) > 1 or any(piece in subtitle_names._WORD.findall(text) for text in jp):
                add(piece, 1)
        for match in re.finditer(r"(?:^|[\s，,])([一-鿿]{2,3})(?=你|同学|先生|小姐)", line):
            add(match[1], 2)
    for text in jp:
        if not cn:
            for word in re.findall(r"[ァ-ヺー]{2,12}", text):
                add(word, 1)
        for name in _JP_NAME.findall(text):
            if not cn or any(name in line for line in cn):
                add(name, 3)
            elif len(name) >= 2:
                # Take only original aligned characters. Never translate a name.
                for line in cn:
                    for i in range(len(line)-len(name)+1):
                        part = line[i:i+len(name)]
                        if _WORD.fullmatch(part) and sum(a == b for a, b in zip(part, name)) == len(name)-1:
                            add(part, 2)
    return votes


def extract(rows):
    hints = defaultdict(list)
    for (_, _, end), group in groupby(rows, lambda r: (r.get("id"), r["start"], r["end"])):
        cn, jp = set(), set()
        for row in group:
            for japanese, text in subtitle_names._lines(row):
                (jp if japanese else cn).add(text)
        for name, weight in _signals(cn, jp).items():
            hints[name].append((end, weight))
    return hints


def _rows(db, version):
    for start, end, text, style in db.execute("""SELECT start,end,brief,json_extract(body,'$.style')
            FROM notes WHERE version=? ORDER BY start,end,n""", (version,)):
        yield {"source": "text", "start": start, "end": end, "text": text, "style": style or ""}


def seed(db, mid, version):
    """Inside the completion transaction. A new analysis never replaces an existing list."""
    if db.execute("""SELECT 1 FROM media m JOIN runs r ON r.media=m.id
            WHERE m.id=? AND r.version=? AND r.layer='subtitles' AND r.complete=1
            AND json_extract(r.provenance,'$.kind')='text' AND json_type(m.info,'$.roster') IS NULL""",
                  (mid, version)).fetchone():
        snapshot = {"version": version, "hints": extract(_rows(db, version))}
        db.execute("UPDATE media SET info=json_set(info,'$.roster',json(?)) WHERE id=?",
                   (lib.pack(snapshot), mid))


def ensure(db, scope):
    """One-time backfill for archives made before candidate lists existed."""
    missing = list(db.execute("""SELECT m.id,j.version FROM media m JOIN jobs j ON j.media=m.id
        JOIN runs r ON r.version=j.version WHERE m.title=? AND m.ep<=? AND j.layer='subtitles'
        AND j.parent IS NULL AND r.complete=1 AND json_extract(r.provenance,'$.kind')='text'
        AND json_type(m.info,'$.roster') IS NULL""", (scope.title, scope.episode)))
    if missing:
        with lib.transaction(db):
            for mid, version in missing:
                seed(db, mid, version)


def overrides(db, scope):
    actions = json.loads(lib.get(db, "roster/" + scope.title, "[]"))
    return {name: include for ep, at, name, include in actions
            if ep < scope.episode or ep == scope.episode and (
                scope.at is None or at is not None and at <= scope.at)}


def edit(db, scope, name, include):
    name = name.strip()
    if not name or "\n" in name or "\r" in name:
        raise ValueError("请填写一个角色名。")
    with lib.transaction(db):
        if not db.execute("SELECT 1 FROM media WHERE title=? AND ep<=?", (scope.title, scope.episode)).fetchone():
            raise ValueError("作品已变化，请重新打开名单。")
        key = "roster/" + scope.title
        actions = json.loads(lib.get(db, key, "[]"))
        actions = [a for a in actions if a[:3] != [scope.episode, scope.at, name]]
        actions.append([scope.episode, scope.at, name, include])
        lib.put(db, key, lib.pack(actions))


def candidates(db, scope):
    """Reuse the last projection until the episode set, viewing boundary or edits change."""
    sources = list(db.execute("""SELECT id,ep,json_extract(info,'$.roster.version') FROM media
            WHERE title=? AND ep<=? AND json_type(info,'$.roster')='object' ORDER BY id""",
                              (scope.title, scope.episode)))
    edits = overrides(db, scope)
    key = "roster_view/" + scope.title
    token = lib.key(scope.episode, scope.at, [tuple(row) for row in sources], edits)
    cached = json.loads(lib.get(db, key, "{}"))
    if token == cached.get("key"):
        return [tuple(row) for row in cached["items"]]
    items = _rank(db, scope, edits)
    if sources or edits:
        lib.put(db, key, lib.pack({"key": token, "items": items}))
    return items


def _rank(db, scope, edits):
    votes = Counter()
    versions = []
    for ep, payload in db.execute("""SELECT ep,json_extract(info,'$.roster') FROM media
            WHERE title=? AND ep<=? AND json_type(info,'$.roster')='object'""", (scope.title, scope.episode)):
        snapshot = json.loads(payload)
        versions.append(snapshot["version"])
        for name, signals in snapshot["hints"].items():
            votes[name] += sum(weight for end, weight in signals
                               if ep < scope.episode or scope.at is None or end <= scope.at)
    names = {name for name, score in votes.items() if score >= 3}
    for name, include in edits.items():
        if include:
            names.add(name)
        else:
            names.discard(name)
    if not names:
        return []
    counts = Counter()
    # Count mentions in the pinned subtitle versions, even in episodes where a
    # name wasn't used as a form of address. Count parallel tracks only once.
    lines = db.execute("""SELECT r.media,n.start,n.end,n.brief,json_extract(n.body,'$.style')
        FROM notes n JOIN runs r USING(version)
        JOIN media m ON m.id=r.media WHERE n.version IN (SELECT value FROM json_each(?))
        AND m.title=? AND m.ep<=? AND (m.ep<? OR ? IS NULL OR n.end<=?)
        ORDER BY r.media,n.start,n.end""", (lib.pack(versions), scope.title, scope.episode,
                                             scope.episode, scope.at, scope.at))
    single = {name for name in names if re.fullmatch(_HAN, name)}
    for _, rows in groupby(lines, lambda r: tuple(r[:3])):
        parts = [(jp, text) for r in rows for jp, text in subtitle_names._lines(
            {"source": "text", "style": r[4] or "", "text": r[3]})]
        text = "\n".join(line for _, line in parts)
        hits = {name for name in names if name in text}
        if hits & single:
            jp_words = {word for jp, line in parts if jp for word in subtitle_names._WORD.findall(line)}
            if jp_words:
                hits -= single - jp_words
        counts.update(hits)
    return sorted(((n, counts[n]) for n in names if counts[n] >= 2 or edits.get(n)),
                  key=lambda item: (-item[1], item[0]))
