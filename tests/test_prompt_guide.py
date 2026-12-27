"""Exercise the files and model replies published in the standalone Agent guide."""
import json
import os
import re
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from afterimage import (
    attention,
    desktop,
    models,
    pipeline,
    reader,
    recheck,
    skill,
    worker,
)
from afterimage import library as lib
from afterimage.__main__ import doctor

from .test_storage import SyntheticLibrary, jpeg


class PromptGuide(SyntheticLibrary):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def check_display(self, shot, sound):
        window = desktop.Window(self.home)
        self.addCleanup(window.db.close)
        self.addCleanup(window.close_panel)
        window.setAttribute(Qt.WA_DontShowOnScreen)
        window.show()
        window.switch(1)
        page = window.library
        page.through.setText("1")
        page.confirm()
        for item, term in ((shot, "出口"), (sound, "脆响")):
            page.layer.setCurrentIndex(page.layer.findData(item["layer"]))
            page.filter.setText(term)
            page.search()
            self.app.processEvents()
            self.assertEqual(page.selected["ref"], item["ref"])
            self.assertEqual(page.raw.toPlainText(), item["text"])
            self.assertEqual(page.original.isVisible(), item["layer"] == "visual")
        self.assertIn("听感记录", page.source.text())

    def test_agent_examples_survive_real_extraction_search_and_review_planning(self):
        root, _ = skill.installation()
        self.assertIn("references/prompts.md", skill.document()["skill"])
        guide = (root / "skills/afterimage/references/prompts.md").read_text("utf8")
        packs = re.findall(r"```json\n(.*?)\n```", guide, re.DOTALL)
        visual, audio = re.findall(r"```text\n(.*?)\n```", guide, re.DOTALL)
        self.assertEqual(len(packs), 2)
        cfg = {"auto_review": False}
        for kind, text in zip(("visual", "audio"), packs):
            path = self.root / f"{kind}.json"
            path.write_text(text, "utf8")
            cfg[kind] = {"model": "same", "base_url": "http://127.0.0.1:9001/v1", "prompt_style": "concise",
                         "prompt_files": {"same": str(path)}}
        models.save(self.home, cfg)
        report = doctor(self.home)["models"]
        self.assertNotIn("prompt_pack", report["asr"])
        self.assertNotEqual(report["audio"]["prompt_pack"], report["visual"]["prompt_pack"])
        film = self.root / "test.mkv"
        film.write_bytes(b"test material")
        lib.enqueue(self.db, film, "样片", 1, {"track": "1", "duration": 4, "audio": {"1": "test"}}, subs=lib.SKIP)
        images = [(0., jpeg("blue")), (1., jpeg("green")), (3., jpeg("white"))]

        def windows(item, kind, *args):
            if kind == "visual":
                yield 0, 4, images, {"cuts": [2.]}
            else:
                yield 0, 4, b"RIFF", {"peak": 2}

        def respond(url, timeout, payload, *args, **kwargs):
            content = payload["messages"][-1]["content"]
            answer = audio if content[0]["type"] == "input_audio" else visual
            return lib.pack({"choices": [{"message": {"content": answer}, "finish_reason": "stop"}]}).encode()

        with patch.object(pipeline, "windows", windows), patch.object(models, "_request", side_effect=respond):
            status = worker.start(self.db, foreground=True)
            self.assertFalse(status["failures"], status)
        scope = reader.Scope("样片", 1)

        def find(layer, query):
            return reader.query(self.db, scope, layer=layer, search=query, notes=True, detail=True)["items"]

        shot, = find("visual", "出口")
        self.assertIn("穿蓝外套", shot["text"])
        self.assertNotIn("需复核", shot["text"])
        self.assertFalse(find("visual", "指尖"))
        self.assertEqual(shot["evidence"]["raw"], visual)
        self.assertEqual(shot["evidence"]["visible"], shot["text"])
        self.assertEqual(recheck.plan(shot["evidence"], "standard", 0, 4, [at for at, _ in images]),
                         {"ranges": [[0, 2.]], "topics": ["action"]})
        sound, = find("audio", "脆响")
        self.assertEqual(sound["text"], audio)
        self.assertTrue(find("audio", "第三响"))
        for row in (shot, sound):
            self.assertEqual(row["flags"], ["辨识疑点"])
            self.assertEqual(row["evidence"]["prompt_pack"], report[row["layer"]]["prompt_pack"])
        self.assertEqual({r["topic"] for r in attention.suggestions(self.db, scope)}, {"action", "audio"})
        self.check_display(shot, sound)

        structured, = re.findall(r'`(\{"声音":".*?"\})`', guide)
        self.assertEqual(set(json.loads(structured)), {"声音"})
        spec = dict(cfg["audio"], structured=True)
        with patch.object(models, "_request", return_value=lib.pack({
                "choices": [{"message": {"content": structured}, "finish_reason": "stop"}]}).encode()):
            response = models.Engine().ask(spec, "audio", 0, 4, b"RIFF", lambda: None)
        self.assertEqual(response["response"], structured)
        self.assertTrue(recheck.has_doubt("audio", response["raw"]))
