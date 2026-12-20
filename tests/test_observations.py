from types import SimpleNamespace
from unittest.mock import Mock, patch

from afterimage import cinema, library as lib, pipeline, reader, recheck, sampling
from afterimage.observations import UNCERTAIN, bookends, brief, visual_text
from .support import FilmCase


class ObservationTests(FilmCase):
    def test_extract_only_visible_bookends_and_keep_the_last_subject(self):
        first = "图1：车窗后面有人。" + "远处有一排灯。" * 20
        changed = "图3：镜头切换，看见路边的房子。" + "窗户带绿色窗帘。" * 14
        raw = f"{first}\n图2：同前。\n{changed}\n图4：同前。\n图5：同前构图。\n图6：同前。"
        preview = bookends(raw)
        self.assertLessEqual(len(preview), 120)
        for clue in ("图1：车窗", "图3：镜头切换，看见路边的房子", "图6：同前。"):
            self.assertIn(clue, preview)
        for excerpt in preview.split("…〔中略〕"):
            self.assertIn(excerpt, " ".join(raw.split()))
        self.assertNotIn("房子", brief(raw))
        self.assertEqual(bookends("短句。\n末句。"), "短句。 末句。")
        self.assertEqual(bookends("甲"*180), brief("甲"*180))
        text = "右侧是几个树影。" * 16 + "没有看到任何人从右边走进远处的房子。"
        self.assertTrue(bookends(text).endswith("没有看到任何人从右边走进远处的房子。"))

    def test_listening_quotes_warn_on_read_only_and_never_turn_into_captions(self):
        self.add(self.film(), subs=lib.ASR)
        lib.put(self.db, "intent", "run")
        quoted = "很轻的呼吸声。" * 21 + "随后有人说“回头”。"
        cut = '{"声音": "' + "轻响。" * 41 + "00:00-00:05 一声低响"
        raw = [quoted, "一声“叮”，接着是脚步。", "男声回答はい。", cut]
        for kind in ("visual", "audio", "asr"):
            item = lib.claim(self.db)
            self.assertEqual(pipeline.kind_for(item), kind)
            lib.begin_run(self.db, item, {"kind": kind})
            with lib.transaction(self.db):
                for n, text in enumerate(raw if kind == "audio" else [quoted]):
                    body = {"raw": text, "flags": ["输出未完"] if n == 3 else []}
                    if n == 1:
                        body["level_rises_relative"] = [.25, .78]
                    lib.record(self.db, item, n, n, n+1, text[:120], body)
            lib.finish(self.db, item, "done")
        scope = reader.Scope("海岸", 1)
        for notes in (False, True):
            items = reader.query(self.db, scope, notes=notes)["items"]
            audio = [r for r in items if r["layer"] == "audio"]
            self.assertEqual([reader.AUDIO_QUOTE in r.get("flags", []) for r in audio], [True, False, True, False])
            self.assertEqual(audio[0]["text"], quoted if notes else quoted[:120])
            self.assertEqual(audio[1].get("level_rises_relative"), [.25, .78] if notes else None)
            self.assertNotIn("level_rises_relative", audio[0])
            self.assertNotIn("source", audio[0])
            self.assertTrue(all("flags" not in r for r in items if r["layer"] != "audio"))
            self.assertIn(lib.BAD_CLOCK, audio[3]["flags"])
            self.assertIn("回听核实", str(audio[3]["flags"]))
        detail = reader.query(self.db, scope, ref=audio[0]["ref"])["items"][0]
        self.assertEqual(detail["evidence"], {"raw": quoted, "flags": []})
        part = reader.context(self.db, reader.Scope("海岸", 1, 1.7), audio[0]["ref"], notes=True)
        self.assertNotIn("level_rises_relative", str(part))
        self.assertIsNone(lib.next_task(self.db))

    def test_recheck_between_two_shot_rows_does_not_hide_the_second(self):
        question = "图2＋男子手中是什么？\n图3｜有无文字？\n图4：是否转身"
        last = "图5-6｜人脸逐渐隐去，城市夜景变清晰。"
        for gap in ("\n", "\n\n"):
            raw = "图1-4｜男子在左。\n需复核：" + question + gap + last
            self.assertEqual(visual_text(raw), ("图1-4｜男子在左。\n" + last, False))
            self.assertEqual([q for q, _ in recheck.questions(raw)], [question])
        self.assertNotIn("标语", visual_text("需复核：图1的字\n图2｜是否出现标语")[0])

    def test_discard_short_and_grouped_person_codes_without_linking_shots(self):
        raw = ("左侧男子（男A）戴帽。女子B转向男A。\n"
               "两名白衣人（人物C、D）站在桌边。人物A、C、D向左。\n"
               "画面文字：人物A、C  TV  女B\n"
               "[图4] 切换到女B的背影。画面上有字母E。")
        text, _ = visual_text(raw)
        self.assertEqual(text, "左侧男子戴帽。女子转向男子。\n"
                               "两名白衣人站在桌边。几人向左。\n"
                               "画面文字：人物A、C  TV  女B\n"
                               "[图4] 切换到女子的背影。画面上有字母E。")
        self.assertEqual(lib.local_people("两个人物（人物C和D）与角色Ｂ。"), "两个人物与本镜头人物。")
        self.assertEqual(lib.local_people("男女2人、女演员、人物ABC"), "男女2人、女演员、人物ABC")
        self.assertEqual(lib.local_people("女子A与2名男子相遇，男生2人。"), "女子与2名男子相遇，男生2人。")

    def test_full_hd_review_keeps_every_sample_and_gapless_time(self):
        params = sampling.profile("standard", "visual", review=True)
        samples = [sampling.Sample(i / 2, SimpleNamespace(width=1920, height=1080), 0.) for i in range(7)]
        with (patch.object(sampling, "visual_windows", return_value=[(0, 3.5, samples, [])]),
              patch.object(sampling, "jpeg", return_value=b"fixture")):
            groups = list(pipeline.windows({"info": "{}", "path": "generated"}, "visual",
                                           params, lambda: None, 0, 3.5))
        self.assertEqual([t for _, _, images, _ in groups for t, _ in images], [s.time for s in samples])
        self.assertTrue(all(0 < len(images) <= 3 for _, _, images, _ in groups))
        self.assertEqual([group[0] for group in groups] + [3.5], [0] + [group[1] for group in groups])
        self.assertTrue(all(a <= t < b for a, b, images, _ in groups for t, _ in images))

    def test_multiple_formats_keep_subsequent_shots_and_real_label_text(self):
        raw = ("<画面>瓶身有蓝色标签。</画面><标签>想象地点</标签>\n"
               "画面文字：WATER。标签：饮料店\n"
               "0.500秒：瓶子转动。\n「标签」补写物件\n镜头二：手指抬起。")
        self.assertEqual(visual_text(raw), ("瓶身有蓝色标签。\n画面文字：WATER。\n0.500秒：瓶子转动。\n镜头二：手指抬起。", False))

    def test_preferred_review_preserves_history_and_scope(self):
        mid = self.add(self.film(audio=False))
        lib.put(self.db, "intent", "run")
        item = lib.claim(self.db)
        lib.begin_run(self.db, item, {"kind": "visual"})
        lib.record(self.db, item, 0, 0, 4, "旧地点", {"raw": "旧地点"})
        lib.finish(self.db, item, "done")
        original = item["version"] + "/0"
        lib.schedule_review(self.db, mid, "visual", 0, 4)
        second = lib.claim(self.db)
        lib.begin_run(self.db, second, {"kind": "visual", "preferred": True})
        scope = reader.Scope("海岸", 1)
        lib.record(self.db, second, 0, 0, 2, "近景", {"raw": "近景"})
        self.assertTrue(reader.query(self.db, scope, search="旧地点")["items"])
        lib.record(self.db, second, 1, 2, 4, "远景", {"raw": "远景"})
        lib.finish(self.db, second, "done")
        self.assertFalse(reader.query(self.db, scope, search="旧地点")["items"])
        self.assertFalse(cinema.find(self.db, scope, "旧地点")["items"])
        self.assertTrue(cinema.find(self.db, scope, "远景")["items"][0]["review"])
        self.assertEqual(len(reader.query(self.db, scope, reviews="all")["items"]), 3)
        self.assertEqual(len(reader.query(self.db, scope, reviews=False)["items"]), 1)
        self.assertEqual(len(reader.context(self.db, scope, original)["items"]), 2)
        old = reader.query(self.db, scope, ref=original)["items"][0]
        self.assertTrue(old["superseded"])
        self.assertEqual(old["evidence"]["raw"], "旧地点")
        limited = reader.Scope("海岸", 1, 2.1)
        self.assertFalse(cinema.find(self.db, limited, "远景")["items"])
        self.assertFalse(reader.query(self.db, limited, ref=original)["items"])
        self.assertEqual([r["text"] for r in reader.query(self.db, limited)["items"]], ["近景"])

    def test_separate_guesses_and_keep_screen_text(self):
        shot = "画面\n前景有数道竖条，可能是栅栏。后面可见浅色长桌。\n"
        raw = shot * 3 + "**画面文字**：可能是春天\n标签：长桌、监狱\n需复核：是否是院墙"
        visible, guessed = visual_text(raw)
        self.assertTrue(guessed)
        self.assertEqual(visible, "前景有数道竖条。后面可见浅色长桌。\n画面文字：可能是春天")
        engine = Mock()
        engine.ask.return_value = {"raw": raw}
        result = pipeline.analyze(engine, {"model": "fixture"}, "visual", 0, 2, [], {}, lambda: None)
        self.assertEqual(result["raw"], raw)
        self.assertEqual(result["visible"], visible)
        self.assertIn(UNCERTAIN, result["flags"])
        self.assertEqual(visual_text("画面：人物A抬手。\n画面文字：角色A"), ("本镜头人物抬手。\n画面文字：角色A", False))

    def test_legacy_and_new_text_search_use_the_same_evidence(self):
        self.add(self.film())
        lib.put(self.db, "intent", "run")
        item = lib.claim(self.db)
        lib.begin_run(self.db, item, {"kind": "visual"})
        raw = "画面：镜头左边有红色圆点。疑似交通信号灯。\n画面文字：出口\n标签：码头、红色圆点"
        visible = visual_text(raw)[0]
        with lib.transaction(self.db):
            lib.record(self.db, item, 0, 0, 2, raw, {"raw": raw})
            lib.record(self.db, item, 1, 2, 4, visible, {"raw": raw, "visible": visible, "flags": [UNCERTAIN]})
        lib.finish(self.db, item, "done")
        scope = reader.Scope("海岸", 1)
        for term in ("码头", "信号灯"):
            self.assertFalse(reader.query(self.db, scope, search=term)["items"])
        for term in ("圆点", "出口"):
            rows = reader.query(self.db, scope, search=term)["items"]
            self.assertEqual(len(rows), 2)
            for row in rows:
                self.assertNotIn("信号灯", row["text"])
                self.assertIn(UNCERTAIN, row["flags"])
                item = reader.query(self.db, scope, ref=row["ref"])["items"][0]
                self.assertEqual(item["evidence"]["raw"], raw)
                self.assertEqual(item["evidence"]["visible"], visible)
