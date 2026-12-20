"""Use disposable catalogues and generated media, never a real library."""
from contextlib import closing
import json
from pathlib import Path
from unittest.mock import patch

from afterimage import annotations, board, locations, models, reader, relocate, runtime, storage, worker
from afterimage import library as lib
from afterimage.__main__ import execute, parser

from .support import FilmCase
from .test_storage import SyntheticLibrary
from .test_worker import fixture


class FolderTests(SyntheticLibrary):
    def setUp(self):
        super().setUp()
        self.parent = self.root / "新资料"
        self.parent.mkdir()

    def move(self, title="甲", parent=None, **kwargs):
        parent = parent or self.parent
        snap = relocate.preview(self.db, title, parent)
        return relocate.move(self.db, title, parent, snap["preview_id"], **kwargs)

    def test_shared_old_library_annotations_and_backup(self):
        one = self.add()
        old, shared = self.record(one, "blue", "yellow")
        two = self.add(ep=2)
        self.record(two, "blue")
        other = self.add("乙")
        self.record(other, "yellow")
        source = Path(lib.medium(self.db, one)["path"])
        scope = reader.Scope("甲", 2)
        ref = reader.query(self.db, scope, mid=one)["items"][0]["ref"]
        annotations.mark(self.db, scope, ref, "一", 0, .2, .4)
        annotations.check(self.db, scope, ref, "correction", "合成意见")
        old_bytes = old.read_bytes()
        result = self.move()
        dest = Path(result["directory"])
        self.assertEqual(dest, self.parent / "甲")
        self.assertTrue(source.exists() and shared.exists())
        self.assertFalse(old.exists())
        self.assertEqual(locations.path_for(self.db, two), dest)
        self.assertEqual(reader.frame(self.db, scope, one, 0)[1].read_bytes(), old_bytes)
        self.assertIn(str(dest), annotations.gallery(self.db, scope)["一"][0]["path"])
        self.assertNotIn("一", annotations.gallery(self.db, reader.Scope("甲", 1)))
        self.assertTrue(board.build(self.db, scope, [ref])[0])
        self.assertTrue(any("合成意见" in p.read_text("utf8") for p in dest.rglob("*.json")))
        for pic in dest.rglob("*.jpg"):
            self.assertEqual(lib.digest(pic), pic.stem)
        saved = self.remove(ids=[one], backup=self.root)
        with closing(lib.connect(saved["backup"], readonly=True)) as copy:
            self.assertTrue(board.build(copy, scope, [ref])[0])
        self.assertEqual(reader.frame(self.db, scope, two, 0)[1].read_bytes(), old_bytes)
        self.remove()
        self.assertTrue(shared.exists() and source.exists())
        self.assertFalse(list(dest.rglob("*.jpg")) + list(dest.rglob("*.json")))

    def test_stale_approval_and_interruption_resume(self):
        mid = self.add()
        photos = self.record(mid, "green", "blue")
        plan = relocate.preview(self.db, "甲", self.parent)
        with self.assertRaises(ValueError):
            relocate.move(self.db, "甲", self.root, plan["preview_id"])
        with patch.object(relocate.shutil, "disk_usage", return_value=type("Full", (), {"free": 0})):
            with self.assertRaisesRegex(ValueError, "不足"):
                self.move()
        self.assertFalse(list(self.parent.iterdir()))
        with self.assertRaisesRegex(ValueError, "未完成迁移"):
            self.move(progress=lambda *_: (_ for _ in ()).throw(OSError("模拟中断")))
        self.assertTrue(all(p.exists() for p in photos))
        self.assertEqual(locations.path_for(self.db, mid), self.home)
        partial, = self.parent.iterdir()
        self.assertEqual(self.move()["directory"], str(partial))
        self.assertEqual(locations.path_for(self.db, mid), partial)
        self.assertFalse(any(p.exists() for p in photos))
        with self.assertRaises(ValueError):
            self.move()

    def test_interrupted_move_with_missing_or_replaced_staging(self):
        mid = self.add()
        original, = self.record(mid, "red")

        def cut(*_):
            raise OSError("模拟中断")

        with self.assertRaisesRegex(ValueError, "未完成迁移"):
            self.move(progress=cut)
        self.assertTrue(relocate.preview(self.db, "甲", self.parent)["resuming"])
        partial, = self.parent.iterdir()
        partial.rename(self.root / "已移走的临时资料")
        partial.mkdir()
        with self.assertRaisesRegex(ValueError, "归属"):
            self.move()
        self.assertFalse(list(partial.iterdir()))
        partial.rmdir()
        self.assertFalse(relocate.preview(self.db, "甲", self.parent)["resuming"])
        with patch.object(relocate.shutil, "disk_usage", return_value=type("Full", (), {"free": 0})):
            with self.assertRaisesRegex(ValueError, "不足"):
                self.move()
        self.assertTrue(original.exists())
        self.assertEqual(self.move()["directory"], str(partial))
        self.assertTrue(reader.frame(self.db, reader.Scope("甲", 1), mid, 0)[1].exists())

    def test_pending_cleanup_guards_only_its_required_copy(self):
        one = self.add()
        two = self.add(ep=2)
        locked, = self.record(one, "teal")
        self.record(two, "pink")
        unlink = storage._unlink

        def held(path, expected):
            if path == locked:
                raise PermissionError("文件被占用")
            unlink(path, expected)

        with patch.object(storage, "_unlink", held):
            self.assertEqual(self.move()["retry"], 1)
        with self.assertRaisesRegex(ValueError, "继续清理"):
            self.move(parent=self.root)
        with self.assertRaisesRegex(ValueError, "继续清理"):
            self.remove(ids=[one])
        self.remove(ids=[two])
        self.assertTrue(locked.exists())
        self.assertEqual(storage.retry(self.db, confirm=storage.retry(self.db)["preview_id"])["retry"], 0)
        self.assertFalse(locked.exists())
        self.assertEqual(self.move(parent=self.root)["moved"], 1)
        self.remove()
        self.assertFalse(storage.pending(self.db))

    def test_split_legacy_and_managed_history(self):
        one = self.add()
        self.record(one, "green")
        self.move()
        for ep in (2, 3):
            lib.edit(self.db, one, ep=ep)
        saved = {p.name: p.read_bytes() for p in (self.parent / "甲").rglob("*.json")}
        self.assertGreaterEqual(len(saved), 4)
        two = self.add(ep=4)
        self.record(two, "green")
        self.assertEqual(len(locations.directories(self.db, "甲")), 2)
        target = Path(self.move(parent=self.root)["directory"])
        self.assertEqual(len(list(target.rglob("*.jpg"))), 1)
        self.assertTrue(saved.items() <= {p.name: p.read_bytes() for p in target.rglob("*.json")}.items())
        with self.assertRaisesRegex(ValueError, "资料库之外"):
            self.remove(backup=target)
        self.assertEqual(locations.directories(self.db, "甲"), [target])

    def test_old_deletion_journal_and_reserved_folder(self):
        old, = self.record(self.add(), "green")
        identity = storage._identity(old.lstat())
        with patch.object(storage, "_reclaim", side_effect=OSError("旧版清理中断")):
            self.remove()
        self.db.execute("UPDATE control SET name=?,value=? WHERE name GLOB 'reclaim/*'",
                        ("reclaim/old/" + old.stem, lib.pack(identity)))
        storage.retry(self.db, confirm=storage.retry(self.db)["preview_id"])
        self.assertFalse(old.exists())
        self.assertFalse(storage.pending(self.db))
        self.add("作品")
        result = self.move("作品", self.home)
        self.assertNotEqual(Path(result["directory"]), locations.default(self.db))
        self.assertFalse(locations.default(self.db).exists())
        self.assertTrue(list(Path(result["directory"]).rglob("*.json")))

    def test_work_changed_during_copy(self):
        mid = self.add()
        pic, = self.record(mid, "red")

        def change(*_):
            with closing(lib.connect(self.home)) as other:
                lib.edit(other, mid, ep=9)

        with self.assertRaisesRegex(ValueError, "变化"):
            self.move(progress=change)
        self.assertTrue(pic.exists())
        self.assertEqual(locations.path_for(self.db, mid), self.home)
        self.assertEqual(lib.medium(self.db, mid)["ep"], 9)
        self.assertEqual(storage.pending(self.db), 0)

    def test_corrupt_source_and_busy_job_keep_old_files(self):
        mid = self.add()
        pic, = self.record(mid, "red")
        self.db.execute("UPDATE jobs SET state='running' WHERE media=?", (mid,))
        with runtime.exclusive(self.home), self.assertRaisesRegex(ValueError, "正在处理"):
            self.move()
        pic.write_bytes(b"broken")
        with self.assertRaisesRegex(ValueError, "不一致"):
            self.move()
        self.assertTrue(pic.exists())
        self.assertEqual(locations.path_for(self.db, mid), self.home)

    def test_missing_destination_during_reclaim_does_not_destroy_last_copy(self):
        mid = self.add()
        pic, = self.record(mid, "navy")
        with patch.object(storage, "_reclaim", side_effect=OSError("模拟清理中断")):
            res = self.move()
        self.assertTrue(res.get("warning"))
        dest = Path(res["directory"])
        unplugged = self.root / "离线"
        dest.rename(unplugged)
        result = storage.retry(self.db, confirm=storage.retry(self.db)["preview_id"])
        self.assertTrue(result["retry"] and pic.exists())
        unplugged.rename(dest)
        self.assertEqual(storage.retry(self.db, confirm=storage.retry(self.db)["preview_id"])["retry"], 0)
        self.assertFalse(pic.exists())
        self.assertEqual(locations.path_for(self.db, mid), dest)

    def test_offline_and_replaced_destination_leave_original(self):
        mid = self.add()
        original, = self.record(mid, "cyan")
        plan = relocate.preview(self.db, "甲", self.parent)
        renamed = self.root / "旧目标"
        self.parent.rename(renamed)
        self.parent.mkdir()
        with self.assertRaisesRegex(ValueError, "变化"):
            relocate.move(self.db, "甲", self.parent, plan["preview_id"])
        self.assertTrue(original.exists())
        moved = Path(self.move()["directory"])
        marker = moved / locations.MARKER
        marker.write_text("wrong", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "归属"):
            storage.preview(self.db, "甲")
        with self.assertRaisesRegex(ValueError, "归属"):
            relocate.preview(self.db, "甲", renamed)
        self.assertEqual(locations.path_for(self.db, mid), moved)
        self.assertTrue(reader.query(self.db, reader.Scope("甲", 1))["items"])
        self.assertTrue(list(moved.rglob("*.jpg")))

    def test_changed_copy_fails_before_cleanup(self):
        mid = self.add()
        original, = self.record(mid, "yellow")

        def tamper(*_):
            target, = self.parent.rglob("*.jpg")
            target.write_bytes(b"replaced")

        with self.assertRaisesRegex(ValueError, "已改变"):
            self.move(progress=tamper)
        self.assertTrue(original.exists())
        self.assertEqual(locations.path_for(self.db, mid), self.home)
        self.assertFalse(storage.pending(self.db))

    def test_safe_names_distinct_works_and_unrelated_files(self):
        (self.parent / "甲").mkdir()
        personal = self.parent / "甲" / "照片.jpg"
        personal.write_bytes(b"personal")
        for title in ("甲", "../甲", "CON", "a:b", "a?b", "a/b", "..."):
            self.record(self.add(title), "red")
            result = self.move(title)
            self.assertEqual(Path(result["directory"]).parent, self.parent)
        self.assertEqual(len(list(self.parent.iterdir())), 8)
        self.assertEqual(personal.read_bytes(), b"personal")


class EndToEnd(FilmCase):
    def cli(self, *args):
        return execute(parser().parse_args(["--home", str(self.home), *map(str, args)]))

    def test_analysis_history_relocation_and_new_episodes(self):
        first, second = self.root / "work A", self.root / "work B"
        first.mkdir()
        second.mkdir()
        film = self.film(embedded=True)
        out = self.cli("add", film, "--title", "作品", "--ep", 1, "--save-to", first, "--subs", "#2")
        self.assertFalse(out["errors"])
        mid = out["items"][0]["id"]
        dest = first / "作品"
        self.assertEqual(self.cli("locations", "--title", "作品"),
                         {"default": str(first), "directories": [str(dest)]})
        models.save(self.home, fixture(self.root, "unsure"))
        result = worker.start(self.db, foreground=True)
        self.assertFalse(result["failures"], result)
        versions = {r[0] for r in self.db.execute("SELECT version FROM runs")}
        docs = [json.loads(p.read_text("utf8")) for p in dest.rglob("*.json")]
        self.assertEqual({d["version"] for d in docs}, versions)
        self.assertEqual({d["layer"] for d in docs}, {"subtitles", "visual", "audio"})
        self.assertTrue(list(dest.rglob("*.jpg")))
        self.assertFalse(list(self.home.rglob("*.jpg")))
        self.assertFalse(list(dest.rglob("*.wav")))
        self.assertTrue(any("外面下雨了" in str(d) for d in docs))
        original = film.read_bytes()
        cmd = ("relocate", "--title", "作品", "--to", second)
        old = self.cli(*cmd)
        with self.assertRaises(ValueError):
            self.cli(*cmd, "--confirm", "wrong")
        res = self.cli(*cmd, "--confirm", old["preview_id"])
        self.assertEqual(res["directory"], str(second / "作品"))
        self.assertTrue(list((second / "作品").rglob("*.jpg")))
        self.assertFalse(list(dest.rglob("*.jpg")) + list(dest.rglob("*.json")))
        self.assertEqual(film.read_bytes(), original)
        after = self.cli("add", self.film("第二集.mkv"), "--title", "作品", "--ep", 2)
        self.assertEqual(after["items"][0]["directory"], res["directory"])
        another = self.cli("add", self.film("新作.mkv"), "--title", "其他")
        self.assertEqual(another["items"][0]["directory"], str(first / "其他"))
        self.assertEqual(self.cli("locations")["default"], str(first))
        self.assertEqual(self.cli("frame", mid, "--at", "1", "--title", "作品", "--through", 1)["path"],
                         str(reader.frame(self.db, reader.Scope("作品", 1), mid, 1)[1]))
