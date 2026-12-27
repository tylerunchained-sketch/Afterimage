"""Independent observations. The same code serves small probes and durable work."""
from __future__ import annotations

import concurrent.futures
import hashlib
import http.client
import json
import queue
import re
import threading
import time
from pathlib import Path

from . import library as lib
from . import locations, media, models, providers, recheck, sampling
from .observations import UNCERTAIN, brief, visual_text

REVISION = 1


def kind_for(item):
    if item["layer"] == "subtitles" and json.loads(item["subs"]) == lib.ASR:
        return "asr"
    return item["layer"]


def resolve(cfg, kind, *, required=True):
    if kind in models.deferred(cfg):
        raise ValueError("此项已暂缓，请先在模型设置中恢复。")
    spec = cfg.get(kind) or (cfg.get("audio") if kind == "asr" else None)
    if not spec:
        if not required:
            return None
        raise ValueError(f"请先配置{lib.LABELS.get(kind, '听写')}模型")
    return models.mount(spec, kind)


def _subtitles(db, item, check):
    before = time.monotonic()
    sources = json.loads(item["subs"])
    cues, errors, hashes = [], [], []
    denied = False
    for i, source in enumerate(sources, 1):
        try:
            check()
            if source.startswith("#"):
                fingerprint = source
            else:
                fingerprint = lib.digest(source, check)
            lines = media.read_subs(item["path"], source, check)
            hashes.append((i, fingerprint))
            cues.extend((a, b, i, text, style, raw) for a, b, text, style, raw in lines)
        except (OSError, ValueError, RuntimeError) as exc:
            denied |= isinstance(exc, PermissionError)
            errors.append(f"字幕 {i} · {exc}")
    failure = PermissionError if denied else ValueError
    if not cues:
        raise failure(" / ".join(errors) or "未读到字幕")
    cues.sort(key=lambda v: v[:3])
    done, _ = lib.begin_run(db, item, {"revision": REVISION, "kind": "text", "tracks": hashes})
    # Small commits leave useful partial records after a crash even for very large tracks.
    for offset in range(done, len(cues), 200):
        check()
        with lib.transaction(db):
            for n, (a, b, track, text, style, raw) in enumerate(cues[offset:offset + 200], offset):
                lib.record(db, item, n, a, b, text, {"raw": raw, "track": track, "style": style})
            db.execute("UPDATE jobs SET elapsed=elapsed+? WHERE id=?", (time.monotonic() - before, item["job"]))
        before = time.monotonic()
    if errors:
        raise failure("已保留读到的字幕。其余出错：" + " / ".join(errors))


def _boundaries(db, mid):
    rows = db.execute("""SELECT n.start,n.end FROM jobs j JOIN notes n USING(version)
                         JOIN runs r USING(version) WHERE j.media=? AND j.layer='subtitles'
                         AND json_extract(r.provenance,'$.kind')='text'""", (mid,))
    return {round(v * 5) for row in rows for v in row}


def doubts(kind, result):
    raw = result["raw"].strip()
    flags = []
    if providers.truncated(result.get("finish")):
        flags.append("输出未完")
    if recheck.has_doubt(kind, result["raw"]):
        flags.append("辨识疑点")
    if kind == "audio" and result.get("peak") and re.fullmatch(
            r"(声音[：: ]*)?(静音|无声|没有声音|完全无声|未检测到声音)[。.!！ ]*", raw):
        flags.append("样本非零，模型判断无声")
    if kind == "visual" and lib.PERSON_CODE.search(raw):
        flags.append("人物称谓仅限本镜头，身份未核实")
    return flags


def observe(engine, spec, kind, start, end, payload, check, *, review=False, visual_type="general", visual_focus=None):
    """Bound retries per window. A retry never writes a second record for the same input."""
    for attempt in range(3):
        check()
        try:
            result = engine.ask(spec, kind, start, end, payload, check, review=review, visual_type=visual_type,
                                visual_focus=visual_focus, restart_on_error=attempt == 1)
            result["attempts"] = attempt + 1
            return result
        except PermissionError:
            raise
        except (OSError, http.client.HTTPException, models.ModelError):
            check()
            if attempt == 2:
                raise
            time.sleep(.25 * 2 ** attempt)


def windows(item, kind, params, check, start, stop, boundaries=()):
    if kind == "visual":
        info = json.loads(item["info"])
        display = {} if params.get("display") else None
        for a, b, chosen, cuts in sampling.visual_windows(
                item["path"], info, params, check, boundaries, start=start, stop=stop):
            if not chosen:
                yield a, b, None, {"gap": True}
                continue
            # Keep all the selected frames, splitting full-HD reviews into balanced requests.
            groups = 1
            detail = sampling.detailed_still(chosen, cuts)
            if params.get("per_shot"):
                pixels = sum(s.frame.width * s.frame.height for s in chosen)
                groups = min(len(chosen), 1 + (pixels - 1) // (3 * 1920 * 1080))
            for i in range(groups):
                lo, hi = i * len(chosen) // groups, (i + 1) * len(chosen) // groups
                width = None if params.get("per_shot") else params["width"]
                images = [(s.time, sampling.jpeg(s.frame, width, sar=s.sar, display=display))
                          for s in chosen[lo:hi]]
                facts = {"cuts": cuts}
                if params.get("changes") and (changes := sampling.local_changes(chosen, cuts)):
                    facts["changes"] = changes
                if detail and not lo:
                    frame = chosen[0].original
                    images[0] = chosen[0].time, sampling.jpeg(frame, 1920 if frame.width > 1920 else None,
                                                              sar=chosen[0].sar, display=display)
                    facts["detail_at"] = chosen[0].time
                yield (a if not lo else chosen[lo].time, b if hi == len(chosen) else chosen[hi].time,
                       images, facts)
    else:
        yield from sampling.audio_windows(item["path"], item["track"], params, check, start=start, stop=stop)


def analyze(engine, spec, kind, a, b, payload, facts, check, review=False, *, visual_type="general"):
    if payload is None:
        text = "此处无音频样本" if facts.get("gap") else "静音（解码样本全零）"
        if kind == "visual":
            text = "视频轨已结束，此处无画面样本"
        return {"raw": text, "method": "signal", "elapsed": 0, **facts, "flags": []}
    if not spec:
        raise ValueError(f"请先配置{lib.LABELS.get(kind, '听写')}模型")
    focus = None
    if "detail_at" in facts and visual_type not in lib.STORY_TYPES:
        focus = "detail"
    elif visual_type == "animation" and facts.get("changes") and (
            facts.get("cuts") or len(facts["changes"]) > 1):
        focus = "motion"
    spec = models.mount(spec, kind)
    if kind == "visual" and focus and not spec.get("_visual_pack"):
        visual_type, focus = focus, None
    result = observe(engine, spec, kind, a, b, payload, check, review=review,
                     visual_type=visual_type, visual_focus=focus)
    result.update(facts, method="model")
    if kind in ("visual", "audio"):
        result["review_format"] = recheck.FORMAT
        if pack := spec.get(f"_{kind}_pack"):
            result["prompt_pack"] = pack.fingerprint()
    result["flags"] = doubts(kind, result)
    if kind == "visual":
        result["visual_prompt"] = focus or visual_type
        text, guessed = visual_text(result["raw"], current=True)
        # Preserve literal review headings in OCR even on readers with the old fallback.
        if text != result["raw"] or "需复核" in result["raw"]:
            result["visible"] = text
        if guessed:
            result["flags"].append(UNCERTAIN)
    if kind in ("audio", "asr") and lib.outside_clip(result["raw"], b - a):
        result["flags"].append(lib.BAD_CLOCK)
    return result


def store_frames(home, images):
    paths = []
    for timestamp, data in images:
        name = hashlib.sha256(data).hexdigest()
        file = Path("frames", name[:2], name + ".jpg")
        path = home / file
        if not path.is_file() or path.stat().st_size != len(data):
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_suffix(".tmp")
            temp.write_bytes(data)
            temp.replace(path)
        paths.append((timestamp, file.as_posix()))
    return paths


def _source(db, item, check):
    path = item["path"]
    if lib.signature(path) != item["stat"]:
        raise ValueError("原片已变化，请核实并重连")
    if not item["sha"]:
        fingerprint = json.loads(item["info"]).get("sample_id")
        if fingerprint and fingerprint != lib.sample_id(path):
            raise ValueError("原片内容在导入后发生变化，请重新核实")
        item["sha"] = lib.digest(path, check)
        if lib.signature(path) != item["stat"]:
            raise ValueError("读取期间原片发生变化，请重新检查")
        with lib.transaction(db):
            if not lib.active(db, item):
                raise lib.Interrupted
            db.execute("UPDATE media SET sha=? WHERE id=?", (item["sha"], item["id"]))


def _spans(ranges):
    """Seek once for adjoining shots. The visual sampler still splits at every cut."""
    start, stop = ranges[0]
    for a, b in ranges[1:]:
        if a != stop:
            yield start, stop
            start = a
        stop = b
    yield start, stop


def _run_windows(segments_fn, engine, spec, kind, check, on_result, *, review=False, visual_type="general"):
    """Run windows sequentially or with bounded concurrency while committing strictly in order."""
    workers = spec.get("concurrency", 1) if spec else 1
    if workers <= 1:
        for a, b, payload, facts in segments_fn(check):
            check()
            result = analyze(engine, spec, kind, a, b, payload, facts, check, review, visual_type=visual_type)
            on_result(a, b, payload, facts, result)
        return

    cancel = threading.Event()
    wake = threading.Event()
    prod_q = queue.Queue(maxsize=workers)

    def worker_check(force=False):
        if cancel.is_set():
            raise lib.Interrupted

    def put_item(entry):
        while not cancel.is_set():
            try:
                prod_q.put(entry, timeout=.1)
                wake.set()
                return
            except queue.Full:
                continue

    def producer():
        try:
            for seg in segments_fn(worker_check):
                if cancel.is_set():
                    return
                put_item(("item", seg))
            put_item(("eof", None))
        except BaseException as exc:  # Forward every producer exit to the thread that owns the job.
            put_item(("error", exc))

    def run_one(a, b, payload, facts):
        return analyze(engine, spec, kind, a, b, payload, facts, worker_check, review, visual_type=visual_type)

    prod = threading.Thread(target=producer, name="afterimage-prefetch", daemon=True)
    prod.start()
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=workers, thread_name_prefix="afterimage-infer")
    in_flight = {}
    completed = {}
    next_seq = commit_seq = 0
    prod_done = False
    prod_error = None
    selected = False
    max_uncommitted = workers * 2
    try:
        while True:
            wake.clear()
            check()
            progressed = False

            for seq in list(in_flight):
                a, b, payload, facts, fut = in_flight[seq]
                if fut.done():
                    del in_flight[seq]
                    completed[seq] = (a, b, payload, facts, fut)
                    # Finish earlier windows, but stop dispatching new work
                    # once a later window has exhausted its retries.
                    if fut.exception() is not None:
                        prod_done = True
                    progressed = True

            while commit_seq in completed:
                a, b, payload, facts, entry = completed.pop(commit_seq)
                result = entry.result() if isinstance(entry, concurrent.futures.Future) else entry
                on_result(a, b, payload, facts, result)
                commit_seq += 1
                progressed = True

            while not prod_done and len(in_flight) < workers and (next_seq - commit_seq) < max_uncommitted:
                check()
                try:
                    tag, val = prod_q.get_nowait()
                except queue.Empty:
                    break
                progressed = True
                if tag == "eof":
                    prod_done = True
                elif tag == "error":
                    prod_error = val
                    prod_done = True
                else:
                    a, b, payload, facts = val
                    seq = next_seq
                    next_seq += 1
                    if payload is None:
                        completed[seq] = (a, b, payload, facts,
                                          analyze(engine, spec, kind, a, b, None, facts, check, review,
                                                  visual_type=visual_type))
                        if seq == commit_seq:
                            # Publish an initial gap or silence before trying
                            # to start a model for the first audible segment.
                            break
                    else:
                        if not selected:
                            engine.select(spec, check, kind)
                            selected = True
                        fut = pool.submit(run_one, a, b, payload, facts)
                        fut.add_done_callback(lambda _: wake.set())
                        in_flight[seq] = (a, b, payload, facts, fut)

            if prod_done and commit_seq == next_seq:
                if prod_error is not None:
                    raise prod_error
                break

            if not progressed:
                wake.wait(.15)
    finally:
        cancel.set()
        pool.shutdown(wait=True, cancel_futures=True)
        prod.join(timeout=5)


def process(db, home, item, engine, check):
    kind = kind_for(item)
    review = bool(item["parent"])
    prior = {}
    if kind != "subtitles" and item["version"]:
        existing = db.execute("SELECT provenance FROM runs WHERE version=?", (item["version"],)).fetchone()
        if existing:
            prior = json.loads(existing[0])
    # Never reclassify a started review, and never narrow a user-requested range.
    focus = prior.get("focus") if kind == "visual" else None
    if not prior and recheck.is_automatic(item):
        focus = recheck.pending_plan(db, item)
        if not focus:
            return "noted"
    locations.check(db, locations.token(db, item["id"]))
    _source(db, item, check)
    if kind == "subtitles":
        _subtitles(db, item, check)
        return
    cfg = models.settings(home)
    if kind in models.deferred(cfg):
        raise lib.Interrupted
    # A track containing only true zero samples can be classified without any model.
    spec = resolve(cfg, kind, required=kind == "visual")
    params = sampling.profile(item["mode"], kind, review)
    provenance = {"revision": REVISION, "kind": kind, "mode": item["mode"],
                  "sampling": params, "review": review}
    visual_type = "general"
    if kind == "visual":
        visual_type = json.loads(item["info"]).get("visual_type", "general")
        pack = spec.get("_visual_pack")
        if not prior or prior.get("sampling", {}).get("display"):
            params["display"] = True
        if prior and "visual_type" not in prior and not pack:
            # An interrupted 0.2.0 run continues with its exact prompt and sampling.
            visual_type = "legacy"
        else:
            provenance["visual_type"] = visual_type
            if not review:
                params.update(detail=True, changes=True)
                if not pack and visual_type not in lib.STORY_TYPES:
                    provenance["detail_prompt"] = lib.key(models.VISUAL["detail"])
                if not pack and visual_type == "animation":
                    provenance["motion_prompt"] = lib.key(models.VISUAL["motion"])
            if focus:
                provenance["focus"] = focus
                params.update(focused=True, frames=3 if item["mode"] == "standard" else 6)
    if spec:
        # Don't replace an existing checkpoint with a fingerprint missing the
        # executable or a weight. A new, wholly silent track needs no model.
        if "command" in spec and (kind == "visual" or item["version"]):
            models.validate({kind: spec}, files=True)
        prompt = models.build_request(spec, kind, 0, 1, [] if kind == "visual" else b"", review,
                                      visual_type=visual_type)
        provenance.update(models.identify(spec, kind=kind, previous=prior.get("config"), visual_type=visual_type,
                                          review=review), prompt=lib.key(prompt["messages"]))
    boundaries = set()
    if kind == "visual":
        boundaries = _boundaries(db, item["id"])
        provenance["boundary_key"] = lib.key(sorted(boundaries))
    else:
        provenance["track"] = item["track"]
    n, cursor = lib.begin_run(db, item, provenance)
    ranges = focus["ranges"] if focus else [[item["lo"] or 0, item["hi"] if review else item["duration"]]]
    end = ranges[-1][1]
    if n and cursor >= end - (.000063 if kind == "visual" else .05):
        return
    before = time.monotonic()
    start_cursor = cursor

    def segments(seg_check):
        for left, right in _spans(ranges):
            if right > start_cursor:
                yield from windows(item, kind, params, seg_check, max(start_cursor, left), right, boundaries)

    def commit(a, b, payload, facts, result):
        nonlocal before, cursor, n
        if lib.signature(item["path"]) != item["stat"]:
            raise ValueError("处理期间原片发生变化，请核实后重连")
        follow = None
        if kind != "asr" and not review and cfg.get("auto_review", True) and result["flags"]:
            if kind == "visual":
                plan = recheck.plan(result, item["mode"], a, b, [t for t, _ in payload])
                if plan:
                    follow = "自动复核 · " + "、".join(recheck.TOPICS[t] for t in plan["topics"])
            else:
                follow = "、".join(result["flags"])
        with lib.transaction(db):
            # Serialize publishing a file and its reference with reclaiming unreferenced files.
            if not lib.active(db, item):
                raise lib.Interrupted
            frames = []
            if kind == "visual" and payload:
                key = locations.token(db, item["id"])
                if key:
                    dest = locations.check(db, key)
                    frames = [(at, locations.store(dest, data, image=True)) for at, data in payload]
                else:
                    frames = store_frames(home, payload)
            text = result.get("visible", result["raw"])
            lib.record(db, item, n, a, b, brief(text), result, time.monotonic() - before,
                       frames=frames, review=follow)
        before = time.monotonic()
        cursor = b
        n += 1
        check(force=True)

    _run_windows(segments, engine, spec, kind, check, commit, review=review, visual_type=visual_type)


def probe(home, path, kind, start, end, mode="standard", track=None, *, gpu=False, check=None,
          visual_type="general"):
    """No catalogue writes, including on success. All sample bytes stay in memory."""
    from .runtime import Meter, exclusive
    path = str(Path(path).resolve())
    info = media.inspect(path)
    start, end = float(start), min(float(end), info["duration"])
    if not 0 <= start < end:
        raise ValueError("试跑时间范围无效")
    item = {"path": path, "info": lib.pack(info), "track": track if track is not None else info["track"]}
    if kind != "visual" and item["track"] not in info["audio"]:
        raise ValueError("请选择有效音轨")
    spec = resolve(models.settings(home), kind)
    params = sampling.profile(mode, kind)
    if kind == "visual":
        params.update(detail=True, changes=True, display=True)
    observations = []
    with exclusive(home, "engine"):
        engine = models.Engine(Meter(gpu))
        check = check or (lambda: None)
        t = time.monotonic()
        try:
            def collect(a, b, payload, facts, result):
                if kind == "visual":
                    result["frames"] = [at for at, _ in payload or ()]
                observations.append({"start": a, "end": b, **result})

            _run_windows(lambda seg_check: windows(item, kind, params, seg_check, start, end),
                         engine, spec, kind, check, collect, visual_type=visual_type)
        finally:
            engine.close()
    return {"kind": kind, "model": spec["model"], "concurrency": spec.get("concurrency", 1),
            "observations": observations,
            "loaded_seconds": round(engine.load_time, 3), "total_seconds": round(time.monotonic() - t, 3),
            **engine.meter.report()}
