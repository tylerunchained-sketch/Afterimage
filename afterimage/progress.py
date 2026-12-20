"""Queue estimates from like-for-like observations. Unmeasured later stages stay explicit."""
from collections import defaultdict

ORDER = ("subtitles", "visual", "visual_review", "audio", "audio_review", "asr", "portraits")
NAMES = {"subtitles": "读取字幕", "visual": "画面首遍", "visual_review": "画面复核",
         "audio": "听取原声", "audio_review": "声音复核", "asr": "原声听写", "portraits": "建立角色索引"}
BUSY = ("pending", "running")
FINISHED = ("done", "missing", "noted")


def fraction(covered, total, complete):
    """Reserve 100% for completed work, even when the missing tail rounds away."""
    if not total:
        return 0.
    return 1. if complete else min(.9999, round(covered / total, 4))


def _group(row, job):
    preset = row.get("visual_type", "general") if job["kind"] == "visual" else None
    return job["stage"], row["mode"], job.get("method"), preset


def summarize(rows, blocked):
    samples = defaultdict(lambda: [0., 0., 0])
    seconds, unmeasured, running = 0., set(), None
    total = done = 0.
    complete = True
    pending_text = pending_models = False
    for row in rows:
        for job in row["jobs"]:
            part = job["kind"] + ("_review" if job["review"] else "")
            job["stage"] = part
            job["units"] = job.get("shots") or job["range"][1] - job["range"][0]
            if (row["pos"] is not None and job["elapsed"] and job["progress"]
                    and job["state"] not in ("missing", "noted")):
                data = samples[_group(row, job)]
                data[0] += job["elapsed"]
                data[1] += job["progress"] * job["units"]
                data[2] += job["count"]
            if job["state"] == "running" and row["pos"] is not None and not job.get("skip"):
                running = (row["id"], part)
    for row in rows:
        stages = {}
        active = row["pos"] is not None and row["id"] not in blocked
        row_total = row_done = 0.
        row["noted"] = 0
        for job in row["jobs"]:
            units = job.pop("units")
            if job["state"] == "noted" or job.get("skip"):
                row["noted"] += 1
                continue
            if job["state"] == "missing":
                continue
            part = job["stage"]
            stage = stages.setdefault(part, {"total": 0, "done": 0, "pending": 0, "elapsed": 0.,
                                              "eta": 0., "weight": 0., "covered": 0.})
            stage["total"] += 1
            stage["done"] += int(job["state"] == "done")
            stage["elapsed"] += job["elapsed"]
            span = job["range"][1] - job["range"][0]
            weight = 1. if job["review"] else span
            stage["weight"] += weight
            stage["covered"] += weight * job["progress"]
            if part != "subtitles":
                row_total += span
                row_done += span * job["progress"]
            if job["state"] not in BUSY:
                continue
            stage["pending"] += 1
            if part == "subtitles":
                # Plain subtitle imports are never timed by the model. Don't let an untimed
                # sidecar block otherwise measured queue estimates or report a fictitious zero.
                pending_text |= active
                stage["eta"] = None
                continue
            pending_models |= active
            # A long action sequence and a quiet dialogue can cost very different
            # amounts even with the same preset. Use the active film once measured.
            if part == "visual" and job["count"] >= 3 and job["progress"] and job["elapsed"]:
                elapsed, covered, count = job["elapsed"], job["progress"] * units, job["count"]
            else:
                elapsed, covered, count = samples[_group(row, job)]
            if covered and count >= 3:
                eta = (1 - job["progress"]) * units * elapsed / covered
                job["eta"] = round(eta)
                if stage["eta"] is not None:
                    stage["eta"] += eta
                if active:
                    seconds += eta
            else:
                stage["eta"] = None
                if active:
                    unmeasured.add(part)
        row["stages"] = {k: stages[k] for k in ORDER if k in stages}
        for stage in row["stages"].values():
            stage["progress"] = fraction(stage.pop("covered"), stage.pop("weight"), stage["done"] == stage["total"])
            stage["elapsed"] = round(stage["elapsed"], 2)
            if stage["eta"] is not None:
                stage["eta"] = round(stage["eta"])
        if not row_total and "subtitles" in stages:
            row_total, row_done = 1., stages["subtitles"]["progress"]
        finished = all(j["state"] in FINISHED for j in row["jobs"])
        row["progress"] = fraction(row_done, row_total, finished)
        if row["pos"] is not None:
            complete &= finished
            total += row_total
            done += row_done
    if pending_text and not pending_models:
        unmeasured.add("subtitles")
    return {"progress": fraction(done, total, complete), "pending_text": pending_text,
            "eta": None if unmeasured or blocked else round(seconds),
            "estimated_seconds": round(seconds), "unmeasured": [k for k in ORDER if k in unmeasured],
            "current": {"id": running[0], "stage": running[1]} if running else None}


def stage_in_view(report):
    """Mirror the worker's priority order for a saved queue with no active request."""
    current = report["current"]
    if current:
        row = next(r for r in report["items"] if r["id"] == current["id"])
        return row, current["stage"]
    options = []
    for row in report["items"]:
        if row["id"] not in report["ready"]:
            continue
        for part, stage in row["stages"].items():
            if stage["pending"]:
                layer = ORDER.index(part.removesuffix("_review"))
                options.append(((-row["urgent"], row["pos"] if row["urgent"] else 0, layer,
                                 row["pos"], ORDER.index(part)), row, part))
                break
    return min(options, key=lambda item: item[0])[1:] if options else (None, None)
