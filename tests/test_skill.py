from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from afterimage import skill
from afterimage.__main__ import execute, parser


class SkillTests(TestCase):
    def test_native_marker_matches_cli_and_does_not_open_a_library(self):
        with TemporaryDirectory() as folder, patch("afterimage.library.connect", side_effect=AssertionError):
            home = Path(folder) / "未建库"

            def run(*args):
                return execute(parser().parse_args(["--home", str(home), "skill", *args]))

            info = run("--info")
            self.assertNotIn("skill", info)
            doc = run()
            self.assertIn(f"Skill 版本 `{info['revision']}`", doc["skill"])
            self.assertEqual(run("--known", info["revision"]), dict(info, unchanged=True))
            self.assertEqual(run("--known", "old"), doc)
            prompt = skill.agent_prompt(home)
            self.assertIn(info["revision"], prompt)
            self.assertIn("直接复用", prompt)
            self.assertNotIn(doc["skill"], prompt)
            self.assertFalse(home.exists())

    def test_updates_newlines_and_missing_files(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "Agent's Files"
            path = root / "skills/afterimage/SKILL.md"
            path.parent.mkdir(parents=True)
            with patch.object(skill, "installation", return_value=(root, root / "Afterimage-CLI.exe")):
                with self.assertRaises(ValueError):
                    skill.document()
                self.assertIn("检查安装文件", skill.agent_prompt(root))
                path.write_bytes(b"one\r\ntwo")
                rev = skill.document()["revision"]
                path.write_bytes(b"one\ntwo")
                self.assertTrue(skill.document(known=rev)["unchanged"])
                path.write_bytes(b"one\nnew")
                self.assertEqual(skill.document(known=rev)["skill"], "one\nnew")
                self.assertIn("Agent''s Files", skill.agent_prompt(root))
