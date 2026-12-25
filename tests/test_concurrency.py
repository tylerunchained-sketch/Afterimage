"""Bounded concurrency tests: strict commit order, partial recovery, abort and retries."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import subprocess
import sys
import threading
import time
from unittest.mock import MagicMock

from afterimage import library as lib, models, pipeline, reader, runtime, worker
from .support import FilmCase


class _ThreadedServer:
    def __init__(self, handler_fn):
        self.handler_fn = handler_fn
        self.lock = threading.Lock()
        self.active = 0
        self.peak = 0
        self.calls = []
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                data = b'{"status":"ok"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                with parent.lock:
                    parent.active += 1
                    parent.peak = max(parent.peak, parent.active)
                    idx = len(parent.calls)
                    parent.calls.append(body)
                try:
                    status, text = parent.handler_fn(idx, body)
                finally:
                    with parent.lock:
                        parent.active -= 1
                if status != 200:
                    try:
                        self.send_error(status)
                    except OSError:
                        pass
                    return
                data = json.dumps({"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}).encode()
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def _prompt_text(body):
    return body["messages"][-1]["content"][-1]["text"]


class ConcurrencyTests(FilmCase):
    def test_validation_and_basalt_weight_check(self):
        base = {"visual": {"model": "x", "base_url": "http://127.0.0.1:8080/v1"}}
        for bad in (0, -2, 1.5, "4", True, False):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                models.validate({"visual": {**base["visual"], "concurrency": bad}})
        models.validate({"visual": {**base["visual"], "concurrency": 4}})

        exe = self.root / "basalt.exe"
        exe.touch()
        weight = self.root / "model.basalt"
        spec = {"command": [str(exe), "serve", str(weight), "--port", "{port}"], "model": "glimmer", "concurrency": 4}
        with self.assertRaises(models.LocalModelUnavailable):
            models.validate({"visual": spec}, files=True)
        weight.write_bytes(b"basalt-v1")
        models.validate({"visual": spec}, files=True)
        fp1 = models.identify(spec)
        weight.write_bytes(b"basalt-v2-changed")
        fp2 = models.identify(spec)
        self.assertNotEqual(fp1["config"], fp2["config"])

    def test_out_of_order_completion_commits_in_strict_order(self):
        path = self.film(seconds=30, audio=False)
        mid = self.add(path)

        def handle(idx, body):
            # Earlier requests finish slower so results complete out of order.
            delays = [0.45, 0.25, 0.08, 0.02, 0.01]
            time.sleep(delays[idx] if idx < len(delays) else 0.01)
            span = _prompt_text(body).splitlines()[0]
            return 200, f"画面：窗口{idx} · {span}"

        srv = _ThreadedServer(handle)
        self.addCleanup(srv.close)
        models.save(self.home, {"visual": {"model": "fixture", "base_url": srv.url, "concurrency": 4}})
        report = worker.start(self.db, foreground=True)
        self.assertFalse(report["failures"], report)
        self.assertEqual(report["progress"], 1.)
        self.assertGreaterEqual(srv.peak, 2)

        rows = self.db.execute("SELECT n,start,end,brief,body FROM notes ORDER BY n").fetchall()
        self.assertGreaterEqual(len(rows), 4)
        self.assertEqual([r["n"] for r in rows], list(range(len(rows))))
        for prev, cur in zip(rows, rows[1:]):
            self.assertAlmostEqual(prev["end"], cur["start"], places=3)
        for row in rows:
            span = f"片段时长 {row['end'] - row['start']:.3f} 秒。"
            self.assertIn(span, json.loads(row["body"])["raw"])

    def test_mid_batch_failure_preserves_prefix_and_does_not_commit_suffix(self):
        path = self.film(seconds=30, audio=False)
        mid = self.add(path)
        fail_window = {"active": True}

        def handle(idx, body):
            # Window 0 finishes slower, Window 1 always fails, Windows 2+ finish fast.
            # Identify window 1 by its start/duration or sequence order of first submission.
            if fail_window["active"] and idx in (1, 4, 5):
                return 503, ""
            if idx == 0:
                time.sleep(0.25)
            else:
                time.sleep(0.02)
            return 200, f"画面：正常观测 {idx}"

        # Make failure deterministic by window content: fail on the second window's exact frame timestamps.
        seen_keys = []
        key_lock = threading.Lock()

        def handle_by_window(idx, body):
            prompt = _prompt_text(body)
            with key_lock:
                if prompt not in seen_keys:
                    seen_keys.append(prompt)
                win_no = seen_keys.index(prompt)
            if fail_window["active"] and win_no == 1:
                return 503, ""
            if win_no == 0:
                time.sleep(0.25)
            else:
                time.sleep(0.02)
            return 200, f"画面：窗口编号{win_no}"

        srv = _ThreadedServer(handle_by_window)
        self.addCleanup(srv.close)
        models.save(self.home, {"visual": {"model": "fixture", "base_url": srv.url, "concurrency": 4}})
        report = worker.start(self.db, foreground=True)
        self.assertEqual(len(report["failures"]), 1, report)
        rows = self.db.execute("SELECT n,start,end,brief FROM notes ORDER BY n").fetchall()
        # Only window 0 may be committed; windows 2+ must NOT skip ahead past failed window 1.
        self.assertEqual([r["n"] for r in rows], [0])
        self.assertIn("窗口编号0", rows[0]["brief"])

        # Repair server, retry, and ensure resumption completes cleanly from window 1 onward.
        fail_window["active"] = False
        lib.retry(self.db, mid)
        resumed = worker.start(self.db, foreground=True)
        self.assertFalse(resumed["failures"], resumed)
        self.assertEqual(resumed["progress"], 1.)
        final_rows = self.db.execute("SELECT n,start,end FROM notes ORDER BY n").fetchall()
        self.assertGreaterEqual(len(final_rows), 4)
        self.assertEqual([r["n"] for r in final_rows], list(range(len(final_rows))))
        self.assertEqual(final_rows[0]["end"], rows[0]["end"])
        for prev, cur in zip(final_rows, final_rows[1:]):
            self.assertAlmostEqual(prev["end"], cur["start"], places=3)

    def test_concurrent_pause_aborts_inflight_and_resumes_cleanly(self):
        path = self.film(seconds=42, audio=False)
        self.add(path)
        gate = threading.Event()

        def handle(idx, body):
            # First window finishes quickly so we can trigger pause while windows 1..4 are in flight.
            if idx == 0:
                time.sleep(0.05)
            else:
                gate.wait(timeout=1.5)
            return 200, f"画面：段{idx}"

        srv = _ThreadedServer(handle)
        self.addCleanup(srv.close)
        models.save(self.home, {"visual": {"model": "fixture", "base_url": srv.url, "concurrency": 4, "timeout": 10}})

        worker.control(self.db, "run")
        proc = subprocess.Popen(
            [sys.executable, "-c", "import sys; from afterimage.worker import run; run(sys.argv[1])", str(self.home)],
            creationflags=runtime.HIDDEN,
        )

        def cleanup():
            gate.set()
            if proc.poll() is None:
                worker.control(self.db, "stop")
                proc.wait(10)

        self.addCleanup(cleanup)

        deadline = time.monotonic() + 12
        while self.db.execute("SELECT count(*) FROM notes").fetchone()[0] < 1:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.03)

        t_pause = time.monotonic()
        worker.control(self.db, "pause")
        deadline = time.monotonic() + 8
        while self.db.execute("SELECT 1 FROM jobs WHERE state='running'").fetchone():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.03)
        # Active socket abort should exit promptly rather than waiting for full timeout.
        self.assertLess(time.monotonic() - t_pause, 3.0)

        worker.control(self.db, "release")
        self.assertEqual(proc.wait(8), 0)
        gate.set()

        committed_before = self.db.execute("SELECT n,start,end FROM notes ORDER BY n").fetchall()
        self.assertGreaterEqual(len(committed_before), 1)

        final = worker.start(self.db, foreground=True)
        self.assertFalse(final["failures"], final)
        self.assertEqual(final["progress"], 1.)
        rows = self.db.execute("SELECT n,start,end FROM notes ORDER BY n").fetchall()
        self.assertEqual([r["n"] for r in rows], list(range(len(rows))))
        for prev, cur in zip(rows, rows[1:]):
            self.assertAlmostEqual(prev["end"], cur["start"], places=3)

    def test_concurrent_truncated_file_commits_valid_prefix_before_producer_error(self):
        original = self.film(seconds=24, audio=False).read_bytes()
        path = self.root / "截断并发.mkv"
        path.write_bytes(original[:len(original) * 2 // 3])
        mid = self.add(path)

        srv = _ThreadedServer(lambda idx, body: (200, f"画面：前缀{idx}"))
        self.addCleanup(srv.close)
        models.save(self.home, {"visual": {"model": "fixture", "base_url": srv.url, "concurrency": 4}})
        state = worker.start(self.db, foreground=True)
        self.assertEqual([f["layer"] for f in state["failures"]], ["visual"])
        rows = reader.query(self.db, reader.Scope("海岸", 1), mid=mid, layer="visual")["items"]
        self.assertTrue(rows)
        self.assertLess(rows[-1]["end"], 22.)

    def test_concurrent_probe_preserves_order(self):
        path = self.film(seconds=24, audio=False)

        def handle(idx, body):
            time.sleep(0.25 if idx == 0 else 0.02)
            return 200, f"画面：试跑 {_prompt_text(body).splitlines()[0]}"

        srv = _ThreadedServer(handle)
        self.addCleanup(srv.close)
        models.save(self.home, {"visual": {"model": "fixture", "base_url": srv.url, "concurrency": 4}})
        res = pipeline.probe(self.home, path, "visual", 0, 24)
        obs = res["observations"]
        self.assertGreaterEqual(len(obs), 3)
        for prev, cur in zip(obs, obs[1:]):
            self.assertAlmostEqual(prev["end"], cur["start"], places=3)
        self.assertFalse(self.db.execute("SELECT 1 FROM notes").fetchone())

    def test_reset_if_closes_failed_child_only_once(self):
        engine = models.Engine()
        fake = MagicMock()
        engine.child = fake
        barrier = threading.Barrier(4)

        def worker_fn():
            barrier.wait()
            engine.reset_if(fake)

        threads = [threading.Thread(target=worker_fn) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)
        fake.close.assert_called_once()
        self.assertIsNone(engine.child)
