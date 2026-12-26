"""Synthetic API contracts. The transport doubles never contact an outside service."""
import json
import os
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QMessageBox

from afterimage import api_keys, desktop, models, pipeline, preferences, providers, worker
from afterimage import library as lib
from afterimage.__main__ import doctor

from .support import FilmCase
from .test_worker import fixture


class Formats(unittest.TestCase):
    def ask(self, kind, spec, reply, samples=5):
        images = [(n + .5, b"jpeg") for n in range(samples)]
        with patch.object(models.http.client, "HTTPSConnection") as transport, patch.dict(
                os.environ, {spec.get("key_env", "FAKE_TEST"): "unit-test-only"}):
            conn = transport.return_value
            conn.getresponse.return_value.status = 200
            conn.getresponse.return_value.read.return_value = json.dumps(reply).encode()
            result = models.Engine().ask(spec, kind, 0., 7., images if kind == "visual" else b"RIFF-test",
                                         lambda: None, visual_type="storyboard")
            method, path, body, headers = conn.request.call_args.args
            self.assertEqual(method, "POST")
            self.assertEqual(headers["Authorization"], "Bearer unit-test-only")
            self.assertNotIn("unit-test-only", str(result))
            return path, body, headers, result

    def test_all_presets_never_mix_media(self):
        for preset in providers.PRESETS:
            for role in preset.models:
                with self.subTest(provider=preset.name, role=role):
                    spec = preset.spec(role)
                    api = spec["api"]
                    reply = {"choices": [{"message": {"content": "observation"}, "finish_reason": "stop"}]}
                    if api == "responses":
                        reply = {"status": "completed", "output": [{"type": "reasoning"},
                                 {"type": "message", "role": "assistant",
                                  "content": [{"type": "output_text", "text": "observation"}]}]}
                    if api in ("transcriptions", "deepseek_asr"):
                        reply = {"text": "observation"}
                    path, body, headers, result = self.ask(role, spec, reply)
                    self.assertEqual(result["raw"], "observation")
                    self.assertEqual(path, "/" + spec["base_url"].split("/", 3)[-1] + providers.PATHS[api]
                                     if spec["base_url"].count("/") > 2 else providers.PATHS[api])
                    if api in ("transcriptions", "deepseek_asr"):
                        self.assertIn("multipart/form-data", headers["Content-Type"])
                        self.assertIn(b'name="file"; filename="clip.wav"', body)
                        self.assertIn(b"RIFF-test", body)
                        self.assertEqual(b'name="model"' in body, api == "transcriptions")
                        self.assertNotIn(b"messages", body)
                    elif role == "visual":
                        self.assertEqual(body.count(b"data:image/jpeg;base64,"), 5)
                        self.assertIn(b"4.500", body)
                        self.assertNotIn(b"input_audio", body)
                        if api == "responses":
                            self.assertFalse(json.loads(body)["store"])
                            self.assertNotIn(b"max_tokens", body)
                        if api == "frames":
                            self.assertEqual(len(json.loads(body)["messages"][0]["content"][0]["video"]), 5)
                    else:
                        self.assertIn(b"input_audio", body)
                        self.assertNotIn(b"image_url", body)

    def test_frames_short_window_and_response_failures(self):
        spec = next(p for p in providers.PRESETS if p.name.startswith("千问")).spec("visual")
        _, body, _, _ = self.ask("visual", spec, {"choices": [{"message": {"content": "frame"}}]}, 3)
        self.assertEqual(body.count(b"data:image/jpeg;base64,"), 3)
        self.assertNotIn(b'"video"', body)
        spec.update(api="responses", options={})
        with self.assertRaises(models.ModelError):
            self.ask("audio", spec, {"status": "failed", "output": []})
        path, body, _, result = self.ask("audio", spec, {
            "status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
            "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "a"}]}]})
        self.assertTrue(path.endswith("/responses"))
        self.assertIn(b"data:audio/wav;base64,", body)
        self.assertEqual(result["finish"], "length")

    def test_wrong_role_or_disabled_remote_rejected_before_send(self):
        spec = providers.PRESETS[0].spec("asr")
        with patch.object(models, "_request") as request:
            for role in ("visual", "audio"):
                with self.assertRaises(ValueError):
                    models.Engine().ask(spec, role, 0, 1, [] if role == "visual" else b"x", lambda: None)
            with self.assertRaises(ValueError):
                models.validate({"asr": dict(spec, allow_remote=False)})
            request.assert_not_called()

    def test_transcription_empty_and_malformed_replies(self):
        for api in ("transcriptions", "deepseek_asr"):
            spec = dict(providers.PRESETS[0].spec("asr"), api=api)
            for value in ("", " ", "\n", " ... ", "…", "\u3000"):
                with self.subTest(api=api, value=value):
                    result = self.ask("asr", spec, {"text": value, "error": None})[-1]
                    self.assertEqual(result["raw"], "[未转写出文字]")
            self.assertEqual(self.ask("asr", spec, {"text": "你好", "error": ""})[-1]["raw"], "你好")
            for invalid in ({}, {"text": None}, {"text": "x", "error": "failed"}):
                with self.assertRaises(models.ModelError):
                    self.ask("asr", spec, invalid)

    def test_invalid_env_key_is_not_a_response_error_or_retried(self):
        spec = providers.PRESETS[0].spec("visual")
        engine = models.Engine()
        with patch.dict(os.environ, OPENAI_API_KEY="mock-value"):
            engine.select(spec, lambda: None)
            for value in ("", "a b", "a\n", " abc", "测试"):
                os.environ["OPENAI_API_KEY"] = value
                with self.subTest(value=value), patch.object(models.http.client, "HTTPSConnection") as conn:
                    with self.assertRaises(ValueError):
                        models.validate({"visual": spec}, files=True)
                    with self.assertRaises(ValueError), patch("time.sleep") as delay:
                        pipeline.observe(engine, spec, "visual", 0, 1, [(0, b"x")], lambda: None)
                    conn.return_value.request.assert_not_called()
                    delay.assert_not_called()

    def test_invalid_urls_and_key_type(self):
        spec = providers.PRESETS[0].spec("visual")
        for url in ("https://example.invalid/a b", "https://example.invalid/\x10", "https://foo\tbar"):
            with self.assertRaises(ValueError):
                models.validate({"visual": dict(spec, base_url=url)})
        spec.pop("key_env")
        with self.assertRaises(ValueError):
            models.validate({"visual": dict(spec, key_dpapi=23)})

    def test_rejected_request_keeps_service_body_private(self):
        spec = providers.PRESETS[0].spec("audio")
        with patch.object(models.http.client, "HTTPSConnection") as transport, patch.dict(
                os.environ, OPENAI_API_KEY="unit-test-only"):
            response = transport.return_value.getresponse.return_value
            response.status = 401
            response.read.return_value = b"provider echoed unit-test-only"
            with self.assertRaisesRegex(models.ModelError, "401") as error:
                models.Engine().ask(spec, "audio", 0, 1, b"wav", lambda: None)
            self.assertNotIn("unit-test-only", str(error.exception))
            response.read.assert_not_called()

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
    def test_pasted_key_bound_to_endpoint(self):
        root = "https://example.invalid/v1"
        spec = {"model": "fixture", "base_url": root, "allow_remote": True,
                "key_dpapi": api_keys.seal("unit-test-only", root)}
        self.assertNotIn("unit-test-only", str(spec))
        self.assertNotIn(spec["key_dpapi"], str(models.identify(spec)))
        self.ask("visual", spec, {"choices": [{"message": {"content": "test"}}]})
        for other in ("https://other.invalid/v1", "https://example.invalid/v2", "http://example.invalid/v1"):
            with self.assertRaises(ValueError):
                models.validate({"visual": dict(spec, base_url=other)}, files=True)


class Selection(FilmCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_parallel_setting_is_visible_and_survives_editing_the_same_endpoint(self):
        w = desktop.Window(self.home)
        self.addCleanup(w.db.close)
        self.addCleanup(w.close_panel)
        page = w.models
        spec = {"model": "fixture", "base_url": "http://127.0.0.1:8100/v1", "concurrency": 3}
        page.editor.setPlainText(json.dumps({"visual": spec}))
        page.save()
        self.assertIn("并发 3", page.rows["visual"][0].text())
        config = models.settings(self.home)
        self.assertEqual(config["visual"], spec)
        dialog = preferences.ConnectionDialog(page, "visual", config["visual"])
        self.assertEqual(dialog.spec()["concurrency"], 3)
        dialog.url.setText("http://127.0.0.1:8101/v1")
        self.assertNotIn("concurrency", dialog.spec())

    def test_qwen_workspace_root_controls_key_and_request(self):
        for name in ("千问 · 国际", "千问 · 北京"):
            for root in ("https://workspace.invalid/compatible-mode/v1", "http://127.0.0.1:9090/v1"):
                d = preferences.ConnectionDialog(None, "visual", {})
                d.source.setCurrentIndex(d.source.findText(name))
                d.url.setText(root)
                d.auth.setCurrentIndex(d.auth.findData("env"))
                spec = d.spec()
                self.assertEqual(spec["base_url"], root)
                self.assertEqual(bool(spec.get("allow_remote")), root.startswith("https"))
                if sys.platform == "win32":
                    d.auth.setCurrentIndex(d.auth.findData("paste"))
                    d.key.setText("test-value")
                    spec = d.spec()
                    models.validate({"visual": spec}, files=True)
                    with patch.object(models, "_request", return_value=b'{"choices":[{"message":{"content":"ok"}}]}') as post:
                        models.Engine().ask(spec, "visual", 0, 1, [(0, b"test")], lambda: None)
                        self.assertEqual(post.call_args.args[0], root + "/chat/completions")
                    d.reject()
                    self.assertFalse(d.key.text())

    def test_defer_unmounted_model_and_reconfirm_on_resume(self):
        w = desktop.Window(self.home)
        self.addCleanup(w.db.close)
        self.addCleanup(w.close_panel)
        page = w.models
        cfg = {"audio": {"command": [str(self.root / "not-installed.exe"), "{port}"], "model": "off"},
               "visual": providers.PRESETS[0].spec("visual"), "defer": ["visual", "audio"]}
        page.editor.setPlainText(json.dumps(cfg))
        with patch.object(QMessageBox, "question", return_value=QMessageBox.No) as confirm, patch.dict(
                os.environ, OPENAI_API_KEY="unit-test"), patch.object(preferences, "error") as error:
            page.save()
            error.assert_not_called()
            confirm.assert_not_called()
            self.assertEqual(models.settings(self.home), cfg)
            page.defer("visual")
            page.save()
            self.assertIn("https://api.openai.com/v1", confirm.call_args.args[2])
            self.assertEqual(models.settings(self.home), cfg)
        with self.assertRaises(ValueError):
            models.validate(dict(cfg, defer=["visual"]), files=True)

    def test_defer_after_claim_then_recover_interrupted_job(self):
        mid = self.add(self.film(audio=False))
        worker.control(self.db, "run")
        item = lib.claim(self.db)
        models.save(self.home, {"defer": ["visual"]})
        self.assertFalse(worker.status(self.db)["interrupted"])
        with self.assertRaises(lib.Interrupted):
            pipeline.process(self.db, self.home, item, None, lambda: None)
        models.save(self.home, fixture(self.root))
        report = worker.status(self.db)
        self.assertTrue(report["interrupted"])
        self.assertEqual(report["ready"], [mid])
        self.assertEqual(worker.start(self.db, foreground=True)["progress"], 1)

    def test_configuration_and_cancelled_save(self):
        w = desktop.Window(self.home)
        self.addCleanup(w.db.close)
        self.addCleanup(w.close_panel)
        page = w.models
        dlg = preferences.ConnectionDialog(page, "audio", {})
        self.assertEqual(dlg.source.findText("DeepSeek"), -1)
        dlg = preferences.ConnectionDialog(page, "visual", {})
        dlg.source.setCurrentIndex(dlg.source.findText("DeepSeek"))
        dlg.auth.setCurrentIndex(dlg.auth.findData("env"))
        cfg = {"visual": dlg.spec()}
        page.editor.setPlainText(json.dumps(cfg))
        page.defer("audio")
        self.assertFalse(page.rows["asr"][1].isEnabled())
        with patch.dict(os.environ, DEEPSEEK_API_KEY="fake"), patch.object(
                QMessageBox, "question", return_value=QMessageBox.No) as confirm:
            page.save()
            self.assertIn("api.deepseek.com", confirm.call_args.args[2])
            self.assertFalse((self.home / "models.json").exists())
            confirm.return_value = QMessageBox.Yes
            page.save()
            self.assertEqual(doctor(self.home)["deferred"], ["asr", "audio"])
            self.assertTrue(doctor(self.home)["ready"])
        self.assertNotIn("fake", (self.home / "models.json").read_text("utf8"))

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
    def test_key_entry_reopen_and_switch(self):
        d = preferences.ConnectionDialog(None, "asr", {})
        d.source.setCurrentIndex(d.source.findText("Groq · Whisper"))
        d.key.setText("dummy-only")
        spec = d.spec()
        models.save(self.home, {"asr": spec})
        self.assertNotIn("dummy-only", (self.home / "models.json").read_text("utf8"))
        edit = preferences.ConnectionDialog(None, "asr", models.settings(self.home)["asr"])
        self.assertTrue(edit.can_reuse())
        self.assertEqual(edit.spec(), spec)
        self.assertFalse(edit.key.text())
        edit.key.setText("different-dummy")
        edit.source.setCurrentIndex(edit.source.findText("DeepSeek"))
        self.assertFalse(edit.key.text())
        with self.assertRaises(ValueError):
            edit.spec()

    def test_only_deferred_urgent_work_does_not_interrupt_another_episode(self):
        a = self.add(self.film(), ep=1)
        b = self.add(self.film(name="海岸 02.mkv"), ep=2)
        self.db.execute("UPDATE jobs SET state='done' WHERE media=? AND layer='visual'", (a,))
        lib.rearrange(self.db, a, "first")
        models.save(self.home, {"defer": ["audio"]})
        worker.control(self.db, "run")
        item = lib.claim(self.db, ["audio"])
        self.assertEqual(item["id"], b)
        worker._check(self.db, item)(force=True)

    def test_deferred_audio_can_be_filled_later_without_rerunning_visual(self):
        mid = self.add(self.film(), subs=lib.ASR)
        cfg = fixture(self.root)
        cfg["asr"] = cfg["audio"]
        models.save(self.home, dict(cfg, defer=["audio"]))
        first = worker.start(self.db, foreground=True)
        self.assertFalse(first["failures"])
        self.assertFalse(first["ready"])
        self.assertLess(first["progress"], 1)
        self.assertIn("deferred", [j["state"] for j in first["items"][0]["jobs"]])
        before = {j["kind"]: j["version"] for j in first["items"][0]["jobs"]}
        self.assertTrue(before["visual"] and before["asr"])
        self.assertIsNone(before["audio"])
        models.save(self.home, cfg)
        self.assertEqual(worker.status(self.db)["ready"], [mid])
        final = worker.start(self.db, foreground=True)
        self.assertEqual(final["progress"], 1)
        self.assertTrue(all(j["version"] == before[j["kind"]] for j in final["items"][0]["jobs"]
                            if j["kind"] != "audio"))
        calls = [json.loads(line)[1] for line in (self.root / "calls.log").read_text().splitlines()]
        self.assertEqual(calls, ["visual", "asr", "audio"])

    def test_plain_subtitle_only_with_urgent_deferred_jobs(self):
        mid = self.add(self.film(embedded=True), subs=["#2"])
        lib.rearrange(self.db, mid, "first")
        self.add(self.film(name="海岸 02.mkv", embedded=False), ep=2)
        models.save(self.home, {"defer": ["visual", "audio"]})
        result = worker.start(self.db, foreground=True)
        self.assertFalse(result["failures"])
        self.assertFalse(result["ready"])
        self.assertEqual(sorted(j["state"] for j in result["items"][0]["jobs"]), ["deferred", "deferred", "done"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM notes").fetchone()[0], 1)
        self.assertFalse((self.root / "calls.log").exists())
