import json
import subprocess
import sys
import time

from afterimage import models, runtime
from .support import FilmCase
from .test_worker import fixture


class AgentTests(FilmCase):
    def cli(self, *args, code=0, raw=False):
        proc = subprocess.run([sys.executable, "-m", "afterimage", "--home", str(self.home), *map(str, args)],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20, creationflags=runtime.HIDDEN)
        self.assertEqual(proc.returncode, code, proc.stderr.decode("utf8", "replace"))
        if raw:
            return proc.stdout
        return json.loads(proc.stdout or proc.stderr)

    def test_panel_free(self):
        path = self.film()
        models.save(self.home, fixture(self.root))
        row = self.cli("add", path, "--title", "海岸", "--type", "storyboard")["items"][0]
        mid = row["id"]
        self.assertTrue(row["needs_subtitles"])
        self.cli("start", "--foreground")
        self.assertFalse((self.root / "calls.log").exists())
        self.cli("edit", mid, "--subs", "missing")
        self.cli("resume")
        start = time.monotonic()
        while True:
            status = self.cli("status")
            if not status["worker"] and status["intent"] == "idle":
                break
            self.assertLess(time.monotonic() - start, 10, status)
            time.sleep(.05)
        self.assertEqual(status["progress"], 1.)
        self.assertEqual(self.cli("works")[0]["title"], "海岸")
        scope = ("--title", "海岸", "--through", "2")
        item = self.cli("query", *scope, "--search", "闪光")["items"][0]
        overview = self.cli("query", *scope, "--layer", "visual", "--ends", "--overview")
        self.assertEqual(overview["items"][0]["text"], item["text"])
        self.assertIn("闪光", str(self.cli("context", item["ref"], *scope, "--ends")))
        details = self.cli("get", item["ref"], *scope)["items"][0]
        self.assertIn("白色", details["evidence"]["raw"])
        self.assertEqual(details["origin"]["visual_type"], "storyboard")
        self.assertEqual(details["evidence"]["visual_prompt"], "storyboard")
        found = self.cli("shots", "白色闪光", *scope)["items"][0]
        self.assertEqual(found["ref"], item["ref"])
        self.assertTrue(self.cli("board", found["ref"], *scope, "--raw", raw=True).startswith(b"\xff\xd8"))
        self.assertIn("error", self.cli("board", found["ref"], "--title", "海岸", "--through", "0", "--raw", code=2))
        image = self.cli("frame", mid, *scope, "--at", "2.1", "--raw", raw=True)
        self.assertTrue(image.startswith(b"\xff\xd8"))
        self.assertTrue(self.cli("listen", mid, *scope, "--from", "0", "--to", "1",
                                 "--raw", raw=True).startswith(b"RIFF"))
        self.assertTrue(self.cli("review", mid, *scope, "--from", "0", "--to", "2", "--layer", "visual"))
        self.cli("start", "--foreground")
        shots = self.cli("query", *scope, "--reviews", "only")["items"]
        self.assertEqual([(r["start"], r["end"]) for r in shots], [(0., .52), (.52, .56), (.56, 2.)])
        self.assertFalse(self.cli("query", "--title", "海岸", "--through", "2@0.8",
                                  "--reviews", "first")["items"])
        self.assertEqual(len(self.cli("versions", mid, *scope)), 3)
        self.assertFalse(runtime.busy(self.home))
