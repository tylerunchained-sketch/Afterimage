from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from afterimage import library as lib, media


class FilmCase(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "资料库"
        self.db = lib.connect(self.home)
        self.addCleanup(self.db.close)

    def film(self, name="海岸 S01E02.mkv", audio=True, embedded=False, seconds=4):
        path = self.root / name
        # A one-frame white flash followed by a scene change, on a 25 fps clock.
        args = ["-f", "lavfi", "-i", f"color=black:s=320x180:r=25:d={seconds}"]
        if audio:
            args += ["-f", "lavfi", "-i", f"sine=frequency=430:sample_rate=48000:duration={seconds}"]
        if embedded:
            side = self.root / "内嵌.srt"
            side.write_text("1\n00:00:00,127 --> 00:00:02,191\n外面下雨了\n", "utf8")
            args += ["-i", str(side), "-c:s", "srt"]
        media.ffmpeg(*args, "-vf", r"drawbox=w=iw:h=ih:color=white:t=fill:enable='eq(n,13)+gte(n,53)'",
                     "-c:v", "ffv1", "-c:a", "pcm_s16le", path)
        return path

    def add(self, path, ep=1, title="海岸", subs=lib.SKIP, mode="standard"):
        return lib.enqueue(self.db, path, title, ep, media.inspect(path), subs=subs, mode=mode)
