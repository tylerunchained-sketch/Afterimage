import io
import wave

import av
import numpy as np
from PIL import Image

from afterimage import library as lib, media, pipeline
from afterimage import sampling as samp
from .support import FilmCase


class MediaTests(FilmCase):
    def test_millisecond_rounding_at_eof_cannot_create_an_extra_voice_fragment_on_resume(self):
        path = self.root / "短声轨.mkv"
        media.ffmpeg("-f", "lavfi", "-i", "color=s=64x64:d=6",
                     "-f", "lavfi", "-i", "sine=sample_rate=48000:duration=4.673",
                     "-af", "asetnsamples=n=512:p=0", "-c:v", "ffv1", "-g", "12", "-c:a", "pcm_s16le", path)
        def parts(start):
            return [(a, b, flags.get("gap", False)) for a, b, _, flags in
                    samp.audio_windows(path, "1", {"window": 6.5}, lambda: None, start=start, stop=6.)]
        for start in (0., .7, 1.33, 2.75, 3.9):
            samples, gap = parts(start)
            self.assertEqual(samples, (start, gap[0], False))
            self.assertAlmostEqual(gap[0], 4.673, places=3)
            self.assertEqual(parts(gap[0]), [gap])

    def test_non_square_pixels_are_corrected_in_new_runs_and_original_stills(self):
        path = self.root / "四比三.mkv"
        media.ffmpeg("-f", "lavfi", "-i", "testsrc2=size=720x480:rate=6:duration=1",
                     "-vf", "setsar=8/9", "-c:v", "ffv1", path)
        info = media.inspect(path)
        item = {"path": path, "info": lib.pack(info)}
        for mode, display, size in (("standard", True, (704, 528)), ("deep", True, (720, 540)),
                                    ("standard", False, (704, 469))):
            cfg = samp.profile(mode, "visual")
            if display:
                cfg["display"] = True
            (a, b, images, _), = pipeline.windows(item, "visual", cfg, lambda: None, 0, 1)
            self.assertEqual((a, b), (0, 1))
            for _, data in images:
                with Image.open(io.BytesIO(data)) as im:
                    self.assertEqual(im.size, size)
        with Image.open(io.BytesIO(samp.original_frame(path, info, 0)[1])) as im:
            self.assertEqual(im.size, (720, 540))

    def test_display_transform_is_tagged_cached_and_bounded(self):
        gradient = np.tile(np.arange(160, dtype=np.uint8), (90, 1))
        frame = av.VideoFrame.from_ndarray(gradient, format="gray").reformat(format="yuv420p10le")
        frame.color_primaries = 9
        frame.colorspace = 9
        cache = {}
        for trc in (1, 16, 18):
            frame.color_trc = trc
            before = samp.jpeg(frame, 96)
            still = samp.jpeg(frame, 96, display=cache)
            self.assertEqual(still == before, trc == 1)
            self.assertEqual(still, samp.jpeg(frame, 96, display=cache))
        self.assertEqual(len(cache), 2)
        frame.color_primaries = 1
        self.assertEqual(samp.jpeg(frame, display=cache), samp.jpeg(frame))
        for sar in (1e-7, float("nan"), 0):
            with Image.open(io.BytesIO(samp.jpeg(frame, sar=sar))) as im:
                self.assertLessEqual(max(im.size), 160)

    def test_titles(self):
        for name, expect in (("海岸.S01E04.1080p.mkv", ("海岸 S01", 4)),
                             ("[组名] 海岸 [03][x265].mkv", ("海岸", 3)),
                             ("[组名][海岸][1080P][HEVC].mkv", ("海岸", 1)),
                             ("海岸 第12集.mkv", ("海岸", 12)),
                             ("海岸.2013.BluRay.mkv", ("海岸", 1))):
            self.assertEqual(media.identify(name), expect)
        self.assertEqual(lib.seconds("0:13:03,55"), 783.55)
        self.assertEqual(lib.stamp(59.9996), "00:01:00.000")
        for value in ("0:60", -1, "nan", "inf", "::3"):
            with self.assertRaises(ValueError):
                lib.seconds(value)

    def test_lines(self):
        lines = list(media.parse_subs(
            "Dialogue: 0,0:00:00.09,0:00:02.01,CN,,0,0,0,,{\\i1}下雨\\N了,吗？\n"
            "Dialogue: 0,0:00:00.09,0:00:02.01,JP,,0,0,0,,雨？\n"
            "Dialogue: 0,0:00:00.09,0:00:02.01,Draw,,0,0,0,,{\\p1}m 0 0"))
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0][:4], (.09, 2.01, "下雨\n了,吗？", "CN"))
        self.assertIn(r"{\i1}", lines[0][4])
        self.assertEqual(next(media.parse_subs("WEBVTT\n\n00:01.125 --> 00:03.789\n<i>a &amp; b</i>"))[:3],
                         (1.125, 3.789, "a & b"))

    def test_embedded_and_external(self):
        path = self.film(embedded=True)
        side = path.with_suffix(".简体.ass")
        side.write_text("Dialogue: 0,0:00:01.00,0:00:03.00,字幕,,0,0,0,,门铃\n", "utf8")
        info = media.inspect(path)
        self.assertEqual(len(info["subs"]), 2)
        self.assertEqual(media.read_subs(path, "#2")[0][:3], (.127, 2.191, "外面下雨了"))
        self.assertEqual(media.read_subs(path, str(side))[0][2], "门铃")
        self.assertEqual(list(media.videos([self.root, path, side])), [path])

    def test_flash_and_bounds(self):
        path = self.film()
        info = media.inspect(path)
        for mode in lib.MODES:
            windows = list(samp.visual_windows(path, info, samp.profile(mode, "visual"), lambda: None))
            self.assertEqual(windows[0][0], 0)
            self.assertEqual(windows[-1][1], 4)
            self.assertIn(.52, [v.time for _, _, frames, _ in windows for v in frames])
        self.assertEqual(samp.original_frame(path, info, .519)[0], .48)
        self.assertEqual(samp.original_frame(path, info, .52)[0], .52)
        a, b, data, stats = next(samp.audio_windows(path, "1", {"window": 6}, lambda: None,
                                                     start=.25, stop=2.75))
        self.assertEqual((a, b), (.25, 2.75))
        self.assertGreater(stats["peak"], 0)
        with wave.open(io.BytesIO(data)) as w:
            self.assertEqual(w.getnframes(), 40000)
        with wave.open(io.BytesIO(samp.original_audio(path, "1", .11, 1.82))) as w:
            self.assertEqual(w.getnframes(), 82080)

    def test_silence_and_opposite_phase(self):
        channels = np.zeros((3200, 2), np.float32)
        self.assertEqual(samp._clip(channels, 16000), (None, {"zero": True}))
        channels[:, 0] = 1e-8
        channels[:, 1] = -1e-8
        data, stats = samp._clip(channels, 16000)
        self.assertTrue(stats["single_channel"])
        self.assertGreater(stats["gain"], 1)
        self.assertTrue(any(data[44:]))

    def test_level_changes_keep_source_offsets(self):
        channels = np.zeros((32000, 2), np.float32)
        channels[4800:5600] = .03
        channels[19200:20000] = .05
        self.assertEqual(samp._clip(channels, 16000)[1]["level_rises_relative"], [.3, 1.2])
