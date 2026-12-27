"""Transport and wording changes must not change which evidence gets reviewed."""
from __future__ import annotations

import json
from unittest import TestCase
from unittest.mock import Mock, patch

from afterimage import attention, models, pipeline, providers, reader, recheck
from afterimage import library as lib

from .test_storage import SyntheticLibrary, jpeg

LOCAL = {"model": "unfamiliar", "base_url": "http://127.0.0.1:7777/v1"}
IMAGES = [(15.02, b"first"), (16.33, b"second")]


class PromptTests(TestCase):
    def test_task_instructions_do_not_depend_on_model_or_launch_method(self):
        for review in (False, True):
            for kind, profiles in (("visual", models.VISUAL), ("audio", ["general"]), ("asr", ["general"])):
                for profile in profiles:
                    media = IMAGES if kind == "visual" else b"RIFF"
                    managed = {"command": ["server", "{port}"], "model": "different",
                               "options": {"seed": 123, "reasoning_budget_tokens": 80}}
                    with self.subTest(kind=kind, profile=profile, review=review):
                        a, b = (models.build_request(spec, kind, 15, 17, media, review, visual_type=profile)
                                for spec in (LOCAL, managed))
                        self.assertEqual(a["messages"], b["messages"])
                        self.assertNotIn("reasoning_budget_tokens", a)
                        self.assertNotIn("seed", a)
                        self.assertNotIn("different", str(b["messages"]))

    def test_grouped_storyboards_preserve_labels_times_and_all_images(self):
        for api in ("chat", "frames", "responses"):
            for kind in lib.STORY_TYPES:
                spec = dict(LOCAL, api=api, image_layout="images_first")
                models.validate({"visual": spec})
                req = models.build_request(spec, "visual", 15, 17, IMAGES, visual_type=kind)
                original = req["messages"][0]["content"]
                prompt = original[-1]["text"]
                urls = [p["image_url"]["url"] for p in original if p["type"] == "image_url"]
                adapted = providers.adapt(spec, req, IMAGES)
                if api == "responses":
                    parts = adapted["input"][0]["content"]
                    self.assertEqual([part["image_url"] for part in parts[:-1]], urls)
                else:
                    parts = adapted["messages"][0]["content"]
                    self.assertEqual([part["image_url"]["url"] for part in parts[:-1]], urls)
                self.assertEqual(len(parts), 3)
                self.assertEqual(parts[-1]["text"], "图1（片段内0.020秒）\n图2（片段内1.330秒）\n" + prompt)
                self.assertIn(models.VISUAL[kind], prompt)
                self.assertNotIn("image_layout", adapted)

    def test_style_is_separate_from_the_schema_and_never_shortens_asr(self):
        for review in (False, True):
            for style in ("standard", "concise"):
                spec = dict(LOCAL, prompt_style=style)
                plain, schema = (models.build_request(dict(spec, structured=structured), "audio", 0, 3,
                                                     b"RIFF", review) for structured in (False, True))
                self.assertEqual(plain["messages"], schema["messages"])
                self.assertIn(models.PROMPTS["audio"], plain["messages"][-1]["content"][-1]["text"])
                self.assertIn("response_format", schema)
                self.assertNotIn("response_format", plain)
                self.assertNotIn("prompt_style", plain)
                for structured in (True, False):
                    cfg = {"audio": dict(spec, structured=structured)}
                    inherited = pipeline.resolve(cfg, "asr")
                    self.assertEqual(models.build_request(inherited, "asr", 0, 3, b"RIFF", review),
                                     models.build_request(dict(LOCAL, structured=structured), "asr",
                                                          0, 3, b"RIFF", review))
        short = models.build_request(dict(LOCAL, prompt_style="concise"), "visual", 15, 17, IMAGES)
        self.assertIn("覆盖到最后一图", str(short))
        self.assertEqual(short["max_tokens"], models.build_request(LOCAL, "visual", 15, 17, IMAGES)["max_tokens"])
        for role, field in (("audio", {"image_layout": "images_first"}), ("visual", {"image_layout": True}),
                            ("visual", {"prompt_style": "unknown"})):
            with self.assertRaises(ValueError):
                models.validate({role: dict(LOCAL, **field)})

    def test_inherited_audio_and_explicit_transcript_are_independent_of_vision(self):
        cfg = {"audio": dict(LOCAL, model="sound", structured=True), "visual": LOCAL}
        before = pipeline.resolve(cfg, "asr")
        cfg["visual"] = dict(LOCAL, model="other", image_layout="images_first", prompt_style="concise")
        self.assertIs(pipeline.resolve(cfg, "asr"), before)
        self.assertIs(pipeline.resolve(cfg, "audio"), before)
        cfg["asr"] = dict(LOCAL, model="separate", api="transcriptions")
        cfg["defer"] = ["audio"]
        self.assertIs(pipeline.resolve(cfg, "asr"), cfg["asr"])
        with self.assertRaises(ValueError):
            pipeline.resolve(cfg, "audio")


class ReplyTests(TestCase):
    def analyze(self, content, kind="visual", *, finish="stop", structured=False, **fields):
        message = {"role": "assistant", "content": content, **fields}
        response = {"choices": [{"message": message, "finish_reason": finish}]}
        with patch.object(models, "_request", return_value=json.dumps(response).encode()) as post:
            out = pipeline.analyze(models.Engine(), dict(LOCAL, structured=structured), kind, 15, 17,
                                   IMAGES if kind == "visual" else b"RIFF", {"cuts": [16.]}, lambda: None)
            post.assert_called_once()
        return out

    def test_text_parts_exclude_reasoning_and_keep_the_original_answer(self):
        out = self.analyze([{"type": "reasoning", "text": "不应出现"}, {"type": "text", "text": "图1：杯子。"},
                            {"type": "output_text", "text": "待核实：图1手部动作。"}], reasoning_content="不应出现")
        self.assertEqual(out["raw"], "图1：杯子。\n待核实：图1手部动作。")
        self.assertEqual(out["visible"], "图1：杯子。")
        self.assertNotIn("不应出现", str(out))
        sound = self.analyze([{"type": "text", "text": '{"声音":"轻'}, {"type": "text", "text": '响。"}'}],
                             "audio", structured=True)
        self.assertEqual((sound["raw"], sound["response"]), ("轻响。", '{"声音":"轻响。"}'))

    def test_invalid_or_refused_parts_do_not_become_evidence(self):
        for content in (None, [], [{"type": "thinking", "text": "猜想"}], [{"type": "refusal", "text": "拒绝"}],
                        [{"type": "text", "text": 123}], [{"type": "image_url"}]):
            with self.subTest(content=content), self.assertRaises(models.ModelError), patch("time.sleep"):
                self.analyze(content)
        with self.assertRaises(models.ModelError), patch("time.sleep"):
            self.analyze("部分文字", refusal="不能回答")

    def test_visual_blocks_keep_their_boundaries_with_a_redundant_schema_setting(self):
        blocks = [{"type": "text", "text": "图1：桌上有杯子"},
                  {"type": "output_text", "text": "待确认：图2手指是否碰到杯沿？"}]
        out = self.analyze(blocks, structured=True)
        self.assertEqual(out["raw"], "图1：桌上有杯子\n待确认：图2手指是否碰到杯沿？")
        self.assertEqual(out["visible"], "图1：桌上有杯子")
        self.assertEqual(out["flags"], ["辨识疑点"])

    def test_bare_text_question_does_not_consume_the_next_observation(self):
        raw = "图1：桌上有卡片。\n待确认：\n图1：手指是否接触卡片？\n图2：小字内容\n图3：小字内容是“入口”。"
        out = self.analyze(raw)
        self.assertEqual(out["raw"], raw)
        self.assertEqual(out["visible"], "图1：桌上有卡片。\n图3：小字内容是“入口”。")
        self.assertEqual(recheck.plan(out, "standard", 15, 17, [15.02, 16.33, 16.8]),
                         {"ranges": [[15, 16], [16, 17]], "topics": ["action", "text"]})

    def test_truncation_is_not_a_malformed_schema_retry(self):
        for finish in ("max_tokens", "length", "MAX_TOKENS", "max_output_tokens"):
            out = self.analyze('{"声音":"脚步', "audio", structured=True, finish=finish)
            self.assertEqual(out["finish"], finish)
            self.assertEqual(out["raw"], '{"声音":"脚步')
            self.assertEqual(out["flags"], ["输出未完"])
        with self.assertRaises(models.ModelError), patch("time.sleep"):
            self.analyze('{"听写":"原话"}', "audio", structured=True)

    def test_explicit_doubts_survive_rewording_without_losing_later_shots(self):
        for heading in ("需复核：", "需要复核：", "待确认:", "**待核实**：", "【需核对】", "「需复核」", "- 复核建议：", "待确认 – ",
                        "## 待复核\n", "需复查：", "建议复核："):
            with self.subTest(heading=heading):
                raw = f"图1：左边有杯子。\r\n{heading}图1：手指是否碰到杯子？\r\n图2：右侧出现花瓶。"
                out = self.analyze(raw)
                self.assertEqual(out["raw"], raw)
                self.assertEqual(out["visible"], "图1：左边有杯子。\n图2：右侧出现花瓶。")
                self.assertEqual(out["flags"], ["辨识疑点"])
                self.assertEqual(recheck.plan(out, "standard", 15, 17, [15.02, 16.33]),
                                 {"ranges": [[15, 16.]], "topics": ["action"]})
        audio = self.analyze("先传来响声。\n待确认：尾音是否有重叠？", "audio")
        self.assertEqual(audio["flags"], ["辨识疑点"])
        self.assertEqual([s for s, _ in recheck.audio_questions(audio)], ["尾音是否有重叠？"])
        self.assertFalse(self.analyze("待确认：尾音是否有重叠？", "asr")["flags"])

    def test_inline_question_keeps_its_own_shot_and_multiple_questions_keep_their_frames(self):
        out = self.analyze("镜头一：左手打开。待确认：手指是否弯曲？\n第二个镜头：右侧有窗。")
        self.assertEqual(out["visible"], "镜头一：左手打开。\n第二个镜头：右侧有窗。")
        self.assertEqual(recheck.plan(out, "standard", 15, 17, [15.02, 16.33])["ranges"], [[15, 16]])
        raw = "图1：桌子上有信件。\n待确认：\n图1：信上文字能否辨认？\n图2：手指是否触碰信件？"
        out = self.analyze(raw)
        self.assertEqual(out["visible"], "图1：桌子上有信件。")
        self.assertEqual(recheck.plan(out, "standard", 15, 17, [15.02, 16.33]),
                         {"ranges": [[15, 16], [16, 17]], "topics": ["text", "action"]})

    def test_nonissues_and_protected_text(self):
        for raw in ("无需复核", "不需要复核", "没有需要复核的文字", "画面文字：待确认：设备编号",
                    "图1：有人。\n画面文字：需复核：设备编号", "画面文字：模糊不清", "图1：待确认的表格。",
                    "画面文字：请登记。需复核：设备编号", "图1：牌子上写着“需复核：设备编号”。",
                    "图1：牌子上写着「需复核：设备编号」。", "图1：牌子上写着『需复核：设备编号』。",
                    "图1：牌子上写着「模糊不清」。", "图1：牌子上写着『请登记。待确认：设备编号』。",
                    "图1：牌子上写着“请登记。待确认：设备编号”。", "需复核：不需要复核。",
                    "图1：蓝色杯子。\n待确认：无", "图1：画面静止。\n复核建议：暂无。"):
            with self.subTest(raw=raw):
                out = self.analyze(raw)
                self.assertFalse(out["flags"])
                self.assertIsNone(recheck.plan(out, "deep", 15, 17, [15.02, 16.33]))
                if "画面文字" in raw or "牌子" in raw:
                    self.assertEqual(out.get("visible", raw), raw)
        for text in ("人物身份", "图1手中的物件完全被遮挡", "镜头外的动作"):
            self.assertIsNone(recheck.plan(self.analyze("待确认：" + text), "deep", 15, 17, [15.02, 16.33]))
        out = self.analyze("待确认：图2的图案")
        self.assertIsNone(recheck.plan(out, "standard", 15, 17, [15.02, 16.33]))
        self.assertEqual(recheck.plan(out, "deep", 15, 17, [15.02, 16.33])["ranges"], [[16., 17]])


class ReviewQueueTests(SyntheticLibrary):
    def test_switching_model_after_a_checkpoint_keeps_raw_versions_separate(self):
        mid = self.add()
        lib.put(self.db, "intent", "run")
        engine = Mock()
        engine.ask.side_effect = [{"raw": text, "elapsed": .1} for text in ("旧描述", "新描述")]
        cfg = {"visual": LOCAL}
        with (patch.object(models, "settings", return_value=cfg),
              patch.object(pipeline, "windows", return_value=[(0, 4, [(0., jpeg("blue"))], {})]) as windows):
            old = lib.claim(self.db)
            pipeline.process(self.db, self.home, old, engine, lambda **_: None)
            lib.finish(self.db, old, "pending")
            cfg["visual"] = dict(LOCAL, model="other", image_layout="images_first")
            new = lib.claim(self.db)
            pipeline.process(self.db, self.home, new, engine, lambda **_: None)
            lib.finish(self.db, new, "done")
            self.assertEqual([call.args[4] for call in windows.call_args_list], [0., 0.])
        self.assertNotEqual(old["version"], new["version"])
        scope = reader.Scope("甲", 1)
        self.assertEqual({v["model"] for v in reader.versions(self.db, scope, mid)}, {"unfamiliar", "other"})
        self.assertEqual([r["text"] for r in reader.query(self.db, scope)["items"]], ["新描述"])
        archived = reader.query(self.db, scope, ref=old["version"] + "/0")["items"][0]
        self.assertEqual(archived["evidence"]["raw"], "旧描述")

    def test_new_flags_schedule_once_across_an_interruption(self):
        mid = self.add()
        messages = ["图2的手部动作无法辨识。", "图1的文字模糊不清。"]
        windows_seen = []

        def windows(item, kind, params, check, start, stop, boundaries):
            windows_seen.append((start, stop))
            for a in (start, start+2):
                if a < stop:
                    yield a, a+2, [(a, jpeg("red")), (a+1, jpeg("green"))], {"cuts": [a+1]}

        def pause(force=False):
            if force:
                raise lib.Interrupted

        lib.put(self.db, "intent", "run")
        item = lib.claim(self.db)
        engine = Mock()
        engine.ask.side_effect = [{"raw": text, "elapsed": .1} for text in messages]
        with (patch.object(models, "settings", return_value={"visual": LOCAL}),
              patch.object(pipeline, "windows", side_effect=windows)):
            with self.assertRaises(lib.Interrupted):
                pipeline.process(self.db, self.home, item, engine, pause)
            lib.finish(self.db, item, "pending")
            resume = lib.claim(self.db)
            pipeline.process(self.db, self.home, resume, engine, lambda **_: None)
            lib.finish(self.db, resume, "done")
        self.assertEqual((resume["version"], windows_seen), (item["version"], [(0., 4.), (2., 4.)]))
        rows = self.db.execute("SELECT * FROM jobs WHERE parent=? ORDER BY lo", (item["version"],)).fetchall()
        self.assertEqual([recheck.pending_plan(self.db, {**j, "mode": "standard"})["ranges"] for j in rows],
                         [[[1., 2.]], [[2., 3.]]])
        self.assertTrue(all(j["media"] == mid and recheck.is_automatic(j) for j in rows))
        first = self.db.execute("SELECT body FROM notes ORDER BY n").fetchall()
        self.assertEqual([json.loads(r[0])["raw"] for r in first], messages)

    def test_old_notes_and_previously_queued_ranges_do_not_change(self):
        mid = self.add()
        self.record(mid, "red", "blue")
        raw = "图1：门开了。\n待确认：图2是否抬起手指？"
        body = lib.pack({"raw": raw, "cuts": [1.], "flags": []})
        self.db.execute("UPDATE notes SET body=?", (body,))
        lib.schedule_review(self.db, mid, "visual", 0, 4, "辨识疑点")
        old = self.db.execute("SELECT * FROM jobs WHERE parent IS NOT NULL").fetchone()
        self.assertIsNone(recheck.pending_plan(self.db, {**old, "mode": "standard"}))
        scope = reader.Scope("甲", 1)
        self.assertEqual(reader.query(self.db, scope, notes=True)["items"][0]["text"], raw)
        self.assertFalse(attention.suggestions(self.db, scope))
        self.assertEqual(self.db.execute("SELECT body FROM notes").fetchone()[0], body)

    def test_disabling_review_keeps_doubts_without_extra_jobs(self):
        self.add()
        engine = Mock()
        engine.ask.return_value = {"raw": "图1：抬起手。\n待确认：图1手指是否触碰杯沿？", "elapsed": .1}
        lib.put(self.db, "intent", "run")
        item = lib.claim(self.db)
        with (patch.object(models, "settings", return_value={"visual": LOCAL, "auto_review": False}),
              patch.object(pipeline, "windows", return_value=[(0, 4, [(0., jpeg("orange"))], {})])):
            pipeline.process(self.db, self.home, item, engine, lambda **_: None)
        lib.finish(self.db, item, "done")
        self.assertFalse(self.db.execute("SELECT 1 FROM jobs WHERE parent IS NOT NULL").fetchone())
        scope = reader.Scope("甲", 1)
        self.assertEqual(attention.suggestions(self.db, scope)[0]["topic"], "action")
        self.assertFalse(reader.query(self.db, scope, search="杯沿")["items"])
        self.assertTrue(reader.query(self.db, scope, search="抬起手")["items"])
