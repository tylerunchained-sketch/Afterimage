from pathlib import Path
from afterimage import library as lib, reader
from .support import FilmCase


class ReadingTests(FilmCase):
    def setUp(self):
        super().setUp()
        self.ids = []
        self.versions = []
        self.scope = reader.Scope.parse("海岸", "2@2.5")
        for ep in (1, 2, 3):
            path = self.film(f"coast{ep}.mkv")
            mid = self.add(path, ep)
            self.ids.append(mid)
            self.db.execute("UPDATE jobs SET state='pending' WHERE media=? AND layer='subtitles'", (mid,))
            lib.put(self.db, "intent", "run")
            item = lib.claim(self.db)
            item["sha"] = lib.digest(path)
            lib.begin_run(self.db, item, {"kind": "text"})
            self.versions.append(item["version"])
            self.assertEqual(item["layer"], "subtitles")
            with lib.transaction(self.db):
                for n, (a, b, line) in enumerate(((.1, .8, "那只鸟"), (.9, 1.9, "下雨了"),
                                                  (2, 2.7, "另一只鸟"), (2.8, 3.9, "秘密"))):
                    text = f"{ep} {line}"
                    lib.record(self.db, item, n, a, b, text, {"raw": text, "style": "原文", "track": 1})
            lib.finish(self.db, item, "done")

    def test_cross_episode_search_and_raw_bounds(self):
        for invalid in (None, "", "?", "2@", "0@nan"):
            with self.assertRaises(ValueError):
                reader.Scope.parse("海岸", invalid)
        res = reader.query(self.db, self.scope, search="鸟", detail=True)
        self.assertEqual([x["episode"] for x in res["items"]], [1, 1, 2])
        self.assertNotIn("2 另一", str(res))
        self.assertNotIn("3 那", str(res))
        for idx, n in ((1, 2), (1, 3), (2, 0)):
            ref = self.versions[idx] + f"/{n}"
            self.assertFalse(reader.query(self.db, self.scope, ref=ref)["items"])
            with self.assertRaises(ValueError):
                reader.context(self.db, self.scope, ref)
        around = reader.context(self.db, self.scope, self.versions[1]+"/1", 60)
        self.assertEqual(len(around["items"]), 2)
        with self.assertRaises(ValueError):
            reader.versions(self.db, self.scope, self.ids[2])
        self.assertEqual(len(reader.coverage(self.db, self.scope)), 2)

    def test_unbroken_cues_and_pagination(self):
        data = reader.query(self.db, self.scope, episodes=[1], start=1.1, end=1.5)["items"]
        self.assertEqual(data[0]["text"], "1 下雨了")
        self.assertTrue(data[0]["overlaps_edge"])
        self.assertEqual((data[0]["start"], data[0]["end"]), (.9, 1.9))
        self.assertFalse(reader.query(self.db, self.scope, start=1.1, end=1.5, strict=True)["items"])
        result = reader.query(self.db, self.scope, limit=4)
        self.assertEqual(result["next_offset"], 4)
        self.assertEqual(len(reader.query(self.db, self.scope, offset=4)["items"]), 2)
        for limit in range(1, 9):
            sample = reader.query(self.db, self.scope, overview=True, limit=limit)
            self.assertEqual(len(sample["items"]), min(6, limit))
            self.assertEqual(sample["sampled"], limit < 6)
            if limit > 1:
                self.assertEqual(sample["items"][-1]["episode"], 2)
        self.assertEqual(len(reader.query(self.db, self.scope, overview=True, limit=3, offset=2)["items"]), 3)

    def test_original_and_offline(self):
        mid = self.ids[1]
        for at in (2.5, 3.0):
            with self.assertRaises(ValueError):
                reader.frame(self.db, self.scope, mid, at, hd=True)
        with self.assertRaises(ValueError):
            reader.listen(self.db, self.scope, mid, 0, 2.501)
        with self.assertRaises(ValueError):
            reader.frame(self.db, self.scope, self.ids[2], .1)
        with self.assertRaises(ValueError):
            reader.review(self.db, self.scope, mid, "audio", 1, 3)
        t, image = reader.frame(self.db, self.scope, mid, 1.34, hd=True)
        self.assertLessEqual(t, 1.34)
        self.assertTrue(image.startswith(b"\xff\xd8"))
        self.assertTrue(reader.listen(self.db, self.scope, mid, 0, 1).startswith(b"RIFF"))
        Path(lib.medium(self.db, mid)["path"]).rename(self.root / "offline.mkv")
        with self.assertRaises(FileNotFoundError):
            reader.listen(self.db, self.scope, mid, 0, 1)
        with lib.connect(self.home, readonly=True) as db:
            self.assertEqual(len(reader.query(db, self.scope, mid=mid)["items"]), 2)
            self.assertFalse(reader.coverage(db, self.scope)[1]["original"])
        db.close()
