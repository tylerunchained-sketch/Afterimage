"""Offline ranking, evidence sheets and prompt selection on generated records."""
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from afterimage import annotations, board, cinema, library as lib, models, pipeline, reader
from afterimage.__main__ import execute, parser
from .test_storage import SyntheticLibrary, jpeg


class CinemaTests(SyntheticLibrary):
    def setUp(self):
        super().setUp()
        self.scope = reader.Scope("甲", 1)
        self.mid = self.add()
        self.paths = self.record(self.mid, "red", "green", "blue", "white")
        self.v = self.db.execute("SELECT version FROM runs").fetchone()[0]
        self.ref = f"{self.v}/0"

    def replace_text(self, text, **extras):
        self.db.execute("UPDATE notes SET body=? WHERE version=? AND n=0",
                        (lib.pack({"raw": text, **extras}), self.v))

    def append(self, n, start, end, text, frames=()):
        self.db.execute("INSERT INTO notes VALUES(?,?,?,?,?,?)",
                        (self.v, n, start, end, text, lib.pack({"visible": text})))
        self.db.executemany("INSERT INTO frames VALUES(?,?,?,?)",
                            ((self.v, n, t, file) for t, file in pipeline.store_frames(self.home, frames)))

    def cli(self, *args, through="1"):
        return execute(parser().parse_args(["--home", str(self.home), *args, "--title", "甲", "--through", through]))

    def test_distinguish_gaze_negation_and_lens_inference(self):
        self.replace_text("人物仰视天空。手放在身侧。镜头缓慢推进，未见明显透视变形。")
        for words in ("仰拍", "透视变形", "不存在的火山"):
            self.assertFalse(cinema.find(self.db, self.scope, words)["items"])
        self.assertIn("未见", self.cli("query", "--search", "透视变形")["items"][0]["text"])
        self.replace_text("面部特写。伸出的手掌占据画面左侧前景。")
        item = self.cli("shots", "手伸向镜头，近大远小，像广角变形")["items"][0]
        self.assertIn("手部前景", item["matched"])
        self.assertIn("透视线索", item["unconfirmed"])
        self.assertNotIn("广角", item["text"])
        self.assertNotIn("evidence", item)
        self.assertNotIn("frames", item)
        self.replace_text("人物抬手。镜头切到空旷的场地。")
        item = self.cli("shots", "突然切到手伸向镜头")["items"][0]
        self.assertNotIn("手部前景", item["matched"])

    def test_search_scope_before_ranking_and_user_marks(self):
        self.replace_text("画面：近景人物闭眼。\n推测：山坡上有一座秘密城堡。\n需复核：岩浆喷发")
        self.assertFalse(self.cli("shots", "秘密城堡")["items"])
        self.assertFalse(self.cli("shots", "岩浆喷发")["items"])
        scope = reader.Scope("甲", 2)
        annotations.mark(self.db, scope, self.ref, "山羊", 0., .5, .5)
        annotations.check(self.db, scope, self.ref, "correction", "后来发现是牧场")
        self.assertFalse(self.cli("shots", "山羊")["items"])
        before = self.cli("shots", "闭眼")
        self.assertNotIn("牧场", str(before))
        item = self.cli("shots", "山羊", through="2")["items"][0]
        self.assertEqual(item["characters"][0]["name"], "山羊")
        self.assertIn("牧场", item["user_check"]["comment"])
        self.assertFalse(self.cli("shots", "闭眼", through="1@3.99")["items"])
        self.assertFalse(self.cli("shots", "闭眼", "--reviews", "only")["items"])
        for title, ep in (("甲", 2), ("乙", 1)):
            self.record(self.add(title, ep), "black")
        self.db.execute("UPDATE notes SET body=? WHERE version!=?", (lib.pack({"raw": "闭眼特写，后续内容。"}), self.v))
        self.assertEqual(self.cli("shots", "闭眼"), before)
        self.assertEqual(len(self.cli("shots", "闭眼", through="2")["items"]), 2)
        self.assertEqual(self.cli("shots", "闭眼", "--episodes", "2", through="2")["items"][0]["episode"], 2)
        self.assertFalse(self.cli("shots", "闭眼", "--id", str(self.mid), "--search", "山羊")["items"])

    def test_stream_paging_durations_and_filters(self):
        self.replace_text("俯拍。", cuts=[.5, 1., 2., 3.])
        self.db.execute("UPDATE media SET duration=5000")
        with lib.transaction(self.db):
            for n in range(1, 600):
                self.append(n, 5*n, 5*n+3, "俯拍天台。" if n % 2 else "俯拍两人。")
            self.append(600, 3000, 3012, "俯拍，画面居中，蓝色双层巴士停下。")
        result = self.cli("shots", "从高处往下拍的双层巴士", "--limit", "3")
        self.assertEqual(result["items"][0]["ref"], self.v+"/600")
        self.assertEqual(result["next_offset"], 3)
        second = self.cli("shots", "从高处往下拍的双层巴士", "--offset", "3", "--limit", "3")
        self.assertFalse({r["ref"] for r in result["items"]} & {r["ref"] for r in second["items"]})
        spans = self.cli("shots", "长镜头", "--limit", "601")
        self.assertEqual(spans["items"][0]["sample_span"], 12)
        self.assertEqual(spans["items"][-1]["sample_span"], 1)
        self.assertIn("不能", spans["notice"])
        self.assertFalse(self.cli("shots", "长镜头", "--from", "3004", "--strict")["items"])
        self.assertEqual(self.cli("shots", "长镜头", "--to", "00:04")["items"][0]["ref"], self.ref)
        self.assertEqual(len(self.cli("shots", "俯拍", "--version", self.v, "--offset", "600")["items"]), 1)
        for opts in ({"offset": -1}, {"limit": 0}):
            with self.assertRaises(ValueError):
                cinema.find(self.db, self.scope, "俯拍", **opts)
        with self.assertRaises(ValueError):
            cinema.find(self.db, self.scope, "  ")

    def test_ordered_clues_span_only_touching_visible_records(self):
        self.db.execute("UPDATE media SET duration=18")
        self.replace_text("特写，侧脸张嘴。")
        self.append(1, 4, 8, "空旷大厅，地上有人。")
        self.append(2, 8, 12, "手持雨伞。")
        self.append(3, 13, 18, "栏杆旁的大楼。")
        words = "侧脸大喊之后，切到空旷的大厅"
        first = self.cli("shots", words, "--limit", "1")["items"][0]
        self.assertEqual(first["ref"], self.ref)
        second = first["next_shot"]
        self.assertEqual(second["ref"], self.v + "/1")
        self.assertEqual(second["start"], first["end"])
        self.assertIn("大厅", second["text"])
        self.assertNotIn("大厅", first["text"])
        self.assertNotIn("next_shot", second)
        self.assertNotIn("frames", second)
        for phrase in ("大厅之后侧脸张嘴", "侧脸和大厅", "打伞之后切到栏杆"):
            self.assertNotIn("next_shot", str(self.cli("shots", phrase)["items"]))
        for flags in (("--to", "4"), ("--to", "6", "--strict"), ("--search", "侧脸")):
            self.assertNotIn("next_shot", str(self.cli("shots", words, *flags)["items"]))
        scoped = self.cli("shots", words, through="1@7.99")["items"]
        self.assertNotIn("大厅", str(scoped))
        self.assertNotIn("next_shot", str(scoped))
        self.assertIn("next_shot", self.cli("shots", words, through="1@8")["items"][0])

    def test_distinctive_props_in_short_catalogue_and_no_cross_episode_links(self):
        self.replace_text("雪山。")
        self.append(1, 4, 8, "钢琴。")
        self.record(self.add(ep=2), "white")
        self.db.execute("UPDATE notes SET start=8,end=12,body=? WHERE version!=?",
                        (lib.pack({"raw": "落日。"}), self.v))
        a = self.cli("shots", "雪山然后钢琴")["items"]
        self.assertEqual(a[0]["next_shot"]["ref"], self.v + "/1")
        self.assertNotIn("next_shot", str(self.cli("shots", "钢琴然后落日", through="2")["items"]))

    def test_scan_pages_count_distinct_sources_without_losing_mark_visibility(self):
        self.db.execute("UPDATE media SET duration=12")
        self.replace_text("窗外有风。" * 14 + "桌边放着钢琴。" + "周围一片昏暗。" * 15, cuts=[2.])
        self.append(1, 4, 8, "落日映红海面。")
        self.append(2, 8, 12, "钢琴旁有雨伞。")
        later = reader.Scope("甲", 2)
        annotations.mark(self.db, later, self.ref, "小熊", 0., .5, .5)
        annotations.check(self.db, later, self.ref, "correction", "乐器是电子琴")
        words = "桌边钢琴然后落日"
        normal = self.cli("shots", words)["items"]
        self.assertTrue(any("next_shot" in x for x in normal))
        ordered = list(dict.fromkeys(part["ref"] for row in normal
                                     for part in (row, row.get("next_shot")) if part))
        scan = self.cli("shots", words, "--scan")
        self.assertIn("定位", scan["notice"])
        self.assertEqual([r["ref"] for r in scan["items"]], ordered)
        self.assertIsNone(scan["next_offset"])
        self.assertNotIn("小熊", str(scan))
        self.assertNotIn("电子琴", str(scan))
        for i, row in enumerate(scan["items"]):
            part = self.cli("shots", words, "--scan", "--limit", "1", "--offset", str(i))
            self.assertEqual(part["items"], [row])
            self.assertEqual(part["next_offset"], i+1 if i+1 < len(ordered) else None)
            self.assertLessEqual(len(row["text"]), 56)
            self.assertFalse({"next_shot", "cuts", "changes", "matched", "frames"} & row.keys())
        self.assertNotIn("落日", str(self.cli("shots", words, "--scan", through="1@7.99")))
        shown = self.cli("shots", "小熊", "--scan", through="2")["items"][0]
        self.assertEqual(shown["characters"][0]["name"], "小熊")
        self.assertIn("电子琴", shown["user_check"]["comment"])
        self.assertEqual((shown["id"], shown["episode"], shown["start"], shown["end"]), (self.mid, 1, 0, 4))

    def test_colloquial_clues_distinguish_pose_from_camera_and_setting(self):
        self.replace_text("低机位镜头，卧室。床上两个枕头，一群鸟飞过。")
        for q, label in (("垂眼", "低头"), ("躺着", "躺卧"), ("很多人", "人群")):
            for hit in self.cli("shots", q)["items"]:
                self.assertNotIn(label, hit["matched"])
        self.replace_text("左侧儿童身体前倾，眉头紧锁，目光低垂。")
        words = "记得左边有个小孩，弯腰低下了头，皱着眉"
        hit = self.cli("shots", words)["items"][0]
        self.assertTrue({"左侧", "孩子", "俯身", "皱眉", "低头"} <= set(hit["matched"]))

    def test_neighbor_support_stays_local_and_does_not_merge_unordered_words(self):
        self.db.execute("UPDATE media SET duration=16")
        self.replace_text("蓝色长椅。")
        self.append(1, 4, 8, "没有其他物件。")
        self.append(2, 8, 12, "蓝色长椅。")
        self.append(3, 12, 16, "两把雨伞。")
        for cutoff in ("1@12", "1@14"):
            rows = self.cli("shots", "长椅和雨伞", through=cutoff)["items"]
            self.assertEqual(rows[0]["ref"], self.ref)
            self.assertTrue(all("雨伞" not in it["matched"] for it in rows))
        items = self.cli("shots", "长椅和雨伞")["items"]
        hits = [r for r in items if "长椅" in r["text"]]
        self.assertEqual([r["ref"] for r in hits], [self.v + "/2", self.ref])
        self.assertNotIn("雨伞", hits[0]["matched"])
        self.assertTrue(all("next_shot" not in x for x in items))
        self.assertEqual(self.cli("shots", "长椅和雨伞", "--search", "长椅")["items"][0]["ref"], self.ref)
        self.db.execute("UPDATE notes SET start=13 WHERE n=3")
        hits = [r for r in self.cli("shots", "长椅和雨伞")["items"] if "长椅" in r["text"]]
        self.assertEqual(hits[0]["ref"], self.ref)

    def test_focus_lighting_and_clothes_remain_search_hints(self):
        self.replace_text("红色行人信号灯亮着，斑马线上两人相拥。蓝发女子穿红衣。")
        self.append(1, 4, 8, "前景是肩膀，焦点转移到虚化背景里的男人。")
        hit = self.cli("shots", "两个人在人行横道上抱在一起，旁边是红灯")["items"][0]
        self.assertEqual(hit["ref"], self.ref)
        self.assertTrue({"拥抱", "人行横道"} <= set(hit["matched"]))
        self.assertNotIn("蓝衣", str([r["matched"] for r in self.cli("shots", "蓝衣")["items"]]))
        focus = self.cli("shots", "过肩，拉焦")["items"][0]
        self.assertEqual(focus["ref"], self.v + "/1")
        self.assertTrue({"过肩", "焦点转移"} <= set(focus["matched"]))
        self.replace_text("背景没有明显虚化，未出现过肩镜头。")
        self.assertFalse(self.cli("shots", "虚化", "--to", "4")["items"])
        self.assertFalse(self.cli("shots", "过肩", "--to", "4")["items"])

    def test_focus_changes_are_distinct_from_a_gaze_or_a_sharper_image(self):
        self.db.execute("UPDATE media SET duration=12")
        self.replace_text("人的目光焦点转移至远方。镜头焦点一直不变。")
        self.append(1, 4, 8, "窗外天光渐亮，远处的楼房逐渐清晰。")
        self.append(2, 8, 12, "焦点由桌面转向窗外。前景变得模糊，背景逐渐清晰。")
        words = "一虚一实，焦点换过去，窗外才清楚起来"
        hits = self.cli("shots", words)["items"]
        self.assertEqual(hits[0]["ref"], self.v + "/2")
        self.assertTrue({"焦点转移", "清晰度变化"} <= set(hits[0]["matched"]))
        early = self.cli("shots", words, through="1@11")["items"]
        self.assertTrue(all("焦点转移" not in row["matched"] for row in early))
        self.assertTrue(any("清晰度变化" in row["matched"] for row in early))
        self.replace_text("视线的焦点由树转移至窗外，未发生拉焦。只更换焦段。")
        for row in self.cli("shots", "焦点从前景转到背景", "--to", "4")["items"]:
            self.assertNotIn("焦点转移", row["matched"])
            self.assertNotIn("转身", row["unconfirmed"])

    def test_all_frames_time_neighbours_and_partial_progress(self):
        self.db.execute("UPDATE media SET duration=12")
        self.replace_text("切换", cuts=[1.8])
        self.append(1, 4, 8, "第二段", [(4., jpeg("orange")), (6., jpeg("blue"))])
        self.append(2, 9, 12, "有空隙", [(9., jpeg("pink"))])
        next_ref = self.v+"/1"
        data, meta = board.build(self.db, self.scope, [self.ref, next_ref], neighbors=True)
        with Image.open(BytesIO(data)) as image:
            self.assertEqual(image.format, "JPEG")
            self.assertGreater(image.width, 1000)
            self.assertGreater(image.height, 300)
        first, second = (g["frames"] for g in meta["groups"])
        self.assertEqual([f["at"] for f in first], [0, 1, 2, 3, 4])
        self.assertEqual(first[-1]["context"], "after")
        self.assertEqual([f["index"] for f in first if f["cut_hint"]], [3])
        self.assertEqual([f["at"] for f in second], [3, 4, 6])
        self.assertEqual(second[0]["context"], "before")
        self.assertNotIn("path", str(meta))
        bounded = reader.Scope("甲", 1, 5.)
        _, short = board.build(self.db, bounded, [self.ref], neighbors=True)
        self.assertEqual(len(short["groups"][0]["frames"]), 4)
        with self.assertRaises(ValueError):
            board.build(self.db, bounded, [self.ref, next_ref])
        _, near = board.build(self.db, self.scope, [next_ref], neighbors=True, at=4.1)
        self.assertEqual([f["at"] for f in near["groups"][0]["frames"]], [3., 4., 6.])
        self.assertTrue(near["groups"][0]["frames"][1]["nearest"])
        for refs, at in (([], None), ([self.ref], 4), ([next_ref], 3.99), ([self.ref, next_ref], 2)):
            with self.assertRaises(ValueError):
                board.build(self.db, self.scope, refs, at=at)

    def test_choose_actual_samples_in_original_order_without_guessing_a_missing_number(self):
        self.db.execute("UPDATE media SET duration=8")
        self.append(1, 4, 8, "第二段", [(4., jpeg("orange")), (6., jpeg("blue"))])
        target = self.root / "两端.jpg"
        selected = self.cli("board", self.ref, self.v+"/1", "--pick", "last", "1", "1", "--out", str(target))
        self.assertEqual([[f["index"] for f in g["frames"]] for g in selected["groups"]], [[1, 4], [1, 2]])
        self.assertIn("省略", selected["notice"])
        with Image.open(target) as image:
            self.assertLess(image.width, 600)
        for bad in (["0"], ["-1"], ["5"], ["bad"]):
            with self.assertRaises(ValueError):
                board.build(self.db, self.scope, [self.ref], pick=bad)
        with self.assertRaises(ValueError):
            board.build(self.db, reader.Scope("甲", 1, 2), [self.ref], pick=["1"])
        with self.assertRaises(ValueError):
            board.build(self.db, self.scope, [self.ref], at=2., pick=["2"])

    def test_read_only_offline_output_does_not_overwrite(self):
        Path(lib.medium(self.db, self.mid)["path"]).rename(self.root / "relocated.mkv")
        self.paths[1].rename(self.root / "moved.jpg")
        out = self.root / "临时对照 1.jpg"
        with patch.object(models.Engine, "ask", side_effect=AssertionError):
            data = self.cli("board", self.ref, "--out", str(out))
            self.assertTrue(data["groups"][0]["frames"][1]["missing"])
            self.assertEqual(self.cli("board", self.ref, "--raw"), out.read_bytes())
            old = out.read_bytes()
            with self.assertRaises(FileExistsError):
                self.cli("board", self.ref, "--at", "1", "--out", str(out))
            self.assertEqual(out.read_bytes(), old)
            with self.assertRaises(ValueError):
                self.cli("board", self.ref, "--raw", through="1@3")
            self.assertFalse(lib.get(self.db, "intent"))

    def test_storyboard_is_separate_and_preserves_evidence(self):
        self.assertEqual(lib.MODES, ("standard", "deep"))
        self.assertEqual(parser().parse_args(["probe", "clip", "--kind", "visual", "--to", "3"]).visual_type, "general")
        engine = Mock()
        engine.ask.return_value = {"raw": "图1–2：有逆光。", "elapsed": 1}
        result = pipeline.analyze(engine, {"model": "fixture"}, "visual", 0, 3, [(1., jpeg("pink"))],
                                  {"changes": [1, 2], "cuts": [1.2], "detail_at": .8}, lambda: None,
                                  visual_type="storyboard")
        self.assertEqual(engine.ask.call_count, 1)
        self.assertEqual(result["visual_prompt"], "storyboard")
        self.assertEqual(result["detail_at"], .8)
        self.assertEqual(result["raw"], "图1–2：有逆光。")
        self.assertIn("焦距", models.VISUAL["storyboard"])
        self.assertIn("图号", models.VISUAL["storyboard"])
        execute(parser().parse_args(["--home", str(self.home), "edit", str(self.mid), "--type", "storyboard"]))
        self.assertEqual(reader.visual_record(self.db, self.scope, self.ref)["evidence"]["raw"], "测试")
        self.assertEqual(len(board.build(self.db, self.scope, [self.ref])[1]["groups"][0]["frames"]), 4)

    def test_film_specific_requests_bind_times_to_actual_images(self):
        spec = {"model": "fixture"}
        images = [(15.02, b"one"), (16.33, b"two")]

        def request(kind):
            return models.build_request(spec, "visual", 15, 17, images, visual_type=kind)["messages"][0]["content"]

        original = request("animation")
        self.assertIn("0.020、1.330", original[-1]["text"])
        self.assertNotEqual(original, request("live"))
        for kind, topic, other in (("storyboard", "动画", "真人影片"), ("live_storyboard", "真人影片", "动画")):
            parts = request(kind)
            self.assertEqual(parts[1::2], original[:-1])
            self.assertEqual([p["text"] for p in parts[:-1:2]], ["图1（片段内0.020秒）", "图2（片段内1.330秒）"])
            self.assertIn(topic, parts[-1]["text"])
            self.assertNotIn(other, parts[-1]["text"])
            self.assertNotIn("各图在片段内", parts[-1]["text"])
            engine = Mock()
            engine.ask.return_value = {"raw": "图1：近景。\n图2：闭眼。"}
            for review in (False, True):
                result = pipeline.analyze(engine, spec, "visual", 15, 17, images, {"detail_at": 15.02},
                                          lambda: None, review, visual_type=kind)
                self.assertEqual(result["visual_prompt"], kind)
                self.assertEqual(engine.ask.call_args.kwargs["visual_type"], kind)
                self.assertEqual(result["raw"].splitlines()[1], "图2：闭眼。")
            opts = parser().parse_args(["add", "film", "--type", kind])
            self.assertEqual(opts.visual_type, kind)
