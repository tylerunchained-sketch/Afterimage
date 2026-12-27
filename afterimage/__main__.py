"""The desktop and local agents share one library and worker. JSON on stdout, errors on stderr."""
from __future__ import annotations

import argparse
import base64
import json
from contextlib import closing
from pathlib import Path
import shutil
import sys

from . import __version__, annotations as user, attention, library as lib, media, models, reader, visual_prompts, worker

READ = ("works", "coverage", "versions", "query", "get", "context", "compare", "shots", "board",
        "frame", "sequence", "listen", "checks", "cast", "portraits")
CONTROLS = ("start", "resume", "pause", "release", "stop", "quit")


def parser():
    root = argparse.ArgumentParser(prog="afterimage", description="Afterimage · 本地影视观察资料库")
    root.add_argument("--version", action="version", version=__version__)
    root.add_argument("--home", type=Path, default=lib.HOME, help="独立资料库和模型设置目录")
    commands = root.add_subparsers(dest="command", metavar="命令")

    def cmd(name, help, *, mid=False, scope=False):
        p = commands.add_parser(name, help=help, description=help)
        if mid:
            p.add_argument("id", type=int, help="资料库条目编号")
        if scope:
            p.add_argument("--title", required=True, help="作品名，与 works 返回值一致")
            p.add_argument("--through", required=True, help="已看完集数、集数@时:分:秒，整部看完填 看完 或 end")
        return p

    cmd("gui", "打开桌面面板")
    p = cmd("skill", "读取随附的 Agent Skill，无需打开资料库")
    p.add_argument("--info", action="store_true", help="只查看名称和正文版本")
    p.add_argument("--known", help="已读的正文版本，相同时不重复返回正文")
    cmd("doctor", "检查本地环境和模型设置，不加载模型")
    p = cmd("models", "校验配置。传入 --apply 后保存为本资料库设置")
    p.add_argument("file", type=Path, nargs="?")
    p.add_argument("--apply", action="store_true")
    p = cmd("probe", "用原片小段试跑指定模型，不写入资料库")
    p.add_argument("path")
    p.add_argument("--kind", choices=("visual", "audio", "asr"), required=True)
    p.add_argument("--mode", choices=lib.MODES, default="standard")
    p.add_argument("--type", dest="visual_type", choices=lib.VISUAL_TYPES, default="general")
    p.add_argument("--track")
    p.add_argument("--from", dest="start", type=lib.seconds, default=0.)
    p.add_argument("--to", dest="end", type=lib.seconds, required=True)
    p.add_argument("--measure-gpu", action="store_true", help="显式采样整机显存占用")
    cmd("inspect", "识别文件、文件夹、轨道和集数").add_argument("paths", nargs="+")
    for name, help in (("add", "导入文件或文件夹，不自动启动模型"), ("edit", "修改条目和选轨")):
        p = cmd(name, help, mid=name == "edit")
        if name == "add":
            p.add_argument("paths", nargs="+")
            p.add_argument("--save-to", type=Path, help="新作品保存根目录。成功导入后记作默认，已有条目不迁移")
        p.add_argument("--title")
        p.add_argument("--ep", type=int, help="文件夹按此起始集数依次编号")
        p.add_argument("--mode", choices=lib.MODES)
        p.add_argument("--type", dest="visual_type", choices=lib.VISUAL_TYPES, help="画面类型，通用、动画、真人、动画分镜或真人分镜")
        p.add_argument("--track", help="全局音轨索引")
        p.add_argument("--subs", nargs="+", help="字幕文件、#轨道、missing 或 asr")
    cmd("relink", "核对文件内容并重连原片", mid=True).add_argument("path")
    cmd("move", "移到队列的指定位置，或恢复已收起项目", mid=True).add_argument("position", type=int)
    for name, help in (("first", "优先完整处理此集"), ("normal", "取消优先"),
                       ("archive", "移出队列，保留所有资料")):
        cmd(name, help, mid=True)
    cmd("rerun", "重跑选定层，旧版本保留", mid=True).add_argument("--layer", choices=lib.LAYERS)
    cmd("retry", "重试未完成的失败任务").add_argument("id", nargs="?", type=int)
    cmd("status", "查看队列、错误和预计剩余时间").add_argument("--all", action="store_true")
    for name, help in zip(CONTROLS, ("按需启动", "从断点继续", "暂停，保留已加载的模型", "暂停并释放自管资源",
                                     "保存后停止处理", "保存并退出处理进程和面板"), strict=True):
        p = cmd(name, help)
        if name in ("start", "resume"):
            p.add_argument("--foreground", action="store_true", help="等处理结束并返回队列状态")
    commands.add_parser("_worker")
    cmd("works", "仅列出作品名和独立笔记目录编号")
    p = cmd("remove", "预览删除整部作品或指定条目。核对后以相同范围和预览编号执行")
    p.allow_abbrev = False
    p.add_argument("--title", required=True)
    p.add_argument("--id", type=int, nargs="+", help="仅删除这些条目编号，省略则针对整部作品")
    p.add_argument("--confirm", help="已确认删除范围后传入对应的 preview_id")
    how = p.add_mutually_exclusive_group()
    how.add_argument("--backup", type=Path, help="在此目录新建并校验独立备份")
    how.add_argument("--no-backup", action="store_true", help="永久删除，不留备份")
    p = cmd("reclaim", "核对或重试此前已确认清理但仍被占用的文件")
    p.allow_abbrev = False
    p.add_argument("--confirm", help="来自本次文件清理预览的 preview_id")
    p = cmd("locations", "显示资料保存位置和新作品默认目录")
    p.add_argument("--title")
    p = cmd("relocate", "预览整部作品的资料迁移，确认后复制、校验并清理独占旧文件")
    p.add_argument("--title", required=True)
    p.add_argument("--to", type=Path, required=True)
    p.add_argument("--confirm", help="本次预览返回的 preview_id")
    p.allow_abbrev = False
    cmd("coverage", "查看可见范围内的集数与资料覆盖", scope=True)
    cmd("versions", "查看指定条目的历史分析和复核版本", scope=True, mid=True)
    cmd("get", "读取单条原始记录和图像路径", scope=True).add_argument("ref")
    p = cmd("compare", "按镜头取首、中、末关键帧，或只取指定时刻前后的图", scope=True)
    p.add_argument("ref")
    p.add_argument("--at", type=lib.seconds, help="原片时间")
    p = cmd("board", "把一条或多条画面记录做成标有原片时间的分镜对照图", scope=True)
    p.add_argument("refs", nargs="+", metavar="ref")
    selection = p.add_mutually_exclusive_group()
    selection.add_argument("--at", type=lib.seconds, help="单条记录，只看离此时间最近的图和前后各一张，可跨切换")
    selection.add_argument("--pick", nargs="+", help="每条只看指定的取样图号，从 1 开始，最后一张可写 last")
    p.add_argument("--neighbors", action="store_true", help="包含同版本紧邻记录的边界帧")
    seq = cmd("sequence", "原片连看，按实际时间核对取样之间的动作，不改资料", scope=True, mid=True)
    seq.add_argument("--from", dest="start", type=lib.seconds, required=True)
    seq.add_argument("--to", dest="end", type=lib.seconds, required=True, help="不含此时刻")
    how = seq.add_mutually_exclusive_group()
    how.add_argument("--count", type=int, default=8, help="按时间抽看，默认最多 8 张")
    how.add_argument("--every-frame", dest="count", action="store_const", const=None, help="逐帧核对短片段")
    for action in (p, seq):
        output = action.add_mutually_exclusive_group(required=True)
        output.add_argument("--out", type=Path, help="写入一个新的 JPEG 文件")
        output.add_argument("--raw", action="store_true", help="向标准输出直接写入 JPEG 字节")
    p = cmd("checks", "可选的核对片段，不会暂停队列", scope=True)
    p.add_argument("--id", type=int, nargs="+")
    p = cmd("check", "记录用户回答、看过、仍不清楚、补充或重新提醒", scope=True)
    p.add_argument("ref")
    p.add_argument("state", choices=[*user.STATES, "answer"])
    p.add_argument("--comment", default="", help="用户明确给出的回答、补充或纠错")
    visible_help = "默认沿用本次范围，可按用户要求填写更早的进度，如 3 或 3@12:30"
    p.add_argument("--visible-from", help=visible_help)
    cast = cmd("cast", "本次范围内用户已标明的角色参考图", scope=True)
    cast.add_argument("--name")
    mode = cast.add_mutually_exclusive_group()
    mode.add_argument("--excluded", action="store_true", help="单独查看明确排除的位置和撤回编号")
    mode.add_argument("--suggest", action="store_true", help="配合 --name，在没有精确标记时列出可见名字和双语字幕线索")
    index = cmd("index-portraits", "按需为已有取样建立可续跑的本地外观索引，不改观察")
    index.allow_abbrev = False
    index.add_argument("--title", required=True, help="作品名，与 works 返回值一致")
    source = index.add_mutually_exclusive_group(required=True)
    source.add_argument("--through", help="只处理本次已看到的范围，如 3 或 3@12:30")
    source.add_argument("--all-imported", action="store_true", help="预处理该作品的已导入范围，不设观看进度，不输出内容")
    index.add_argument("--detector", type=Path, required=True)
    index.add_argument("--encoder", type=Path, required=True)
    index.add_argument("--device", choices=("cpu", "cuda"), required=True)
    index.add_argument("--body-detector", type=Path, help="可选的独立人物定位模型，须同时提供身体特征模型")
    index.add_argument("--body-encoder", type=Path, help="独立提取人物外观特征，不以衣着确认身份")
    index.add_argument("--motion", action="store_true", help="在相邻关键帧间检查双向运动，遇到切镜提示即停止")
    photos = cmd("portraits", "浏览未确认的角色图片，或按已确认参考图找相似画面", scope=True)
    for action in (index, photos):
        action.add_argument("--kind", choices=("animation", "live", "live-arc"), required=action is index)
        action.add_argument("--episodes", type=int, nargs="+")
        action.add_argument("--from", dest="start", type=lib.seconds, default=0.)
        action.add_argument("--to", dest="end", type=lib.seconds)
    photos.add_argument("--name", help="只用当前可见且已确认的这个名字找相似画面")
    photos.add_argument("--cue", help="找字幕称呼附近的画面，自动对照双语字幕中的日文写法")
    photos.add_argument("--exact-cue", action="store_true", help="仅查输入的称呼，不扩展日文写法")
    photos.add_argument("--words", help="按画面描述和动作线索进一步筛选并排序")
    purpose = photos.add_mutually_exclusive_group()
    purpose.add_argument("--scan", action="store_true", help="配合 --name 和 --words，在一页短摘录中兼查人物和动作漏项")
    purpose.add_argument("--wider", action="store_true", help="按参考图查询时也列依据较弱的相似画面")
    purpose.add_argument("--suggest", action="store_true", help="按名挑有助补充参考的不同角度供用户确认")
    purpose.add_argument("--leads", action="store_true", help="单独找容易漏掉的外观和连续动作线索，须回看")
    photos.add_argument("--all-frames", action="store_true", help="按参考图查找时，同一条记录也返回多张匹配图")
    photos.add_argument("--limit", type=int, default=8)
    photos.add_argument("--offset", type=int, default=0)
    photos.add_argument("--out", type=Path, help="把本页做成有序号和时间的图片，另存为新 JPEG")
    photos.add_argument("--neighbors", action="store_true", help="配合 --out，每行一个候选，左右附同段前后图")
    p = cmd("mark", "只记录用户已确认的本帧角色，可为人物或动物", scope=True)
    p.add_argument("ref")
    image = p.add_mutually_exclusive_group(required=True)
    image.add_argument("--at", type=lib.seconds, help="取 get 返回的关键帧时间")
    image.add_argument("--pick", type=int, help="这条记录中的取样图号，从 1 开始。可用 portraits 的 pick")
    p.add_argument("--name", required=True)
    p.add_argument("--exclude", action="store_true", help="用户明确排除此位置是该角色。未选择不等于排除")
    p.add_argument("--point", nargs=2, type=float, required=True, metavar=("X", "Y"), help="左上到右下，坐标从 0 到 1")
    p.add_argument("--visible-from", help=visible_help)
    p = cmd("unmark", "撤回指定的角色标记，不改原图和观察", scope=True)
    p.add_argument("ref")
    p.add_argument("key", help="cast 返回的标记编号")
    for name, help in (("query", "按时间浏览或搜索多集证据"), ("context", "读取指定记录周围的三路证据"),
                       ("shots", "用构图、视角、动作等线索找候选画面，按相关程度排序")):
        p = cmd(name, help, scope=True)
        if name == "shots":
            from .cinema import SHIFTS
            p.add_argument("words", nargs="?", default="", help="描述要找的画面。只查位移可留空")
            p.add_argument("--shift", choices=SHIFTS, help="只找多处画面内容共同移向该方向的取样，逐条读取保存的图片")
            p.add_argument("--scan", action="store_true", help="按不同来源返回短摘录，先浏览更多候选，再按编号核实")
        if name != "context":
            p.add_argument("--episodes", type=int, nargs="+")
            p.add_argument("--id", type=int)
            p.add_argument("--from", dest="start", type=lib.seconds, default=0.)
            p.add_argument("--to", dest="end", type=lib.seconds)
            p.add_argument("--search", help="原文、描述或标签，不填即可自由浏览")
            p.add_argument("--version", help="读取指定历史版本")
            p.add_argument("--strict", action="store_true", help="只显示完全落在所选时间内的记录")
        else:
            p.add_argument("ref")
            p.add_argument("--radius", type=lib.seconds, default=5.)
        if name == "query":
            p.add_argument("--overview", action="store_true", help="抽取沿时间分布的浏览入口")
        if name != "shots":
            p.add_argument("--layer", choices=lib.LAYERS)
            p.add_argument("--detail", action="store_true")
            length = p.add_mutually_exclusive_group()
            length.add_argument("--notes", action="store_true", help="读取完整观察、切换时间及音量突升位置，省去原始响应和图片清单")
            length.add_argument("--ends", action="store_true", help="在画面摘要中同时摘录开头和末段，标明中间省略处")
        p.add_argument("--reviews", choices=("first", "only", "all"), help="首次、复核，或包括已替代记录的全部结果")
        p.add_argument("--limit", type=int, default=8 if name == "shots" else 24)
        p.add_argument("--offset", type=int, default=0)
    for name, help in (("frame", "返回关键帧路径，或原片高清画面"), ("listen", "按原片时间返回可听 WAV 数据"),
                       ("review", "加入独立复核，保留首次观察")):
        p = cmd(name, help, scope=True, mid=True)
        if name == "frame":
            p.add_argument("--at", type=lib.seconds, required=True)
            p.add_argument("--hd", action="store_true")
            p.add_argument("--out", type=Path, help="将画面写入一个新文件")
        else:
            p.add_argument("--from", dest="start", type=lib.seconds, required=True)
            p.add_argument("--to", dest="end", type=lib.seconds, required=True)
        if name == "review":
            p.add_argument("--layer", choices=("audio", "visual"), required=True)
        else:
            p.add_argument("--version")
            p.add_argument("--raw", action="store_true", help="向标准输出直接写入媒体字节")
    return root


def doctor(home, cfg=None):
    result = {"version": __version__, "home": str(home), "ffmpeg": bool(shutil.which("ffmpeg")),
              "ffprobe": bool(shutil.which("ffprobe")), "models": {}}
    cfg = models.settings(home) if cfg is None else models.validate(cfg)
    result["deferred"] = models.deferred(cfg)
    for kind in ("visual", "audio", "asr"):
        if kind in result["deferred"]:
            continue
        spec = cfg.get(kind, cfg.get("audio") if kind == "asr" else None)
        if spec:
            path = visual_prompts.selected(spec) if kind == "visual" else None
            if path:
                spec = models.mount(spec)
            models.validate({kind: spec}, files=True)
            result["models"][kind] = {"model": spec["model"], "managed": "command" in spec,
                                      "concurrency": spec.get("concurrency", 1)}
            if path:
                result["models"][kind].update(prompt_file=Path(path).name,
                                              prompt_pack=spec["_visual_pack"].fingerprint())
    result["ready"] = bool(result["ffmpeg"] and result["ffprobe"] and
                           {"visual", "audio"} <= result["models"].keys() | set(result["deferred"]))
    return result


def ingest(args, db=None):
    from . import locations
    items, errors = [], []
    for index, path in enumerate(media.videos(args.paths)):
        try:
            title, ep = media.identify(path)
            info = media.inspect(path)
            if db is None:
                items.append({"path": str(path), "title": title, "ep": ep, **info})
                continue
            exists = db.execute("SELECT id FROM media WHERE path=?", (str(path),)).fetchone()
            mid = lib.enqueue(db, path, args.title or title, args.ep + index if args.ep is not None else ep, info,
                              track=args.track, subs=media.sources(args.subs, info), mode=args.mode or "standard",
                              visual_type=args.visual_type or "general", managed=True, save_to=args.save_to)
            row = lib.medium(db, mid)
            items.append({"id": mid, "title": row["title"], "ep": row["ep"], "existing": bool(exists),
                          "visual_type": json.loads(row["info"]).get("visual_type", "general"),
                          "directory": str(locations.path_for(db, mid)),
                          "needs_subtitles": not json.loads(row["subs"])})
        except Exception as exc:
            errors.append({"path": str(path), "error": str(exc)})
    return {"items": items, "errors": errors}


def index_pictures(db, a):
    """Preprocessing permission is independent of any subsequent reader's progress."""
    from . import portrait_index, portrait_models
    scope = reader.Scope.parse(a.title, "end" if a.all_imported else a.through)
    if bool(a.body_detector) != bool(a.body_encoder):
        raise ValueError("请同时指定 --body-detector 和 --body-encoder")
    body_load = None
    if a.body_detector:
        def body_load():
            return portrait_models.load(portrait_index.body_kind(a.kind), a.body_detector, a.body_encoder, a.device)
    result = portrait_index.build(db, scope, a.kind,
                                  lambda: portrait_models.load(a.kind, a.detector, a.encoder, a.device),
                                  episodes=a.episodes, start=a.start, end=a.end, body_load=body_load, motion=a.motion)
    if a.all_imported:
        result.pop("regions")
        if "body" in result:
            result["body"].pop("regions")
    return result


def read(db, a):
    c = a.command
    if c == "works":
        return reader.works(db)
    scope = reader.Scope.parse(a.title, a.through)
    if c == "coverage":
        return reader.coverage(db, scope)
    if c == "versions":
        return reader.versions(db, scope, a.id)
    if c == "get":
        return reader.query(db, scope, ref=a.ref)
    if c == "compare":
        return reader.compare(db, scope, a.ref, a.at)
    if c == "checks":
        return attention.suggestions(db, scope, ids=a.id)
    if c == "check":
        if a.state == "answer":
            question = next((item["question"] for item in attention.suggestions(db, scope)
                             if item["ref"] == a.ref), None)
            if not question:
                raise ValueError("本次范围内找不到该待核对问题，请重新查看 checks。")
            return user.check(db, scope, a.ref, "correction", a.comment,
                              question=question, visible_from=a.visible_from)
        return user.check(db, scope, a.ref, a.state, a.comment, visible_from=a.visible_from)
    if c == "cast":
        if a.suggest:
            return user.lookup_cast(db, scope, a.name)
        return user.gallery(db, scope, a.name, excluded=a.excluded)
    if c == "portraits":
        from . import portraits
        return portraits.find(db, scope, name=a.name, cue=a.cue, exact_cue=a.exact_cue, kind=a.kind, words=a.words,
                              wider=a.wider, suggest=a.suggest, leads=a.leads, all_frames=a.all_frames, scan=a.scan,
                              limit=a.limit, offset=a.offset,
                              out=a.out, neighbors=a.neighbors, episodes=a.episodes, start=a.start, end=a.end)
    if c == "mark":
        at = a.at
        if a.pick is not None:
            frames = reader.visual_record(db, scope, a.ref)["frames"]
            if not 1 <= a.pick <= len(frames):
                raise ValueError("取样图号超出这条记录的范围")
            at = frames[a.pick-1]["at"]
        return user.mark(db, scope, a.ref, a.name, at, *a.point, visible_from=a.visible_from, exclude=a.exclude)
    if c == "unmark":
        return user.withdraw(db, scope, a.ref, a.key)
    if c in ("query", "context", "shots"):
        opts = dict(limit=a.limit, offset=a.offset, reviews={"first": False, "only": True}.get(a.reviews, a.reviews))
        if c != "context":
            opts.update(episodes=a.episodes, mid=a.id, start=a.start, end=a.end, version=a.version,
                        search=a.search, strict=a.strict)
        if c == "shots":
            from .cinema import find
            return find(db, scope, a.words, scan=a.scan, shift=a.shift, **opts)
        opts.update(layer=a.layer, detail=a.detail, notes=a.notes, ends=a.ends)
        if c == "context":
            return reader.context(db, scope, a.ref, a.radius, **opts)
        return reader.query(db, scope, overview=a.overview, **opts)
    if c == "review":
        return {"job": reader.review(db, scope, a.id, a.layer, a.start, a.end)}
    if c == "listen":
        data = reader.listen(db, scope, a.id, a.start, a.end, version=a.version)
        result = {"type": "audio/wav", "start": a.start, "end": a.end}
    elif c == "board":
        from .board import build
        data, result = build(db, scope, a.refs, at=a.at, neighbors=a.neighbors, pick=a.pick)
    elif c == "sequence":
        from .board import sequence
        data, result = sequence(db, scope, a.id, a.start, a.end, a.count)
    else:
        at, data = reader.frame(db, scope, a.id, a.at, hd=a.hd, version=a.version)
        result = {"type": "image/jpeg", "at": at}
        if isinstance(data, Path):
            if not a.raw and not a.out:
                return {**result, "path": str(data)}
            data = data.read_bytes()
    if c in ("frame", "board", "sequence") and a.out:
        with a.out.open("xb") as f:
            f.write(data)
        return {**result, "path": str(a.out.resolve())}
    if a.raw:
        return data
    return {**result, "base64": base64.b64encode(data).decode("ascii")}


def execute(a):
    if a.command == "skill":
        from .skill import document
        return document(info=a.info, known=a.known)
    home, c = a.home.resolve(), a.command
    if c in (None, "gui"):
        from .desktop import launch
        return launch(home)
    if c == "_worker":
        return worker.run(home)
    if c == "inspect":
        return ingest(a)
    if c in ("doctor", "models"):
        if c == "models" and a.file:
            cfg = json.loads(a.file.read_text("utf-8-sig"))
            report = doctor(home, cfg)
            if a.apply:
                models.save(home, cfg)
            return {**report, "saved": a.apply}
        return doctor(home)
    if c == "probe":
        from .pipeline import probe
        return probe(home, a.path, a.kind, a.start, a.end, a.mode, a.track,
                     gpu=a.measure_gpu, visual_type=a.visual_type)
    maintenance = c in ("remove", "reclaim", "relocate")
    if (maintenance or c == "index-portraits") and not (home / "catalog.sqlite3").is_file():
        raise FileNotFoundError("尚未建立资料库")
    with closing(lib.connect(home, readonly=c in READ or c == "locations" or (maintenance and a.confirm is None))) as db:
        if c == "locations":
            from . import locations
            paths = [str(p) for p in locations.directories(db, a.title)] if a.title else []
            return {"default": str(locations.default(db)), "directories": paths}
        if c == "relocate":
            from . import relocate
            if a.confirm is None:
                return relocate.preview(db, a.title, a.to)
            return relocate.move(db, a.title, a.to, a.confirm)
        if maintenance:
            from . import storage
            if c == "reclaim":
                return storage.retry(db, confirm=a.confirm)
            if a.confirm is None:
                return storage.preview(db, a.title, a.id)
            return storage.remove(db, a.title, a.id, a.confirm, backup=a.backup, no_backup=a.no_backup)
        if c == "index-portraits":
            return index_pictures(db, a)
        if c in READ or c in ("review", "check", "mark", "unmark"):
            return read(db, a)
        if c == "add":
            return ingest(a, db)
        if c == "status":
            return worker.status(db, archived=a.all)
        if c in ("start", "resume"):
            return worker.start(db, foreground=a.foreground)
        if c in CONTROLS:
            worker.control(db, c)
            return {"requested": c}
        if c == "edit":
            info = json.loads(lib.medium(db, a.id)["info"])
            lib.edit(db, a.id, title=a.title, ep=a.ep, mode=a.mode, track=a.track, visual_type=a.visual_type,
                     subs=media.sources(a.subs, info) if a.subs is not None else None)
        elif c == "relink":
            lib.relink(db, a.id, a.path)
        elif c == "rerun":
            lib.reset(db, a.id, a.layer)
        elif c == "retry":
            return {"queued": lib.retry(db, a.id)}
        else:
            lib.rearrange(db, a.id, c, getattr(a, "position", None))
        return {"id": a.id, "ok": True}


def main():
    for stream in (sys.stdout, sys.stderr):
        if stream:
            stream.reconfigure(encoding="utf-8")
    args = parser().parse_args()
    try:
        result = execute(args)
        if result is None or not sys.stdout:
            return 0
        if isinstance(result, bytes):
            sys.stdout.buffer.write(result)
        else:
            print(lib.pack(result))
        return 1 if isinstance(result, dict) and (result.get("errors") or
                    args.command == "index-portraits" and not result["complete"] or
                    args.command in ("start", "resume") and
                    (result.get("failures") or result.get("last_error"))) else 0
    except Exception as exc:
        if sys.stderr:
            print(lib.pack({"error": str(exc) or type(exc).__name__}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
