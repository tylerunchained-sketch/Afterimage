"""Bounded concurrency tests: strict commit order, partial recovery, abort and retries."""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import pairwise
from unittest.mock import MagicMock, patch

from afterimage import library as lib
from afterimage import media, models, pipeline, reader, recheck, runtime, worker
from afterimage.__main__ import doctor

from .support import FilmCase
from .test_storage import jpeg


class _ThreadedServer:
    def __init__(self, handler_fn, *, before_body=None):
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
                    if before_body:
                        self.wfile.write(data[:1])
                        self.wfile.flush()
                        before_body()
                        data = data[1:]
                    self.wfile.write(data)
                except OSError:
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        self.thread = threading.Thread(target=self.server.serve_forever, args=(.05,), daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def _prompt_text(body):
    return body["messages"][-1]["content"][-1]["text"]


def _unique_windows(item, kind, params, check, start, stop, boundaries=()):
    # Distinct lengths identify requests even when arrival, completion and
    # retry order differ. The same suffix is produced on a resumed run.
    for a, b in pairwise((0, 1, 3, 6, 10, 15, 21, 28)):
        if start <= a and b <= stop:
            check()
            yield a, b, [(a, jpeg("purple"))], {"cuts": []}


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

    def test_concurrency_is_scheduling_only_and_old_keys_can_resume(self):
        original = {"model": "x", "base_url": "http://127.0.0.1:8080/v1"}
        parallel = dict(original, concurrency=3)
        identity = models.identify(original)
        self.assertEqual(models.identify(parallel), identity)
        self.assertEqual(models.identify(dict(parallel, concurrency=1)), identity)
        previous = lib.key(parallel, [])
        self.assertEqual(models.identify(parallel, previous=previous)["config"], previous)
        changed = models.identify(dict(parallel, model="other"), previous=previous)
        self.assertNotEqual(changed["config"], previous)
        self.assertNotEqual(changed["config"], identity["config"])
        report = doctor(self.home, {"audio": parallel, "visual": original})
        self.assertEqual([report["models"][k]["concurrency"] for k in ("visual", "audio", "asr")], [1, 3, 3])

    def test_out_of_order_completion_commits_in_strict_order(self):
        path = self.film(seconds=30, audio=False)
        self.add(path)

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
        self.assertLessEqual(srv.peak, 4)

        rows = self.db.execute("SELECT n,start,end,brief,body FROM notes ORDER BY n").fetchall()
        self.assertGreaterEqual(len(rows), 4)
        self.assertEqual([r["n"] for r in rows], list(range(len(rows))))
        for prev, cur in pairwise(rows):
            self.assertAlmostEqual(prev["end"], cur["start"], places=3)
        for row in rows:
            span = f"片段时长 {row['end'] - row['start']:.3f} 秒。"
            self.assertIn(span, json.loads(row["body"])["raw"])

    @patch.object(pipeline, "windows", _unique_windows)
    def test_mid_batch_failure_preserves_prefix_and_does_not_commit_suffix(self):
        path = self.film(seconds=28, audio=False)
        mid = self.add(path)
        repaired = threading.Event()

        def handle_by_window(idx, body):
            span = _prompt_text(body).splitlines()[0]
            if not repaired.is_set() and " 2.000 " in span:
                return 503, ""
            if " 1.000 " in span:
                time.sleep(0.25)
            return 200, f"画面：{span}"

        srv = _ThreadedServer(handle_by_window)
        self.addCleanup(srv.close)
        models.save(self.home, {"visual": {"model": "fixture", "base_url": srv.url, "concurrency": 4}})
        report = worker.start(self.db, foreground=True)
        self.assertEqual(len(report["failures"]), 1, report)
        rows = self.db.execute("SELECT * FROM notes ORDER BY n").fetchall()
        self.assertEqual([r["n"] for r in rows], [0])
        self.assertIn(" 1.000 ", rows[0]["brief"])
        self.assertEqual(sum(" 2.000 " in _prompt_text(body) for body in srv.calls), 3)
        self.assertTrue(any(" 3.000 " in _prompt_text(body) for body in srv.calls))

        # Lowering concurrency after a failure must not re-bill the saved prefix.
        repaired.set()
        models.save(self.home, {"visual": {"model": "fixture", "base_url": srv.url}})
        lib.retry(self.db, mid)
        resumed = worker.start(self.db, foreground=True)
        self.assertFalse(resumed["failures"], resumed)
        self.assertEqual(resumed["progress"], 1.)
        final_rows = self.db.execute("SELECT * FROM notes ORDER BY n").fetchall()
        self.assertEqual([r["n"] for r in final_rows], list(range(7)))
        self.assertEqual(final_rows[0], rows[0])
        self.assertEqual(sum(" 1.000 " in _prompt_text(body) for body in srv.calls), 1)
        for prev, cur in pairwise(final_rows):
            self.assertAlmostEqual(prev["end"], cur["start"], places=3)

    def test_concurrent_pause_aborts_inflight_and_resumes_cleanly(self):
        path = self.film(seconds=42, audio=False)
        self.add(path)
        gate = threading.Event()
        waiting = threading.Event()

        def handle(idx, body):
            # Only the first window contains the black-to-white flash.
            images = {p["image_url"]["url"] for p in body["messages"][-1]["content"] if p["type"] == "image_url"}
            if len(images) == 1:
                waiting.set()
                gate.wait(timeout=12)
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

        self.assertTrue(waiting.wait(3))
        t_pause = time.monotonic()
        worker.control(self.db, "pause")
        deadline = time.monotonic() + 8
        while self.db.execute("SELECT 1 FROM jobs WHERE state='running'").fetchone():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.03)
        # No response headers are available until we explicitly release the server.
        self.assertLess(time.monotonic() - t_pause, 3.0)

        worker.control(self.db, "release")
        self.assertEqual(proc.wait(8), 0)
        gate.set()

        committed_before = self.db.execute("SELECT n,start,end FROM notes ORDER BY n").fetchall()
        self.assertEqual(len(committed_before), 1)

        final = worker.start(self.db, foreground=True)
        self.assertFalse(final["failures"], final)
        self.assertEqual(final["progress"], 1.)
        rows = self.db.execute("SELECT n,start,end FROM notes ORDER BY n").fetchall()
        self.assertEqual([r["n"] for r in rows], list(range(len(rows))))
        self.assertEqual(rows[0], committed_before[0])
        self.assertAlmostEqual(rows[-1]["end"], 42)
        for prev, cur in pairwise(rows):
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

    def test_pause_during_partial_http_body_does_not_wait_for_server(self):
        reading, release = threading.Event(), threading.Event()

        def stall():
            reading.set()
            release.wait(8)

        srv = _ThreadedServer(lambda *_: (200, "画面：未收完"), before_body=stall)
        self.addCleanup(srv.close)
        self.addCleanup(release.set)
        spec = {"model": "fixture", "base_url": srv.url, "concurrency": 2, "timeout": 6}
        deadline = time.monotonic() + 4

        def check():
            if reading.is_set():
                time.sleep(.1)
                raise lib.Interrupted
            self.assertLess(time.monotonic(), deadline)

        def segments(check):
            yield 0, 1, [(0, jpeg("blue"))], {}

        store = MagicMock()
        with self.assertRaises(lib.Interrupted):
            pipeline._run_windows(segments, models.Engine(), spec, "visual", check, store)
        self.assertLess(time.monotonic(), deadline)
        store.assert_not_called()
        self.assertEqual(len(srv.calls), 1)

    def test_slow_body_is_not_a_network_timeout_or_a_second_request(self):
        srv = _ThreadedServer(lambda *_: (200, "画面：完整"), before_body=lambda: time.sleep(.45))
        self.addCleanup(srv.close)
        spec = {"model": "fixture", "base_url": srv.url, "concurrency": 2, "timeout": 2}
        result = pipeline.observe(models.Engine(), spec, "visual", 0, 1, [(0, jpeg("blue"))], lambda: None)
        self.assertEqual(result["raw"], "画面：完整")
        self.assertEqual(result["attempts"], 1)
        self.assertEqual(len(srv.calls), 1)

    def test_interrupted_producer_propagates_after_signal_only_prefix(self):
        def segments(check):
            yield 0, 1, None, {"gap": True}
            yield 1, 2, None, {"peak": 0}
            raise lib.Interrupted

        saved = []
        deadline = time.monotonic() + 3
        spec = {"model": "x", "command": ["missing.exe", "{port}"], "concurrency": 2}
        with self.assertRaises(lib.Interrupted), patch.object(models.Engine, "select") as choose:
            pipeline._run_windows(segments, models.Engine(), spec, "audio",
                                  lambda: self.assertLess(time.monotonic(), deadline),
                                  lambda *args: saved.append(args[-1]))
        choose.assert_not_called()
        self.assertEqual([row["raw"] for row in saved], ["此处无音频样本", "静音（解码样本全零）"])

    def test_signal_prefix_is_saved_even_if_the_first_model_start_fails(self):
        def segments(check):
            yield 0, 1, None, {"gap": True}
            yield 1, 2, None, {"peak": 0}
            yield 2, 3, b"sound", {}

        saved = []
        spec = {"model": "x", "command": [str(self.root / "missing.exe"), "{port}"], "concurrency": 3}
        with self.assertRaises(models.LocalModelUnavailable):
            pipeline._run_windows(segments, models.Engine(), spec, "audio", lambda: None,
                                  lambda a, b, *args: saved.append((a, b)))
        self.assertEqual(saved, [(0, 1), (1, 2)])

    def test_parallel_audio_and_inherited_asr_keep_separate_observations(self):
        self.add(self.film(seconds=24), subs=lib.ASR)

        def handle(idx, body):
            content = body["messages"][-1]["content"]
            if [item["type"] for item in content] != ["input_audio", "text"]:
                return 400, ""
            time.sleep(.12 if idx % 2 == 0 else .03)
            return 200, "听写原文" if "逐字听写" in _prompt_text(body) else "持续的音调"

        srv = _ThreadedServer(handle)
        self.addCleanup(srv.close)
        spec = {"model": "fixture", "base_url": srv.url, "concurrency": 2}
        models.save(self.home, {"audio": spec, "defer": ["visual"]})
        status = worker.start(self.db, foreground=True)
        self.assertFalse(status["failures"], status)
        self.assertEqual(srv.peak, 2)
        for layer, expected in (("audio", "持续的音调"), ("subtitles", "听写原文")):
            rows = self.db.execute("SELECT n,start,end,body FROM notes JOIN runs USING(version) "
                                   "WHERE layer=? ORDER BY n", (layer,)).fetchall()
            self.assertGreaterEqual(len(rows), 3)
            self.assertEqual({json.loads(row["body"])["raw"] for row in rows}, {expected})
            self.assertAlmostEqual(rows[0]["start"], 0)
            self.assertAlmostEqual(rows[-1]["end"], 24, places=2)
            for prev, cur in pairwise(rows):
                self.assertAlmostEqual(prev["end"], cur["start"])

    def test_late_error_cannot_restart_a_replacement_or_a_busy_server(self):
        spec = {"model": "fixture", "command": ["test.exe", "{port}"], "concurrency": 2}
        engine = models.Engine()
        old, new = MagicMock(), MagicMock()
        old.proc.poll.return_value = new.proc.poll.return_value = None
        engine.spec, engine.child, engine.url = spec, old, "http://127.0.0.1:8080"

        def replacement(*args, **kwargs):
            old.proc.poll.return_value = 1
            engine.reset_if(old)
            engine.spec, engine.child, engine.url = spec, new, "http://127.0.0.1:8081"
            raise models.ModelError("late reply")

        with patch.object(models, "_request", side_effect=replacement), self.assertRaises(models.ModelError):
            engine.ask(spec, "audio", 0, 1, b"wav", lambda: None, restart_on_error=True)
        new.close.assert_not_called()
        self.assertIs(engine.child, new)

        def another_failure(*args, **kwargs):
            def fail(*args, **kwargs):
                raise models.ModelError("concurrent error")
            with patch.object(models, "_request", side_effect=fail), self.assertRaises(models.ModelError):
                engine.ask(spec, "audio", 1, 2, b"wav", lambda: None, restart_on_error=True)
            new.close.assert_not_called()
            return b'{"choices":[{"message":{"content":"success"}}]}'

        with patch.object(models, "_request", side_effect=another_failure):
            result = engine.ask(spec, "audio", 0, 1, b"wav", lambda: None)
        self.assertEqual(result["raw"], "success")
        engine.reset_if(new)
        new.close.assert_called_once()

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
        for prev, cur in pairwise(obs):
            self.assertAlmostEqual(prev["end"], cur["start"], places=3)
        self.assertFalse(self.db.execute("SELECT 1 FROM notes").fetchone())

    def test_parallel_grouped_storyboards_keep_review_times_and_literal_signs(self):
        path = self.film(audio=False)
        lib.enqueue(self.db, path, "海岸", 1, media.inspect(path), subs=lib.SKIP, visual_type="storyboard")
        later = threading.Event()

        def segments(*args, **kwargs):
            yield 0, 1.5, [(.2, jpeg("blue")), (1.1, jpeg("green"))], {"cuts": [.85]}
            yield 1.5, 4, [(1.8, jpeg("red")), (3.2, jpeg("purple"))], {"cuts": [3.]}

        def handle(idx, body):
            if " 1.500 " in _prompt_text(body):
                if not later.wait(3):
                    return 500, ""
                return 200, [{"type": "text", "text": "图1：杯子。"},
                             {"type": "reasoning", "text": "不应入库"},
                             {"type": "output_text", "text": "待确认：图2手指是否碰到杯子？"}]
            later.set()
            return 200, "画面文字：需复核：设备编号"

        srv = _ThreadedServer(handle)
        self.addCleanup(srv.close)
        models.save(self.home, {"visual": {"model": "fixture", "base_url": srv.url, "concurrency": 2,
                                           "image_layout": "images_first", "prompt_style": "concise"}})
        lib.put(self.db, "intent", "run")
        item = lib.claim(self.db)
        with patch.object(pipeline, "windows", segments):
            pipeline.process(self.db, self.home, item, models.Engine(), lambda **kw: None)
        lib.finish(self.db, item, "done")
        self.assertEqual(len(srv.calls), 2)
        for body in srv.calls:
            parts = body["messages"][-1]["content"]
            self.assertEqual([p["type"] for p in parts], ["image_url", "image_url", "text"])
            self.assertIn("覆盖到最后一图", _prompt_text(body))
        self.assertTrue(any("图2（片段内1.700秒）" in _prompt_text(body) for body in srv.calls))
        rows = [json.loads(r[0]) for r in self.db.execute("SELECT body FROM notes ORDER BY n")]
        self.assertEqual(rows[0]["raw"], "图1：杯子。\n待确认：图2手指是否碰到杯子？")
        self.assertEqual(rows[0]["visible"], "图1：杯子。")
        self.assertEqual(rows[1]["visible"], "画面文字：需复核：设备编号")
        self.assertEqual(rows[1]["flags"], [])
        job, = self.db.execute("SELECT * FROM jobs WHERE parent IS NOT NULL")
        self.assertEqual(recheck.pending_plan(self.db, {**job, "mode": "standard"}),
                         {"ranges": [[.85, 1.5]], "topics": ["action"]})

    def test_staggered_timeouts_wait_for_siblings_then_restart_once(self):
        self._check_pending_restart("timeout")

    def test_pending_restart_is_cancelled_by_a_slow_success(self):
        self._check_pending_restart("success")

    def test_pause_while_waiting_for_restart_retires_only_the_failed_instance(self):
        self._check_pending_restart("pause")

    def _check_pending_restart(self, outcome):
        engine = models.Engine()
        spec = {"model": "fixture", "command": ["fixture.exe", "{port}"], "concurrency": 2}
        old, new = MagicMock(), MagicMock()
        old.proc.poll.return_value = new.proc.poll.return_value = None
        engine.spec, engine.child, engine.url = spec, old, "http://127.0.0.1:8080"
        busy, finish, waiting = threading.Event(), threading.Event(), threading.Event()

        def select(*args):
            if engine.child is None:
                engine.spec, engine.child, engine.url = spec, new, "http://127.0.0.1:8081"

        def send(url, *args, **kwargs):
            if ":8081/" in url:
                return b'{"choices":[{"message":{"content":"recovered"}}]}'
            if not busy.is_set():
                busy.set()
                if not finish.wait(5):
                    raise AssertionError("stalled test worker")
                if outcome == "pause":
                    raise lib.Interrupted
                if outcome == "success":
                    return b'{"choices":[{"message":{"content":"slow reply"}}]}'
            elif waiting.is_set():
                return b'{"choices":[{"message":{"content":"reused"}}]}'
            raise TimeoutError

        def ask(check=lambda: None, restart=False):
            return engine.ask(spec, "audio", 0, 1, b"wav", check, restart_on_error=restart)

        def check_waiter():
            waiting.set()
            if outcome == "pause" and finish.is_set():
                raise lib.Interrupted

        with (patch.object(models, "_request", side_effect=send),
              patch.object(engine, "select", side_effect=select), ThreadPoolExecutor(2) as pool):
            slow = pool.submit(ask)
            try:
                self.assertTrue(busy.wait(3))
                with self.assertRaises(TimeoutError):
                    ask(restart=True)
                old.close.assert_not_called()
                # The next retry cannot keep the unhealthy instance busy.
                retry = pool.submit(ask, check_waiter)
                self.assertTrue(waiting.wait(3))
                self.assertFalse(retry.done())
            finally:
                finish.set()
            if outcome == "success":
                self.assertEqual(slow.result(3)["raw"], "slow reply")
                self.assertEqual(retry.result(3)["raw"], "reused")
                self.assertIs(engine.child, old)
                old.close.assert_not_called()
            elif outcome == "pause":
                for future in (slow, retry):
                    with self.assertRaises(lib.Interrupted):
                        future.result(3)
                self.assertIsNone(engine.child)
                old.close.assert_called_once()
            else:
                with self.assertRaises(TimeoutError):
                    slow.result(3)
                self.assertEqual(retry.result(3)["raw"], "recovered")
                old.close.assert_called_once()
        self.assertFalse(engine._restart_pending)
        self.assertEqual(engine._in_use, 0)
        new.close.assert_not_called()

    def test_ordinary_pause_keeps_healthy_service_but_denial_cannot_clear_a_restart(self):
        spec = {"model": "fixture", "command": ["fixture.exe", "{port}"], "concurrency": 2}
        engine = models.Engine()
        child = MagicMock()
        child.proc.poll.return_value = None
        engine.spec, engine.child, engine.url = spec, child, "http://127.0.0.1:8080"
        with patch.object(models, "_request", side_effect=lib.Interrupted), self.assertRaises(lib.Interrupted):
            engine.ask(spec, "audio", 0, 1, b"wav", lambda: None, restart_on_error=True)
        child.close.assert_not_called()

        def denied(*args, **kwargs):
            engine.reset_if(child)
            child.close.assert_not_called()
            raise PermissionError

        with patch.object(models, "_request", side_effect=denied), self.assertRaises(PermissionError):
            engine.ask(spec, "audio", 0, 1, b"wav", lambda: None)
        child.close.assert_called_once()
        self.assertIsNone(engine.child)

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
