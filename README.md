# Audio SFX Slicer

A reusable Agent / Codex Skill for precise audio & sound-effect slicing, acoustic-fingerprint categorization, cumulative multi-level gradients, timestamped dialogue splicing, and video contact-sheet verification on a unified 44.1 kHz PCM timeline.

## Features

- **Unified 44.1 kHz Stereo PCM Timeline (`normalize`)**: Decodes lossy sources once to 16-bit PCM WAV so every cut aligns at sample accuracy without MP3 frame drift.
- **Resilient Video / Audio Fetching (`fetch`)**: Uses `python -m yt_dlp` with socket timeouts, retries, and automatic format fallback (including Bilibili CDN stream fallback).
- **Acoustic Fingerprinting & Deduplication (`analyze`)**: Hysteresis RMS segmentation + dominant frequency (`DomHz`), spectral centroid (`CentHz`), zero-crossing rate (`ZCR`), similarity clustering, and `--reference` waveform matching.
- **5–15 ms ASCII Waveform Microscope (`zoom`)**: Pinpoints lead-in swooshes, syllable valleys, and clean trailing fades without needing multimodal audio playback.
- **Offline Word-Level Alignment (`transcribe`)**: Local `faster-whisper` (`int8`) with `word_timestamps=True` and VAD support.
- **Visual Subtitle / Cue Verification (`contact-sheet`)**: Tiles timestamped video frames via FFmpeg so text-only agents can read on-screen captions and visual stages.
- **Cumulative Multi-Level Gradients (`gradient`)**: Builds progressive N-level slice manifests aligned to natural valleys or word endings.
- **Click-Free Batch Export & Auto QC (`slice` / `splice`)**: Re-encodes clean MP3/WAV/OGG with micro-fades (`afade`) or triangular crossfades (`acrossfade`), automatically verifies duration/clipping/edge attenuation, and generates `目录索引.txt`.

## Structure

```text
audio-sfx-slicer/
├── SKILL.md               # Skill instructions & workflow specification
└── scripts/
    └── audio_kit.py       # All-in-one CLI toolkit (9 subcommands)
```

## Quick Install (Codex / Agents)

Clone into your skills directory:

```bash
git clone https://github.com/mddnbb66-bit/audio-sfx-slicer.git ~/.codex/skills/audio-sfx-slicer
```

Windows PowerShell:

```powershell
git clone https://github.com/mddnbb66-bit/audio-sfx-slicer.git "$env:USERPROFILE\.codex\skills\audio-sfx-slicer"
```

## Requirements

- Python 3.10+ with `numpy`, `scipy`
- Optional (for specific subcommands): `yt_dlp`, `faster_whisper`, `edge_tts`, `av` (PyAV)
- `ffmpeg` & `ffprobe` on `PATH` (or set `AUDIO_KIT_FFMPEG` / `AUDIO_KIT_FFPROBE`)

## Quick Usage

Invoke inside Codex with `$audio-sfx-slicer`, or run the CLI directly:

```bash
python scripts/audio_kit.py --help
python scripts/audio_kit.py fetch "<URL>" work/src --video --max-height 480
python scripts/audio_kit.py analyze work/src/audio.wav --json work/analysis.json
python scripts/audio_kit.py zoom work/src/audio.wav --start 4.10 --end 4.85 --step-ms 10
python scripts/audio_kit.py slice work/src/audio.wav cuts.json export/sfx_pack
```

See [SKILL.md](./SKILL.md) for the complete workflow and manifest schemas.
