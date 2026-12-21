"""One on-demand worker per library. Control changes are observed at safe checkpoints."""
from __future__ import annotations

import json
import os
import subprocess as sp
import sys
import threading
import time
from pathlib import Path

from . import library as lib, models, progress, recheck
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
        raise Busy("试跑或角色索引正在使用模型，请等它结束后再启动队列")
    control(db, "run")
    if foreground:
        return run(home)
    if not busy(home):
        flags = HIDDEN | (sp.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0)
        env = dict(os.environ, AFTERIMAGE_HOME=str(home))
        try:
            frozen = getattr(sys, "frozen", False)
            launcher = [sys.executable] if frozen else [sys.executable, "-m", "afterimage"]
            cwd = Path(sys.executable).parent if frozen else Path(__file__).resolve().parent.parent
            child = sp.Popen([*launcher, "_worker"], env=env,
                             cwd=cwd, creationflags=flags,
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
        if (db.execute("SELECT 1 FROM media WHERE urgent=1 AND pos IS NOT NULL LIMIT 1").fetchone()
                and db.execute("SELECT 1 FROM media WHERE id=? AND urgent=0", (item["id"],)).fetchone()):
            first = lib.next_task(db, _deferred(lib.home_of(db)))
            if first and first["urgent"]:
                raise lib.Interrupted
    return check


def _deferred(home):
    try:
        return models.deferred(models.settings(home))
    except (ValueError, OSError):
        # Model jobs still validate before sending. Keep plain subtitle import available.
        return []


def _hold(db, item, reason, previous=None):
    """Leave checkpoints intact and release the engine instead of waiting with it loaded."""
    with lib.transaction(db):
        if not lib.active(db, item) or lib.get(db, "intent") != "run":
            return
        if previous:
            db.execute("""UPDATE jobs SET state='pending',error=''
                WHERE id=? AND revision=? AND state='failed' AND error=?""", previous)
        db.execute("UPDATE jobs SET state='pending',error='' WHERE id=?", (item["job"],))
        lib.put(db, "last_error", f"队列已暂停。{reason}。进度已保留，排查后点“继续处理”。")
        lib.put(db, "intent", "pause")


def _work(db, home):
    from . import pipeline
    engine = models.Engine()
    with lib.transaction(db):
        db.execute("UPDATE jobs SET state='pending' WHERE state='running'")
        lib.put(db, "pid", os.getpid())
    previous_denial = None
    try:
        while True:
            if lib.get(db, "intent") == "pause":
                time.sleep(.35)
                continue
            item = lib.claim(db, _deferred(home))
            if not item:
                break
            previous, previous_denial = previous_denial, None
            try:
                check = _check(db, item)
                if item["layer"] == "portraits":
                    from . import portrait_runner
                    engine.close()
                    check(force=True)
                    portrait_runner.queued(db, item, check)
                    outcome = None
                else:
                    outcome = pipeline.process(db, home, item, engine, check)
                try:
                    lib.finish(db, item, outcome or "done")
                except PermissionError:
                    raise
                except (OSError, ValueError) as exc:
                    lib.finish(db, item, "failed", f"保存分析记录失败。{exc}")
            except lib.Interrupted:
                lib.finish(db, item, "pending")
            except models.LocalModelUnavailable as exc:
                _hold(db, item, f"{exc}。请在模型设置中检查或暂缓该项", previous)
                break
            except PermissionError as exc:
                if previous:
                    _hold(db, item, "连续两项被系统拒绝访问，请检查文件权限和安全软件报告", previous)
                    break
                error = str(exc) or "系统拒绝访问"
                lib.finish(db, item, "failed", error)
                previous_denial = (item["job"], item["revision"], error)
            except Exception as exc:
                lib.finish(db, item, "failed", str(exc) or type(exc).__name__)
            else:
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
    deferred = _deferred(lib.home_of(db))
    rows = {m["id"]: {k: m[k] for k in ("id", "title", "ep", "mode", "duration", "pos", "urgent", "track")}
            | {"jobs": [], "asr": json.loads(m["subs"]) == lib.ASR,
               "portrait_kind": (info := json.loads(m["info"])).get("portrait_kind"),
               "visual_type": info.get("visual_type", "general")} for m in db.execute(
                "SELECT * FROM media WHERE pos IS NOT NULL OR ? ORDER BY pos IS NULL,pos,id", (archived,))}
    failures, blocked = [], []
    for job in db.execute("""SELECT j.*,json_extract(r.provenance, '$.focus') focus FROM jobs j
            LEFT JOIN runs r ON j.version=r.version WHERE j.parent IS NULL OR
            EXISTS(SELECT 1 FROM jobs p WHERE p.version=j.parent) ORDER BY j.id"""):
        row = rows.get(job["media"])
        if not row:
            continue
        state = job["state"]
        layer = job["layer"]
        if layer == "portraits" and state == "missing":
            continue
        kind = "asr" if row["asr"] and layer == "subtitles" else layer
        if kind in deferred and (state == "pending" or state == "running" and not active):
            state = "deferred"
        lo = job["lo"] or 0.
        hi = job["hi"] or row["duration"]
        span = hi - lo
        through = max(0., min(job["cursor"] - lo, span))
        if state == "blocked" and row["pos"] is not None:
            blocked.append(row["id"])
        extra = {}
        if recheck.is_automatic(job):
            plan = json.loads(job["focus"]) if job["focus"] else None
            if not job["version"] and state in progress.BUSY:
                plan = recheck.pending_plan(db, {**job, "mode": row["mode"]})
                if not plan:
                    extra["skip"] = True
            if plan:
                ranges = plan["ranges"]
                extra.update(method="focused", shots=len(ranges))
                through = sum(max(0., min(b, job["cursor"]) - a) / (b - a) for a, b in ranges)
                span = len(ranges)
            else:
                extra["method"] = "legacy"
        entry = {"job": job["id"], "layer": layer, "kind": kind, "state": state,
                 "review": bool(job["parent"]), "range": [lo, hi], "count": job["done"],
                 "through": job["cursor"], "elapsed": job["elapsed"],
                 "progress": progress.fraction(through, span, state in progress.FINISHED),
                 "version": job["version"], "error": job["error"], **extra}
        row["jobs"].append(entry)
        if state == "failed":
            # A review starts at lo even before its first record is saved.
            entry["partial"] = job["done"] > 0
            failures.append({"id": row["id"], **entry})
    totals = progress.summarize(rows.values(), blocked)
    ready = [row["id"] for row in rows.values() if row["pos"] is not None and row["id"] not in blocked
             and any(j["state"] in ("pending", "running") for j in row["jobs"])]
    return {"worker": active, "intent": intent, "ready": ready, "interrupted": not active and any(
        j["state"] == "running" for row in rows.values() for j in row["jobs"]),
        **totals, "deferred": deferred,
        "last_error": lib.get(db, "last_error"), "failures": failures, "blocked": blocked,
        "items": list(rows.values())}
