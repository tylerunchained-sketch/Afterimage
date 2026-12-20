"""Streaming evidence on the playback clock. No other layer enters the sound pass."""
from __future__ import annotations

import io
import math
import wave
from itertools import pairwise
from dataclasses import dataclass

import av
import numpy as np

from .library import seconds

PROFILES = {
    "standard": {"visual": (7.2, 6, 704), "audio": 6.5},
    "deep": {"visual": (4.6, 8, 960), "audio": 4.2},
}


def profile(mode, layer, review=False):
    if layer == "visual":
        span, frames, width = PROFILES[mode][layer]
        if review:
            return {"window": span * .48, "frames": frames + 1, "width": 1920, "per_shot": True}
        return {"window": span, "frames": frames, "width": width}
    return {"window": PROFILES[mode]["audio"] * (.55 if review else 1.)}


def _seek(movie, start):
    base = (movie.start_time or 0) / 1e6
    if start > 1:
        movie.seek(int((base + start - .8) * 1e6), backward=True)
    return base


@dataclass
class Sample:
    time: float
    frame: av.VideoFrame
    delta: float
    cut: bool = False
    original: av.VideoFrame | None = None
    sar: float = 1.


def _hdr(frame):
    # BT.2020 primaries with PQ or HLG transfer. Do not infer HDR from bit depth.
    return frame.color_primaries == 9 and frame.color_trc in (16, 18)


def _srgb(frame, cache):
    # A graph belongs to the current decoder pass. Reuse its colour transform between samples.
    key = (frame.width, frame.height, frame.format.name, frame.color_trc, frame.colorspace, frame.color_range)
    if key not in cache:
        graph = av.filter.Graph()
        graph.threads = 2
        source = graph.add_buffer(template=frame)
        convert = graph.add("scale", "out_transfer=iec61966-2-1:out_primaries=bt709")
        graph.link_nodes(source, convert, graph.add("format", "rgb24"), graph.add("buffersink"))
        graph.configure()
        cache[key] = graph
    graph = cache[key]
    graph.push(frame)
    return graph.pull()


def jpeg(frame, width=None, *, sar=1., display=None):
    # Correct non-square pixels when creating a JPEG, including on-demand full-resolution stills.
    w = min(width or frame.width, frame.width)
    if not math.isfinite(sar) or sar <= 0:
        sar = 1.
    h = max(2, round(w * frame.height / frame.width / sar))
    # A corrupt aspect ratio must never ask the decoder to allocate an enormous buffer.
    if h > (limit := max(w, frame.height)):
        w, h = max(2, round(w * limit / h)), limit
    if display is not None and _hdr(frame):
        frame = _srgb(frame.reformat(width=w, height=h), display)
    out = io.BytesIO()
    frame.reformat(width=w, height=h, format="rgb24").to_image().save(out, "JPEG", quality=90 if width else 97)
    return out.getvalue()


def choose(samples, count):
    cuts = [i for i, s in enumerate(samples) if i and s.cut]
    edges = [0, *cuts, len(samples)]
    chosen = {(a + b - 1) // 2 for a, b in pairwise(edges)}
    while len(chosen) < min(count, len(samples)):
        def score(i):
            distance = min(abs(samples[i].time - samples[j].time) for j in chosen)
            return distance * (1 + min(20, samples[i].delta) / 18)
        chosen.add(max((i for i in range(len(samples)) if i not in chosen), key=score))
    return [samples[i] for i in sorted(chosen)], [samples[i].time for i in cuts]


def detailed_still(chosen, cuts):
    """Retain one sharper view when several near-still samples precede a cut."""
    if not cuts or chosen[0].original is None:
        return False
    still = [s for s in chosen if s.time < cuts[0]]
    return len(still) >= 3 and all(s.delta < 1 for s in still[1:])


def local_changes(chosen, cuts):
    """Times of local contrast changes, never claims about the subject or what it did."""
    hits = []
    previous = None
    for sample in chosen:
        small = sample.frame.reformat(width=80, height=46, format="gray").to_ndarray().astype(np.int16)
        if previous is not None and not any(previous[0] < t <= sample.time for t in cuts):
            diff = np.abs(small - previous[1])
            # An 8 x 4 grid distinguishes local activity from broad camera movement.
            peak = diff[1:-1].reshape(4, 11, 8, 10).mean(axis=(1, 3)).max()
            if peak >= max(32., 4 * diff.mean()):
                hits.append(sample.time)
        previous = sample.time, small
    return hits


def _track_ended(movie, stream, base, end, stop, check):
    """A shorter track is not a broken file. Require evidence beyond decoder EOF."""
    if end is None or stop - end <= .05 or (movie.duration and stop > movie.duration / 1e6 + .05):
        return False
    if stream.duration is not None:
        expected = float(((stream.start_time or 0) + stream.duration) * stream.time_base) - base
        return abs(expected - end) <= .05
    if tag := stream.metadata.get("DURATION"):
        try:
            return abs(seconds(tag) - base - end) <= .05
        except ValueError:
            pass
    # Untagged tracks: verify the final packet and that another stream really continues.
    # Seeking is safe here only after the decoder has drained.
    movie.seek(int((base + max(0., end - 1)) * 1e6), backward=True)
    last, other = -math.inf, -math.inf
    for packet in movie.demux():
        check()
        if packet.pts is None or packet.stream.type not in ("video", "audio"):
            continue
        at = float((packet.pts + (packet.duration or 0)) * packet.time_base) - base
        if packet.stream.index == stream.index:
            last = max(last, at)
        else:
            other = max(other, at)
    return abs(last - end) <= .05 and other >= stop - .05


def visual_windows(path, info, cfg, check, boundaries=(), *, start=0., stop=None):
    """Inspect every frame at low resolution. Bound retained candidates by motion and window length."""
    width, count, span = cfg["width"], cfg["frames"], cfg["window"]
    stop = info["duration"] if stop is None else min(info["duration"], stop)
    stride = min(.18, span / count / 5)
    with av.open(path) as movie:
        stream = movie.streams[info["video"]]
        display = cfg.get("display", False)
        sar = float(stream.sample_aspect_ratio or 1) if display else 1.
        stream.codec_context.thread_type = "AUTO"
        stream.codec_context.thread_count = 6
        base = _seek(movie, start)
        previous = None
        buf, cuts, motion = [], 0, 0.
        last = -1.
        decoded_end = None
        for frame in movie.decode(stream):
            if frame.pts is None:
                continue
            t = round(frame.time - base, 6)
            if t >= stop:
                decoded_end = None
                break
            if t <= last:
                continue
            decoded_end = round(t + float(frame.duration * frame.time_base), 6) if frame.duration else None
            if t < start:
                continue
            check()
            last = t
            thumb = frame.reformat(width=80, height=46, format="gray").to_ndarray().astype(np.int16)
            if previous is None:
                delta = 0.
            else:
                diff = np.abs(thumb - previous)
                # Local changes help retain a blink, a short gesture or a line of screen text.
                delta = float(diff.mean() + .12 * diff.reshape(2, 23, 4, 20).mean(axis=(1, 3)).max())
            previous = thumb
            cut = delta >= 28
            age = t - start
            active = motion / max(1, len(buf))
            target = span * (.72 if active > 8 else 1 if active > 2.5 else 1.2)
            pause = age >= target * .76 and round(t * 5) in boundaries
            if buf and ((cut and (cfg.get("per_shot") or cuts + 1 >= count or age >= target * .60)) or
                        (not cfg.get("focused") and ((pause or age >= target) and stop - t > .85
                                                      or age >= span * 1.42))):
                # Drop all unused decoded frames before waiting for model inference.
                picked = choose(buf, count)
                buf.clear()
                yield start, t, *picked
                del picked
                buf, cuts, motion, start = [], 0, 0., t
                if cfg.get("focused"):
                    delta = 0.  # Same scoring as a fresh seek to the start of the selected shot.
            if buf and not cut and t - buf[-1].time < stride and delta < 6:
                continue
            if buf:
                cuts += int(cut)
                motion += min(25, delta)
            original = frame if (not buf and cfg.get("detail") and frame.width > width
                                 and frame.width >= frame.height) else None
            if frame.width > width:
                frame = frame.reformat(width=width, height=max(2, round(frame.height * width / frame.width)),
                                       format="yuv420p10le" if display and _hdr(frame) else "yuv420p")
            buf.append(Sample(t, frame, delta, cut, original, sar))
        short = decoded_end is not None and stop - decoded_end > .05
        gap = short and _track_ended(movie, stream, base, decoded_end, stop, check)
        if not buf and not (gap and decoded_end <= start):
            raise ValueError("所选时间内未读到带时间的画面")
        if decoded_end is None and stop - last > max(2., span * .6):
            raise ValueError(f"视频在 {last:.2f}s 提前结束，请检查音画时长")
        if buf:
            picked = choose(buf, count)
            buf.clear()
            yield start, decoded_end if short else stop, *picked
        if gap:
            yield max(start, decoded_end), stop, [], []
        elif short:
            raise ValueError(f"视频在 {decoded_end:.2f}s 提前结束，已保留此前记录，请检查音画时长")


def original_frame(path, info, at):
    """Return the displayed frame at or immediately before 'at', never a future frame."""
    with av.open(path) as movie:
        stream = movie.streams[info["video"]]
        base = _seek(movie, at)
        found = None
        for frame in movie.decode(stream):
            if frame.pts is None:
                continue
            t = round(frame.time - base, 6)
            if t > at:
                break
            found = t, frame
        else:
            if found and found[1].duration:
                end = found[0] + float(found[1].duration * found[1].time_base)
                if _track_ended(movie, stream, base, end, at, lambda: None):
                    raise ValueError("视频轨已结束，此处无画面样本")
        if found is None:
            raise ValueError("此时还没有可见画面")
        return found[0], jpeg(found[1], sar=float(stream.sample_aspect_ratio or 1), display={})


def original_sequence(path, info, start, end, count, width):
    """Decode a half-open time range. Only selected source frames are encoded."""
    if count is not None and count < 2:
        raise ValueError("连看至少需要两张图，单张请用高清帧")
    with av.open(path) as movie:
        stream = movie.streams[info["video"]]
        display = {}
        sar = float(stream.sample_aspect_ratio or 1)

        def decode(pos):
            base = _seek(movie, pos)
            for frame in movie.decode(stream):
                if frame.pts is None:
                    raise ValueError("原片有缺少时间的画面，无法按时间逐帧核对")
                t = round(frame.time - base, 6)
                if t >= end:
                    break
                if t >= start:
                    yield t, frame

        def selected():
            source = decode(start)
            if count is None:
                yield from source
                return
            last = pending = None
            for i in range(count):
                # Keep the first in-range frame, then the frame showing at each target.
                # Reserve the following frame instead of using the final one twice.
                target = start + (end - start) * (i / (count - 1))
                if last is not None and target - last > 8:
                    # Do not decode a whole feature for a handful of widely spaced pictures.
                    source = decode(target)
                    pending = None
                pick, pending = pending, None
                if pick is None or pick[0] < target:
                    for t, frame in source:
                        if last is not None and t <= last:
                            continue
                        if pick is not None and t > target:
                            pending = t, frame
                            break
                        pick = t, frame
                        if t >= target:
                            break
                if pick is None:
                    break
                last = pick[0]
                yield pick

        for t, frame in selected():
            yield t, jpeg(frame, width, sar=sar, display=display)


def wav(samples, rate):
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams((1 if samples.ndim == 1 else samples.shape[1], 2, rate, 0, "NONE", ""))
        w.writeframes(np.clip(np.rint(samples * 32768), -32768, 32767).astype("<i2").tobytes())
    return out.getvalue()


def _pcm(path, track, rate, start, stop, check, *, include_tail=False):
    """Yield small planar-decoded blocks and explicit timestamp gaps. Never collect a whole film."""
    if track is None:
        raise ValueError("原片缺少音轨")
    cursor = math.ceil(start * rate - 1e-6)
    limit = math.floor(stop * rate + 1e-6) if stop is not None else None
    with av.open(path) as movie:
        stream = movie.streams[int(track)]
        base = _seek(movie, start)
        converter = av.AudioResampler(format="fltp", rate=rate)
        last_frame = None

        def chunks():
            nonlocal last_frame
            for frame in movie.decode(stream):
                check()
                last_frame = frame
                yield from converter.resample(frame)
            yield from converter.resample(None)

        received = False
        decoded_end = None
        for block in chunks():
            if block.pts is None:
                raise ValueError("声音缺少时间信息")
            pos = round((block.time - base) * rate)
            # Matroska timestamps frequently have only millisecond precision.
            if received and abs(pos - cursor) <= rate * .0025:
                pos = cursor
            decoded_end = (pos + block.samples) / rate
            if pos + block.samples <= cursor:
                continue
            if limit is not None and cursor >= limit:
                return
            if pos > cursor:
                end = pos if limit is None else min(pos, limit)
                yield cursor, end, None
                cursor = end
            begin = max(0, cursor - pos)
            end = block.samples if limit is None else min(block.samples, limit - pos)
            if end > begin:
                yield cursor, pos + end, block.to_ndarray().T[begin:end]
                cursor = pos + end
                received = True
            if limit is not None and cursor >= limit:
                return
        if (include_tail and limit is not None and cursor < limit
                and _track_ended(movie, stream, base, decoded_end, stop, check)):
            # Resampling after a seek can shift the last timestamp by a few samples.
            # Anchor the gap to the last source frame so a retry cannot reclassify that
            # rounding residue as another sound. All decoded samples stay in the clip.
            if received and last_frame is not None and last_frame.pts is not None:
                tick = float(last_frame.time_base)
                ticks = math.ceil(last_frame.samples / last_frame.sample_rate / tick - 1e-9)
                end_time = last_frame.time - base + ticks * tick
                edge = math.ceil(end_time * rate - 1e-6)
                if start < edge / rate and abs(cursor - edge) <= rate * .0025:
                    cursor = edge
            yield cursor, limit, None


def _rises(samples, rate):
    """Relative times of abrupt level increases, not guesses about what caused them."""
    step = rate // 50
    count = len(samples) // step
    if count < 9:
        return []
    blocks = samples[:count * step].reshape(count, step, -1)
    level = np.sqrt(np.mean(blocks * blocks, axis=(1, 2)))
    prior = np.lib.stride_tricks.sliding_window_view(level, 8)[:-1]
    threshold = np.maximum(level.max() * .1, 4 * np.median(prior, axis=1))
    hits = np.flatnonzero(level[8:] > threshold) + 8
    return [int(i) / 50 for j, i in enumerate(hits) if not j or i - hits[j - 1] > 5]


def _clip(samples, rate):
    peak = float(np.max(np.abs(samples)))
    if not peak:
        return None, {"zero": True}
    mono = samples.mean(axis=1)
    gain = 1.
    fallback = float(np.max(np.abs(mono))) < peak * .02
    if fallback:
        mono = samples[:, np.argmax(np.sum(samples ** 2, axis=0))]
    highest = float(np.max(np.abs(mono)))
    if highest < .002:
        gain = .08 / highest
        mono = mono * gain
    return wav(mono, rate), {"peak": peak, "gain": gain, "single_channel": fallback,
                             "level_rises_relative": _rises(samples, rate)}


def audio_windows(path, track, cfg, check, *, start=0., stop=None):
    rate = 16000
    target = max(1.8, float(cfg["window"]))
    unit = rate // 20
    size = round(target * rate)
    margin = min(28, int(target * 6))
    pending = []
    length = 0
    cursor = None

    def drain(final, until=None):
        nonlocal length, cursor, pending
        while length and (final or length >= size + (margin + 2) * unit):
            data = np.concatenate(pending, axis=0)
            end = length
            if length >= size + (margin + 2) * unit:
                lo = size - margin * unit
                blocks = data[lo:lo + unit * 2 * margin].reshape(-1, unit, data.shape[1])
                power = np.sqrt(np.mean(blocks * blocks, axis=(1, 2)))
                cost = power / max(1.e-12, float(power.mean())) + np.abs(np.arange(len(power)) - margin) / 65
                end = lo + int(np.argmin(cost)) * unit + unit // 2
            edge = until if end == length and until is not None else cursor + end
            yield cursor / rate, edge / rate, *_clip(data[:end], rate)
            length -= end
            cursor += end
            pending = [data[end:]] if length else []

    for a, b, data in _pcm(path, track, rate, start, stop, check, include_tail=True):
        if data is None:
            yield from drain(True, a)
            yield a / rate, b / rate, None, {"gap": True}
            cursor = b
            continue
        if not length:
            cursor = a
        pending.append(data)
        length += len(data)
        yield from drain(False)
    if cursor is None:
        raise ValueError("未解码到音频样本")
    yield from drain(True)
    if stop is not None and cursor / rate < stop - .05:
        raise ValueError(f"音轨在 {cursor / rate:.3f}s 提前结束，已保留此前记录，请核对时长")


def original_audio(path, track, start, end):
    """Decode just the requested span for playback. No temporary WAV or audio cache."""
    rate = 48000
    output = []
    audible_track = False
    for a, b, data in _pcm(path, track, rate, start, end, lambda: None):
        if data is None:
            output.append(np.zeros((b - a, 2), np.float32))
        else:
            audible_track = True
            if data.shape[1] == 1:
                data = data.repeat(2, axis=1)
            elif data.shape[1] > 2:
                data = .6 * data[:, :2] + .4 * data[:, 2:].mean(axis=1, keepdims=True)
            output.append(data)
    if not audible_track:
        raise ValueError("这一段没有可读取的声音样本")
    return wav(np.concatenate(output), rate)
