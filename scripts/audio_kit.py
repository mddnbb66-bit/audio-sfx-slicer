#!/usr/bin/env python3
"""Inspect, align and export sound effects on a 44.1 kHz PCM timeline."""

import argparse
from contextlib import ExitStack, contextmanager
import itertools
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from urllib.parse import urlsplit
import wave


RATE = 44_100
HOP = 441
WINDOW = 882
FORMATS = {
    "mp3": ["-c:a", "libmp3lame", "-b:a", "192k"],
    "wav": ["-c:a", "pcm_s16le"],
    "ogg": ["-c:a", "libvorbis", "-q:a", "5"],
}
CATEGORIES = {
    "pulses": "01_节奏与音高_多峰片段",
    "short": "02_单音_短促点按",
    "lead": "03_弱起与前奏",
    "tail": "04_爆发与长尾",
    "other": "05_其他特色候选",
}


class KitError(Exception):
    """An actionable command error."""


def run(command, *, timeout=None, cwd=None, binary=False):
    try:
        result = subprocess.run(
            [str(arg) for arg in command], stdin=subprocess.DEVNULL,
            capture_output=True, cwd=cwd, timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise KitError(f"{Path(command[0]).name} exceeded {timeout:g}s") from exc
    except OSError as exc:
        raise KitError(f"Could not launch {command[0]}: {exc}") from exc
    if result.returncode:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        raise KitError(f"{Path(command[0]).name} ({result.returncode}): {stderr[-3500:]}")
    return result.stdout if binary else result.stdout.decode("utf-8", errors="replace")


def binary_path(name):
    override = os.environ.get(f"AUDIO_KIT_{name.upper()}")
    if override:
        candidate = Path(override).expanduser().resolve()
        if candidate.is_file():
            return candidate
        raise KitError(f"AUDIO_KIT_{name.upper()} points to an unavailable file: {candidate}")
    resolved = shutil.which(name)
    if resolved:
        return Path(resolved).resolve()
    raise KitError(f"{name} was not found. Add its bin folder to PATH or set AUDIO_KIT_{name.upper()}.")


def ffmpeg(*args, cwd=None, binary=False):
    return run([binary_path("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args],
               cwd=cwd, binary=binary)


def probe(path):
    return json.loads(run([binary_path("ffprobe"), "-v", "error", "-show_streams",
                           "-show_format", "-of", "json", path]))


def time_value(value):
    """Accept decimal seconds and MM:SS or HH:MM:SS."""
    if isinstance(value, bool):
        raise ValueError("expected a time in seconds")
    parts = str(value).split(":")
    if len(parts) > 3:
        raise ValueError(f"invalid time: {value}")
    seconds = 0.0
    for index, part in enumerate(parts):
        number = float(part)
        if (not math.isfinite(number) or number < 0 or (index > 0 and number >= 60)
                or (index < len(parts) - 1 and not number.is_integer())):
            raise ValueError(f"invalid time: {value}")
        seconds = seconds * 60 + number
    return seconds


def number(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("expected a finite number")
    return result


def source_file(value):
    path = Path(value).expanduser().resolve()
    if not path.is_file():
        raise KitError(f"Input file not found: {path}")
    return path


def new_output(value):
    requested = Path(value).expanduser().absolute()
    path = requested.parent.resolve() / requested.name
    if path.exists() or path.is_symlink():
        raise KitError(f"Output already exists: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


@contextmanager
def staged_file(value):
    path = new_output(value)
    with tempfile.TemporaryDirectory(prefix=".audio-kit-", dir=path.parent) as tmp:
        staged = Path(tmp) / path.name
        yield staged
        if path.exists() or path.is_symlink():
            raise KitError(f"Output already exists: {path}")
        staged.rename(path)


@contextmanager
def staged_directory(value):
    path = new_output(value)
    with tempfile.TemporaryDirectory(prefix=".audio-kit-", dir=path.parent) as tmp:
        staged = Path(tmp) / "result"
        staged.mkdir()
        yield staged
        if path.exists() or path.is_symlink():
            raise KitError(f"Output already exists: {path}")
        staged.rename(path)


def read_json(path):
    return json.loads(source_file(path).read_text(encoding="utf-8-sig"))


def write_text(path, content):
    with staged_file(path) as staged:
        staged.write_text(content, encoding="utf-8")


def json_text(payload):
    return json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def is_pcm(path):
    if path.suffix.lower() != ".wav":
        return False
    try:
        with wave.open(str(path), "rb") as audio:
            return (audio.getframerate(), audio.getnchannels(), audio.getsampwidth(),
                    audio.getcomptype()) == (RATE, 2, 2, "NONE")
    except (wave.Error, EOFError):
        return False


def normalize(source, output):
    ffmpeg("-i", source, "-map", "0:a:0", "-vn", "-c:a", "pcm_s16le", "-ar", RATE,
           "-ac", 2, "-rf64", "never", output)


@contextmanager
def pcm_source(value):
    source = source_file(value)
    if is_pcm(source):
        yield source
        return
    with tempfile.TemporaryDirectory(prefix="audio-kit-pcm-") as tmp:
        output = Path(tmp) / "audio.wav"
        normalize(source, output)
        yield output


def frame_count(path):
    with wave.open(str(path), "rb") as audio:
        count = audio.getnframes()
    if count == 0:
        raise KitError(f"No PCM samples in {path}")
    return count


def bounds(start, end, count):
    first = round(time_value(start) * RATE)
    last = round(time_value(end) * RATE) if end is not None else count
    if first >= last or last > count:
        raise KitError(f"Expected 0 <= start < end <= {count / RATE:.6f}s; got {start} to {end}")
    return first, last


def read_pcm(path, start=0, end=None):
    import numpy as np

    with wave.open(str(path), "rb") as audio:
        audio.setpos(start)
        expected = (end if end is not None else audio.getnframes()) - start
        data = audio.readframes(expected)
    if len(data) != expected * 4:
        raise KitError(f"Truncated PCM WAV: {path}")
    return np.frombuffer(data, dtype="<i2").reshape(-1, 2).astype(np.float32) / 32768


def cmd_normalize(args):
    source = source_file(args.input)
    if Path(args.output).suffix.lower() != ".wav":
        raise KitError("normalize output must have a .wav extension")
    with staged_file(args.output) as staged:
        normalize(source, staged)
        print(f"{frame_count(staged) / RATE:.6f}s, PCM s16le 44100 Hz stereo")
    print(Path(args.output).resolve())


def download_formats(host, video, height):
    web = host in {"b23.tv", "bili2233.cn"} or host == "bilibili.com" or host.endswith(".bilibili.com")
    if web:
        audio_preference = ["bestaudio[format_id=30232]", "bestaudio[format_id=30216]",
                            "bestaudio[format_id!=30280]"]
        if video:
            visual = f"bestvideo[height<={height}][ext=mp4]"
            return [f"{visual}+{audio}" for audio in audio_preference] + [f"best[height<={height}]"]
        return audio_preference + ["best"]
    if video:
        return [f"bestvideo[height<={height}][ext=mp4]+bestaudio[ext=m4a]/"
                f"best[height<={height}][ext=mp4]/best[height<={height}]"]
    return ["bestaudio/best"]


def cmd_fetch(args):
    url = urlsplit(args.url)
    if url.scheme not in {"http", "https"} or not url.hostname:
        raise KitError("fetch requires an http(s) URL")
    if args.attempt_timeout <= 0 or args.max_height < 144:
        raise KitError("Use a positive attempt timeout and a video height of at least 144")
    executable = binary_path("ffmpeg")
    formats = download_formats(url.hostname, args.video, args.max_height)
    errors = []
    with staged_directory(args.output) as output:
        for preference in formats:
            with tempfile.TemporaryDirectory(prefix="download-", dir=output.parent) as tmp:
                work = Path(tmp)
                command = [sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-playlist",
                           "--socket-timeout", "15", "--retries", "3", "--fragment-retries", "3",
                           "--no-progress", "--no-simulate", "--encoding", "utf-8", "--ffmpeg-location", executable,
                           "--print", "after_move:filepath", "-o", work / "source.%(ext)s",
                           "-f", preference]
                if args.video:
                    command.extend(["--merge-output-format", "mp4"])
                try:
                    result = run([*command, "--", args.url], timeout=args.attempt_timeout)
                    lines = result.splitlines()
                    media = Path(lines[-1]).resolve() if lines else work
                    if media.parent != work.resolve() or not media.is_file():
                        raise KitError("Downloader did not return a local media file")
                    normalize(media, output / "audio.wav")
                    frame_count(output / "audio.wav")
                    if args.video or args.keep_source:
                        media.rename(output / media.name)
                except KitError as exc:
                    errors.append(f"{preference}: {exc}")
                    print(f"Download attempt failed ({preference}).", file=sys.stderr)
                    continue
                break
        else:
            raise KitError("All download formats failed:\n" + "\n".join(errors))
    print(Path(args.output).resolve() / "audio.wav")


def rms(signal):
    import numpy as np

    return float(np.sqrt(np.mean(np.square(signal, dtype=np.float64)))) if signal.size else 0.0


def envelope(pcm):
    """Calculate stereo RMS in centered 20 ms windows every 10 ms."""
    import numpy as np

    power = np.mean(np.square(pcm), axis=1)
    prefix = np.concatenate(([0.0], np.cumsum(power, dtype=np.float64)))
    ticks = np.arange(0, len(pcm), HOP)
    left = np.maximum(ticks - WINDOW // 2, 0)
    right = np.minimum(ticks + WINDOW // 2, len(pcm))
    return np.sqrt(np.maximum(0, (prefix[right] - prefix[left]) / (right - left)))


def energy_ranges(values, low, high, min_frames, gap_frames):
    active = []
    first = None
    for index, level in enumerate(values):
        if first is None and level >= high:
            first = index
            while first > 0 and values[first - 1] >= low:
                first -= 1
        elif first is not None and level < low:
            active.append((first, index))
            first = None
    if first is not None:
        active.append((first, len(values)))
    merged = []
    for start, end in active:
        if merged and start - merged[-1][1] < gap_frames:
            merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    return [(start, end) for start, end in merged if end - start >= min_frames]


def split_long(values, start, end, max_frames, low):
    """Only split a long run where a locally deep dip has energy on both sides."""
    from scipy.signal import find_peaks

    pending = [(start, end)]
    result = []
    while pending:
        first, last = pending.pop()
        if last - first <= max_frames:
            result.append((first, last))
            continue
        candidates, _ = find_peaks(-values[first:last], plateau_size=1)
        best = None
        best_depth = 0.0
        for offset in candidates:
            position = first + int(offset)
            if position - first < 18 or last - position < 18:
                continue
            left = max(values[position - 18:position])
            right = max(values[position + 1:position + 19])
            flank = min(left, right)
            depth = 1 - values[position] / max(flank, 1e-8)
            if depth >= 0.66 and values[position] <= max(low * 2, flank * 0.30) and depth > best_depth:
                best, best_depth = position, depth
        if best is None:
            result.append((first, last))
        else:
            pending.extend([(best, last), (first, best)])
    return result


def fingerprint(pcm, values):
    import numpy as np
    from scipy.signal import find_peaks, welch

    duration = len(pcm) / RATE
    # Average channel spectra to keep out-of-phase stereo information.
    freqs, spectra = welch(pcm, RATE, nperseg=min(len(pcm), 8192), nfft=16384, axis=0)
    power = spectra.mean(axis=1)
    magnitude = np.sqrt(power)
    band = np.flatnonzero((freqs >= 80) & (freqs <= 3000))
    strongest = int(band[np.argmax(power[band])])
    dominant = float(freqs[strongest]) if power[strongest] > 1e-15 else 0.0
    centroid = float(np.dot(freqs, magnitude) / magnitude.sum()) if magnitude.any() else 0.0
    zcr = float(np.mean(np.signbit(pcm[1:]) != np.signbit(pcm[:-1]))) if len(pcm) > 1 else 0.0
    highest = float(max(values))
    padded = np.pad(values, 1)
    peaks, _ = find_peaks(padded, height=highest * 0.24, prominence=highest * 0.18, distance=8)
    peak_at = int(np.argmax(values)) * HOP / RATE
    core = np.flatnonzero(values >= highest * 0.40)
    lead = int(core[0]) * HOP / RATE if len(core) else 0.0
    tail = max(0.0, duration - (int(core[-1]) + 1) * HOP / RATE) if len(core) else 0.0
    if duration <= 0.28:
        category = "short"
    elif lead >= 0.14:
        category = "lead"
    elif tail >= 0.19:
        category = "tail"
    elif len(peaks) >= 2:
        category = "pulses"
    else:
        category = "other"
    color = "低频主峰" if dominant < 400 else "中频主峰" if dominant < 750 else "高频主峰"
    tags = [color, f"{len(peaks)} 个能量峰"]
    if zcr >= 0.10:
        tags.append("高过零率")
    if centroid >= 3600:
        tags.append("高频成分丰富")
    elif centroid and centroid < 1800:
        tags.append("频谱偏低")
    metrics = {
        "peak": round(float(np.max(np.abs(pcm))), 6), "rms": round(rms(pcm), 6),
        "dom_hz": round(dominant, 1), "cent_hz": round(centroid, 1), "zcr": round(zcr, 5),
        "peaks": len(peaks), "peak_at": round(peak_at, 3),
        "lead": round(lead, 3), "tail": round(tail, 3),
        "category": CATEGORIES[category], "tags": tags,
    }
    band_edges = np.geomspace(70, 12000, 36)
    spectrum = np.sqrt([power[(freqs >= a) & (freqs < b)].sum()
                        for a, b in itertools.pairwise(band_edges)])
    shape = np.interp(np.linspace(0, len(values) - 1, 32), np.arange(len(values)), values)
    spectrum /= max(1e-12, np.linalg.norm(spectrum))
    shape /= max(1e-12, np.linalg.norm(shape))
    return metrics, spectrum, shape


def report_for(pcm, low, high, min_ms, gap_ms, max_seconds):
    import numpy as np

    values = envelope(pcm)
    ranges = energy_ranges(values, low, high, math.ceil(min_ms / 10), math.ceil(gap_ms / 10))
    segments = []
    clusters = []
    for first, last in ranges:
        for start, end in split_long(values, first, last, round(max_seconds * 100), low):
            left, right = start * HOP, min(end * HOP, len(pcm))
            clip = pcm[left:right]
            metrics, spectrum, shape = fingerprint(clip, values[start:end])
            index = len(segments) + 1
            span = (right - left) / RATE
            context = np.concatenate((pcm[max(0, left - 3 * HOP):left], pcm[right:right + 3 * HOP]))
            clean_db = 20 * math.log10(max(rms(clip), 1e-6) / max(rms(context), 1e-4))
            best_id, best_score = 0, 0.0
            for cluster_id, (length, freq, ref_spectrum, ref_shape) in enumerate(clusters, 1):
                if not 0.78 <= span / length <= 1.28 or abs(metrics["dom_hz"] - freq) > max(30, freq * 0.12):
                    continue
                spectral_score = float(spectrum @ ref_spectrum)
                envelope_score = float(shape @ ref_shape)
                score = 0.65 * spectral_score + 0.35 * envelope_score
                if spectral_score >= 0.91 and envelope_score >= 0.86 and score > best_score:
                    best_id, best_score = cluster_id, score
            if not best_id:
                clusters.append((span, metrics["dom_hz"], spectrum, shape))
                best_id, best_score = len(clusters), 1.0
            segments.append({"id": index, "start": round(left / RATE, 6), "end": round(right / RATE, 6),
                             "duration": round(span, 6), **metrics, "cluster": best_id,
                             "similarity": round(best_score, 4), "edge_contrast_db": round(clean_db, 2)})
    ranked = sorted(segments, key=lambda item: (
        item["peak"] < 0.999, item["edge_contrast_db"], item["rms"]), reverse=True)
    recommended = {}
    for segment in ranked:
        recommended.setdefault(segment["cluster"], segment["id"])
    for segment in segments:
        segment["recommended"] = recommended[segment["cluster"]] == segment["id"]
    return segments


def alignment_signal(pcm):
    import numpy as np
    from scipy.signal import resample_poly

    mono = pcm.mean(axis=1)
    if rms(mono) < 0.2 * rms(pcm):
        mono = pcm[:, int(np.argmax(np.mean(pcm * pcm, axis=0)))]
    return resample_poly(mono, 1, 8)


def reference_matches(pcm, paths, threshold, segments):
    """Locate a known clip within the same source recording by waveform correlation."""
    import numpy as np
    from scipy.signal import fftconvolve

    track = alignment_signal(pcm)
    running = np.r_[0.0, np.cumsum(track, dtype=np.float64)]
    squares = np.r_[0.0, np.cumsum(np.square(track), dtype=np.float64)]
    results = []
    for path in paths:
        with pcm_source(path) as canonical:
            clip = read_pcm(canonical)
        template = alignment_signal(clip)
        item = {"reference": str(path), "label": path.stem, "matched": False}
        size = len(template)
        if len(track) < size or size < 64:
            results.append(item)
            continue
        template -= template.mean()
        norm = np.linalg.norm(template)
        if norm < 1e-4:
            results.append(item)
            continue
        variance = (squares[size:] - squares[:-size]) - np.square(running[size:] - running[:-size]) / size
        correlation = fftconvolve(track, template[::-1], mode="valid")
        scores = correlation / (norm * np.sqrt(np.maximum(variance, 1e-8)))
        position = int(np.argmax(scores))
        score = float(np.clip(scores[position], -1.0, 1.0))
        item["score"] = round(score, 4)
        if score >= threshold:
            first = position * 8
            last = min(first + len(clip), len(pcm))
            clip_values = envelope(pcm[first:last])
            metrics, _, _ = fingerprint(pcm[first:last], clip_values)
            start, end = first / RATE, last / RATE
            segment_ids = [s["id"] for s in segments if min(end, s["end"]) > max(start, s["start"])]
            item.update(matched=True, start=round(start, 6), end=round(end, 6),
                        dom_hz=metrics["dom_hz"], cent_hz=metrics["cent_hz"], segment_ids=segment_ids)
        results.append(item)
    return results


def cmd_analyze(args):
    low = args.low
    high = args.high if args.high is not None else min(1, low * 1.6)
    if not 0 < low < high <= 1 or args.min_ms < 10 or args.gap_ms < 0 or args.max_segment < 0.36:
        raise KitError("Use 0 < low < high <= 1, min-ms >= 10, gap-ms >= 0 and max-segment >= 0.36")
    if not 0 < args.match_threshold <= 1:
        raise KitError("Use a match threshold in (0, 1]")
    source = source_file(args.input)
    with pcm_source(source) as canonical:
        pcm = read_pcm(canonical, end=frame_count(canonical))
    segments = report_for(pcm, low, high, args.min_ms, args.gap_ms, args.max_segment)
    references = reference_matches(pcm, [source_file(path) for path in args.reference],
                                  args.match_threshold, segments)
    payload = {"source": str(source), "sample_rate": RATE, "duration": round(len(pcm) / RATE, 6),
               "hop_ms": 10, "window_ms": 20, "thresholds": {"low": low, "high": high},
               "segments": segments, "reference_matches": references}
    if args.json:
        write_text(args.json, json_text(payload))
    print(f'{payload["duration"]:.3f}s | {len(segments)} segments | low {low:g} high {high:g}')
    print(" ID      Start        End     Dur     Peak      RMS    DomHz   CentHz     ZCR   Cluster  Tags")
    for s in segments:
        keep = "*" if s["recommended"] else " "
        print(f'{s["id"]:3} {s["start"]:10.3f} {s["end"]:10.3f} {s["duration"]:7.3f} '
              f'{s["peak"]:8.4f} {s["rms"]:8.4f} {s["dom_hz"]:8.1f} {s["cent_hz"]:8.1f} '
              f'{s["zcr"]:7.4f}  {s["cluster"]:3}{keep}     {s["category"]} / {", ".join(s["tags"])}')
    for item in references:
        if item["matched"]:
            print(f'{item["start"]:8.3f}–{item["end"]:.3f}s  {item["dom_hz"]:7.1f} Hz '
                  f' score {item["score"]:.3f}  {item["label"]}')
        else:
            print(f'No reliable match ({item.get("score", 0):.3f}): {item["label"]}')


def cmd_zoom(args):
    import numpy as np

    if not 5 <= args.step_ms <= 50 or not 5 <= args.window_ms <= 50 or not 8 <= args.width <= 100:
        raise KitError("Use step/window of 5–50 ms and width of 8–100")
    if args.scale is not None and args.scale <= 0:
        raise KitError("--scale must be positive")
    with pcm_source(args.input) as canonical:
        count = frame_count(canonical)
        first, last = bounds(args.start, args.end, count)
        step = round(args.step_ms * RATE / 1000)
        radius = round(args.window_ms * RATE / 2000)
        base = max(0, first - radius)
        pcm = read_pcm(canonical, base, min(count, last + radius))
    rows = []
    for sample in range(first, last, step):
        block = pcm[max(0, sample - radius - base):sample + radius - base]
        rows.append((sample / RATE, rms(block), float(np.max(np.abs(block)))))
    scale = args.scale or max(max(row[1] for row in rows), 1e-9)
    print(f"Centered {args.window_ms:g} ms RMS window, {args.step_ms:g} ms step, full bar = {scale:.4f} RMS")
    print("   Time(s)      RMS     Peak  RMS bar")
    for index, (timestamp, level, peak) in enumerate(rows):
        valley = 0 < index < len(rows) - 1 and rows[index - 1][1] > level <= rows[index + 1][1]
        bar = "#" * min(args.width, round(level / scale * args.width))
        print(f'{timestamp:10.4f}  {level:7.4f}  {peak:7.4f}  {bar:<{args.width}} {"v" if valley else ""}')


def cmd_transcribe(args):
    from scipy.signal import resample_poly

    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise KitError(f"faster-whisper is required for transcribe: {exc}") from exc
    source = source_file(args.input)
    model = WhisperModel(args.model, device="cpu", compute_type="int8", local_files_only=args.offline)
    result = []
    with pcm_source(source) as canonical:
        mono = read_pcm(canonical, end=frame_count(canonical)).mean(axis=1)
    model_rate = model.feature_extractor.sampling_rate
    divisor = math.gcd(RATE, model_rate)
    samples = resample_poly(mono, model_rate // divisor, RATE // divisor)
    segments, info = model.transcribe(samples, language=args.language, word_timestamps=True,
                                      vad_filter=not args.no_vad, condition_on_previous_text=False)
    for segment in segments:
        words = [
            {"start": word.start, "end": word.end, "text": word.word, "probability": word.probability}
            for word in (segment.words or ()) if word.start is not None and word.end is not None
        ]
        result.append({"start": segment.start, "end": segment.end, "text": segment.text, "words": words})
    payload = {"source": str(source), "model": args.model, "language": info.language,
               "language_probability": info.language_probability, "segments": result}
    lines = [f"Language: {info.language} | model: {args.model}"]
    for segment in result:
        lines.append(f'{segment["start"]:.3f}–{segment["end"]:.3f}  {segment["text"].strip()}')
        lines.extend(f'  {word["start"]:.3f}–{word["end"]:.3f}  {word["text"].strip()} '
                     f'({word["probability"]:.2f})' for word in segment["words"])
    if not result:
        lines.append("No speech timestamps found.")
    transcript = "\n".join(lines) + "\n"
    if args.json:
        write_text(args.json, json_text(payload))
    if args.text:
        write_text(args.text, transcript)
    print(transcript, end="")


def cmd_contact_sheet(args):
    if not 1 <= args.cols <= 12 or not 1 <= args.rows <= 12 or not 96 <= args.width <= 1000:
        raise KitError("Use 1–12 rows/columns and a tile width of 96–1000 pixels")
    if args.interval < 0.001 or (args.end is not None and args.end <= args.start):
        raise KitError("Use a positive interval and end after start")
    if Path(args.output).suffix.lower() not in {".png", ".jpg", ".jpeg"}:
        raise KitError("Use .png or .jpg for the contact sheet")
    source = source_file(args.input)
    streams = probe(source)["streams"]
    video = next((s for s in streams if s["codec_type"] == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    if video is None:
        raise KitError("No video stream found")
    origin = next((s for s in streams if s["codec_type"] == "audio"), video)
    base = float(origin.get("start_time", 0.0))
    single = args.cols * args.rows
    trim = f",trim=end={args.end:.6f}" if args.end is not None else ""
    if args.at:
        times = sorted(set(args.at))
        if len(times) > single or any(t < args.start or (args.end is not None and t >= args.end) for t in times):
            raise KitError("--at times must fit in the grid and fall in [start, end)")
        schedule = "+".join(f"gte(t,{t:.6f})*if(isnan(prev_selected_t),1,lt(prev_selected_t,{t:.6f}))"
                            for t in times)
    else:
        offset = f"(t-{args.start:.6f})/{args.interval:.6f}"
        previous = f"(prev_selected_t-{args.start:.6f})/{args.interval:.6f}"
        schedule = f"gte(t,{args.start:.6f})*if(isnan(prev_selected_t),1,gt(floor({offset}),floor({previous})))"
    fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    font = ":fontfile=arial.ttf" if os.name == "nt" and (fonts / "arial.ttf").is_file() else ""
    stamp = (r"drawtext=text='%{pts\:hms}':x=8:y=h-th-8:fontsize=16:fontcolor=white:"
             "box=1:boxcolor=black@0.75:boxborderw=4" + font)
    filters = (f"setpts=PTS-({base:.6f})/TB{trim},select='{schedule}',"
               f"scale={args.width}:-2,setsar=1,{stamp},tile={args.cols}x{args.rows}:padding=4:margin=4")
    with staged_file(args.output) as staged:
        ffmpeg("-copyts", "-i", source, "-map", f'0:{video["index"]}', "-an", "-vf", filters,
               "-frames:v", 1, "-update", 1, staged, cwd=fonts if font else None)
        if not staged.is_file() or staged.stat().st_size == 0:
            raise KitError("No frames were generated for the requested times")
    print(Path(args.output).resolve())


def safe_name(value):
    if not isinstance(value, str):
        raise KitError("Clip names and categories must be strings")
    reserved = re.match(r"(?i)^(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(?:\.|$)", value)
    if (not value or value != value.strip(" .") or reserved or len(value) > 100
            or re.search(r'[<>:"/\\|?*\x00-\x1f]', value)):
        raise KitError(f"Invalid output name or category: {value!r}")
    return value


def manifest_rows(data, key):
    rows = data.get(key) if isinstance(data, dict) else data
    if not isinstance(rows, list) or not rows or any(not isinstance(row, dict) for row in rows):
        raise KitError(f'Manifest must be a nonempty list or {{"{key}": [...]}}')
    return rows


def fade_filter(length):
    seconds = length / RATE
    if seconds <= 0.28:
        fade_in, fade_out = 0.004, 0.010
    elif seconds >= 1.3:
        fade_in, fade_out = 0.006, 0.018
    else:
        fade_in, fade_out = 0.005, 0.012
    fade_in = max(2, min(round(fade_in * RATE), length // 4))
    fade_out = max(2, min(round(fade_out * RATE), length // 3))
    return f"afade=t=in:ss=0:ns={fade_in},afade=t=out:ss={length - fade_out}:ns={fade_out}"


def trim_filter(start, end):
    return f"atrim=start_sample={start}:end_sample={end},asetpts=PTS-STARTPTS"


def duration_check(length):
    if length < round(0.015 * RATE):
        raise KitError("Each exported span must be at least 15 ms for edge fades and QC")


def quality_check(path, length, output_format):
    import numpy as np

    if not path.is_file() or path.stat().st_size == 0:
        raise KitError(f"QC rejected empty output: {path.name}")
    raw = ffmpeg("-i", path, "-map", "0:a:0", "-f", "f32le", "-acodec", "pcm_f32le", "pipe:1", binary=True)
    decoded = np.frombuffer(raw, dtype="<f4").reshape(-1, 2)
    allowed = 1 if output_format == "wav" else round(0.006 * RATE)
    if abs(len(decoded) - length) > allowed:
        raise KitError(f"QC duration mismatch for {path.name}: expected {length / RATE:.6f}s, "
                       f"decoded {len(decoded) / RATE:.6f}s")
    if not len(decoded) or not np.isfinite(decoded).all():
        raise KitError(f"QC rejected invalid PCM: {path.name}")
    peak = float(np.max(np.abs(decoded)))
    level = rms(decoded)
    if level < 0.0003 or peak < 0.002:
        raise KitError(f"QC rejected silence: {path.name} (peak {peak:.6f}, RMS {level:.6f})")
    if peak >= 0.9995:
        raise KitError(f"QC found clipping or codec overshoot in {path.name} (peak {peak:.5f})")
    edge = []
    for samples in (decoded[:HOP], decoded[::-1][:HOP]):
        near = rms(samples[:44])
        boundary = float(np.max(np.abs(samples[:2])))
        limit = max(0.007, float(np.max(np.abs(samples))) * 0.32)
        if boundary > max(0.008, min(0.04, peak * 0.06)) or near > limit:
            raise KitError(f"QC found an abrupt edge in {path.name} (endpoint {boundary:.5f}, "
                           f"first-millisecond RMS {near:.5f}, RMS limit {limit:.5f})")
        edge.append(max(boundary, near))
    return {"duration": len(decoded) / RATE, "peak": peak, "rms": level,
            "first_edge": edge[0], "last_edge": edge[1], "size": path.stat().st_size}


def encode(inputs, filters, staged, codec, length, gain_db):
    if not -60 <= gain_db <= 24:
        raise KitError("--gain-db must be between -60 and +24 dB")
    input_args = list(itertools.chain.from_iterable(("-i", path) for path in inputs))
    graph = filters + f",volume={gain_db:g}dB[out]"
    ffmpeg(*input_args, "-filter_complex", graph, "-map", "[out]", "-ar", RATE, "-ac", 2,
           *FORMATS[codec], staged)
    return quality_check(staged, length, codec)


def cmd_slice(args):
    index_lines = ["音效目录索引", "时长以导出文件解码后的样本数计算。", ""]
    rows = manifest_rows(read_json(args.manifest), "clips")
    with pcm_source(args.input) as canonical:
        count = frame_count(canonical)
        plans = {}
        names = set()
        for index, row in enumerate(rows, 1):
            category = safe_name(row.get("category", "01_音效"))
            name = safe_name(row.get("name", f"{index:02d}")) + f".{args.format}"
            key = unicodedata.normalize("NFC", f"{category}/{name}").casefold()
            if key in names:
                raise KitError(f"Duplicate output path: {category}/{name}")
            names.add(key)
            first, last = bounds(row["start"], row["end"], count)
            duration_check(last - first)
            plans.setdefault(category, []).append((name, first, last, row.get("note", "")))
        with staged_directory(args.output) as output:
            for category, clips in plans.items():
                (output / category).mkdir(exist_ok=True)
                index_lines.append(f"[{category}]")
                for name, first, last, note in clips:
                    length = last - first
                    filters = f"[0:a]{trim_filter(first, last)},{fade_filter(length)}"
                    stats = encode([canonical], filters, output / category / name, args.format, length, args.gain_db)
                    index_lines.append(f'  {name}  {stats["duration"]:.3f}s  {stats["size"]:,} B  '
                                       f'{first / RATE:.3f}–{last / RATE:.3f}s  '
                                       f'Peak {stats["peak"]:.4f} RMS {stats["rms"]:.4f} '
                                       f'Edge {stats["first_edge"]:.4f}/{stats["last_edge"]:.4f}  '
                                       f'{" ".join(str(note).split())}')
                index_lines.append("")
            (output / "目录索引.txt").write_text("\n".join(index_lines), encoding="utf-8")
    print(f"{len(rows)} clips passed QC | {Path(args.output).resolve() / '目录索引.txt'}")


def cmd_splice(args):
    manifest = source_file(args.manifest)
    rows = manifest_rows(read_json(manifest), "segments")
    codec = Path(args.output).suffix.lower().lstrip(".")
    if codec not in FORMATS:
        raise KitError("Use .mp3, .wav or .ogg for splice output")
    if not 0 <= args.pad_ms <= 100 or not 0 < args.crossfade_ms <= 100 or not 0 <= args.highpass < RATE / 2:
        raise KitError("Use pad 0–100 ms, crossfade > 0 and <= 100 ms, highpass below Nyquist")
    pad = round(args.pad_ms * RATE / 1000)
    requested_fade = max(1, round(args.crossfade_ms * RATE / 1000))
    inputs = {}
    spans = []
    filters = []
    with ExitStack() as stack:
        for row in rows:
            original = (manifest.parent / row["source"]) if "source" in row else args.input
            source = source_file(original)
            if source not in inputs:
                canonical = stack.enter_context(pcm_source(source))
                inputs[source] = (len(inputs), canonical, frame_count(canonical))
            input_id, _, count = inputs[source]
            first, last = bounds(row["start"], row["end"], count)
            first, last = max(0, first - pad), min(count, last + pad)
            duration_check(last - first)
            filters.append(f"[{input_id}:a]{trim_filter(first, last)}[p{len(spans)}]")
            spans.append(last - first)
        total = spans[0]
        current = "p0"
        for part in range(1, len(spans)):
            overlap = min(requested_fade, spans[part - 1] // 3, spans[part] // 3)
            filters.append(f"[{current}][p{part}]acrossfade=ns={overlap}:c1=tri:c2=tri[j{part}]")
            current = f"j{part}"
            total += spans[part] - overlap
        processing = []
        if args.highpass:
            processing.append(f"highpass=f={args.highpass:g}")
        if args.loudnorm:
            processing.extend(("loudnorm=I=-18:TP=-2:LRA=7", f"aresample={RATE}",
                               f"apad=whole_len={total}", f"atrim=end_sample={total}"))
        processing.append(fade_filter(total))
        filters.append(f"[{current}]" + ",".join(processing))
        with staged_file(args.output) as staged:
            stats = encode([item[1] for item in inputs.values()], ";".join(filters), staged, codec, total, args.gain_db)
    print(f'{len(spans)} spans | {stats["duration"]:.3f}s | QC passed | {Path(args.output).resolve()}')


def gradient_candidates(pcm, first, last, transcript, depth):
    from scipy.signal import find_peaks

    values = envelope(pcm)
    if transcript:
        candidates = []
        segments = manifest_rows(read_json(transcript), "segments")
        words = [word for segment in segments for word in (segment.get("words") or [segment])]
        for index, word in enumerate(words):
            endpoint = round(time_value(word["end"]) * RATE)
            if not first < endpoint < last:
                continue
            following = round(time_value(words[index + 1]["start"]) * RATE) if index + 1 < len(words) else last
            limit = min(endpoint + 3 * HOP, following, last - 1)
            ticks = range((endpoint + HOP - 1) // HOP, limit // HOP + 1)
            center = endpoint // HOP
            choices = [(endpoint, values[center]), *((tick * HOP, values[tick]) for tick in ticks)]
            chosen, quiet = min(choices, key=lambda item: item[1])
            local_peak = max(values[max(0, center - 10):center + 11])
            contrast = 1 - quiet / max(local_peak, 1e-8)
            candidates.append((chosen, contrast))
        return candidates
    dips, _ = find_peaks(-values, plateau_size=1)
    candidates = []
    for dip in dips:
        left = max(values[max(0, dip - 12):dip])
        right = max(values[dip + 1:dip + 13])
        contrast = 1 - values[dip] / max(1e-8, min(left, right))
        if contrast >= depth and first < dip * HOP < last:
            candidates.append((int(dip) * HOP, float(contrast)))
    return candidates


def cmd_gradient(args):
    if not 1 <= args.count <= 100 or args.min_step_ms <= 0 or not 0 < args.depth <= 1:
        raise KitError("Use 1–100 levels, a positive minimum step and valley depth in (0, 1]")
    with pcm_source(args.input) as canonical:
        first, last = bounds(args.start, args.end, frame_count(canonical))
        spacing = max(1, round(args.min_step_ms * RATE / 1000))
        if args.ends:
            ends = [round(t * RATE) for t in args.ends]
            if len(ends) != args.count or ends[-1] != last:
                raise KitError("Supply --count endpoints, ending at --end or at the source end")
        else:
            signal = read_pcm(canonical) if args.count > 1 else None
            candidates = gradient_candidates(signal, first, last, args.transcript, args.depth) if signal is not None else []
            spaced = []
            for candidate, score in sorted(candidates, key=lambda item: (-item[1], item[0])):
                if first + spacing <= candidate <= last - spacing and all(abs(candidate - point) >= spacing for point in spaced):
                    spaced.append(candidate)
            spaced.sort()
            if len(spaced) < args.count - 1:
                raise KitError(f"Only {len(spaced) + 1} endpoints meet the criteria; use verified --ends or fewer levels")
            ends = []
            cursor = 0
            for level in range(1, args.count):
                target = first + (last - first) * level / args.count
                stop = len(spaced) - (args.count - level - 1)
                index = min(range(cursor, stop), key=lambda i: abs(spaced[i] - target))
                ends.append(spaced[index])
                cursor = index + 1
            ends.append(last)
        if any(b - a < spacing for a, b in itertools.pairwise([first, *ends])):
            raise KitError("Endpoints must increase by at least --min-step-ms, including the first level")
    method = "explicit" if args.ends else "transcript" if args.transcript else "energy-valleys"
    rows = [{"name": f"{i:02d}_{args.name}", "category": args.category,
             "start": round(first / RATE, 6), "end": round(end / RATE, 6),
             "note": f"第 {i:02d} 档 / {args.count:02d} 档，累计 {((end - first) / RATE):.3f}s"}
            for i, end in enumerate(ends, 1)]
    write_text(args.manifest, json_text({"method": method, "clips": rows}))
    print(f"{len(ends)} levels ({method}) | {Path(args.manifest).resolve()}")


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)

    command = commands.add_parser("normalize", help="Extract PCM s16le, 44.1 kHz, stereo WAV")
    command.add_argument("input")
    command.add_argument("output")
    command.set_defaults(handler=cmd_normalize)

    command = commands.add_parser("fetch", help="Download with yt_dlp and extract audio.wav")
    command.add_argument("url")
    command.add_argument("output", help="new output directory")
    command.add_argument("--video", action="store_true", help="save caption/visual source video too")
    command.add_argument("--keep-source", action="store_true", help="keep original downloaded audio")
    command.add_argument("--max-height", type=int, default=480, help="video height limit (default: 480)")
    command.add_argument("--attempt-timeout", type=number, default=180, help="seconds per format (default: 180)")
    command.set_defaults(handler=cmd_fetch)

    command = commands.add_parser("analyze", help="Find energy ranges, fingerprints and duplicate candidates")
    command.add_argument("input")
    command.add_argument("--low", type=number, default=0.025, help="hysteresis low threshold (default: .025)")
    command.add_argument("--high", type=number, help="attack threshold (default: 1.6 x low)")
    command.add_argument("--min-ms", type=int, default=80)
    command.add_argument("--gap-ms", type=int, default=40)
    command.add_argument("--max-segment", type=number, default=1.3, help="try splitting runs longer than this")
    command.add_argument("--json", metavar="REPORT")
    command.add_argument("--reference", action="append", default=[], help="known clip from the same recording; repeatable")
    command.add_argument("--match-threshold", type=number, default=0.8)
    command.set_defaults(handler=cmd_analyze)

    command = commands.add_parser("zoom", help="Print a time-labeled ASCII RMS waveform")
    command.add_argument("input")
    command.add_argument("--start", required=True, type=time_value)
    command.add_argument("--end", required=True, type=time_value)
    command.add_argument("--step-ms", type=number, default=10)
    command.add_argument("--window-ms", type=number, default=10)
    command.add_argument("--width", type=int, default=40)
    command.add_argument("--scale", type=number, help="fixed full-bar RMS for comparing windows")
    command.set_defaults(handler=cmd_zoom)

    command = commands.add_parser("transcribe", help="Offline-capable faster-whisper word timestamps")
    command.add_argument("input")
    command.add_argument("--model", default="small", help="model identifier or local CTranslate2 model directory")
    command.add_argument("--language", help="e.g. zh, en, or omit for auto detection")
    command.add_argument("--offline", action="store_true", help="require a local/cached model")
    command.add_argument("--no-vad", action="store_true", help="retain short/musical phrases missed by VAD")
    command.add_argument("--json", metavar="TRANSCRIPT_JSON")
    command.add_argument("--text", metavar="TRANSCRIPT_TXT")
    command.set_defaults(handler=cmd_transcribe)

    command = commands.add_parser("contact-sheet", help="Tile timestamped frames from a video")
    command.add_argument("input")
    command.add_argument("output")
    command.add_argument("--start", type=time_value, default=0.0)
    command.add_argument("--end", type=time_value)
    command.add_argument("--interval", type=number, default=1.0)
    command.add_argument("--at", type=time_value, action="append", help="explicit sample time; repeatable")
    command.add_argument("--cols", type=int, default=4)
    command.add_argument("--rows", type=int, default=4)
    command.add_argument("--width", type=int, default=320, help="tile width in pixels")
    command.set_defaults(handler=cmd_contact_sheet)

    command = commands.add_parser("slice", help="Batch export a clip manifest with fades and QC")
    command.add_argument("input")
    command.add_argument("manifest")
    command.add_argument("output", help="new output directory")
    command.add_argument("--format", choices=FORMATS, default="mp3")
    command.add_argument("--gain-db", type=number, default=0.0)
    command.set_defaults(handler=cmd_slice)

    command = commands.add_parser("splice", help="Join manifest spans using triangular crossfades")
    command.add_argument("input", help="default source for segments without a source field")
    command.add_argument("manifest")
    command.add_argument("output", help=".mp3, .wav or .ogg")
    command.add_argument("--pad-ms", type=number, default=20)
    command.add_argument("--crossfade-ms", type=number, default=25)
    command.add_argument("--highpass", type=number, default=0, help="e.g. 80 Hz for dialogue")
    command.add_argument("--loudnorm", action="store_true")
    command.add_argument("--gain-db", type=number, default=0.0)
    command.set_defaults(handler=cmd_splice)

    command = commands.add_parser("gradient", help="Build a cumulative slice manifest from reviewed ends or candidates")
    command.add_argument("input")
    command.add_argument("manifest", help="new JSON manifest for slice")
    command.add_argument("--start", type=time_value, default=0.0)
    command.add_argument("--end", type=time_value, help="end of full version (default: source end)")
    command.add_argument("--count", type=int, default=10)
    command.add_argument("--name", default="递进")
    command.add_argument("--category", default="01_递进梯度")
    command.add_argument("--min-step-ms", type=number, default=80)
    command.add_argument("--depth", type=number, default=0.45, help="minimum envelope valley depth")
    mode = command.add_mutually_exclusive_group()
    mode.add_argument("--ends", type=time_value, nargs="+", help="reviewed endpoints, including the full end")
    mode.add_argument("--transcript", help="transcribe JSON with word-end candidates")
    command.set_defaults(handler=cmd_gradient)
    return cli


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
        sys.stderr.reconfigure(errors="backslashreplace")
    args = parser().parse_args()
    try:
        args.handler(args)
    except (KitError, ImportError, KeyError, OSError, OverflowError, TypeError, ValueError, wave.Error) as exc:
        print(f"audio_kit: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
