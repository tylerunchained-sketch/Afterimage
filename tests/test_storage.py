"""Destructive paths run only on generated data in a fresh temporary directory."""
from contextlib import closing, contextmanager
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from afterimage import library as lib, pipeline, reader, runtime, storage
from afterimage.__main__ import execute, parser


def jpeg(color):
    buf = BytesIO()
    Image.new("RGB", (16, 12), color).save(buf, "JPEG")
    return buf.getvalue()


class SyntheticLibrary(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / "catalog"
        self.db = lib.connect(self.home)
        self.addCleanup(self.db.close)
        self.side = self.root / "side.srt"
        self.side.write_bytes(b"generated test text")
        self.serial = 0

    def add(self, title="甲", ep=1):
        self.serial += 1
        source = self.root / f"source-{self.serial}.mkv"
        source.write_bytes(b"synthetic media " + bytes([self.serial]))
        info = {"track": None, "subs": [str(self.side)], "duration": 4, "audio": []}
        return lib.enqueue(self.db, source, title, ep, info, subs=lib.SKIP)

    def record(self, mid, *colors):
        m = lib.medium(self.db, mid)
        job = dict(self.db.execute("SELECT * FROM jobs WHERE media=? AND layer='visual'", (mid,)).fetchone())
        item = {**job, **m, "job": job["id"], "sha": lib.digest(m["path"])}
        self.db.execute("UPDATE jobs SET state='running' WHERE id=?", (job["id"],))
        lib.begin_run(self.db, item, {"kind": "visual", "test": True})
        with lib.transaction(self.db):
            step = min(1, 4 / len(colors))
            frames = pipeline.store_frames(self.home, [(i * step, jpeg(c)) for i, c in enumerate(colors)])
            lib.record(self.db, item, 0, 0, 4, "测试", {"raw": "测试"}, frames=frames)
        lib.finish(self.db, item, "done")
        return [self.home / name for _, name in frames]

    def remove(self, title="甲", ids=None, **kwargs):
        preview = storage.preview(self.db, title, ids)
        return storage.remove(self.db, title, ids, preview["preview_id"], **(kwargs or {"no_backup": True}))


class StorageTests(SyntheticLibrary):
    def test_last_episode_removal_clears_only_its_saved_progress(self):
        one = self.add()
        self.add(ep=2)
        self.add("乙")
        lib.put(self.db, "through/甲", "看完")
        lib.put(self.db, "through/乙", "1@00:02")
        self.remove(ids=[one])
        self.assertEqual(lib.get(self.db, "through/甲"), "看完")
        self.remove()
        self.assertEqual(lib.get(self.db, "through/甲"), "")
        self.assertEqual(lib.get(self.db, "through/乙"), "1@00:02")

    def test_distinct_birth_and_write_times_use_the_same_file_identity(self):
        pic, = self.record(self.add(), "orange")
        os.utime(pic, (1701000000, 1701000000))
        with pic.open("rb") as file:
            self.assertEqual(storage._identity(pic.lstat()), storage._identity(os.fstat(file.fileno())))
        result = self.remove()
        self.assertEqual(result["kept"], 0)
        self.assertFalse(pic.exists())

    def test_episode_history_and_verified_offline_backup(self):
        one, two, other = self.add(), self.add(ep=2), self.add("乙")
        source = Path(lib.medium(self.db, one)["path"])
        old, shared = self.record(one, "orange", "black")
        lib.reset(self.db, one, "visual")
        current, = self.record(one, "green")
        lib.schedule_review(self.db, one, "visual", 0, 2)
        self.record(two, "black", "purple")
        other_pic, = self.record(other, "black")
        lib.rearrange(self.db, one, "archive")
        plan = storage.preview(self.db, "甲", [one])
        self.assertEqual((plan["unique_frames"], plan["shared"], plan["counts"]["runs"]), (2, 1, 2))
        self.assertTrue(current.exists() and source.exists() and old.exists())
        result = self.remove(ids=[one], backup=self.root)
        self.assertEqual(result["removed_frame_bytes"], plan["estimated_frame_bytes"])
        self.assertTrue(source.exists() and shared.exists() and other_pic.exists())
        self.assertFalse(current.exists() or old.exists())
        self.assertEqual(self.side.read_bytes(), b"generated test text")
        self.assertEqual(storage.choices(self.db, "甲"), [{"id": two, "ep": 2}])
        self.assertFalse(self.db.execute("SELECT 1 FROM jobs WHERE media=?", (one,)).fetchone())
        self.assertFalse(self.db.execute("PRAGMA foreign_key_check").fetchall())
        backup = Path(result["backup"])
        self.assertFalse((backup / "models.json").exists())
        source.rename(self.root / "offline")
        with closing(lib.connect(backup, readonly=True)) as copy:
            self.assertEqual(storage.choices(copy, "甲"), [{"id": one, "ep": 1}])
            self.assertEqual(storage.choices(copy, "乙"), [])
            self.assertEqual(len(reader.versions(copy, reader.Scope("甲", 1), one)), 2)
            self.assertEqual(copy.execute("SELECT count(*) FROM jobs").fetchone()[0], 4)
            for (name,) in copy.execute("SELECT file FROM frames"):
                self.assertEqual(lib.digest(backup / name), Path(name).stem)
        self.remove()
        self.assertTrue(shared.exists())
        self.remove("乙")
        self.assertFalse(shared.exists())
        self.assertFalse(reader.works(self.db))
        self.assertEqual(storage.pending(self.db), 0)

    def test_stale_plan_wrong_title_replaced_media_and_no_implicit_consent(self):
        mid = self.add()
        pic, = self.record(mid, "red")
        plan = storage.preview(self.db, "甲")
        for options in ({}, {"no_backup": True, "backup": self.root}):
            with self.assertRaises(ValueError):
                storage.remove(self.db, "甲", None, plan["preview_id"], **options)
        with self.assertRaises(ValueError):
            storage.preview(self.db, "乙", [mid])
        with self.assertRaises(ValueError):
            storage.remove(self.db, "甲", [mid], plan["preview_id"], no_backup=True)
        other = self.add(ep=2)
        with self.assertRaises(ValueError):
            storage.remove(self.db, "甲", None, plan["preview_id"], no_backup=True)
        plan = storage.preview(self.db, "甲", [mid])
        lib.edit(self.db, mid, ep=21)
        with self.assertRaises(ValueError):
            storage.remove(self.db, "甲", [mid], plan["preview_id"], no_backup=True)
        self.assertTrue(pic.exists())
        previous_job = self.db.execute("SELECT max(id) FROM jobs").fetchone()[0]
        self.remove()
        new = self.add()
        self.assertGreater(new, other)
        self.assertGreater(self.db.execute("SELECT min(id) FROM jobs").fetchone()[0], previous_job)
        with self.assertRaises(ValueError):
            lib.edit(self.db, mid, title="旧窗口")
        self.assertEqual(lib.medium(self.db, new)["title"], "甲")

    def test_atomic_catalogue_and_busy_selection(self):
        mid = self.add()
        pic, = self.record(mid, "red")
        self.db.execute("UPDATE jobs SET state='running' WHERE media=? AND layer='visual'", (mid,))
        with runtime.exclusive(self.home), self.assertRaisesRegex(ValueError, "处理"):
            self.remove()
        self.db.execute("UPDATE jobs SET state='done' WHERE media=? AND layer='visual'", (mid,))
        self.db.execute("""CREATE TEMP TRIGGER cancel BEFORE DELETE ON notes
                         BEGIN SELECT RAISE(ABORT,'synthetic interruption'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.remove()
        self.assertTrue(pic.exists())
        self.assertEqual(self.db.execute("SELECT count(*) FROM frames").fetchone()[0], 1)
        self.assertEqual(storage.pending(self.db), 0)
        self.assertTrue(lib.medium(self.db, mid))

    def test_concurrent_panel_and_agent_can_commit_only_once(self):
        self.record(self.add(), "yellow")
        plan = storage.preview(self.db, "甲")
        gate = Barrier(2)

        def confirm():
            with closing(lib.connect(self.home)) as db:
                gate.wait(timeout=5)
                try:
                    storage.remove(db, "甲", None, plan["preview_id"], no_backup=True)
                    return "ok"
                except ValueError:
                    return "stale"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(confirm) for _ in range(2)]
            self.assertCountEqual([r.result(timeout=15) for r in results], ["stale", "ok"])
        self.assertFalse(reader.works(self.db))
        self.assertFalse(storage.pending(self.db))

    def test_new_episode_during_backup_invalidates_whole_work_consent(self):
        self.record(self.add(), "purple")
        original = storage._backup

        def also_import(*args):
            saved = original(*args)
            with closing(lib.connect(self.home)) as other:
                source = self.root / "different.mkv"
                source.write_bytes(b"test")
                lib.enqueue(other, source, "甲", 2, {"track": None, "audio": [], "duration": 4, "subs": []})
            return saved

        with patch.object(storage, "_backup", also_import), self.assertRaisesRegex(ValueError, "已保存备份"):
            self.remove(backup=self.root)
        self.assertEqual(len(storage.choices(self.db, "甲")), 2)
        self.assertFalse(storage.pending(self.db))

    def test_missing_frame_prevents_incomplete_backup(self):
        pic, = self.record(self.add(), "purple")
        pic.rename(self.root / "offline.jpg")
        plan = storage.preview(self.db, "甲")
        self.assertEqual(plan["missing"], 1)
        with self.assertRaisesRegex(ValueError, "备份未完成"):
            self.remove(backup=self.root)
        self.assertTrue(reader.works(self.db))
        self.remove()
        self.assertTrue((self.root / "offline.jpg").exists())

    def test_reject_backup_inside_library(self):
        pic, = self.record(self.add(), "navy")
        for location in (self.home, pic.parent):
            with self.assertRaisesRegex(ValueError, "之外"):
                self.remove(backup=location)
        self.assertTrue(pic.exists())
        self.assertTrue(reader.works(self.db))

    def test_later_alias_is_protected_during_retry(self):
        shared, = self.record(self.add(), "gray")
        with patch.object(storage, "_unlink", side_effect=PermissionError()):
            self.remove()
        self.record(self.add("乙"), "gray")
        name = shared.relative_to(self.home).as_posix().replace("frames/", "frames/./").upper()
        self.db.execute("UPDATE frames SET file=?", (name,))
        plan = storage.retry(self.db)
        result = storage.retry(self.db, confirm=plan["preview_id"])
        self.assertEqual(result["kept"], 1)
        self.assertTrue(shared.exists())

    def test_worker_republishes_a_frame_between_reclaim_batches(self):
        self.record(self.add(), *((i * 3, i * 2, i) for i in range(70)))
        with patch.object(storage, "_reclaim", side_effect=OSError("interruption")):
            self.remove()
        self.assertGreater(storage.pending(self.db), 64)
        last = max(self.home.rglob("*.jpg"), key=lambda f: f.stem)
        data = last.read_bytes()
        second = self.add("乙")
        lib.put(self.db, "intent", "run")
        original = lib.transaction
        batches = 0

        @contextmanager
        def interleave(connection):
            nonlocal batches
            if connection is self.db:
                batches += 1
                if batches == 2:
                    with closing(lib.connect(self.home)) as other:
                        item = lib.claim(other)
                        engine = Mock()
                        engine.ask.return_value = {"raw": "新记录"}
                        pipeline.process(other, self.home, item, engine, lambda **kw: None)
                        lib.finish(other, item, "done")
            with original(connection):
                yield

        plan = storage.retry(self.db)
        with (patch.object(lib, "transaction", interleave),
              patch.object(pipeline.models, "settings", return_value={"visual": {"model": "fixture"}}),
              patch.object(pipeline, "windows", return_value=[(0, 4, [(0, data)], {"cuts": []})])):
            result = storage.retry(self.db, confirm=plan["preview_id"])
        self.assertEqual(result["kept"], 1)
        self.assertEqual(last.read_bytes(), data)
        self.assertEqual(reader.frame(self.db, reader.Scope("乙", 1), second, 0)[1], last)

    def test_guard_direct_paths_changed_bytes_hardlinks_and_sidecars(self):
        mid = self.add()
        src = Path(lib.medium(self.db, mid)["path"])
        before = src.read_bytes()
        changed, linked, side, _ = self.record(mid, "red", "green", "yellow", "gray")
        changed.write_bytes(b"replacement")
        copy = self.root / "hardlink.jpg"
        os.link(linked, copy)
        self.db.execute("UPDATE media SET subs=? WHERE id=?", (lib.pack([str(side)]), mid))
        self.db.execute("UPDATE frames SET file=? WHERE at=3", ("../" + src.name,))
        plan = storage.preview(self.db, "甲")
        self.assertEqual(plan["protected"], 3)
        with self.assertRaises(ValueError):
            self.remove(backup=self.root)
        self.assertTrue(lib.medium(self.db, mid))
        result = self.remove()
        self.assertEqual((result["kept"], result["removed_frame_bytes"]), (1, 0))
        self.assertEqual(src.read_bytes(), before)
        self.assertEqual(changed.read_bytes(), b"replacement")
        self.assertTrue(linked.exists() and copy.exists() and side.exists())

    def test_redirected_frame_directory(self):
        mid = self.add()
        pic, = self.record(mid, "red")
        original = pic.parent
        outside = self.root / "outside"
        original.rename(outside)
        try:
            original.symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"symlink not available: {exc}")
        self.assertEqual(storage.preview(self.db, "甲")["protected"], 1)
        self.remove()
        self.assertTrue((outside / pic.name).exists())

    def test_interrupted_reclaim_text_is_gone_and_live_references_are_rechecked(self):
        mid = self.add()
        retained, changed, free = self.record(mid, "blue", "gray", "green")
        with patch.object(storage, "_reclaim", side_effect=OSError("test interruption")):
            result = self.remove()
        self.assertIn("warning", result)
        self.assertFalse(reader.works(self.db))
        self.assertEqual(storage.pending(self.db), 3)
        self.record(self.add("乙"), "blue")
        changed.write_bytes(b"new content")
        preview = storage.retry(self.db)
        with self.assertRaises(ValueError):
            storage.retry(self.db, confirm="wrong")
        result = storage.retry(self.db, confirm=preview["preview_id"])
        self.assertEqual(result["kept"], 2)
        self.assertTrue(retained.exists() and changed.exists())
        self.assertFalse(free.exists())
        self.assertEqual(storage.pending(self.db), 0)

    def test_user_locked_frame_can_be_retried(self):
        mid = self.add()
        pic, = self.record(mid, "teal")
        lock = pic.open("rb") if os.name == "nt" else patch.object(storage, "_unlink", side_effect=PermissionError())
        with lock:
            result = self.remove()
        self.assertEqual(result["retry"], 1)
        self.assertTrue(pic.exists())
        preview = storage.retry(self.db)
        self.assertEqual(preview["pending"], 1)
        storage.retry(self.db, confirm=preview["preview_id"])
        self.assertFalse(pic.exists())

    def test_command_line_preview_and_explicit_consent(self):
        first, second = self.add(), self.add(ep=2)
        self.record(first, "blue")
        root = parser()

        def run(*args):
            return execute(root.parse_args(["--home", str(self.home), *args]))
        selection = ("remove", "--title", "甲", "--id", str(first))
        plan = run(*selection)
        self.assertTrue(lib.medium(self.db, first))
        self.assertTrue(plan["preview_id"].startswith("remove-"))
        cleanup = run("reclaim")
        self.assertTrue(cleanup["preview_id"].startswith("reclaim-"))
        with self.assertRaises(ValueError):
            run(*selection, "--confirm", cleanup["preview_id"], "--no-backup")
        with self.assertRaises(ValueError):
            run("reclaim", "--confirm", plan["preview_id"])
        self.assertEqual(plan["entries"], [{"id": first, "ep": 1}])
        with self.assertRaises(ValueError):
            run(*selection, "--confirm", plan["preview_id"])
        result = run(*selection, "--confirm", plan["preview_id"], "--no-backup")
        self.assertEqual(result["removed"], plan["entries"])
        self.assertEqual(storage.choices(self.db, "甲"), [{"id": second, "ep": 2}])
        self.assertEqual(run("reclaim")["pending"], 0)
