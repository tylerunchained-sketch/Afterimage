"""External prompts in the desktop, request formats, probes and resumable queue."""
import json
import os
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from afterimage import (
    desktop,
    models,
    pipeline,
    preferences,
    providers,
    visual_prompts,
    worker,
)
from afterimage import library as lib
from afterimage.__main__ import doctor

from .test_storage import SyntheticLibrary, jpeg

LOCAL = {"model": "fixture", "base_url": "http://127.0.0.1:9001/v1"}
MEDIA = [(20.002, b"first"), (21.7, b"second")]
OK = b'{"choices":[{"message":{"content":"OK"}}]}'


def pack(**changes):
    return {"version": 1, "common": "共同要求（{count}张）", "numbered": True,
            "tasks": {k: f"任务 {k}" for k in lib.VISUAL_TYPES},
            "motion": "动作提示", "detail": "高清提示", "first_pass": "首遍要求", "review": "复核要求",
            "concise": "精简要求", **changes}


class VisualPrompts(SyntheticLibrary):
    def setUp(self):
        super().setUp()
        self.file = self.root / "独立 提示词.json"
        self.spec = dict(LOCAL, prompt_files={"fixture": str(self.file), "idle": str(self.root / "offline.json")})
        self.write()

    def write(self, **changes):
        self.file.write_text(json.dumps(pack(**changes), ensure_ascii=False), "utf-8-sig")

    def test_distributed_examples_work_under_an_unrelated_model_alias(self):
        examples = list((Path(__file__).resolve().parents[1] / "prompts").glob("*.json"))
        self.assertTrue(examples)
        for path in examples:
            spec = models.mount(dict(LOCAL, prompt_files={"fixture": str(path)}))
            for kind in lib.VISUAL_TYPES:
                with self.subTest(file=path.name, kind=kind), patch.dict(models.VISUAL, clear=True):
                    body = models.build_request(spec, "visual", 20, 23, MEDIA, visual_type=kind)
                    self.assertNotIn("{count}", str(body))
                    self.assertNotIn(path.name, str(body))
                    self.assertIn("1.700", str(body))
                    review = models.build_request(spec, "visual", 20, 23, MEDIA, True, visual_type=kind)
                    self.assertIn("1.700", str(review))

    def test_independent_first_pass_wording_and_frame_labels_do_not_leak_into_other_routes(self):
        overrides = {"live": {"text": "真人原样 {count}", "numbered": False},
                     "storyboard": {"text": "分镜原样"},
                     "motion": {"text": "动作原样"}}
        self.write(first_pass_overrides=overrides)
        bound = models.mount(self.spec)

        def parts(task, focus=None, review=False):
            body = models.build_request(bound, "visual", 20, 23, MEDIA, review, visual_type=task, visual_focus=focus)
            return [p["text"] for p in body["messages"][0]["content"] if p["type"] == "text"]

        self.assertEqual(parts("live"), ["片段时长 3.000 秒。\n真人原样 2\n各图在片段内的秒数依次为 0.002、1.700。"])
        self.assertEqual(parts("storyboard")[-1], "片段时长 3.000 秒。\n分镜原样")
        self.assertEqual(parts("animation", "motion")[-1], "片段时长 3.000 秒。\n动作原样")
        self.assertIn("图1（片段内0.002秒）", parts("live", "detail"))
        self.assertIn("任务 live\n高清提示\n首遍要求", parts("live", "detail")[-1])
        self.assertIn("任务 live\n复核要求", parts("live", review=True)[-1])
        self.assertNotIn("真人原样", str(parts("live", review=True)))
        overrides["live"]["numbered"] = True
        self.write(first_pass_overrides=overrides)
        for task, review, changes in (("live", False, True), ("live", True, False), ("animation", False, False)):
            old, new = [models.identify(s, visual_type=task, review=review) for s in (bound, self.spec)]
            self.assertEqual(old != new, changes)

    def test_invalid_first_pass_variants_do_not_fall_back_to_builtin(self):
        for bad in ([], {"other": {"text": "x"}}, {"live": "x"}, {"live": {}}, {"live": {"text": ""}},
                    {"motion": {"text": "x", "numbered": 1}}, {"detail": {"text": "x", "options": {}}}):
            self.write(first_pass_overrides=bad)
            with self.subTest(bad=bad), self.assertRaises(models.LocalModelUnavailable):
                models.mount(self.spec)

    def test_round_trip_between_two_mounted_models_and_no_extra_style_from_the_application(self):
        other = self.root / "second.json"
        other.write_text(json.dumps({"version": 1, "tasks": {k: "另一套" for k in lib.VISUAL_TYPES}}), "utf8")
        both = dict(self.spec, prompt_files={"fixture": str(self.file), "new": str(other)})
        for key in ("fixture", "new", "fixture"):
            spec = dict(both, model=key)
            body = models.build_request(spec, "visual", 20, 23, MEDIA, review=True)
            prompt = body["messages"][0]["content"][-1]["text"]
            if key == "new":
                self.assertEqual(prompt, "片段时长 3.000 秒。\n另一套\n各图在片段内的秒数依次为 0.002、1.700。")
                with self.assertRaisesRegex(ValueError, "concise"):
                    models.validate({"visual": dict(spec, prompt_style="concise")}, files=True)
            else:
                self.assertIn("共同要求", prompt)
                self.assertNotIn("另一套", prompt)

    def test_selects_only_explicit_bindings_and_never_sends_file_metadata(self):
        other = dict(self.spec, model="other")
        self.assertEqual(models.identify(other), models.identify(dict(LOCAL, model="other")))
        for task in lib.VISUAL_TYPES:
            for review in (True, False):
                with self.subTest(task=task, review=review):
                    def request(spec, task=task, review=review):
                        return models.build_request(spec, "visual", 20, 23, MEDIA, review, visual_type=task)
                    self.assertEqual(request(other)["messages"], request(LOCAL)["messages"])
                    body = request(dict(self.spec, prompt_style="concise"))
                    parts = body["messages"][0]["content"]
                    self.assertEqual([p["text"] for p in parts[:-1] if "text" in p],
                                     ["图1（片段内0.002秒）", "图2（片段内1.700秒）"])
                    self.assertEqual(parts[-1]["text"], "片段时长 3.000 秒。\n共同要求（2张）\n"
                                     f"任务 {task}\n" + ("复核要求" if review else "首遍要求") + "\n精简要求")
                    self.assertNotIn(self.file.name, str(body))
                    self.assertNotIn("prompt_files", str(body))
                    self.assertNotIn("offline", str(body))
        for kind in ("audio", "asr"):
            base = models.build_request(LOCAL, kind, 0, 2, b"audio")
            self.assertEqual(base, models.build_request(models.mount(self.spec), kind, 0, 2, b"audio"))

    def test_validation_before_sending(self):
        for bad in (None, 2, [], {"fixture": False}, {"": str(self.file)}, {"fixture": "relative.json"},
                    {"fixture": "https://invalid.example/file"}, {"fixture": "//share/path/a.json"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                models.validate({"visual": dict(LOCAL, prompt_files=bad)})
        with self.assertRaises(ValueError):
            models.validate({"asr": self.spec})
        with self.assertRaisesRegex(models.LocalModelUnavailable, "声音提示词"):
            models.validate({"audio": self.spec}, files=True)
        for invalid in (b"\xff", b"[]", b"{", b'{"version":1,"version":1}', json.dumps(pack(version=True)),
                        json.dumps(pack(version=2)), json.dumps(pack(numbered=1)), json.dumps(pack(detail=123)),
                        json.dumps(pack(review=" ")), json.dumps(pack(tasks={"general": "one"})),
                        json.dumps(pack(tasks=dict(pack()["tasks"], general=None))),
                        json.dumps(pack(options={"api": "frames"})), json.dumps(pack(common="\ud800"))):
            with self.subTest(invalid=invalid), patch.object(models, "_request") as post:
                self.file.write_bytes(invalid if isinstance(invalid, bytes) else invalid.encode())
                with self.assertRaises(models.LocalModelUnavailable):
                    models.validate({"visual": self.spec}, files=True)
                with self.assertRaises(models.LocalModelUnavailable):
                    models.Engine().ask(self.spec, "visual", 20, 23, MEDIA, lambda: None)
                post.assert_not_called()
        self.file.unlink()
        models.validate({"visual": self.spec, "defer": ["visual"]}, files=True)
        models.validate({"visual": dict(self.spec, model="other")}, files=True)
        with self.assertRaises(models.LocalModelUnavailable):
            doctor(self.home, {"visual": self.spec})
        self.assertIs(pipeline.resolve({"visual": self.spec, "audio": LOCAL}, "asr"), LOCAL)

    def test_numbering_and_transport_variants_preserve_order(self):
        images = [*MEDIA, (22.1, b"third"), (22.22, b"last")]
        for api in ("chat", "frames", "responses"):
            spec = dict(self.spec, api=api, image_layout="images_first")
            body = models.build_request(spec, "visual", 20, 23, images)
            parts = body["messages"][0]["content"]
            expected = [p["image_url"]["url"] for p in parts if "image_url" in p]
            wire = providers.adapt(spec, body, images)
            parts = wire.get("messages", wire.get("input"))[0]["content"]
            if api == "frames":
                self.assertEqual(parts[0]["video"], expected)
            elif api == "responses":
                self.assertEqual([p["image_url"] for p in parts[:-1]], expected)
            else:
                self.assertEqual([p["image_url"]["url"] for p in parts[:-1]], expected)
            self.assertIn("图4（片段内2.220秒）", parts[-1]["text"])
            self.assertIn("共同要求（4张）", parts[-1]["text"])
        self.write(numbered=False, common='保留 {path} %KEY% {"k":1}')
        req = models.build_request(self.spec, "visual", 20, 23, MEDIA)
        self.assertIn('保留 {path} %KEY% {"k":1}', str(req["messages"]))
        self.assertIn("0.002、1.700", str(req["messages"]))

    def test_only_the_request_changes_when_editing_a_pack(self):
        managed = dict(self.spec, command=[str(self.side), "{port}"])
        managed.pop("base_url")
        engine = models.Engine()
        self.addCleanup(engine.close)
        with patch.object(models, "Child") as launch, patch.object(models, "_request", return_value=OK) as req:
            launch.return_value.proc.poll.return_value = None
            engine.ask(managed, "visual", 20, 23, MEDIA, lambda: None)
            self.assertIn("共同要求", str(req.call_args.args[2]))
            self.write(common="切换新要求")
            engine.ask(managed, "visual", 20, 23, MEDIA, lambda: None)
            self.assertIn("切换新要求", str(req.call_args.args[2]))
            launch.assert_called_once()
            launch.return_value.close.assert_not_called()

    def test_snapshot_and_identity(self):
        cfg = {"visual": self.spec}
        bound = pipeline.resolve(cfg, "visual")
        before = models.identify(bound)
        self.assertEqual(models.identify(self.spec), before)
        self.assertNotIn(self.file.name, str(before))
        self.assertEqual(doctor(self.home, cfg)["models"]["visual"]["prompt_file"], self.file.name)
        self.file.write_text(json.dumps(pack(), indent=4), "utf-8")
        self.assertEqual(models.identify(self.spec), before)
        moved = self.root / "different.json"
        moved.write_bytes(self.file.read_bytes())
        self.assertEqual(models.identify(dict(LOCAL, concurrency=2, prompt_files={"fixture": str(moved)})), before)
        self.write(motion="不同的动作要求")
        self.assertNotEqual(models.identify(self.spec), before)
        self.assertEqual(models.identify(bound), before)
        self.file.unlink()
        self.assertIn("共同要求", str(models.build_request(bound, "visual", 20, 23, MEDIA)))
        with self.assertRaises(models.LocalModelUnavailable):
            pipeline.resolve(cfg, "visual")

    def test_motion_and_detail_add_to_preset_without_builtin_wording(self):
        for task, facts, suffix in (("animation", {"changes": [1, 2]}, "动作提示"),
                                    ("animation", {"detail_at": 20}, "高清提示"),
                                    ("live", {"detail_at": 20}, "高清提示"),
                                    ("storyboard", {"detail_at": 20}, ""),
                                    ("live_storyboard", {"detail_at": 20}, "")):
            with patch.object(models, "_request", return_value=OK) as req:
                out = pipeline.analyze(models.Engine(), self.spec, "visual", 20, 23, MEDIA,
                                       facts, lambda: None, visual_type=task)
                text = req.call_args.args[2]["messages"][0]["content"][-1]["text"]
                self.assertIn(f"任务 {task}\n", text)
                self.assertNotIn(models.VISUAL[task], text)
                self.assertNotIn(models.VISUAL["detail"], text)
                if suffix:
                    self.assertIn(suffix, text)
                else:
                    self.assertNotIn("高清提示", text)
                self.assertEqual(out["raw"], "OK")
                self.assertEqual(out["prompt_pack"], visual_prompts.load(self.file).fingerprint())

    def test_queued_job_reads_once_even_when_file_changes_between_requests(self):
        mid = self.add()
        lib.edit(self.db, mid, visual_type="animation")
        models.save(self.home, {"visual": dict(self.spec, concurrency=2)})
        calls = []

        def windows(*args):
            for i in range(4):
                yield i, i+1, [(i, jpeg("blue"))], {"cuts": [], "changes": [1, 2]}

        def reply(url, timeout, body, *args, **kwargs):
            calls.append(body["messages"][0]["content"][-1]["text"])
            if len(calls) == 1:
                self.write(motion="新提示")
            return OK

        with patch.object(visual_prompts, "load", wraps=visual_prompts.load) as load, \
                patch.object(models, "_request", side_effect=reply), patch.object(pipeline, "windows", windows):
            status = worker.start(self.db, foreground=True)
            self.assertFalse(status["failures"], status)
            self.assertEqual(load.call_count, 1)
            self.assertEqual(len(calls), 4)
            self.assertTrue(all("动作提示" in text for text in calls))
            provenance = self.db.execute("SELECT provenance FROM runs WHERE layer='visual'").fetchone()[0]
            self.assertNotIn(self.file.name, provenance)
            self.assertNotIn("动作提示", provenance)
            self.assertNotIn("新提示", provenance)
            self.assertIn("visual_instructions", json.loads(provenance))

    def test_only_relevant_edits_start_a_fresh_run(self):
        mid = self.add()
        lib.edit(self.db, mid, visual_type="animation")
        models.save(self.home, {"visual": self.spec})
        starts = []

        def interrupted(item, kind, params, check, start, stop, boundaries):
            starts.append(start)
            yield start, start+1, [(start, jpeg("blue"))], {"changes": [.2, .4]}
            raise RuntimeError("中断")

        def step():
            lib.retry(self.db, mid)
            self.assertTrue(worker.start(self.db, foreground=True)["failures"])
            return self.db.execute("SELECT version FROM jobs WHERE layer='visual'").fetchone()[0]

        with patch.object(pipeline, "windows", interrupted), patch.object(models, "_request", return_value=OK) as post:
            first = step()
            self.write(tasks=dict(pack()["tasks"], live="真人改写"), review="更新复核", concise="改动精简")
            self.assertEqual(step(), first)
            self.write(motion="动作改写")
            self.assertNotEqual(step(), first)
            self.assertIn("动作改写", str(post.call_args.args[2]))
            self.assertEqual(starts, [0, 1., 0])
            self.assertEqual(self.db.execute("SELECT count(*) FROM notes WHERE version=?", (first,)).fetchone()[0], 2)
            self.write()
            self.assertEqual(step(), first)
            self.assertEqual(starts[-1], 2.)

    def test_review_is_independent_with_the_same_selected_preset(self):
        mid = self.add()
        lib.edit(self.db, mid, visual_type="live")
        models.save(self.home, {"visual": self.spec})
        calls = []

        def segments(item, kind, params, check, start, stop, boundaries):
            calls.append((start, stop))
            if item["parent"]:
                yield start, stop, [(start, jpeg("blue"))], {"cuts": []}
            else:
                yield 0, 4, [(0, jpeg("red")), (2.1, jpeg("blue"))], {"cuts": [2.]}

        raw = "图1：红色。\n图2：蓝色。\n需复核：图2标牌上写的文字？"
        answer = lib.pack({"choices": [{"message": {"content": raw}, "finish_reason": "stop"}]}).encode()
        with patch.object(pipeline, "windows", segments), patch.object(models, "_request",
                                                                       side_effect=[answer, OK]) as post:
            report = worker.start(self.db, foreground=True)
            self.assertFalse(report["failures"], report)
            self.assertEqual(calls, [(0., 4.), (2., 4.)])
            first, review = [str(call.args[2]["messages"]) for call in post.call_args_list]
            self.assertIn("任务 live", first)
            self.assertIn("首遍要求", first)
            self.assertIn("任务 live", review)
            self.assertIn("复核要求", review)
            self.assertNotIn("首遍要求", review)
            self.assertNotIn("标牌", review)
            row = self.db.execute("SELECT body FROM notes JOIN runs USING(version) WHERE parent IS NULL").fetchone()
            self.assertEqual(json.loads(row[0])["raw"], raw)

    def test_bad_mount_holds_prior_checkpoint_then_recovers(self):
        mid = self.add()
        models.save(self.home, {"visual": self.spec})
        checkpoints = []

        def segments(item, kind, params, check, start, stop, boundaries):
            checkpoints.append(start)
            if not start:
                yield 0, 1, [(0, jpeg("red"))], {"cuts": []}
                raise RuntimeError("中断")
            yield 1, 4, [(1, jpeg("blue"))], {"cuts": []}

        def current():
            return tuple(self.db.execute("SELECT version,done,cursor FROM jobs WHERE media=? AND layer='visual'",
                                         (mid,)).fetchone())

        with patch.object(pipeline, "windows", segments), patch.object(models, "_request", return_value=OK) as send:
            self.assertTrue(worker.start(self.db, foreground=True)["failures"])
            first = current()
            self.assertEqual(first[1:], (1, 1.))
            self.file.write_text("{", "utf8")
            lib.retry(self.db, mid)
            self.assertIn("提示词", worker.start(self.db, foreground=True)["last_error"])
            self.assertEqual(current(), first)
            self.assertEqual(send.call_count, 1)
            self.write()
            self.assertFalse(worker.start(self.db, foreground=True)["failures"])
            self.assertEqual(current(), (first[0], 2, 4.))
            self.assertEqual(checkpoints, [0, 1.])


class PromptSettings(SyntheticLibrary):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_model_page_changes_only_the_selected_binding_until_saved(self):
        old = self.root / "inactive.json"
        path = self.root / "new pack.json"
        path.write_text(json.dumps(pack()), "utf8")
        cfg = {"visual": dict(LOCAL, concurrency=3, options={"seed": 17}, prompt_files={"alt": str(old)}),
               "defer": ["audio"]}
        models.save(self.home, cfg)
        w = desktop.Window(self.home)
        self.addCleanup(w.db.close)
        self.addCleanup(w.close_panel)
        page = w.models
        filename, clear, pick = page.prompt_rows["visual"]
        self.assertFalse(clear.isEnabled())
        with patch.object(preferences.QFileDialog, "getOpenFileName", return_value=(str(path), "")):
            pick.click()
        self.assertEqual(filename.text(), path.name)
        self.assertTrue(clear.isEnabled())
        self.assertEqual(models.settings(self.home), cfg)
        page.save()
        saved = models.settings(self.home)
        self.assertEqual(saved["visual"]["prompt_files"], {"alt": str(old), "fixture": str(path)})
        dlg = preferences.ConnectionDialog(page, "visual", saved["visual"])
        dlg.url.setText("http://127.0.0.1:9002/v1")
        dlg.model.setText("alt")
        self.assertEqual(visual_prompts.selected(dlg.spec()), str(old))
        clear.click()
        page.save()
        self.assertEqual(models.settings(self.home), cfg)
        self.assertTrue(path.exists())
