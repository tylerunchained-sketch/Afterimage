from afterimage import library as lib
from .support import FilmCase


class QueueTests(FilmCase):
    def state(self, mid, layer):
        return self.db.execute("SELECT * FROM jobs WHERE media=? AND layer=? AND parent IS NULL",
                               (mid, layer)).fetchone()

    def claim(self):
        db = self.db
        lib.put(db, "intent", "run")
        item = lib.claim(db)
        item["sha"] = lib.digest(item["path"])
        lib.begin_run(db, item, {"model": "probe"})
        return item

    def complete(self):
        item = self.claim()
        with lib.transaction(self.db):
            lib.record(self.db, item, 0, 0, 4, "test", {})
        lib.finish(self.db, item, "done")
        return item["id"], item["layer"]

    def test_order_and_priority(self):
        a = self.add(self.film("a.mkv"))
        b = self.add(self.film("b.mkv"), ep=2)
        c = self.add(self.film("c.mkv"), ep=3)
        lib.rearrange(self.db, b, "move", 1)
        lib.rearrange(self.db, c, "first")
        self.assertEqual([self.complete() for _ in range(6)], [
            (c, "visual"), (c, "audio"), (b, "visual"), (a, "visual"), (b, "audio"), (a, "audio")])
        self.assertIsNone(lib.next_task(self.db))
        lib.edit(self.db, a, ep=7)
        self.assertIsNone(lib.next_task(self.db))

    def test_missing_choices_and_isolated_failure(self):
        a = self.add(self.film("a.mkv", audio=False), subs=[])
        b = self.add(self.film("b.mkv"), ep=2)
        self.assertEqual(self.state(a, "audio")["state"], "missing")
        self.assertEqual(self.state(a, "subtitles")["state"], "blocked")
        with self.assertRaises(ValueError):
            lib.edit(self.db, a, subs=lib.ASR)
        item = self.claim()
        self.assertEqual(item["id"], b)
        lib.finish(self.db, item, "failed", "bad")
        lib.edit(self.db, a, subs=lib.SKIP)
        self.assertEqual(self.complete(), (a, "visual"))
        self.assertEqual(lib.retry(self.db), 1)
        lib.rearrange(self.db, b, "archive")
        self.assertIsNone(lib.next_task(self.db))

    def test_retry_selection_only_requeues_listed_failures_still_in_queue(self):
        a = self.add(self.film("a.mkv"))
        b = self.add(self.film("b.mkv"), ep=2)
        self.db.execute("UPDATE jobs SET state='failed',error='bad' WHERE layer='visual'")
        selected = [(mid, self.state(mid, "visual")["id"]) for mid in (a, b)]
        self.assertEqual(lib.retry_selected(self.db, []), 0)
        lib.rearrange(self.db, b, "archive")
        self.db.execute("UPDATE jobs SET state='failed',error='new' WHERE layer='audio'")
        self.assertEqual(lib.retry_selected(self.db, selected), 1)
        self.assertEqual(lib.retry_selected(self.db, selected), 0)
        self.assertEqual(self.state(a, "visual")["state"], "pending")
        self.assertEqual(self.state(a, "audio")["error"], "new")
        self.assertEqual(self.state(b, "visual")["state"], "failed")
        self.assertIsNone(lib.medium(self.db, b)["pos"])

    def test_cancelled_write_and_old_version(self):
        mid = self.add(self.film())
        first = self.claim()
        with lib.transaction(self.db):
            lib.record(self.db, first, 0, 0, 2, "first", {"raw": "first"})
        lib.reset(self.db, mid, "visual")
        with self.assertRaises(lib.Interrupted), lib.transaction(self.db):
            lib.record(self.db, first, 1, 2, 4, "late", {})
        lib.finish(self.db, first, "done")
        rerun = self.claim()
        self.assertNotEqual(first["version"], rerun["version"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM notes").fetchone()[0], 1)
        self.assertEqual(self.state(mid, "visual")["state"], "running")

    def test_reconnect_requires_same_content(self):
        path = self.film()
        mid = self.add(path)
        self.db.execute("UPDATE media SET sha=?", (lib.digest(path),))
        new = path.rename(self.root / "moved.mkv")
        other = self.film("different.mkv", seconds=3)
        with self.assertRaises(ValueError):
            lib.relink(self.db, mid, other)
        self.assertEqual(lib.medium(self.db, mid)["path"], str(path))
        lib.relink(self.db, mid, new)
        self.assertEqual(lib.medium(self.db, mid)["path"], str(new))
