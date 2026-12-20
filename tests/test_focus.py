import json
from unittest.mock import Mock, patch

import av
import numpy as np

from afterimage import library as lib, models, pipeline, progress, reader, recheck, sampling, worker
from afterimage.__main__ import execute, parser
from .test_storage import SyntheticLibrary, jpeg


class FocusTests(SyntheticLibrary):
    def test_visual_estimates_respect_preset_and_current_film(self):
        def sample(n, preset, elapsed, *, kind="visual", review=False, archived=False):
            fraction = 1. if n < 3 else .25 if elapsed else 0.
            job = {"kind": kind, "review": review, "range": [0, 100], "elapsed": elapsed,
                   "count": 4 if elapsed else 0, "progress": fraction,
                   "state": "done" if fraction == 1. else "pending"}
            return {"id": n, "pos": None if archived else n, "mode": "standard",
                    "visual_type": preset, "jobs": [job]}

        for review in (False, True):
            rows = [sample(1, "storyboard", 90, review=review),
                    sample(2, "live_storyboard", 180, review=review, archived=True),
                    sample(3, "live_storyboard", 0, review=review)]
            self.assertIsNone(progress.summarize(rows, [])["eta"])
            rows[1]["pos"] = 2
            self.assertEqual(progress.summarize(rows, [])["eta"], 180)
        # A measured first pass must not inherit another film's running speed.
        rows = [sample(1, "storyboard", 90), sample(3, "storyboard", 5)]
        rows[1]["jobs"][0]["state"] = "running"
        self.assertEqual(progress.summarize(rows, [])["eta"], 15)
        # Audio stays independent of the visual preset.
        rows = [sample(1, "storyboard", 30, kind="audio"), sample(3, "live", 0, kind="audio")]
        self.assertEqual(progress.summarize(rows, [])["eta"], 30)

    def test_failed_tail_does_not_round_to_complete(self):
        mid = self.add()
        self.db.execute("UPDATE media SET duration=3600 WHERE id=?", (mid,))
        self.db.execute("UPDATE jobs SET state='done',cursor=3600 WHERE media=?", (mid,))
        for kind in ("audio", "subtitles"):
            self.db.execute("UPDATE jobs SET state='failed',cursor=3599.9 WHERE media=? AND layer=?", (mid, kind))
            report = worker.status(self.db)
            row, = report["items"]
            failed, = [j for j in row["jobs"] if j["state"] == "failed"]
            for section in (failed, row["stages"][kind], row, report):
                self.assertLess(section["progress"], 1.)
                self.assertGreater(section["progress"], .99)
            self.db.execute("UPDATE jobs SET state='done',cursor=3600 WHERE media=?", (mid,))
            self.assertEqual(worker.status(self.db)["progress"], 1.)

    def test_negation_new_shot_vs_list_of_doubts_and_duration(self):
        def plan(raw):
            result = recheck.plan({"raw": raw, "cuts": [12]}, "deep", 10, 14, [10, 13])
            return result and result["ranges"]
        for text in ("没有需复核的文字", "无明显需复核的动作细节", "未发现需复核内容"):
            self.assertIsNone(plan(text))
        self.assertEqual(plan("标签\n无\n需复核\n图2表情"), [[12, 14]])
        self.assertEqual(plan("镜头1：看纸条。\n需复核：第1图纸条文字\n镜头2：人物转身离开。"), [[10, 12]])
        self.assertEqual(plan("需复核：镜头一：纸条文字看不清\n镜头二：目光模糊"), [[10, 12], [12, 14]])
        self.assertEqual(plan("需复核：持续约1秒的手部动作模糊"), [[10, 12], [12, 14]])
        self.assertEqual(plan("需复核：1秒处文字看不清"), [[10, 12]])

    def test_text_import_does_not_block_other_measured_estimates(self):
        def job(kind, count, state):
            return dict(kind=kind, review=False, state=state, count=count,
                        progress=float(state == "done"), elapsed=count*2., range=[0, 100])
        rows = [dict(id=i, mode="standard", pos=i, urgent=i == 1,
                     jobs=[job(layer, 5 if i==1 and layer!="subtitles" else 0, "done" if i==1 else "pending")
                           for layer in lib.LAYERS]) for i in (1, 2)]
        report = progress.summarize(rows, [])
        self.assertEqual(report["eta"], 20)
        self.assertTrue(report["pending_text"])
        self.assertFalse(report["unmeasured"])
        rows[1]["jobs"] = [job("subtitles", 0, "pending")]
        self.assertIsNone(progress.summarize(rows, [])["eta"])

    def test_local_change_is_a_hint_not_an_observation(self):
        still = np.zeros((46, 80), dtype="uint8")
        hand = still.copy()
        hand[1:12, 20:30] = 220
        flash = np.full_like(hand, 220)
        def pick(arrays):
            return [sampling.Sample(i, av.VideoFrame.from_ndarray(a, format="gray"), 0)
                    for i, a in enumerate(arrays)]
        clip = pick([still, hand, still])
        self.assertEqual(sampling.local_changes(clip, []), [1, 2])
        self.assertFalse(sampling.local_changes(clip, [1, 2]))
        self.assertFalse(sampling.local_changes(pick([still, flash]), []))
        def reply(*args, **kwargs):
            return {"raw": "白色物件", "elapsed": .1}
        engine = Mock()
        engine.ask.side_effect = reply
        for style, expected in (("animation", "motion"), ("general", "general"), ("live", "live")):
            result = pipeline.analyze(engine, {"model": "fixture"}, "visual", 0, 3, [], {"changes": [1, 2]},
                                      lambda: None, visual_type=style)
            self.assertEqual(result["visual_prompt"], expected)
            self.assertEqual(result["raw"], "白色物件")
            self.assertFalse(result["flags"])
        result = pipeline.analyze(engine, {"model": "fixture"}, "visual", 0, 3, [],
                                  {"detail_at": 0, "changes": [1,2]}, lambda: None, visual_type="animation")
        self.assertEqual(result["visual_prompt"], "detail")

    def test_targeting_and_ambiguous_references(self):
        self.assertEqual(list(pipeline._spans([[1, 3], [3, 5], [8, 9]])), [(1, 5), (8, 9)])
        def target(reason, mode="standard"):
            raw = "画面：蓝色背景\n需复核：" + reason
            obj = {"raw": raw, "cuts": [11, 12]}
            plan = recheck.plan(obj, mode, 10, 13, [10., 10.5, 11., 11.5, 12., 12.5])
            return plan["ranges"] if plan else []
        for reason in ("无", "无明显模糊细节。", "手中物体完全被遮挡", "人物身份"):
            self.assertFalse(target(reason, "deep"))
        self.assertFalse(target("第三张图，蓝色物件的材质"))
        self.assertEqual(target("第三张图，蓝色物件的材质", "deep"), [[11, 12]])
        self.assertEqual(target("第3图，文字看不清"), [[11, 12]])
        self.assertEqual(target("图1、图5的表情"), [[10, 11], [12, 13]])
        self.assertEqual(target("1.05秒的手势"), [[11, 12]])
        for reason in ("第1至6图的动作", "图一到图五的动作", "表情变化", "镜头四的手势"):
            self.assertEqual(target(reason), [[10, 11], [11, 12], [12, 13]])
        self.assertTrue(recheck.plan({"raw": "截断", "flags": ["输出未完"]}, "standard", 0, 1, []))

    def test_modes_preserve_first_pass_and_manual_review(self):
        self.assertEqual([sampling.profile(m, "visual")["frames"] for m in lib.MODES], [6, 8])
        self.assertEqual([sampling.profile(m, "visual", True)["frames"] for m in lib.MODES], [7, 9])
        self.assertFalse(recheck.is_automatic(dict(layer="visual", reason="manual", parent="test")))
        for mode, expected in (("standard", 3), ("deep", 6)):
            mid = self.add(ep=self.serial + 1)
            lib.edit(self.db, mid, mode=mode, visual_type="animation")
            self.record(mid, "blue", "black", "red", "white")
            parent = self.db.execute("SELECT version FROM runs WHERE media=?", (mid,)).fetchone()[0]
            body = lib.pack({"raw": "需复核：图3的文字", "cuts": [1., 2., 3.]})
            self.db.execute("UPDATE notes SET body=? WHERE version=?", (body, parent))
            lib.schedule_review(self.db, mid, "visual", 0, 4, "辨识疑点")
            lib.schedule_review(self.db, mid, "visual", 0, 4)
            lib.schedule_review(self.db, mid, "visual", 0, 4, "自动复核 · 画面文字")
            starts = []
            def fake(item, kind, params, check, start, stop, boundaries=(), *, starts=starts):
                starts.append((start, stop, params["frames"]))
                yield start, stop, [(start, jpeg("purple"))], {"cuts": []}
            def reply(*args, **kwargs):
                self.assertEqual(kwargs["visual_type"], "animation")
                return {"raw": "小字", "elapsed": 1}
            with patch.object(pipeline, "windows", side_effect=fake), \
                    patch.object(models, "settings", return_value={"visual": {"model": "test"}}), \
                    patch.object(models.Engine, "ask", side_effect=reply):
                result = worker.start(self.db, foreground=True)
            self.assertFalse(result["failures"], result)
            self.assertEqual(starts, [(2, 3, expected), (0, 4, 7 if mode == "standard" else 9), (2, 3, expected)])
            self.assertEqual(result["eta"], 0)
            self.assertEqual(result["progress"], 1.)
            self.assertEqual(self.db.execute("SELECT body FROM notes WHERE version=?", (parent,)).fetchone()[0], body)

    def test_legacy_skip_and_type_edit(self):
        mid = self.add()
        self.record(mid, "pink")
        lib.schedule_review(self.db, mid, "visual", 0, 4, "辨识疑点")
        with patch.object(models.Engine, "ask", side_effect=AssertionError):
            report = worker.start(self.db, foreground=True)
        self.assertFalse(report["failures"])
        self.assertEqual(report["items"][0]["noted"], 1)
        self.assertEqual(report["progress"], 1)
        before = [tuple(r) for r in self.db.execute("SELECT * FROM jobs WHERE layer!='visual'")]
        execute(parser().parse_args(["--home", str(self.home), "edit", str(mid), "--type", "live"]))
        self.assertEqual(before, [tuple(r) for r in self.db.execute("SELECT * FROM jobs WHERE layer!='visual'")])
        self.assertEqual(json.loads(lib.medium(self.db, mid)["info"])["visual_type"], "live")
        self.assertEqual(lib.next_task(self.db)["layer"], "visual")
        self.assertEqual(len(reader.versions(self.db, reader.Scope("甲", 1), mid)), 1)
        with self.assertRaises(ValueError):
            lib.edit(self.db, mid, visual_type="unknown")

    def test_old_interruption_keeps_same_run(self):
        self.check_old_resume(self.add(), False)

    def test_started_old_automatic_review_does_not_get_reclassified(self):
        mid = self.add()
        self.record(mid, "orange")
        lib.schedule_review(self.db, mid, "visual", 0, 4, "辨识疑点")
        self.check_old_resume(mid, True)

    def check_old_resume(self, mid, review):
        lib.put(self.db, "intent", "run")
        item = lib.claim(self.db)
        item["sha"] = lib.digest(item["path"])
        spec = {"model": "fixture"}
        prompt = models.build_request(spec, "visual", 0, 1, [], review, visual_type="legacy")
        sampling_cfg = ({"frames": 7, "window": 7.2*.48, "width": 1920, "per_shot": True} if review
                        else {"frames": 6, "window": 7.2, "width": 704})
        provenance = {"revision": 1, "kind": "visual", "mode": "standard", "review": review,
                      "sampling": sampling_cfg,
                      "prompt": lib.key(prompt["messages"]), "boundary_key": lib.key([]), **models.identify(spec)}
        lib.begin_run(self.db, item, provenance)
        with lib.transaction(self.db):
            lib.record(self.db, item, 0, 0, 1, "首条", {"raw": "首条"})
        lib.finish(self.db, item, "pending")
        engine = Mock()
        engine.ask.return_value = {"raw": "续跑", "elapsed": 1}
        resumed = lib.claim(self.db)
        with patch.object(models, "settings", return_value={"visual": spec}), \
                patch.object(pipeline, "windows", return_value=[(1, 4, [(1, jpeg("red"))], {})]) as decode:
            pipeline.process(self.db, self.home, resumed, engine, lambda **_: None)
        self.assertEqual(decode.call_args.args[4], 1)
        self.assertEqual(engine.ask.call_args.kwargs["visual_type"], "legacy")
        self.assertEqual(item["version"], resumed["version"])
        self.assertEqual(item["id"], mid)

    def test_interrupted_focused_review_resumes_only_selected_ranges(self):
        mid = self.add()
        self.record(mid, "red", "blue", "black", "orange")
        self.db.execute("UPDATE notes SET body=?", (lib.pack({"raw": "需复核：图1、图4的文字", "cuts": [1,2,3]}),))
        lib.schedule_review(self.db, mid, "visual", 0, 4, "辨识疑点")
        lib.put(self.db, "intent", "run")
        item = lib.claim(self.db)
        starts = []
        def partial(_item, _kind, params, _check, start, stop, _boundaries):
            self.assertEqual(params["frames"], 3)
            starts.append((start, stop))
            yield start, .5 if start == 0. else stop, [(start, jpeg("green"))], {}
        def interrupt_after_commit(force=False):
            if force:
                raise lib.Interrupted
        engine = Mock()
        engine.ask.side_effect = lambda *a, **kw: {"raw": "第二次观察", "elapsed": 1}
        with patch.object(models, "settings", return_value={"visual": {"model": "fixture"}}), \
                patch.object(pipeline, "windows", side_effect=partial):
            with self.assertRaises(lib.Interrupted):
                pipeline.process(self.db, self.home, item, engine, interrupt_after_commit)
            lib.finish(self.db, item, "pending")
            progress_now = worker.status(self.db)["items"][0]["stages"]["visual_review"]["progress"]
            self.assertEqual(progress_now, .25)
            resumed = lib.claim(self.db)
            pipeline.process(self.db, self.home, resumed, engine, lambda **_: None)
            lib.finish(self.db, resumed, "done")
        self.assertEqual(item["version"], resumed["version"])
        self.assertEqual(starts, [(0., 1.), (.5, 1.), (3., 4.)])
        rows = self.db.execute("SELECT start,end FROM notes WHERE version=? ORDER BY n", (item["version"],))
        self.assertEqual(list(map(tuple, rows)), [(0., .5), (.5, 1.), (3., 4.)])

    def test_stage_estimates_include_unmeasured_work(self):
        def job(kind, done, state, pos, **kw):
            return dict(kind=kind, review=False, state=state, count=done, progress=pos, elapsed=done*2.,
                        range=[0, 100], **kw)
        visual = job("visual", 10, "running", .5)
        audio = job("audio", 0, "pending", 0.)
        later = {**job("visual", 0, "pending", 0.), "review": True, "method": "focused", "shots": 2}
        rows = [dict(id=1, mode="standard", pos=1, urgent=False, jobs=[visual, audio, later])]
        result = progress.summarize(rows, [])
        self.assertEqual(result["unmeasured"], ["visual_review", "audio"])
        self.assertIsNone(result["eta"])
        self.assertEqual(result["estimated_seconds"], 20)
        self.assertEqual(rows[0]["stages"]["visual"]["eta"], 20)
        self.assertEqual(progress.stage_in_view({**result, "items": rows})[1], "visual")

    def test_cost_bounded_reading_and_shot_comparison(self):
        self.record(self.add(), "black", "white", "red", "blue")
        text = "注意细小的变化。" * 25 + "后来伸手。"
        self.db.execute("UPDATE notes SET body=?", (lib.pack({"raw": text, "cuts": [1.], "changes": [2.]}),))
        s = reader.Scope("甲", 1)
        row = reader.query(self.db, s, notes=True)["items"][0]
        self.assertEqual(row["text"], text)
        self.assertEqual(row["cuts"], [1])
        self.assertEqual(row["changes"], [2])
        self.assertNotIn("evidence", row)
        self.assertNotIn("frames", row)
        self.assertNotIn("后来", reader.query(self.db, s)["items"][0]["text"])
        ref = row["ref"]
        cli = ["--home", str(self.home), "compare", ref, "--title", "甲", "--through", "1", "--at", "2"]
        result = execute(parser().parse_args(cli))
        self.assertEqual([f["at"] for f in result["groups"][0]["frames"]], [1., 2., 3.])
        self.assertEqual([g["available"] for g in reader.compare(self.db, s, ref)["groups"]], [1, 3])
        with self.assertRaises(ValueError):
            reader.compare(self.db, reader.Scope("甲", 1, 3.5), ref)
        with self.assertRaises(ValueError):
            reader.compare(self.db, s, ref, 4.)
