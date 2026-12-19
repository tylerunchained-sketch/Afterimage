import json
from pathlib import Path
import subprocess
import sys
import time

from afterimage import library as lib, models, pipeline, worker, runtime
from .support import FilmCase


def fixture(root, *options):
    spec = {"command": [sys.executable, str(Path(__file__).with_name("model_server.py")),
                        "{port}", str(root / "calls.log"), *options],
            "model": "fixture", "startup": 8, "timeout": 3}
    return {"visual": spec, "audio": spec}


class WorkerTests(FilmCase):
    def calls(self):
        return [json.loads(line) for line in (self.root / "calls.log").read_text().splitlines()]

    def test_fidelity_and_auto_review(self):
        path = self.film(embedded=True)
        mid = self.add(path, subs=["#2"])
        models.save(self.home, fixture(self.root, "unsure"))
        result = worker.start(self.db, foreground=True)
        self.assertFalse(result["failures"], result)
        self.assertEqual(result["progress"], 1.)
        self.assertFalse(result["worker"])
        calls = self.calls()
        self.assertEqual(len({c[0] for c in calls}), 1)
        self.assertEqual(calls[0][1:3], ["visual", False])
        self.assertEqual(calls[1][1:3], ["visual", True])
        self.assertEqual(calls[-1][1], "audio")
        self.assertEqual(self.db.execute("SELECT count(*) FROM runs WHERE parent IS NOT NULL").fetchone()[0], 1)
        for row in self.db.execute("SELECT * FROM frames"):
            self.assertTrue((self.home / row["file"]).read_bytes().startswith(b"\xff\xd8"))
        self.assertFalse(list(self.home.rglob("*.wav")))
        self.assertTrue(all(j["version"] for j in result["items"][0]["jobs"]))
        self.assertEqual(lib.medium(self.db, mid)["sha"], lib.digest(path))
        worker.start(self.db, foreground=True)
        self.assertEqual(calls, self.calls())

    def test_failure_retry_and_explicit_asr(self):
        self.add(self.film(), subs=lib.ASR)
        models.save(self.home, fixture(self.root, "fail"))
        report = worker.start(self.db, foreground=True)
        self.assertEqual(len(report["failures"]), 1, report)
        self.assertEqual([r[1] for r in self.calls()], ["visual"] * 3 + ["audio", "asr"])
        models.save(self.home, fixture(self.root))
        lib.retry(self.db)
        self.assertFalse(worker.start(self.db, foreground=True)["failures"])
        self.assertEqual([r[1] for r in self.calls()][5:], ["visual"])

    def test_external_and_probe(self):
        path = self.film()
        spec = fixture(self.root)["visual"]
        owner = models.Engine()
        self.addCleanup(owner.close)
        owner.select(spec, lambda: None)
        models.save(self.home, {"visual": {"model": "fixture", "base_url": owner.url}})
        result = pipeline.probe(self.home, path, "visual", 0, 2)
        self.assertIn("白色", result["observations"][0]["raw"])
        self.assertIsNone(owner.child.proc.poll())
        self.assertFalse(self.db.execute("SELECT 1 FROM notes").fetchone())
        self.assertEqual(models._request(owner.url[:-3] + "/health", 1), b'{"status": "ok"}')
        with self.assertRaises(ValueError):
            models.validate({"visual": {"model": "x", "base_url": "https://outside.example/v1"}})

    def test_pause_and_resume(self):
        self.add(self.film(seconds=16))
        models.save(self.home, fixture(self.root, "slow"))
        process = self.launch()
        self.wait_for(lambda: self.db.execute("SELECT count(*) FROM notes").fetchone()[0] > 0)
        worker.control(self.db, "pause")
        self.wait_for(lambda: not self.db.execute("SELECT 1 FROM jobs WHERE state='running'").fetchone())
        count = len(self.calls())
        self.assertTrue(runtime.busy(self.home))
        worker.control(self.db, "release")
        self.assertEqual(process.wait(8), 0)
        self.assertFalse(runtime.busy(self.home))
        self.assertGreater(count, 0)
        report = worker.start(self.db, foreground=True)
        self.assertFalse(report["failures"], report)
        self.assertEqual(len(self.calls()), self.db.execute("SELECT count(*) FROM notes").fetchone()[0])

    def launch(self):
        worker.control(self.db, "run")
        process = subprocess.Popen([sys.executable, "-c",
            "import sys; from afterimage.worker import run;run(sys.argv[1])", str(self.home)],
            creationflags=runtime.HIDDEN)
        def cleanup():
            if process.poll() is None:
                worker.control(self.db, "stop")
                process.wait(10)
        self.addCleanup(cleanup)
        return process

    def wait_for(self, fn, limit=12):
        until = time.monotonic() + limit
        while not fn():
            if time.monotonic() >= until:
                self.fail(f"timeout {worker.status(self.db)}")
            time.sleep(.03)

    def test_crash_and_resumption(self):
        self.add(self.film(seconds=16))
        models.save(self.home, fixture(self.root, "slow"))
        process = self.launch()
        self.wait_for(lambda: self.db.execute("SELECT count(*) FROM notes").fetchone()[0] > 0)
        process.kill()
        process.wait(5)
        self.assertTrue(worker.status(self.db)["interrupted"])
        old = tuple(self.db.execute("SELECT * FROM notes WHERE n=0").fetchone())
        result = worker.start(self.db, foreground=True)
        self.assertFalse(result["failures"], result)
        self.assertEqual(old, tuple(self.db.execute("SELECT * FROM notes WHERE version=? AND n=0", (old[0],)).fetchone()))
        self.assertEqual(result["progress"], 1.)
        self.assertFalse(result["worker"])

    def test_no_false_doubt(self):
        self.assertEqual(pipeline.doubts("visual", {"raw": "需复核：无。"}), [])
        self.assertTrue(pipeline.doubts("audio", {"raw": "静音。", "peak": .1}))
