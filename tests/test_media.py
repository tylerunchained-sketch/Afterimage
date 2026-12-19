import io
import wave
import numpy as np

from afterimage import library as lib, media
from afterimage import sampling as samp
from .support import FilmCase


class MediaTests(FilmCase):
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
