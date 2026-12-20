"""Boundary, signal and partial recovery cases."""
from unittest.mock import patch

from afterimage import cinema, library as lib, media, models, pipeline, reader, sampling, worker
from .support import FilmCase
from .test_worker import fixture


class BoundaryTests(FilmCase):
    def test_truncated_file_cannot_claim_a_valid_silent_or_frozen_ending(self):
        original = self.film(seconds=12).read_bytes()
        path = self.root / "损坏尾部.mkv"
        path.write_bytes(original[:len(original)*2//3])
        mid = self.add(path)
        models.save(self.home, fixture(self.root))
        state = worker.start(self.db, foreground=True)
        self.assertEqual({r["layer"] for r in state["failures"]}, {"audio", "visual"})
        scope = reader.Scope("海岸", 1)
        for layer in ("audio", "visual"):
            rows = reader.query(self.db, scope, mid=mid, layer=layer)["items"]
            self.assertTrue(rows)
            self.assertLess(rows[-1]["end"], 10.)
            self.assertFalse(any(r.get("gap") for r in rows))

    def test_shorter_tracks_finish_with_empty_tail_without_fabricating_samples(self):
        path = self.root / "多音轨.mkv"
        media.ffmpeg("-f", "lavfi", "-i", "color=s=72x48:d=2",
                     "-f", "lavfi", "-i", "sine=frequency=400:duration=1.5",
                     "-f", "lavfi", "-i", "anullsrc=r=48000:d=8",
                     "-map", "0:v", "-map", "1:a", "-map", "2:a", "-c:v", "ffv1", "-c:a", "pcm_s16le", path)
        mid = self.add(path, subs=lib.ASR)
        models.save(self.home, fixture(self.root))
        result = worker.start(self.db, foreground=True)
        self.assertFalse(result["failures"])
        self.assertEqual(result["progress"], 1.)
        self.assertEqual(len((self.root / "calls.log").read_text().splitlines()), 3)
        scope = reader.Scope("海岸", 1)
        for layer, end in (("visual", 2.), ("audio", 1.5), ("subtitles", 1.5)):
            rows = reader.query(self.db, scope, layer=layer, detail=True)["items"]
            self.assertEqual([(r["start"], r["end"]) for r in rows], [(0., end), (end, 8.)])
            tail = rows[-1]
            self.assertTrue(tail["gap"])
            self.assertEqual(tail["evidence"]["method"], "signal")
            self.assertNotIn("source", tail)
            self.assertNotIn("静音", tail["text"])
            self.assertFalse(tail.get("frames"))
        self.assertEqual(len(cinema.find(self.db, scope, "长镜头")["items"]), 1)
        with self.assertRaises(ValueError):
            reader.frame(self.db, scope, mid, 3, hd=True)
        with self.assertRaises(ValueError):
            reader.listen(self.db, scope, mid, 2, 3)

    def test_short_audio_can_be_retried_from_last_real_sample(self):
        path = self.root / "先结束.mkv"
        media.ffmpeg("-f", "lavfi", "-i", "color=s=80x48:d=3",
                     "-f", "lavfi", "-i", "sine=duration=2.895:sample_rate=48000",
                     "-c:v", "ffv1", "-c:a", "pcm_s16le", path)
        mid = self.add(path)
        models.save(self.home, fixture(self.root))
        with patch.object(sampling, "_track_ended", return_value=False):
            failure = worker.start(self.db, foreground=True)["failures"]
        self.assertEqual([f["layer"] for f in failure], ["audio"])
        calls = (self.root / "calls.log").read_bytes()
        scope = reader.Scope("海岸", 1)
        first, = reader.query(self.db, scope, layer="audio")["items"]
        self.assertAlmostEqual(first["end"], 2.895, places=3)
        self.assertEqual(lib.retry(self.db, mid), 1)
        self.assertFalse(worker.start(self.db, foreground=True)["failures"])
        kept, gap = reader.query(self.db, scope, layer="audio")["items"]
        self.assertEqual(kept, first)
        self.assertEqual((gap["start"], gap["end"], gap["gap"]), (first["end"], 3., True))
        self.assertEqual(calls, (self.root / "calls.log").read_bytes())

    def test_early_move_and_false_match(self):
        source = self.film()
        mid = self.add(source)
        moved = source.rename(self.root / "relocated.mkv")
        other = self.film("other.mkv", seconds=2)
        with self.assertRaises(ValueError):
            lib.relink(self.db, mid, other)
        lib.relink(self.db, mid, moved)
        self.assertEqual(lib.medium(self.db, mid)["sha"], lib.digest(moved))

    def test_zero_before_model_and_delayed_audio(self):
        path = self.root / "silence.mkv"
        media.ffmpeg("-f", "lavfi", "-i", "color=s=64x64:d=4",
                     "-itsoffset", "1", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=3",
                     "-c:v", "ffv1", "-c:a", "pcm_s16le", path)
        mid = self.add(path)
        state = worker.start(self.db, foreground=True)
        self.assertEqual([r["layer"] for r in state["failures"]], ["visual"])
        items = reader.query(self.db, reader.Scope("海岸", 1), mid=mid, layer="audio", detail=True)["items"]
        self.assertEqual(len(items), 2)
        self.assertTrue(items[0]["evidence"]["gap"])
        self.assertTrue(items[1]["evidence"]["zero"])
        self.assertEqual((items[0]["start"], items[1]["start"], items[1]["end"]), (0., 1., 4.))

    def test_two_tracks_and_reuse(self):
        path = self.root / "two.mkv"
        media.ffmpeg("-f", "lavfi", "-i", "color=s=128x72:d=4",
                     "-f", "lavfi", "-i", "sine=frequency=600:duration=4",
                     "-f", "lavfi", "-i", "sine=frequency=1200:duration=4",
                     "-map", "0", "-map", "1", "-map", "2", "-c:v", "ffv1", "-c:a", "pcm_s16le", path)
        mid = self.add(path, subs=lib.ASR)
        models.save(self.home, fixture(self.root))
        first = worker.start(self.db, foreground=True)
        self.assertFalse(first["failures"])
        def versions(status):
            return {j["layer"]: j["version"] for j in status["items"][0]["jobs"]}
        initial = versions(first)
        lib.edit(self.db, mid, track="2")
        second = versions(worker.start(self.db, foreground=True))
        self.assertEqual(initial["visual"], second["visual"])
        for layer in ("audio", "subtitles"):
            self.assertNotEqual(initial[layer], second[layer])
        scope = reader.Scope("海岸", 1)
        old = reader.listen(self.db, scope, mid, 0, 1, version=initial["audio"])
        self.assertNotEqual(old, reader.listen(self.db, scope, mid, 0, 1))
        calls = (self.root / "calls.log").read_bytes()
        lib.edit(self.db, mid, track="1")
        self.assertEqual(initial, versions(worker.start(self.db, foreground=True)))
        self.assertEqual((self.root / "calls.log").read_bytes(), calls)
        lib.rearrange(self.db, mid, "archive")
        reader.review(self.db, scope, mid, "audio", 0, 1)
        self.assertEqual(lib.next_task(self.db)["parent"], initial["audio"])

    def test_partial_subtitles_then_repair(self):
        path = self.film(embedded=True)
        bad = path.with_suffix(".srt")
        bad.write_text("broken", encoding="utf8")
        mid = self.add(path, subs=["#2", str(bad)])
        models.save(self.home, fixture(self.root))
        first = worker.start(self.db, foreground=True)
        self.assertEqual([j["layer"] for j in first["failures"]], ["subtitles"])
        scope = reader.Scope("海岸", 1)
        text = reader.query(self.db, scope, layer="subtitles")["items"]
        self.assertEqual(len(text), 1)
        self.assertEqual(text[0]["text"], "外面下雨了")
        bad.write_text("1\n00:00:00,127 --> 00:00:02,191\nIt's raining", encoding="utf8")
        lib.retry(self.db, mid)
        self.assertFalse(worker.start(self.db, foreground=True)["failures"])
        lines = reader.query(self.db, scope, layer="subtitles")["items"]
        self.assertEqual({r["text"] for r in lines}, {"外面下雨了", "It's raining"})
        self.assertEqual(len((self.root / "calls.log").read_text().splitlines()), 2)
        self.assertEqual(len(reader.query(self.db, scope, ref=text[0]["ref"])["items"]), 1)

    def test_inference_caveats_are_not_raw_edits(self):
        text = "黑发人（人物A）在左。再切到人物B。"
        self.assertNotIn("人物A", lib.local_people(text))
        self.assertNotIn("人物B", lib.local_people(text))
        self.assertTrue(pipeline.doubts("visual", {"raw": text}))
        self.assertTrue(lib.outside_clip("00:05-00:06：提示声", 3.7))
        self.assertFalse(lib.outside_clip("00:02-00:03：低声", 3.7))
        self.assertFalse(pipeline.doubts("visual", {"raw": "需复核\n无"}))
        self.assertEqual(pipeline.doubts("visual", {"raw": "文字…", "finish": "length"}), ["输出未完"])

    def test_unconfirmed_run_cannot_see_future_frames(self):
        path = self.film()
        mid = self.add(path)
        models.save(self.home, fixture(self.root))
        worker.start(self.db, foreground=True)
        scope = reader.Scope("海岸", 1, 1.88)
        self.assertEqual(reader.query(self.db, scope)["items"], [])
        t, file = reader.frame(self.db, scope, mid, 1.87)
        self.assertTrue(file.exists())
        self.assertLess(t, 1.88)
        lib.rearrange(self.db, mid, "archive")
        lib.reset(self.db, mid, "visual")
        self.assertEqual(lib.next_task(self.db)["id"], mid)
