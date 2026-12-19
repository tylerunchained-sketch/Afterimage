"""One on-demand worker per library. Control changes are observed at safe checkpoints."""
from __future__ import annotations

import json
import os
import subprocess as sp
import sys
import threading
import time
from pathlib import Path

from . import library as lib
from .media import HIDDEN
from .runtime import Busy, busy, exclusive


def control(db, command):
    if command not in ("run", "pause", "release", "stop", "quit"):
        raise ValueError("未知任务操作")
    with lib.transaction(db):
        if command == "quit":
            lib.put(db, "quit", time.time_ns())
        if command == "run":
            lib.put(db, "last_error", "")
        lib.put(db, "intent", command)


def start(db, *, foreground=False):
    home = lib.home_of(db)
    snapshot = status(db)
    if snapshot["blocked"] and not snapshot["ready"]:
        return {**snapshot, "requested": "waiting",
                "message": "待选字幕的影片暂未开始。可补选字幕、标记缺失继续，或明确启用原声听写。"}
    if not busy(home) and busy(home, "engine"):
        raise Busy("试跑正在使用模型，请等它结束后再启动队列")
    control(db, "run")
    if foreground:
        return run(home)
    if not busy(home):
        flags = HIDDEN | (sp.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0)
        env = dict(os.environ, AFTERIMAGE_HOME=str(home))
        try:
            child = sp.Popen([sys.executable, "-m", "afterimage", "_worker"], env=env,
                             cwd=Path(__file__).resolve().parent.parent, creationflags=flags,
                             stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.DEVNULL,
                             start_new_session=os.name != "nt")
            # Reap the process while a panel stays open, without tying its lifetime to the panel.
            threading.Thread(target=child.wait, daemon=True).start()
        except OSError:
            control(db, "stop")
            raise
    return {"requested": "run", "blocked": snapshot["blocked"]}


def _check(db, item):
    next_check = 0.

    def check(force=False):
        nonlocal next_check
        now = time.monotonic()
        if not force and now < next_check:
            return
        next_check = now + .18
        if lib.get(db, "intent") != "run" or not lib.active(db, item):
            raise lib.Interrupted
        if db.execute("SELECT 1 FROM media WHERE id=? AND urgent=0", (item["id"],)).fetchone():
            first = db.execute("""SELECT 1 FROM media m JOIN jobs j ON m.id=j.media
                WHERE m.urgent=1 AND m.pos IS NOT NULL AND j.state='pending'
                AND NOT EXISTS(SELECT 1 FROM jobs b WHERE b.media=m.id AND b.state='blocked')
                AND (j.parent IS NULL OR EXISTS(SELECT 1 FROM jobs p WHERE p.version=j.parent))""").fetchone()
            if first:
                raise lib.Interrupted
    return check


def _work(db, home):
    from . import models, pipeline
    engine = models.Engine()
    with lib.transaction(db):
        db.execute("UPDATE jobs SET state='pending' WHERE state='running'")
        lib.put(db, "pid", os.getpid())
    try:
        while True:
            if lib.get(db, "intent") == "pause":
                time.sleep(.35)
                continue
            item = lib.claim(db)
            if not item:
                break
            try:
                pipeline.process(db, home, item, engine, _check(db, item))
            except lib.Interrupted:
                lib.finish(db, item, "pending")
            except Exception as exc:
                lib.finish(db, item, "failed", str(exc) or type(exc).__name__)
            else:
                lib.finish(db, item, "done")
                db.execute("""UPDATE media SET urgent=0 WHERE id=? AND NOT EXISTS(
                    SELECT 1 FROM jobs j WHERE j.media=? AND j.state IN ('pending','running')
                    AND (j.parent IS NULL OR EXISTS(SELECT 1 FROM jobs p WHERE p.version=j.parent)))""",
                           (item["id"], item["id"]))
    finally:
        engine.close()
        with lib.transaction(db):
            db.execute("UPDATE jobs SET state='pending' WHERE state='running'")
            lib.put(db, "pid", "")


def run(home):
    db = lib.connect(home)
    try:
        while True:
            try:
                with exclusive(home):
                    try:
                        with exclusive(home, "engine"):
                            _work(db, home)
                    except BaseException as exc:
                        with lib.transaction(db):
                            lib.put(db, "last_error", str(exc) or type(exc).__name__)
                            lib.put(db, "intent", "stop")
                        raise
            except Busy:
                return {"worker": "busy"}
            # A start request may have arrived as the previous model was being released.
            if lib.get(db, "intent") != "run":
                break
        return status(db)
    finally:
        db.close()


def status(db, *, archived=False):
    intent = lib.get(db, "intent", "idle")
    active = busy(lib.home_of(db))
    rows = {m["id"]: {k: m[k] for k in ("id", "title", "ep", "mode", "duration", "pos", "urgent", "track")}
            | {"jobs": [], "asr": json.loads(m["subs"]) == lib.ASR} for m in db.execute(
                "SELECT * FROM media WHERE pos IS NOT NULL OR ? ORDER BY pos IS NULL,pos,id", (archived,))}
    rates = {}
    failures, blocked = [], []
    for job in db.execute("""SELECT * FROM jobs j WHERE j.parent IS NULL OR
            EXISTS(SELECT 1 FROM jobs p WHERE p.version=j.parent) ORDER BY j.id"""):
        row = rows.get(job["media"])
        if not row:
            continue
        state = job["state"]
        layer = job["layer"]
        kind = "asr" if row["asr"] and layer == "subtitles" else layer
        lo = job["lo"] or 0.
        hi = job["hi"] or row["duration"]
        span = hi - lo
        through = max(0., min(job["cursor"] - lo, span))
        if state == "failed":
            failures.append({"id": row["id"], "job": job["id"], "layer": layer, "error": job["error"]})
        if state == "blocked" and row["pos"] is not None:
            blocked.append(row["id"])
        if through and job["elapsed"] and kind != "subtitles":
            group = (kind, row["mode"], bool(job["parent"]))
            secs = rates.setdefault(group, [0., 0.])
            secs[0] += job["elapsed"]
            secs[1] += through
        row["jobs"].append({"job": job["id"], "layer": layer, "kind": kind, "state": state,
                            "review": bool(job["parent"]), "range": [lo, hi], "count": job["done"],
                            "through": job["cursor"], "elapsed": round(job["elapsed"], 2),
                            "progress": 1. if state in ("done", "missing") else round(through / span, 4),
                            "version": job["version"], "error": job["error"]})
    estimate = total = complete = 0.
    unknown = False
    for row in rows.values():
        row_total = row_complete = 0.
        for job in row["jobs"]:
            if job["state"] == "missing":
                continue
            span = job["range"][1] - job["range"][0]
            row_total += span
            row_complete += job["progress"] * span
            if row["pos"] is None or job["state"] not in ("running", "pending") or job["kind"] == "subtitles":
                continue
            group = (job["kind"], row["mode"], job["review"])
            rate = rates.get(group)
            if rate:
                job["eta"] = round((1 - job["progress"]) * span * rate[0] / rate[1])
                estimate += job["eta"]
            else:
                unknown = True
        row["progress"] = round(row_complete / row_total, 4) if row_total else 0.
        if row["pos"] is not None:
            total += row_total
            complete += row_complete
    ready = [row["id"] for row in rows.values() if row["pos"] is not None and row["id"] not in blocked
             and any(j["state"] in ("pending", "running") for j in row["jobs"])]
    return {"worker": active, "intent": intent, "ready": ready, "interrupted": not active and any(
        j["state"] == "running" for row in rows.values() for j in row["jobs"]),
        "progress": round(complete / total, 4) if total else 0., "eta": None if unknown else round(estimate),
        "last_error": lib.get(db, "last_error"), "failures": failures, "blocked": blocked,
        "items": list(rows.values())}
