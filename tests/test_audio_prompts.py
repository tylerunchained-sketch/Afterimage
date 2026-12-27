"""Prompt selection, request isolation and durable listening observations."""
import json
import os
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QMessageBox

from afterimage import (
    audio_prompts,
    desktop,
    models,
    pipeline,
    preferences,
    providers,
    reader,
    worker,
)
from afterimage import library as lib
from afterimage.__main__ import doctor

from .support import FilmCase
from .test_storage import SyntheticLibrary
from .test_worker import fixture

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "prompts/audio/listening-zh.json"
LOCAL = {"model": "one", "base_url": "http://127.0.0.1:9001/v1"}


def reply(text):
    return lib.pack({"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}).encode()


def request(spec, review=False, kind="audio"):
    return models.build_request(spec, kind, 12, 14.75, b"RIFF", review)


class AudioPrompts(SyntheticLibrary):
    def setUp(self):
        super().setUp()
        self.file = self.root / "听音 指令.json"
        self.spec = dict(LOCAL, prompt_files={"one": str(self.file), "two": str(self.root / "offline.json")})
        self.write()

    def write(self, **changes):
        pack = {"version": 1, "common": "只听本段", "first_pass": "先听", "review": "重听", "concise": "简写",
                **changes}
        self.file.write_text(json.dumps(pack, ensure_ascii=False), "utf-8-sig")

    def test_full_replacement_for_both_passes_and_transports(self):
        self.write(system="独立记录", common='保留 {count} {path} %KEY% {"k":1}')
        for api, structured in (("chat", False), ("chat", True), ("responses", False)):
            for style in (None, "standard", "concise"):
                spec = dict(self.spec, api=api, structured=structured, max_tokens=512, options={"seed": 7})
                if style:
                    spec["prompt_style"] = style
                for review in (False, True):
                    with self.subTest(api=api, structured=structured, style=style, review=review), \
                            patch.dict(models.PROMPTS, clear=True):
                        wire = providers.adapt(spec, request(spec, review), b"RIFF")
                        system, user = wire.get("messages", wire.get("input"))
                        self.assertEqual(system, {"role": "system", "content": "独立记录"})
                        self.assertEqual(user["role"], "user")
                        sound, text = user["content"]
                        self.assertEqual(sound["type"], "input_audio")
                        expected = '片段时长 2.750 秒。\n保留 {count} {path} %KEY% {"k":1}\n'
                        expected += "重听" if review else "先听"
                        self.assertEqual(text["text"], expected + ("\n简写" if style == "concise" else ""))
                        self.assertEqual(wire["seed"], 7)
                        self.assertEqual(wire.get("max_tokens", wire.get("max_output_tokens")), 512)
                        self.assertNotIn("prompt_files", str(wire))
                        self.assertNotIn(self.file.name, str(wire))
                        self.assertEqual("response_format" in wire, structured)
                        if structured:
                            schema = wire["response_format"]["json_schema"]["schema"]
                            self.assertEqual(schema["required"], ["声音"])
                            self.assertFalse(schema["additionalProperties"])

    def test_minimal_packs_exact_model_match_and_no_builtin_structured_system(self):
        other = self.root / "other.json"
        other.write_text('{"version":1,"first_pass":"另一份","review":"单独重听"}', "utf8")
        self.file.write_text('{"version":1,"common":"通用"}', "utf8")
        specs = dict(self.spec, structured=True, prompt_files={"one": str(self.file), "two": str(other)})
        for model, expected in (("one", "通用"), ("two", "单独重听"), ("one", "通用")):
            spec = dict(specs, model=model)
            msg, = request(spec, True)["messages"]
            self.assertEqual(msg["content"][-1]["text"], f"片段时长 2.750 秒。\n{expected}")
            with self.assertRaisesRegex(models.LocalModelUnavailable, "concise"):
                models.validate({"audio": dict(spec, prompt_style="concise")}, files=True)
        for structured in (True, False):
            original = dict(LOCAL, structured=structured, model="ONE")
            unbound = dict(original, prompt_files=specs["prompt_files"])
            self.assertEqual(request(unbound), request(original))
            self.assertEqual(models.identify(unbound, kind="audio"), models.identify(original, kind="audio"))
            self.assertNotIn("prompt_file", doctor(self.home, {"audio": unbound})["models"]["audio"])

    def test_bad_file_never_sends_or_silently_uses_defaults(self):
        for bad in (None, [], {"": str(self.file)}, {"one": "relative.json"}, {"one": "//share/x.json"},
                    {"one": "https://invalid.example/a.json"}, {"one": str(self.side)}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                models.validate({"audio": dict(LOCAL, prompt_files=bad)})
        for bad in (b"\xff", b"[]", b"{", b'{"version":1,"version":1,"common":"x"}',
                    b'{"version":1,"common":"x","common":"y"}', b'{"version":1,"common":"\\ud800"}',
                    {"version": True, "common": "x"}, {"version": 2, "common": "x"}, {"version": 1},
                    {"version": 1, "system": "x"}, {"version": 1, "first_pass": "x"}, {"version": 1, "review": "x"},
                    {"version": 1, "common": " "}, {"version": 1, "common": "x", "review": None},
                    {"version": 1, "common": "x", "options": {"seed": 3}}):
            with self.subTest(bad=bad), patch.object(models, "_request") as post:
                self.file.write_bytes(bad if isinstance(bad, bytes) else json.dumps(bad).encode())
                with self.assertRaises(models.LocalModelUnavailable):
                    doctor(self.home, {"audio": self.spec})
                with self.assertRaises(models.LocalModelUnavailable):
                    models.Engine().ask(self.spec, "audio", 0, 1, b"wav", lambda: None)
                post.assert_not_called()
        with self.assertRaises(ValueError):
            models.validate({"audio": dict(LOCAL, _audio_pack={"common": "x"})})
        with self.assertRaises(models.LocalModelUnavailable):
            models.validate({"visual": dict(LOCAL, prompt_files={"one": str(EXAMPLE)})}, files=True)
        self.file.unlink()
        models.validate({"audio": self.spec, "defer": ["audio"]}, files=True)
        self.assertEqual(doctor(self.home, {"audio": self.spec, "defer": ["audio"]})["models"], {})

    def test_asr_inherits_connection_without_prompt_even_when_listening_file_is_missing(self):
        for structured in (True, False):
            spec = dict(self.spec, structured=structured, prompt_style="concise", concurrency=2)
            base = dict(LOCAL, structured=structured, prompt_style="concise", concurrency=2)
            self.write(system="只用于听音")
            bound = pipeline.resolve({"audio": spec}, "audio")
            report = doctor(self.home, {"audio": spec})["models"]
            self.assertEqual(report["audio"]["prompt_file"], self.file.name)
            self.assertNotIn("prompt_pack", report["asr"])
            self.assertEqual(report["asr"]["concurrency"], 2)
            self.file.unlink()
            for source in (spec, bound):
                self.assertEqual(pipeline.resolve({"audio": source}, "asr"), base)
                self.assertEqual(request(source, kind="asr"), request(base, kind="asr"))
                self.assertEqual(models.identify(source, kind="asr"), models.identify(base, kind="asr"))
            cfg = {"audio": spec, "asr": LOCAL, "defer": ["audio"]}
            self.assertIs(pipeline.resolve(cfg, "asr"), LOCAL)
            self.assertEqual(set(doctor(self.home, cfg)["models"]), {"asr"})

    def test_engine_reuses_service_across_changes_and_inherited_asr(self):
        managed = dict(self.spec, command=[str(self.side), "{port}"])
        managed.pop("base_url")
        engine = models.Engine()
        self.addCleanup(engine.close)
        with patch.object(models, "Child") as launch, patch.object(models, "_request", return_value=reply("OK")) as post:
            launch.return_value.proc.poll.return_value = None
            engine.ask(managed, "audio", 0, 1, b"RIFF", lambda: None)
            self.assertIn("只听本段", str(post.call_args.args[2]))
            self.write(common="新要求")
            engine.ask(managed, "audio", 0, 1, b"RIFF", lambda: None)
            self.assertIn("新要求", str(post.call_args.args[2]))
            self.file.unlink()
            engine.ask(managed, "asr", 0, 1, b"RIFF", lambda: None)
            self.assertIn(models.PROMPTS["asr"], str(post.call_args.args[2]))
            self.assertNotIn("新要求", str(post.call_args.args[2]))
            launch.assert_called_once()
            launch.return_value.close.assert_not_called()

    def queue_audio(self, **settings):
        film = self.root / "source.mkv"
        film.write_bytes(b"synthetic source")
        mid = lib.enqueue(self.db, film, "甲", 1, {"track": "1", "duration": 4, "audio": {"1": "test"}},
                          subs=lib.SKIP)
        models.save(self.home, {"audio": dict(self.spec, **settings), "defer": ["visual"]})
        return mid

    def test_concurrent_job_snapshots_once_and_does_not_publish_prompt_text_or_paths(self):
        self.queue_audio(concurrency=2)
        original = audio_prompts.load(self.file).fingerprint()
        sent = []

        def windows(*args):
            for i in range(4):
                yield i, i+1, b"RIFF", {"peak": 1}

        def respond(url, timeout, payload, *args, **kwargs):
            sent.append(payload["messages"][-1]["content"][-1]["text"])
            if len(sent) == 1:
                self.write(common="批次中修改")
            return reply("持续低鸣。")

        with patch.object(audio_prompts, "load", wraps=audio_prompts.load) as load, \
                patch.object(models, "_request", side_effect=respond), patch.object(pipeline, "windows", windows):
            report = worker.start(self.db, foreground=True)
            self.assertFalse(report["failures"], report)
            load.assert_called_once()
        self.assertEqual(sent, ["片段时长 1.000 秒。\n只听本段\n先听"] * 4)
        self.assertNotEqual(doctor(self.home)["models"]["audio"]["prompt_pack"], original)
        rows = self.db.execute("SELECT body,provenance FROM notes JOIN runs USING(version) ORDER BY n").fetchall()
        self.assertEqual(len(rows), 4)
        for body, provenance in rows:
            self.assertEqual(json.loads(body)["prompt_pack"], original)
            self.assertIn("audio_instructions", json.loads(provenance))
            self.assertNotIn(self.file.name, body + provenance)
            self.assertNotIn("只听本段", body + provenance)

    def test_bad_mount_preserves_cursor_and_only_used_text_changes_the_checkpoint(self):
        mid = self.queue_audio()
        starts = []

        def cuts(item, kind, params, check, start, *args):
            starts.append(start)
            yield start, start+1, b"RIFF", {"peak": 1}
            if start < 3:
                raise RuntimeError("测试中断")

        def run():
            lib.retry(self.db, mid)
            status = worker.start(self.db, foreground=True)
            version, cursor = self.db.execute("SELECT version,cursor FROM jobs WHERE layer='audio'").fetchone()
            return version, cursor, status

        with patch.object(pipeline, "windows", cuts), patch.object(models, "_request", return_value=reply("低鸣")) as send:
            original, cursor, status = run()
            self.assertTrue(status["failures"])
            self.assertEqual(cursor, 1)
            self.file.write_text("{", "utf8")
            version, cursor, status = run()
            self.assertIn("声音提示词", status["last_error"])
            self.assertEqual((version, cursor, send.call_count), (original, 1, 1))
            self.write(review="复核改写", concise="精简改写")
            self.assertEqual(run()[:2], (original, 2))
            moved = self.root / "new.json"
            moved.write_text(json.dumps(json.loads(self.file.read_text("utf-8-sig")), indent=2), "utf8")
            cfg = models.settings(self.home)
            cfg["audio"]["prompt_files"]["one"] = str(moved)
            models.save(self.home, cfg)
            self.assertEqual(run()[:2], (original, 3))
            self.file = moved
            self.write(first_pass="改写首遍")
            changed, cursor, _ = run()
            self.assertNotEqual(changed, original)
            self.assertEqual(cursor, 1)
            self.assertIn("改写首遍", str(send.call_args.args[2]))
            self.write()
            version, cursor, status = run()
            self.assertFalse(status["failures"], status)
            self.assertEqual((version, cursor), (original, 4))
            self.assertEqual(starts, [0, 1, 2, 0, 3])
            self.assertEqual(self.db.execute("SELECT count(*) FROM notes WHERE version=?", (changed,)).fetchone()[0], 1)
            self.write(common="后来改动")
            self.assertEqual(run()[:2], (original, 4))
            self.assertEqual(send.call_count, 5)

    def test_structured_reply_is_searchable_with_separate_review_and_original_evidence(self):
        self.queue_audio(structured=True)
        raw = "先有一声脆响，随后传来低鸣。\n需复核：末尾是否还有第二声脆响？"
        response = lib.pack({"声音": raw})
        answers = [reply(response), reply(lib.pack({"声音": "末尾可辨两次短响。"}))]
        with patch.object(pipeline, "windows", return_value=[(0, 4, b"RIFF", {"peak": 2})]), \
                patch.object(models, "_request", side_effect=answers) as send:
            report = worker.start(self.db, foreground=True)
            self.assertFalse(report["failures"], report)
        first, second = [str(c.args[2]["messages"]) for c in send.call_args_list]
        self.assertIn("先听", first)
        self.assertNotIn("重听", first)
        self.assertIn("重听", second)
        self.assertNotIn("先听", second)
        self.assertNotIn("脆响", second)
        scope = reader.Scope("甲", 1)
        item, = reader.query(self.db, scope, layer="audio", search="低鸣", reviews=False, detail=True)["items"]
        self.assertEqual(item["evidence"]["raw"], raw)
        self.assertEqual(item["evidence"]["response"], response)
        self.assertIn("辨识疑点", item["flags"])
        self.assertEqual(item["evidence"]["prompt_pack"], doctor(self.home)["models"]["audio"]["prompt_pack"])
        self.assertEqual((item["start"], item["end"]), (0, 4))
        follow, = reader.query(self.db, scope, layer="audio", reviews=True)["items"]
        self.assertIn("两次短响", follow["text"])
        self.assertFalse(reader.query(self.db, reader.Scope("甲", 1, 3), search="低鸣")["items"])


class AudioProbe(FilmCase):
    def test_example_in_probe_queue_and_inherited_asr(self):
        film = self.film()
        cfg = fixture(self.root)
        cfg["audio"] = dict(cfg["audio"], prompt_files={"fixture": str(EXAMPLE)})
        models.save(self.home, cfg)
        expected = doctor(self.home)["models"]["audio"]["prompt_pack"]
        probe = pipeline.probe(self.home, film, "audio", 0, 2)
        self.assertEqual(probe["observations"][0]["prompt_pack"], expected)
        self.assertFalse(reader.works(self.db))
        self.add(film, subs=lib.ASR)
        report = worker.start(self.db, foreground=True)
        self.assertFalse(report["failures"], report)
        scope = reader.Scope("海岸", 1)
        audio, = reader.query(self.db, scope, layer="audio", detail=True)["items"]
        self.assertEqual(audio["evidence"]["prompt_pack"], expected)
        self.assertEqual(audio["evidence"]["raw"], "有持续的音调。")
        subs, = reader.query(self.db, scope, layer="subtitles", detail=True)["items"]
        self.assertEqual(subs["source"], "asr")
        self.assertEqual(subs["evidence"]["raw"], "[无人声]")
        self.assertNotIn("prompt_pack", subs["evidence"])
        self.assertFalse(list(self.home.rglob("*.wav")))


class AudioSettings(SyntheticLibrary):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        super().setUp()
        self.window = desktop.Window(self.home)
        self.addCleanup(self.window.db.close)
        self.addCleanup(self.window.close_panel)
        self.page = self.window.models
        self.filename, self.clear, self.pick = self.page.prompt_rows["audio"]

    def test_choose_switch_and_reset_do_not_change_other_bindings_or_managed_command(self):
        self.assertFalse(self.pick.isEnabled())
        visual = next((ROOT / "prompts").glob("*.json"))
        other = self.root / "offline.json"
        audio = {"model": "one", "command": [str(self.side), "--port", "{port}", "--extra-option"],
                 "concurrency": 2, "prompt_files": {"two": str(other)}, "options": {"seed": 1}}
        cfg = {"visual": dict(LOCAL, prompt_files={"one": str(visual)}), "audio": audio}
        models.save(self.home, cfg)
        self.page.reload()
        self.assertTrue(self.pick.isEnabled())
        self.assertFalse(self.clear.isEnabled())
        with patch.object(preferences.QFileDialog, "getOpenFileName", return_value=(str(EXAMPLE), "")) as dialog:
            self.pick.click()
            self.assertEqual(Path(dialog.call_args.args[2]), EXAMPLE.parent)
        self.assertEqual(self.filename.text(), EXAMPLE.name)
        self.assertTrue(self.clear.isEnabled())
        self.assertEqual(self.page.prompt_rows["visual"][0].text(), visual.name)
        self.assertEqual(models.settings(self.home), cfg)
        self.page.save()
        saved = models.settings(self.home)
        self.assertEqual(saved["audio"], dict(audio, prompt_files={"one": str(EXAMPLE), "two": str(other)}))
        self.assertEqual(saved["visual"], cfg["visual"])
        switched = dict(saved, audio=dict(saved["audio"], model="two"))
        self.page.editor.setPlainText(json.dumps(switched))
        self.assertEqual(self.filename.text(), other.name)
        self.page.reload()
        self.clear.click()
        self.page.save()
        self.assertEqual(models.settings(self.home), cfg)
        self.assertTrue(EXAMPLE.is_file())
        self.page.editor.setPlainText("{")
        for _, clear, pick in self.page.prompt_rows.values():
            self.assertFalse(clear.isEnabled())
            self.assertFalse(pick.isEnabled())

    def test_wrong_pack_is_rejected_and_remote_confirmation_only_discloses_listening_binding(self):
        visual = next((ROOT / "prompts").glob("*.json"))
        cfg = {"audio": dict(LOCAL, base_url="https://example.invalid/v1", allow_remote=True)}
        self.page.editor.setPlainText(json.dumps(cfg))
        with patch.object(preferences.QFileDialog, "getOpenFileName", return_value=(str(visual), "")), \
                patch.object(preferences, "error") as error:
            self.pick.click()
            error.assert_called_once()
            self.assertEqual(json.loads(self.page.editor.toPlainText()), cfg)
        with patch.object(preferences.QFileDialog, "getOpenFileName", return_value=(str(EXAMPLE), "")):
            self.pick.click()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.No) as confirm:
            self.page.save()
            message = confirm.call_args.args[2]
            self.assertIn("声音理解（含 " + EXAMPLE.name, message)
            self.assertEqual(message.count(EXAMPLE.name), 1)
            self.assertFalse((self.home / "models.json").exists())
        spec = json.loads(self.page.editor.toPlainText())["audio"]
        dialog = preferences.ConnectionDialog(self.page, "audio", spec)
        dialog.url.setText(LOCAL["base_url"])
        dialog.model.setText("another")
        self.assertEqual(dialog.spec()["prompt_files"], spec["prompt_files"])
