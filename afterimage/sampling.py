"""Variable windows. No subtitle text, scene notes or frames enter the sound pass."""
import io
import wave
from dataclasses import dataclass

import av
import numpy as np

from .media import ffmpeg


@dataclass
class Sample:
    time: float
    frame: object
    delta: float


def jpeg(frame, width):
    ratio = frame.width / frame.height
    w = min(width, frame.width)
    h = max(2, round(w / ratio))
    out = io.BytesIO()
    frame.reformat(width=w, height=h, format="rgb24").to_image().save(out, "JPEG", quality=87)
    return out.getvalue()


def choose(samples, end, count):
    # Each detected shot gets at least one actual frame, including short reactions.
    cuts = [i for i, s in enumerate(samples) if i and s.delta >= 28]
    edges = [0, *cuts, len(samples)]
    chosen = set()
    for a, b in zip(edges, edges[1:]):
        chosen.add((a + b - 1) // 2)
    while len(chosen) < min(count, len(samples)):
        def score(i):
            distance = min(abs(samples[i].time - samples[j].time) for j in chosen)
            return distance * (1 + min(16, samples[i].delta) / 24)
        chosen.add(max((i for i in range(len(samples)) if i not in chosen), key=score))
    return [samples[i] for i in sorted(chosen)], [samples[i].time for i in cuts]


def visual_windows(path, info, cfg, check, boundaries=()):
    width = int(cfg.get("width", 640))
    count = max(1, int(cfg.get("frames", 6)))
    span = float(cfg.get("window", 7.5))
    duration = info["duration"]
    with av.open(path) as movie:
        stream = movie.streams[info["video"]]
        stream.thread_type = "AUTO"
        stream.thread_count = 6
        base = (movie.start_time or 0) / 1e6
        previous, last = None, -1.
        buf = []
        start = 0.
        cuts = 0
        motion = 0.
        for frame in movie.decode(stream):
            if frame.pts is None:
                continue
            t = max(0., round(frame.time - base, 6))
            if t - last < 0.1 or t >= duration:
                continue
            check()
            thumb = frame.reformat(width=72, height=40, format="gray").to_ndarray().astype(np.int16)
            delta = float(np.abs(thumb - previous).mean()) if previous is not None else 0.
            previous, last = thumb, t
            cut = delta >= 28
            age = t - start
            active = motion / max(1, len(buf))
            target = span * (0.74 if active > 8 else 1 if active > 2.5 else 1.22)
            pause = age >= target * .77 and round(t * 5) in boundaries
            if buf and ((cut and (cuts + 1 >= count or age >= target * .61)) or
                        ((pause or age >= target) and duration - t > 1.25) or age > span * 1.45):
                picked, changes = choose(buf, t, count)
                yield start, t, picked, changes
                buf, cuts, motion, start = [], 0, 0., t
            if buf:
                cuts += int(cut)
                motion += min(25, delta)
            buf.append(Sample(t, frame, delta if len(buf) else 0))
        if not buf:
            raise ValueError("视频没有带时间的有效帧")
        if duration - last > max(3, span):
            raise ValueError(f"视频在 {last:.2f}s 提前结束，请检查音画时长")
        picked, changes = choose(buf, duration, count)
        yield start, duration, picked, changes


def audio_windows(path, track, cfg, check):
    # Align delayed streams with playback time. Keep the channels separate until
    # after zero detection so that opposite-phase sound isn't reported as silence.
    rate = 16000
    target = max(2., float(cfg.get("window", 6.5)))
    raw = ffmpeg("-i", path, "-map", f"0:{track}", "-af",
                 "aresample=16000:async=1:first_pts=0", "-ac", "2", "-f", "f32le", "pipe:1", timeout=600)
    stereo = np.frombuffer(raw, dtype="<f4").reshape(-1, 2)
    if not len(stereo):
        raise ValueError("未解码到音频样本")
    unit = rate // 20
    start = 0
    while start < len(stereo):
        check()
        end = len(stereo)
        if (end - start) / rate > target + 1.6:
            lo = start + round((target - 1.4) * rate)
            block = stereo[lo:lo + unit * 56].reshape(-1, unit, 2)
            power = np.sqrt(np.mean(block * block, axis=(1, 2)))
            cost = power / max(1.e-9, float(power.mean())) + np.abs(np.arange(len(power)) - 28) / 65
            end = lo + int(np.argmin(cost)) * unit + unit // 2
        clip = stereo[start:end]
        if not clip.any():
            data = None
        else:
            mono = clip.mean(axis=1)
            if not mono.any():
                mono = clip[:, 0]
            out = io.BytesIO()
            with wave.open(out, "wb") as w:
                w.setparams((1, 2, rate, 0, "NONE", ""))
                w.writeframes(np.clip(np.rint(mono * 32768), -32768, 32767).astype("<i2").tobytes())
            data = out.getvalue()
        yield start / rate, end / rate, data
        start = end
