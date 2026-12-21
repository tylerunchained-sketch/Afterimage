import json
from contextlib import closing
from pathlib import Path

from afterimage import annotations as user, attention, library as lib, reader, storage
from afterimage.__main__ import execute, parser
from .test_storage import SyntheticLibrary


class AnnotationTests(SyntheticLibrary):
    def setUp(self):
        super().setUp()
        self.mid = self.add()
        self.record(self.mid, "black", "green", "orange")
        self.early, self.late = reader.Scope("甲", 1), reader.Scope("甲", 2, 3.)
        self.ref = reader.query(self.db, self.early)["items"][0]["ref"]

    def cli(self, name, *args, through="2@3"):
        return execute(parser().parse_args(
            ["--home", str(self.home), name, "--title", "甲", "--through", through, *args]))

    def test_exact_user_frame_no_inferred_identity(self):
        snap = list(map(tuple, self.db.execute("SELECT * FROM notes")))
        role = self.cli("mark", self.ref, "--name", "小鹿", "--at", "1", "--point", ".3", ".72")
        self.assertEqual(self.cli("mark", self.ref, "--name", "小鹿", "--at", "1", "--point", ".3", ".72"), role)
        self.assertEqual(self.cli("cast", through="1"), {})
        for scope in (self.early, reader.Scope("甲", 2, 2.99), reader.Scope("乙", 5)):
            self.assertEqual(reader.query(self.db, scope, search="小鹿")["items"], [])
            self.assertNotIn("小鹿", str(reader.query(self.db, scope, detail=True)))
        item = self.cli("query", "--search", "小鹿", "--notes")["items"][0]
        self.assertEqual(item["text"], "测试")
        self.assertEqual(item["characters"], [role])
        cast = self.cli("cast")["小鹿"]
        self.assertEqual(len(cast), 1)
        self.assertEqual(cast[0]["path"], self.cli("get", self.ref)["items"][0]["frames"][1]["path"])
        self.cli("unmark", self.ref, role["key"])
        self.assertFalse(self.cli("cast"))
        self.assertEqual(snap, list(map(tuple, self.db.execute("SELECT * FROM notes"))))
        for t, x in ((1., -.1), (1., 1.1), (.75, .3), (1., float("nan"))):
            with self.assertRaises(ValueError):
                user.mark(self.db, self.late, self.ref, "小鹿", t, x, .5)
        with self.assertRaises(ValueError):
            user.mark(self.db, reader.Scope("甲", 1, 3), self.ref, "小鹿", 1., .2, .1)

    def test_scoped_user_feedback_is_not_evidence(self):
        comment = "有两枚硬币"
        self.cli("check", self.ref, "correction", "--comment", comment)
        self.assertFalse(self.cli("query", "--search", "硬币", through="2@2.9")["items"])
        self.assertFalse(self.cli("query", "--search", "硬币", through="1")["items"])
        item = self.cli("query", "--search", "硬币", "--detail")["items"][0]
        self.assertEqual(item["user_check"]["comment"], comment)
        self.assertNotIn(comment, str(item["evidence"]))
        self.assertNotIn(comment, item["text"])
        with self.assertRaises(ValueError):
            self.cli("check", self.ref, "correction")
        with self.assertRaises(ValueError):
            self.cli("check", self.ref, "seen", through="1@3.9")
        with self.assertRaises(ValueError):
            self.cli("check", self.ref, "seen", "--comment", "另写的内容")

    def test_complete_scope_does_not_infer_the_final_episode_from_partial_imports(self):
        self.cli("mark", self.ref, "--name", "最后揭晓", "--at", "1", "--point", ".4", ".5", through="看完")
        self.cli("mark", self.ref, "--name", "普通称呼", "--at", "2", "--point", ".5", ".5",
                 "--visible-from", "1", through="end")
        self.cli("check", self.ref, "correction", "--comment", "较晚才知道", "--visible-from", "10@2", through="看完")
        self.assertEqual(set(self.cli("cast", through="1")), {"普通称呼"})
        self.assertNotIn("最后揭晓", str(self.cli("get", self.ref, through="10")))
        self.assertNotIn("较晚才知道", str(self.cli("get", self.ref, through="10@1.9")))
        self.assertIn("较晚才知道", str(self.cli("get", self.ref, through="10@2")))
        self.assertIn("最后揭晓", self.cli("cast", through="end"))
        self.assertIn("最后揭晓", self.cli("cast", through="全部看完"))
        self.assertFalse(self.cli("cast", through="1@3.5"))

    def test_earlier_acknowledgement_does_not_overwrite_later_correction(self):
        self.cli("check", self.ref, "correction", "--comment", "后来的信息", through="2@4")
        self.cli("check", self.ref, "seen", through="1")
        self.assertEqual(self.cli("get", self.ref, through="1")["items"][0]["user_check"]["state"], "seen")
        self.assertFalse(self.cli("query", "--search", "后来的信息", through="2@3")["items"])
        self.assertTrue(self.cli("query", "--search", "后来的信息", through="2@4")["items"])
        self.cli("check", self.ref, "open", through="2@4")
        self.assertNotIn("user_check", self.cli("get", self.ref, through="2")["items"][0])
        plan = storage.preview(self.db, "甲")
        self.assertEqual(plan["counts"]["user_checks"], 3)

    def test_withdrawal_uses_the_visible_corrections_own_boundary(self):
        saved = self.cli("check", self.ref, "correction", "--comment", "早期补充",
                         "--visible-from", " 1 ", through=" 看完 ")
        self.assertEqual(saved["requires"], [1, None])
        for level in ("1", " 2 ", " end "):
            self.assertIn("早期补充", str(self.cli("get", self.ref, through=level)))
        self.cli("check", self.ref, "open", through="看完")
        for level in ("1", "2", "看完"):
            self.assertNotIn("早期补充", str(self.cli("get", self.ref, through=level)))
        self.cli("check", self.ref, "correction", "--comment", "晚期补充", through="2")
        with self.assertRaises(ValueError):
            user.check(self.db, reader.Scope("甲", 2), self.ref, "open", expected=saved)
        with self.assertRaises(ValueError):
            self.cli("check", self.ref, "open", "--visible-from", "2", through="1")
        self.assertIn("晚期补充", str(self.cli("get", self.ref, through="2")))

    def test_cannot_write_into_a_later_viewing_range(self):
        self.cli("check", self.ref, "correction", "--comment", "后期信息", through="2@5")
        before = storage.preview(self.db, "甲")["preview_id"]
        for level, future in (("1", "2@5"), ("2@4.999", "2@5"), ("2@5", "2"), ("2", "看完")):
            with self.assertRaisesRegex(ValueError, "本次看到"):
                self.cli("check", self.ref, "seen", "--visible-from", future, through=level)
            with self.assertRaisesRegex(ValueError, "本次看到"):
                self.cli("mark", self.ref, "--name", "晚期名字", "--at", "1", "--point", ".2", ".4",
                         "--visible-from", future, through=level)
        self.assertEqual(before, storage.preview(self.db, "甲")["preview_id"])
        self.assertIn("后期信息", str(self.cli("get", self.ref, through="2")))
        self.cli("check", self.ref, "unclear", "--visible-from", "2@5", through="2@5")
        self.assertIn("unclear", str(self.cli("get", self.ref, through="2")))

    def test_repeat_undo_after_an_earlier_edit_preserves_history(self):
        self.cli("check", self.ref, "seen", through="2")
        undo = self.cli("check", self.ref, "open", through="2")
        self.cli("check", self.ref, "correction", "--comment", "第一集的补充", through="1")
        before = storage.preview(self.db, "甲")
        self.assertEqual(undo, self.cli("check", self.ref, "open", through="看完"))
        self.assertEqual(before["preview_id"], storage.preview(self.db, "甲")["preview_id"])
        self.assertIn("第一集的补充", str(self.cli("get", self.ref, through="1")))

    def test_label_survives_reanalysis_offline_and_verified_backup(self):
        preview = storage.preview(self.db, "甲")
        user.mark(self.db, self.early, self.ref, "猫", 1., .3, .5)
        self.assertEqual(storage.preview(self.db, "甲")["counts"]["character_marks"], 1)
        with self.assertRaises(ValueError):
            storage.remove(self.db, "甲", None, preview["preview_id"], no_backup=True)
        lib.reset(self.db, self.mid, "visual")
        self.record(self.mid, "white")
        self.assertFalse(reader.query(self.db, self.early, search="猫")["items"])
        self.assertEqual(user.gallery(self.db, self.early)["猫"][0]["ref"], self.ref)
        result = self.remove(backup=self.root)
        self.assertFalse(user.gallery(self.db, self.late))
        with closing(lib.connect(result["backup"], readonly=True)) as db:
            self.assertTrue(Path(user.gallery(db, self.early)["猫"][0]["path"]).is_file())

    def doubts(self, values, *, step=25):
        self.db.execute("UPDATE media SET duration=? WHERE id=?", (step*len(values), self.mid))
        for n, line in enumerate(values):
            body = lib.pack({"raw": "模型观察\n需复核：" + line, "flags": ["辨识疑点"]})
            if n == 0:
                self.db.execute("UPDATE notes SET body=?", (body,))
            else:
                self.db.execute("INSERT INTO notes VALUES(?,?,?,?,?,?)",
                                (self.ref.split("/")[0], n, n*step, n*step+4, "模型观察", body))

    def test_answer_is_bound_to_the_visible_question_and_scope(self):
        self.doubts(["手中物品是否放下", "招牌文字是否完整"])
        first, second = self.cli("checks")
        with self.assertRaises(ValueError):
            self.cli("check", first["ref"], "answer", "--comment", " ")
        with self.assertRaises(ValueError):
            self.cli("check", first["ref"], "answer", "--comment", "还拿着杯子", through="1@3")
        mark = self.cli("check", first["ref"], "answer", "--comment", "还拿着杯子")
        self.assertEqual(mark["question"], first["question"])
        self.assertEqual(self.cli("checks"), [second])
        self.assertEqual(self.cli("checks", through="1"), [first, second])
        self.assertFalse(self.cli("query", "--search", "杯子", through="2@2.9")["items"])
        item, = self.cli("query", "--search", "杯子", "--detail")["items"]
        self.assertEqual(item["user_check"]["comment"], "还拿着杯子")
        self.assertNotIn("杯子", str(item["evidence"]))
        with self.assertRaises(ValueError):
            self.cli("check", first["ref"], "answer", "--comment", "重复")
        self.cli("check", first["ref"], "open")
        self.assertEqual(self.cli("checks"), [first, second])

    def test_cap_after_merging_before_dismiss_no_refill(self):
        self.doubts(["手中物品的动作"]*45, step=11)
        self.assertEqual(len(self.cli("checks", through="1@30")), 2)
        picks = self.cli("checks")
        self.assertEqual(len(picks), 15)
        self.assertEqual(picks[0]["start"], 0)
        self.assertGreater(picks[-1]["start"], 400)
        for idx, item in enumerate(picks):
            self.cli("check", item["ref"], "seen")
            self.assertEqual(len(self.cli("checks")), 14-idx)
        self.assertEqual(len(self.cli("checks", through="1")), 15)
        self.cli("check", picks[-1]["ref"], "open")
        self.assertEqual(self.cli("checks"), picks[-1:])

    def test_other_timeline_corrections_do_not_spend_suggestion_slots(self):
        self.doubts(["图二文字模糊"]*36, step=65)
        shown = self.cli("checks")
        self.assertEqual(len(shown), 15)
        version = self.ref.split("/")[0]
        for n in range(20, 36):
            user.check(self.db, self.late, f"{version}/{n}", "correction", "补充")
        self.assertEqual(self.cli("checks"), shown)

    def test_only_persisting_questions_after_automatic_review(self):
        self.doubts(["文字", "画外的动作", "人物身份", "无明显模糊细节", "手势", "手势"])
        self.assertEqual(len(attention.suggestions(self.db, self.early)), 3)
        for lo in (0., 100., 125.):
            lib.schedule_review(self.db, self.mid, "visual", lo, lo+4, "辨识疑点")
        self.assertFalse(attention.suggestions(self.db, self.early))
        lib.put(self.db, "intent", "run")
        for what in ("文字仍然模糊", "无", "表情看不清"):
            item = lib.claim(self.db)
            lib.begin_run(self.db, item, {"kind": "visual"})
            start = item["lo"]
            with lib.transaction(self.db):
                lib.record(self.db, item, 0, start, start+2, "再看", {"raw": "需复核："+what})
                lib.record(self.db, item, 1, start+2, start+4, "再看", {"raw": "需复核："+what})
            lib.finish(self.db, item, "done")
        picks = attention.suggestions(self.db, self.early)
        self.assertEqual(len(picks), 1)
        self.assertEqual(picks[0]["topic"], "text")
        self.assertEqual(picks[0]["first_ref"], self.ref)
        self.assertNotEqual(picks[0]["ref"], self.ref)
        self.assertFalse(attention.suggestions(self.db, reader.Scope("甲", 1, 3.)))
        self.assertNotIn("文字", json.dumps(self.cli("checks", through="1@3"), ensure_ascii=False))

    def test_early_review_does_not_describe_later_reasons_or_ranges(self):
        lib.schedule_review(self.db, self.mid, "visual", 0, 4, "自动复核 · 后续疑点")
        lib.put(self.db, "intent", "run")
        item = lib.claim(self.db)
        lib.begin_run(self.db, item, {"kind": "visual", "focus": {"topics": ["后续疑点"], "ranges": [[0, 2], [3, 4]]}})
        with lib.transaction(self.db):
            lib.record(self.db, item, 0, 0, 2, "最先出现", {"raw": "最先出现"})
        lib.finish(self.db, item, "pending")
        early = self.cli("get", item["version"]+"/0", through="1@2")
        self.assertIn("最先出现", str(early))
        self.assertNotIn("后续疑点", str(early))
        self.assertNotIn("focus", early["items"][0]["origin"])
        self.assertIn("后续疑点", str(self.cli("get", item["version"]+"/0", through="1")))
