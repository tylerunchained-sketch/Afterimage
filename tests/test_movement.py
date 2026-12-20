"""Directional image search is opt-in, read-only and scoped before touching pictures."""
from io import BytesIO
from unittest.mock import patch

import numpy as np
from PIL import Image

from afterimage import annotations, board, cinema, movement, pipeline, reader
from afterimage import library as lib
from afterimage.__main__ import execute, parser

from .test_storage import SyntheticLibrary


def patterns(*offsets, strip=False):
    image = np.random.default_rng(7623).integers(0, 256, (80, 128), dtype=np.uint8)
    if strip:
        image[:20] = image[60:] = 125
    for x, y in offsets:
        out = BytesIO()
        Image.fromarray(np.roll(image, (y, x), axis=(0, 1))).save(out, "JPEG", quality=92)
        yield out.getvalue()


class MovementTests(SyntheticLibrary):
    def setUp(self):
        super().setUp()
        self.scope = reader.Scope("甲", 1)
        self.record(self.add(), "black")
        self.run_id = self.db.execute("SELECT version FROM runs").fetchone()[0]
        self.db.execute("UPDATE media SET duration=100")
        self.db.execute("UPDATE runs SET provenance=?", (lib.pack({"visual_type": "storyboard"}),))

    def append(self, n, *offsets, strip=False, text="窗外的桥，人物转身", cuts=()):
        start = n * 5
        self.db.execute("INSERT INTO notes VALUES(?,?,?,?,?,?)",
                        (self.run_id, n, start, start+4, text, lib.pack({"visible": text, "cuts": cuts})))
        frames = list(enumerate(patterns(*offsets, strip=strip), start))
        paths = pipeline.store_frames(self.home, frames)
        self.db.executemany("INSERT INTO frames VALUES(?,?,?,?)",
                            ((self.run_id, n, at, path) for at, path in paths))
        return f"{self.run_id}/{n}"

    def cli(self, *args, through="1"):
        opts = ["--home", str(self.home), "shots", *args, "--title", "甲", "--through", through]
        return execute(parser().parse_args(opts))

    def test_directions_are_image_coordinates_and_pick_matches_original_ids(self):
        for n, (name, x, y) in enumerate([("right", 16, 0), ("left", -16, 0),
                                           ("up", 0, -10), ("down", 0, 10)], 1):
            ref = self.append(n, (0, 0), (0, 0), (x, y))
            result = self.cli("--shift", name)
            item, = result["items"]
            self.assertEqual(item["ref"], ref)
            pair = item["shift"]
            self.assertEqual(pair, {"direction": name, "dx_percent": x/128*100, "dy_percent": y/80*100,
                                    "pick": [2, 3], "at": [5*n+1, 5*n+2]})
            _, preview = board.build(self.db, self.scope, [ref], pick=pair["pick"])
            self.assertEqual([r["at"] for r in preview["groups"][0]["frames"]], pair["at"])
        self.assertEqual(len(self.cli("--shift", "any")["items"]), 4)
        self.assertEqual([v["shift"]["direction"] for v in self.cli("--shift", "horizontal")["items"]],
                         ["right", "left"])
        self.assertEqual([v["shift"]["direction"] for v in self.cli("--shift", "vertical")["items"]],
                         ["up", "down"])
        with self.assertRaises(ValueError):
            cinema.find(self.db, self.scope, "", shift="diagonal")

    def test_no_comparison_across_hidden_cuts_gaps_or_search_interval(self):
        self.append(1, (0, 0), (16, 0), cuts=[5.5])
        self.append(2, (0, 0), (8, 0), (16, 0))
        self.db.execute("UPDATE frames SET file='frames/not-here.jpg' WHERE n=2 AND at=11")
        self.append(3, (0, 0), (0, -10))
        with patch.object(movement, "_thumbnail", side_effect=AssertionError):
            self.assertFalse(self.cli("--shift", "up", through="1@04.99")["items"])
            self.assertFalse(self.cli("不存在的水母", "--shift", "up")["items"])
            self.assertFalse(self.cli("--shift", "any", "--episodes", "2")["items"])
            self.assertFalse(self.cli("--shift", "any", "--reviews", "only")["items"])
            self.assertFalse(cinema.find(self.db, self.scope, "", shift="any", cancel=lambda: True)["items"])
            self.assertEqual(len(self.cli("窗外的桥")["items"]), 3)
        res = self.cli("--shift", "any", through="1@18.999")
        self.assertEqual(res["unreadable"], 1)
        self.assertFalse(res["items"])
        self.assertFalse(self.cli("--shift", "any", "--from", "15", "--to", "16")["items"])
        self.assertFalse(self.cli("--shift", "any", "--from", "15.1")["items"])
        self.assertFalse(self.cli("--shift", "any", "--from", "15", "--to", "17", "--strict")["items"])
        found, = self.cli("--shift", "any", "--from", "15", "--to", "17")["items"]
        self.assertTrue(found["overlaps_edge"])

    def test_secondary_matches_stay_available_and_paging_respects_ranking(self):
        weak = self.append(1, (0, 0), (16, 0), strip=True)
        titles = self.append(2, (0, 0), (16, 0), text="黑底白字的名单")
        clear = self.append(3, (0, 0), (16, 0))
        self.append(4, (0, 0), (0, 0))
        self.append(5, (0, 0), (0, -10))
        full = self.cli("--shift", "right")["items"]
        self.assertEqual([r["ref"] for r in full], [clear, titles, weak])
        self.assertTrue(full[-1]["shift"]["weak"])
        for i in range(4):
            page = self.cli("--shift", "right", "--limit", "1", "--offset", str(i))
            self.assertEqual(page["items"], full[i:i+1])
            self.assertEqual(page["next_offset"], i+1 if i<2 else None)
        self.db.execute("UPDATE runs SET provenance=?", (lib.pack({"visual_type": "live_storyboard"}),))
        self.assertNotIn("weak", self.cli("窗外", "--shift", "right")["items"][0]["shift"])

    def test_directional_scan_keeps_only_visible_corrections_and_never_invents_a_cut(self):
        a = self.append(1, (0, 0), (0, -10), text="阴暗的楼梯和墙角的袋子")
        b = self.append(2, (16, 0), (0, 0), text="月光下的木门被遮挡")
        self.db.execute("UPDATE notes SET start=9 WHERE n=2")
        annotations.check(self.db, self.scope, a, "correction", "不确定是不是袋子")
        annotations.mark(self.db, reader.Scope("甲", 2), a, "灰猫", 5., .4, .2)
        before = self.db.total_changes
        result = self.cli("楼梯，随后木门", "--shift", "any", "--scan")
        hits = {r["ref"]: r for r in result["items"]}
        self.assertEqual(set(hits), {a, b})
        self.assertEqual(len(result["items"]), 2)
        self.assertNotIn("next_shot", str(result))
        self.assertNotIn("灰猫", str(result))
        self.assertIn("不确定是不是袋子", hits[a]["user_check"]["comment"])
        self.assertEqual(hits[b]["shift"]["direction"], "left")
        self.assertIn("灰猫", str(self.cli("灰猫", "--shift", "up", through="2")))
        self.assertEqual(before, self.db.total_changes)
