"""No installed models, network services or personal settings needed."""
from contextlib import contextmanager
from io import BytesIO
import json
from pathlib import Path
from unittest.mock import Mock, patch

from afterimage import annotations, library as lib, media, models, portrait_index as index
from afterimage import portrait_runner as runner, portraits, reader, runtime, worker
from .support import FilmCase
from .test_portraits import region
from .test_storage import SyntheticLibrary
from .test_worker import fixture


@contextmanager
def detected():
    blob = index.pack([region()], 128)
    with patch.object(runner, "settings", return_value={}), patch.object(runner, "_reply", return_value=True), \
            patch.object(runner, "_launch") as launch, \
            patch.object(runner, "_request", side_effect=lambda proc, images: [blob] * len(images)) as request:
        yield launch, request


class Automatic(FilmCase):
    def test_import_then_worker_only_indexes_enabled_entries(self):
        for ep in (8, 9):
            path = self.film(f"{ep}.mkv")
            lib.enqueue(self.db, path, "甲", ep, media.inspect(path), subs=lib.SKIP,
                        portrait_kind="live" if ep == 9 else None)
        models.save(self.home, fixture(self.root, "unsure"))
        with detected() as (launch, request):
            state = worker.start(self.db, foreground=True)
            self.assertFalse(state["failures"])
            self.assertEqual(state["progress"], 1.)
            first, second = state["items"]
            self.assertNotIn("portraits", first["stages"])
            self.assertEqual(second["stages"]["portraits"]["done"], 1)
            launch.assert_called_once()
            count = sum(len(c.args[1]) for c in request.call_args_list)
            self.assertGreater(count, 0)
            scope = reader.Scope("甲", 9)
            result = portraits.find(self.db, scope, mid=second["id"])
            self.assertEqual((result["indexed"], result["frames"]), (count, count))
            self.assertTrue(result["items"])
            self.assertFalse(annotations.gallery(self.db, scope))
            self.assertNotIn("portraits", reader.coverage(self.db, scope)[1]["layers"])
            self.assertEqual(portraits.find(self.db, reader.Scope("甲", 8))["indexed"], 0)
            lib.schedule_review(self.db, second["id"], "visual", 0, 2)
            self.assertFalse(worker.start(self.db, foreground=True)["failures"])
            self.assertEqual(launch.call_count, 2)
            worker.start(self.db, foreground=True)
            self.assertEqual(launch.call_count, 2)


class QueueTests(SyntheticLibrary):
    def rows(self):
        return worker.status(self.db)["items"]

    def test_pause_after_batch_and_resume_without_original_or_new_analysis(self):
        mid = self.add(ep=9)
        self.record(mid, *(["green"] * 17))
        Path(lib.medium(self.db, mid)["path"]).unlink()
        before = list(self.db.execute("SELECT * FROM jobs"))
        lib.apply_presets(self.db, self.rows(), portrait_kind="live")
        with detected() as (launch, request):
            first = request.side_effect

            def pause(proc, images):
                worker.control(self.db, "release")
                return first(proc, images)

            request.side_effect = pause
            state = worker.start(self.db, foreground=True)
            self.assertEqual(state["intent"], "release")
            self.assertEqual(state["ready"], [mid])
            self.assertEqual(self.db.execute("SELECT count(*) FROM portrait_cache").fetchone()[0], 12)
            launch.return_value.close.assert_called_once()
            self.db.execute("UPDATE jobs SET elapsed=42 WHERE layer='portraits'")
            request.side_effect = first
            resumed = worker.start(self.db, foreground=True)
            self.assertFalse(resumed["failures"])
            self.assertGreaterEqual(resumed["items"][0]["stages"]["portraits"]["elapsed"], 42)
            self.assertEqual([len(c.args[1]) for c in request.call_args_list], [12, 5])
        self.assertEqual(before, list(self.db.execute("SELECT * FROM jobs WHERE layer!='portraits'")))
        self.assertFalse(runtime.busy(self.home, "engine"))

    def test_missing_config_is_retryable_and_bad_helper_output_fails(self):
        self.record(self.add(), "black")
        lib.apply_presets(self.db, self.rows(), portrait_kind="animation")
        with patch.object(runner, "SETTINGS", self.root / "empty"):
            fail, = worker.start(self.db, foreground=True)["failures"]
        self.assertIn("角色索引设置", fail["error"])
        self.assertEqual(fail["layer"], "portraits")
        proc = Mock(stdin=BytesIO(), stdout=BytesIO(b""))
        with self.assertRaisesRegex(RuntimeError, "OpenCV"):
            runner._request(proc, [b"x"])
        lib.apply_presets(self.db, self.rows(), portrait_kind="live")
        with detected():
            self.assertFalse(worker.start(self.db, foreground=True)["failures"])
        lib.apply_presets(self.db, self.rows(), portrait_kind="")
        self.assertNotIn("portraits", self.rows()[0]["stages"])
        self.assertEqual(portraits.find(self.db, reader.Scope("甲", 1))["indexed"], 1)

    def test_batch_keeps_unselected_and_rejects_stale_selection(self):
        a, b, c = (self.add(ep=i) for i in (7, 8, 9))
        for mid in (a, b, c):
            self.record(mid, "black")
        rows = self.rows()
        lib.edit(self.db, c, mode="deep")
        with self.assertRaisesRegex(ValueError, "未修改"):
            lib.apply_presets(self.db, [rows[0], rows[2]], visual_type="animation")
        self.assertEqual(self.rows()[0]["visual_type"], "general")
        self.assertEqual(self.rows()[0]["stages"]["visual"]["done"], 1)
        lib.apply_presets(self.db, self.rows()[::2], visual_type="animation")
        self.assertEqual([r["mode"] for r in self.rows()], ["standard", "standard", "deep"])
        self.assertEqual([r["visual_type"] for r in self.rows()], ["animation", "general", "animation"])
        self.assertEqual([r["stages"]["visual"]["done"] for r in self.rows()], [0, 1, 0])
        self.assertEqual(self.db.execute("SELECT count(*) FROM notes").fetchone()[0], 3)

    def test_manual_limits_mid_time_and_missing_images(self):
        from afterimage.portrait_setup import backfill
        one, two = self.add(ep=9), self.add(ep=9)
        self.record(one, "black")
        paths = self.record(two, "green", "red", "blue")
        paths[-1].unlink()
        before = list(self.db.execute("SELECT * FROM jobs"))
        scope = reader.Scope("甲", 9)

        def run(scope, **filters):
            return backfill(self.home, [(two, scope, filters)], "live", lambda: None, lambda *args: None)

        with detected() as (launch, request):
            self.assertEqual(run(reader.Scope("甲", 9, 3.9)), (0, 0, 0))
            self.assertEqual(run(scope, start=1, end=2), (1, 0, 1))
            self.assertEqual(run(scope, start=1, end=2), (0, 1, 1))
            self.assertEqual(launch.call_count, 1)
            with self.assertRaisesRegex(ValueError, "不可读"):
                run(scope)
            with runtime.exclusive(self.home, "engine"), self.assertRaises(runtime.Busy):
                run(scope)
        self.assertEqual(portraits.find(self.db, scope, mid=one)["indexed"], 0)
        self.assertEqual(portraits.find(self.db, scope, mid=two)["indexed"], 2)
        self.assertEqual(before, list(self.db.execute("SELECT * FROM jobs")))
        self.assertNotIn("annotations", json.loads(lib.medium(self.db, two)["info"]))
