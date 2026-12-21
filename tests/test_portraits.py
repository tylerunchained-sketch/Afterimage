"""Synthetic features and stills only. No downloads, server, GPU or real library."""
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from afterimage import annotations as user
from afterimage import library as lib
from afterimage import portrait_index as index
from afterimage import portraits, reader, relocate, runtime
from afterimage.__main__ import execute, parser

from .test_storage import SyntheticLibrary


def region(score=1., *, left=.1, right=.5):
    vector = np.zeros(128)
    vector[0], vector[1] = score, np.sqrt(1-score**2)
    return ((left, .2, right, .6), .94, vector)


class Fake:
    IMREAD_COLOR = 1

    def __init__(self, detections):
        self.detections = iter(detections)
        self.cv = self

    def imdecode(self, data, flag):
        return np.zeros((12, 16, 3))

    def __call__(self, images):
        return [next(self.detections) for _ in images]


class PortraitTests(SyntheticLibrary):
    def setUp(self):
        super().setUp()
        self.one = self.add()
        self.two = self.add(ep=2)
        self.early, self.scope = reader.Scope("甲", 1), reader.Scope("甲", 2)
        self.images = self.record(self.one, "black", "red", "green")
        self.record(self.two, "white", "orange", "pink")
        self.first, self.second = [r["ref"] for r in reader.query(self.db, self.scope)["items"]]

    def cli(self, *args, command="portraits", through="2"):
        return execute(parser().parse_args(
            ["--home", str(self.home), command, "--title", "甲", "--through", through, *args]))

    def build(self, detections=None, **kw):
        if detections is None:
            detections = [[region()], [region(.25)], [], [region(.7)], [region(.32)], [region(.12)]]
        return index.build(self.db, self.scope, "live", lambda: Fake(detections), **kw)

    def mark(self, name="小鹿", at=0., scope=None):
        return user.mark(self.db, scope or self.early, self.first, name, at, .3, .4)

    def test_legacy_library_is_unchanged_until_requested(self):
        before = list(self.db.iterdump())
        self.assertEqual(self.cli()["items"], [])
        self.assertFalse(index.available(self.db))
        self.assertEqual(before, list(self.db.iterdump()))
        with patch("afterimage.portrait_models.load", return_value=Fake([[]]*3)) as load:
            result = self.cli("--kind", "live", "--detector", "first", "--encoder", "second",
                              "--device", "cpu", "--episodes", "1", command="index-portraits")
        self.assertEqual((result["indexed"], result["regions"]), (3, 0))
        load.assert_called_once_with("live", Path("first"), Path("second"), "cpu")
        self.assertEqual(self.build([[], [], []])["reused"], 3)
        self.assertEqual(self.cli()["indexed"], 6)
        self.assertEqual(self.cli("--kind", "animation")["indexed"], 0)
        self.assertFalse(self.cli("--cue", "呼唤")["items"])

    def test_wrong_weights_and_invalid_interval_leave_no_cache(self):
        args = ("--kind", "animation", "--detector", str(self.images[0]),
                "--encoder", str(self.images[1]), "--device", "cpu")
        with self.assertRaisesRegex(ValueError, "校验"):
            self.cli(*args, command="index-portraits")
        with self.assertRaisesRegex(ValueError, "时间"):
            self.build(start=4, end=2)
        self.assertFalse(index.available(self.db))
        self.assertFalse(runtime.busy(self.home, "engine"))

    def test_chat_can_mark_the_exact_frame_by_pick_without_rounding_the_timestamp(self):
        at = 1.2345678901234567
        self.db.execute("UPDATE frames SET at=? WHERE version=? AND at=1", (at, reader._ref(self.first)[0]))
        self.build([[], [region()], [], [region(.8)], [], []])
        item, = self.cli("--episodes", "1")["items"]
        self.assertEqual((item["pick"], item["at"]), (2, at))
        args = (item["ref"], "--name", "小鹿", "--point", *map(str, item["point"]), "--pick")
        for n in ("0", "4", "-1"):
            with self.assertRaises(ValueError):
                self.cli(*args, n, command="mark")
        with self.assertRaises(ValueError):
            self.cli(*args, "2", command="mark", through="1@3.9")
        self.assertFalse(self.cli(command="cast"))
        mark = self.cli(*args, str(item["pick"]), command="mark")
        self.assertEqual(mark["at"], at)
        self.assertEqual(self.cli("--name", "小鹿")["items"][0]["ref"], self.second)

    def test_batch_preparation_is_not_viewing_permission(self):
        self.mark("较晚的名字", scope=self.scope)
        args = ["--home", str(self.home), "index-portraits", "--title", "甲", "--all-imported",
                "--kind", "live", "--detector", "d", "--encoder", "e", "--device", "cpu"]
        with patch("afterimage.portrait_models.load", return_value=Fake([[region()]]*6)):
            result = execute(parser().parse_args(args))
        self.assertEqual(result, {"kind": "live", "indexed": 6, "reused": 0, "unreadable": 0, "complete": True})
        self.assertEqual(self.cli(through="1")["frames"], 3)
        self.assertEqual(self.cli("--name", "较晚的名字", through="1")["references"], 0)
        self.assertFalse(self.cli(command="cast", through="1"))
        with patch("sys.stderr"), self.assertRaises(SystemExit):
            parser().parse_args(["portraits", "--title", "甲", "--all-imported"])

    def test_reading_a_different_episode_uses_only_already_indexed_references(self):
        self.mark()
        partial = self.build([[region()]]*3, episodes=[2])
        self.assertEqual(partial["indexed"], 3)
        self.assertEqual(self.cli("--name", "小鹿", "--episodes", "2")["references"], 0)
        self.assertEqual(self.build([[region()]], episodes=[1], end=.5)["indexed"], 1)
        hits = portraits.find(self.db, self.scope, name="小鹿", mid=self.two)
        self.assertEqual((hits["frames"], hits["references"]), (3, 1))
        self.assertEqual(hits["items"][0]["id"], self.two)

    def test_late_names_never_change_earlier_results_or_original_evidence(self):
        self.build()
        before = self.cli(through="1")
        notes = list(map(tuple, self.db.execute("SELECT * FROM notes")))
        mark = self.mark(scope=self.scope)
        self.assertEqual(before, self.cli(through="1"))
        self.assertEqual(self.cli("--name", "小鹿", through="1")["references"], 0)
        self.assertEqual(self.cli("--name", "小鹿", through="2@3.99")["items"], [])
        result = self.cli("--name", "小鹿", "--episodes", "2")
        hit, = result["items"]
        self.assertEqual((hit["ref"], hit["at"], hit["pick"], hit["point"]),
                         (self.second, 0., 1, [.3, .4]))
        self.assertEqual(hit["status"], "similar")
        self.assertNotIn("characters", hit)
        self.assertNotIn("小鹿", str(hit))
        self.assertEqual(self.cli("--name", "小鹿", "--from", "1", "--to", "2")["items"], [])
        weak, = self.cli("--name", "小鹿", "--wider", "--from", "1", "--to", "2")["items"]
        self.assertEqual((weak["at"], weak["status"]), (1., "weak"))
        self.assertTrue(weak["overlaps_edge"])
        self.assertEqual(len(self.cli("--name", "小鹿", "--wider", "--all-frames")["items"]), 2)
        self.assertEqual(len(self.cli("--name", "小鹿", "--wider")["items"]), 1)
        self.assertFalse(reader.query(self.db, self.scope, search="小鹿", episodes=[2])["items"])
        self.assertEqual(self.cli("--name", "小鹿", command="cast")["小鹿"], [
            {**mark, "ref": self.first, "id": self.one, "episode": 1, "path": str(self.images[0])}])
        user.withdraw(self.db, self.scope, self.first, mark["key"])
        self.assertFalse(self.cli("--name", "小鹿")["items"])
        self.assertEqual(self.cli(through="1"), before)
        self.assertEqual(notes, list(map(tuple, self.db.execute("SELECT * FROM notes"))))

    def test_future_reference_and_other_titles_cannot_affect_early_scores(self):
        self.record(self.add("乙"), "purple")
        self.build()
        self.mark()
        before = self.cli("--name", "小鹿", through="1")
        self.assertFalse(before["items"])
        user.mark(self.db, self.scope, self.second, "小鹿", 2., .3, .4, visible_from="1")
        self.assertEqual(before, self.cli("--name", "小鹿", through="1"))
        self.assertEqual(before, self.cli("--name", "小鹿", through="2@3.999"))
        self.assertEqual(self.cli("--name", "小鹿", "--episodes", "1")["items"][0]["at"], 1.)
        self.assertEqual(self.cli()["frames"], 6)
        self.assertFalse(portraits.find(self.db, reader.Scope("乙", 3), name="小鹿")["items"])

    def test_ambiguous_and_off_target_marks_do_not_identify_the_nearest_person(self):
        for refs in ([region(), region(left=.2)], [region(left=.7, right=.9)]):
            self.build([refs]+[[region()]]*5)
            self.mark()
            self.assertEqual(self.cli("--name", "小鹿")["references"], 0)
            self.db.execute("UPDATE portrait_cache SET data=x'01'")
        self.build()
        self.mark("另一个名字")
        self.assertEqual(self.cli("--name", "小鹿")["references"], 0)
        self.assertEqual(len(user.gallery(self.db, self.scope)), 2)

    def test_near_ties_and_duplicate_faces_abstain_even_with_one_name(self):
        self.build([[region()], [], [], [region(.88), region(.87, left=.6, right=.9)],
                    [region(.72), region(.95, left=.6, right=.9)], [region(.24)]])
        self.mark()
        match, = self.cli("--name", "小鹿", "--wider", "--all-frames")["items"]
        self.assertEqual((match["at"], match["point"]), (1, [.75, .4]))
        user.mark(self.db, self.scope, self.second, "他人", 1., .75, .4)
        self.assertEqual(self.cli("--name", "小鹿", "--all-frames")["items"], [])

    def test_competing_gallery_names_are_considered_and_undo_is_immediate(self):
        self.build([[region()], [region(.999)], [], [region()], [], []])
        self.mark()
        mark = self.mark("相似者", 1., self.scope)
        self.assertFalse(self.cli("--name", "小鹿")["items"])
        self.assertFalse(self.cli("--name", "相似者")["items"])
        user.withdraw(self.db, self.scope, self.first, mark["key"])
        self.assertEqual(self.cli("--name", "小鹿", "--episodes", "2")["items"][0]["episode"], 2)

    def subtitles(self, mid, lines, kind="text"):
        version = lib.key("subtitles", mid)
        self.db.execute("INSERT INTO runs(version,media,layer,provenance) VALUES(?,?,'subtitles',?)",
                        (version, mid, lib.pack({"kind": kind})))
        self.db.execute("UPDATE jobs SET version=? WHERE media=? AND layer='subtitles'", (version, mid))
        for n, (start, style, text) in enumerate(lines):
            self.db.execute("INSERT INTO notes VALUES(?,?,?,?,?,?)",
                            (version, n, start, start + .5, text, lib.pack({"raw": text, "style": style})))
        return version

    def test_cast_spelling_hints_are_scoped_and_do_not_relabel(self):
        self.mark("小鹿")
        self.mark("后来者", 1., self.scope)
        self.subtitles(self.two, [(0, "CN", "小鹿在吗"), (0, "JP", "こじかはいる？"),
                                  (2, "CN", "谢谢小鹿"), (2, "JP", "ありがとう こじか")])
        before = list(self.db.iterdump())
        def lookup(name, through="2"):
            return self.cli("--name", name, "--suggest", command="cast", through=through)

        self.assertEqual(self.cli("--name", "こじか", command="cast"), {})
        self.assertEqual(lookup("小鹿")["matches"], self.cli("--name", "小鹿", command="cast"))
        self.assertEqual(lookup("こじか", "2@2.49"), dict(matches={}, names=["小鹿"], hints=[]))
        answer = lookup("コジカ", "2@2.50")
        self.assertEqual(answer["matches"], {})
        hint, = answer["hints"]
        self.assertEqual((hint["name"], hint["pairs"]), ("小鹿", 2))
        self.assertEqual(hint["example"]["jp"], "こじかはいる？")
        self.assertNotIn("后来者", str(answer))
        self.assertIn("后来者", lookup("unknown")["names"])
        self.assertEqual(before, list(self.db.iterdump()))

    def test_cast_hints_reverse_direction_ties_and_withdrawal(self):
        self.mark("こじか")
        self.subtitles(self.one, [(0, "", "小鹿在吗\nこじかとウサギがいる？"),
                                  (1, "", "小鹿来吧\nこじかとウサギ、おいで")])
        def hints(name):
            return self.cli("--name", name, "--suggest", command="cast")["hints"]
        self.assertEqual(hints("小鹿")[0]["name"], "こじか")
        self.assertEqual(hints("コジカ"), [dict(name="こじか", reason="normalized")])
        other = self.mark("ウサギ", 1.)
        self.assertFalse(hints("小鹿"))
        user.withdraw(self.db, self.scope, self.first, other["key"])
        self.assertEqual(hints("小鹿")[0]["name"], "こじか")

    def test_cast_hints_ignore_duplicate_asr_and_ambiguous_intervals(self):
        self.mark()
        self.subtitles(self.one, [(0, "", "小鹿在吗\nこじかはいる？"),
                                  (1, "", "小鹿在吗\nこじかはいる？"),
                                  (2, "CN", "小鹿来了"), (2, "CN", "另外一句"), (2, "JP", "こじかだ")])
        self.subtitles(self.two, [(1, "", "小鹿你好\nこんにちは こじか")], kind="asr")
        self.assertEqual(self.cli("--name", "こじか", "--suggest", command="cast")["hints"], [])

    def test_bilingual_cues_expand_only_from_visible_subtitle_pairs(self):
        self.build()
        first = self.subtitles(self.one, [(0, "Text - CN", "小枫你来了"), (0, "Text - JP", "小楓が来た"),
                                          (2, "Text - CN", "等等，小枫"), (2, "Text - JP", "待って、小楓さん")])
        second = self.subtitles(self.two, [(0, "JP", "小楓がいたよ")])
        before = list(self.db.iterdump())
        result = self.cli("--cue", "小枫")
        match = result["cue_match"]
        self.assertEqual((match["term"], match["pairs"]), ("小楓", 2))
        self.assertEqual(match["example"]["refs"], [first+"/0", first+"/1"])
        extra = [r["subtitle"] for r in result["items"] if r["episode"] == 2]
        self.assertTrue(extra)
        self.assertEqual({(r["matched_term"], r["ref"]) for r in extra}, {("小楓", second+"/0")})
        self.assertTrue(all("matched_term" not in r["subtitle"] for r in result["items"] if r["episode"] == 1))
        exact = self.cli("--cue", "小枫", "--exact-cue")
        self.assertNotIn("cue_match", exact)
        self.assertEqual({x["episode"] for x in exact["items"]}, {1})
        self.assertNotIn("cue_match", self.cli("--cue", "小枫", through="1@2"))
        self.assertNotIn("cue_match", self.cli("--cue", "小枫", "--from", "1"))
        self.assertNotIn("cue_match", self.cli("--cue", "小枫", "--to", "2"))
        self.assertFalse(self.cli("--cue", "小枫", "--episodes", "2")["items"])
        self.assertEqual(before, list(self.db.iterdump()))

    def test_inline_cues_use_verbatim_kana_and_never_expand_asr(self):
        self.build()
        self.subtitles(self.one, [(0, "", "小白在吗\nシロはいる？"), (1, "", "早安小白\nおはようシロ")])
        self.subtitles(self.two, [(0, "", "シロ")], kind="asr")
        result = self.cli("--cue", "小白")
        self.assertEqual(result["cue_match"]["term"], "シロ")
        self.assertEqual({x["episode"] for x in result["items"]}, {1})
        self.assertTrue(self.cli("--cue", "シロ", "--episodes", "2")["items"])

    def test_bilingual_cues_reject_tied_names_and_unrelated_tracks(self):
        self.subtitles(self.one, [(0, "CN", "小枫在吗"), (0, "JP", "小楓と楓子がいる？"),
                                  (1, "CN", "等等小枫"), (1, "JP", "小楓と楓子を待って"),
                                  (2, "CN", "小枫你在哪")])
        self.subtitles(self.two, [(2, "JP", "小楓はどこ？")])
        self.assertNotIn("cue_match", self.cli("--cue", "小枫"))

    def test_repeated_subtitle_does_not_count_as_independent_support(self):
        self.subtitles(self.one, [(0, "CN", "小枫在吗"), (0, "JP", "小楓がいる？"),
                                  (1, "CN", "小枫呢"), (1, "JP", "小楓がいる？")])
        self.assertNotIn("cue_match", self.cli("--cue", "小枫"))

    def test_subtitle_cues_stay_local_and_do_not_imply_a_speaker(self):
        self.build()
        version = lib.key("test")
        self.db.execute("INSERT INTO runs(version,media,layer,provenance) VALUES(?,?,'subtitles',?)",
                        (version, self.two, lib.pack({"kind": "text"})))
        self.db.execute("UPDATE jobs SET version=? WHERE media=? AND layer='subtitles'", (version, self.two))
        self.db.execute("INSERT INTO notes VALUES(?,0,0,1,'小鹿',?)", (version, lib.pack({"raw": "小鹿"})))
        self.assertFalse(self.cli("--cue", "小鹿", through="1")["items"])
        self.assertFalse(self.cli("--cue", "小鹿", "--episodes", "1")["items"])
        self.assertFalse(self.cli("--cue", "小鹿", "--from", "1")["items"])
        page = self.cli("--cue", "小鹿")
        self.assertEqual({x["episode"] for x in page["items"]}, {2})
        self.assertEqual({x["subtitle"]["ref"] for x in page["items"]}, {version+"/0"})
        self.assertEqual({x["status"] for x in page["items"]}, {"unlabelled"})
        self.assertEqual({x["subtitle"]["text"] for x in page["items"]}, {"小鹿"})
        self.assertTrue(all("小鹿" not in x["text"] for x in page["items"]))
        self.assertEqual(self.cli(command="cast"), {})

    def test_introduction_ranks_ahead_of_mention_and_asr_stays_separate(self):
        self.build([[region()]]*6)
        version = lib.key("asr")
        self.db.execute("INSERT INTO runs(version,media,layer,provenance) VALUES(?,?,'subtitles',?)",
                        (version, self.two, lib.pack({"kind": "asr"})))
        self.db.execute("UPDATE jobs SET version=? WHERE media=? AND layer='subtitles'", (version, self.two))
        for t, text in enumerate(("小鹿今天不来", "你好，小鹿", "我叫小鹿")):
            self.db.execute("INSERT INTO notes VALUES(?,?,?,?,'',?)", (version, t, t, t+.2, lib.pack({"raw": text})))
        item, = self.cli("--limit", "1", "--cue", "小鹿")["items"]
        self.assertEqual((item["at"], item["subtitle"]["text"], item["subtitle"]["source"]),
                         (2., "我叫小鹿", "asr"))
        self.assertNotIn("小鹿", item["text"])
        self.assertFalse(self.cli(command="cast"))

    def test_session_skip_does_not_hide_references_or_repeat_identical_crops(self):
        self.build([[region()]] * 6)
        self.mark()
        seen = set()
        for _ in range(3):
            result = portraits.find(self.db, self.scope, name="小鹿", episodes=[2], seen=seen)
            self.assertEqual(result["references"], 1)
            row, = result["items"]
            self.assertNotIn(row["_candidate"], seen)
            seen.add(row["_candidate"])
        self.assertFalse(portraits.find(self.db, self.scope, name="小鹿", episodes=[2], seen=seen)["items"])
        fresh, = self.cli("--name", "小鹿", "--episodes", "2")["items"]
        self.assertNotIn("_candidate", fresh)

    def test_pagination_preserves_order_and_board_never_overwrites(self):
        self.build()
        page = self.cli("--limit", "2")
        more = self.cli("--offset", str(page["next_offset"]))
        self.assertEqual(page["items"]+more["items"], self.cli()["items"])
        self.assertEqual(self.cli(through="1@3.9")["frames"], 0)
        dest = self.root / "选择.jpg"
        self.assertEqual(self.cli("--out", str(dest), "--limit", "2")["path"], str(dest))
        with Image.open(dest) as im:
            self.assertEqual(im.width, 616)
        before = dest.read_bytes()
        with self.assertRaises(FileExistsError):
            self.cli("--out", str(dest))
        self.assertEqual(before, dest.read_bytes())
        for args in [("--limit", "0"), ("--offset", "-1"), ("--from", "2", "--to", "1"),
                     ("--name", " "), ("--wider",)]:
            with self.assertRaises(ValueError):
                self.cli(*args)

    def test_words_and_frame_line_without_rewriting_raw_notes(self):
        self.build()
        self.mark()
        raw = "图1：有人看书。\n[图2-图3] 左侧的人关上雨伞。"
        self.db.execute("UPDATE notes SET body=? WHERE version=?",
                        (lib.pack({"raw": raw}), reader._ref(self.second)[0]))
        hit, = self.cli("--name", "小鹿", "--words", "雨伞", "--from", "1", "--wider")["items"]
        self.assertEqual((hit["pick"], hit["text"], hit["excerpt"]), (2, raw.splitlines()[1], "numbered"))
        self.assertFalse(self.cli("--words", "直升机")["items"])
        self.assertEqual(portraits._excerpt("图10：十\n图1：一", 1), ("numbered", "图1：一"))
        self.assertEqual(portraits._excerpt("画面", 1), ("record", "画面"))
        before = self.cli(through="1")
        user.check(self.db, self.scope, self.first, "correction", "背景还有另一个人")
        self.assertEqual(self.cli(through="1"), before)
        item, = self.cli("--episodes", "1")["items"]
        self.assertEqual(item["user_check"]["comment"], "背景还有另一个人")
        self.assertNotIn("另一个人", item["text"])

    def test_rebuild_after_interruption_disk_loss_and_corruption(self):
        third = self.add(ep=3)
        self.record(third, *(["blue"]*10))
        scope = reader.Scope("甲", 3)
        model = Fake([[]]*12)
        with self.assertRaises(StopIteration):
            index.build(self.db, scope, "live", lambda: model)
        self.assertEqual(self.cli(through="3")["indexed"], 12)
        self.assertFalse(runtime.busy(self.home, "engine"))
        refill = index.build(self.db, scope, "live", lambda: Fake([[]]*4))
        self.assertEqual((refill["indexed"], refill["reused"]), (4, 12))
        self.db.execute("UPDATE portrait_cache SET data=x'ff' WHERE version=? AND at=0",
                        (reader._ref(self.first)[0],))
        self.assertEqual(self.cli()["damaged"], 1)
        old = self.images[0].read_bytes()
        self.images[0].write_bytes(b"corrupt")
        self.assertEqual(self.build()["unreadable"], 1)
        self.images[0].write_bytes(old)
        self.assertEqual(self.build()["indexed"], 1)
        no_model = Mock(side_effect=AssertionError)
        self.assertEqual(index.build(self.db, scope, "live", no_model)["reused"], 16)
        no_model.assert_not_called()
        with runtime.exclusive(self.home, "engine"), self.assertRaises(runtime.Busy):
            self.build()

    def test_older_marked_frame_can_be_reused_after_reanalysis(self):
        self.mark()
        lib.reset(self.db, self.one, "visual")
        self.record(self.one, "grey")
        self.build([[region()]]*5)
        self.assertEqual(self.cli()["frames"], 4)
        self.assertEqual(self.cli("--name", "小鹿", "--episodes", "2")["references"], 1)
        self.assertNotIn(self.first, str(self.cli("--name", "小鹿")))

    def test_relocation_offline_read_backup_and_delete(self):
        self.build()
        self.mark()
        parent = self.root / "迁移"
        parent.mkdir()
        plan = relocate.preview(self.db, "甲", parent)
        dest = Path(relocate.move(self.db, "甲", parent, plan["preview_id"])["directory"])
        hit = self.cli("--name", "小鹿")["items"][0]
        self.assertEqual(portraits.picture(self.db, self.scope, hit).size, (16, 12))
        offline = dest.with_name("离线")
        dest.rename(offline)
        self.assertEqual(self.cli("--name", "小鹿")["items"][0], hit)
        with self.assertRaises((OSError, ValueError)):
            portraits.picture(self.db, self.scope, hit)
        offline.rename(dest)
        result = self.remove(ids=[self.one], backup=self.root)
        self.assertEqual(self.db.execute("SELECT count(*) FROM portrait_cache").fetchone()[0], 3)
        self.assertEqual(self.cli("--name", "小鹿")["items"], [])
        with closing(lib.connect(result["backup"])) as copy:
            self.assertFalse(index.available(copy))
            self.assertTrue(user.gallery(copy, self.scope))
            self.assertEqual(index.build(copy, self.scope, "live", lambda: Fake([[]]*3))["indexed"], 3)
        self.remove()
        self.assertEqual(self.db.execute("SELECT count(*) FROM portrait_cache").fetchone()[0], 0)
