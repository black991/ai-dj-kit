"""Phase 4 SQLite Music Library & Real Local Audio Analyzer (BPM, Key, Camelot, Energy).

Strict rules (ROADMAP.md & ACCEPTANCE.md):
  - Persists every track's BPM, Key, Camelot code, and Energy (LUFS/RMS) into SQLite.
  - Records the exact source of each metric ('local_librosa', 'local_pyloudnorm', 'file_metadata').
  - If analysis fails on a track, leaves fields NULL — NEVER fabricates BPM or Key.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import librosa
import numpy as np
import pyloudnorm as pyln

from config import DB_PATH, LIBRARY_DIR as LIB_DIR
ORIGINAL_TRACKS: list[tuple[Path, str, str, str, int]] = []

# Krumhansl-Schmuckler tonal profiles (C..B)
_MAJOR_PROFILE = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
_MINOR_PROFILE = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])
_PITCH_NAMES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]

_CAMELOT = {
    "C major": "8B", "G major": "9B", "D major": "10B", "A major": "11B",
    "E major": "12B", "B major": "1B", "F# major": "2B", "C# major": "3B",
    "Ab major": "4B", "Eb major": "5B", "Bb major": "6B", "F major": "7B",
    "A minor": "8A", "E minor": "9A", "B minor": "10A", "F# minor": "11A",
    "C# minor": "12A", "Ab minor": "1A", "Eb minor": "2A", "Bb minor": "3A",
    "F minor": "4A", "C minor": "5A", "G minor": "6A", "D minor": "7A",
}

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS tracks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_path TEXT UNIQUE NOT NULL,
    file_name TEXT NOT NULL,
    artist TEXT,
    title TEXT,
    license TEXT,
    is_original INTEGER NOT NULL DEFAULT 0,
    duration_sec REAL,
    sample_rate INTEGER,
    channels INTEGER,
    bpm REAL,
    bpm_source TEXT,
    musical_key TEXT,
    camelot TEXT,
    key_source TEXT,
    energy_lufs REAL,
    rms_db REAL,
    peak_dbfs REAL,
    energy_score REAL,
    energy_source TEXT,
    intro_clean_sec REAL,
    outro_start_sec REAL,
    first_beat_sec REAL,
    analysis_error TEXT,
    analyzed_at TEXT NOT NULL
);
"""


def _ensure_columns(conn: sqlite3.Connection) -> None:
    cols = {r[1] for r in conn.execute("PRAGMA table_info(tracks)").fetchall()}
    for col, ctype in [
        ("intro_clean_sec", "REAL"),
        ("outro_start_sec", "REAL"),
        ("first_beat_sec", "REAL"),
    ]:
        if col not in cols:
            conn.execute(f"ALTER TABLE tracks ADD COLUMN {col} {ctype}")


def _band_rms(y: np.ndarray, sr: int, lo_hz: float, hi_hz: float) -> float:
    if len(y) == 0:
        return 0.0
    spec = np.fft.rfft(y)
    freqs = np.fft.rfftfreq(len(y), 1.0 / sr)
    mask = (freqs >= lo_hz) & (freqs <= hi_hz)
    power = float(np.sum(np.abs(spec[mask]) ** 2) * 2.0) / (len(y) ** 2 + 1e-12)
    return float(np.sqrt(max(power, 0.0)))


def analyze_structure(y_mono: np.ndarray, sr: int, bpm: float) -> tuple[float, float, float]:
    """Estimate first downbeat/beat time, clean intro length (before dense vocals/drop),
    and ideal outro/mix-out start time (last phrase or energy drop before silence)."""
    dur = len(y_mono) / sr
    # First audible onset + beat grid
    onset_env = librosa.onset.onset_strength(y=y_mono[: int(min(dur, 45.0) * sr)], sr=sr)
    _, beat_frames = librosa.beat.beat_track(onset_envelope=onset_env, sr=sr, start_bpm=bpm)
    beat_times = librosa.frames_to_time(beat_frames, sr=sr)
    first_beat = float(beat_times[0]) if len(beat_times) > 0 else 0.0

    # Measure 2-second windows for overall RMS and vocal-mid band (350-3200 Hz)
    win = int(2.0 * sr)
    n_win = max(1, len(y_mono) // win)
    rms_arr = np.zeros(n_win)
    vox_arr = np.zeros(n_win)
    sub_arr = np.zeros(n_win)
    for i in range(n_win):
        seg = y_mono[i * win : (i + 1) * win]
        rms_arr[i] = float(np.sqrt(np.mean(seg ** 2)))
        vox_arr[i] = _band_rms(seg, sr, 350.0, 3200.0)
        sub_arr[i] = _band_rms(seg, sr, 30.0, 140.0)

    med_rms = float(np.median(rms_arr[rms_arr > 1e-4])) if np.any(rms_arr > 1e-4) else 0.05
    med_vox = float(np.median(vox_arr[vox_arr > 1e-4])) if np.any(vox_arr > 1e-4) else 0.03

    # Intro clean length: how long from start before vocal-band & full RMS reach main level
    intro_clean = 0.0
    for i in range(min(18, n_win)):  # up to 36s
        if vox_arr[i] >= 0.85 * med_vox and rms_arr[i] >= 0.75 * med_rms:
            intro_clean = float(i * 2.0)
            break
    else:
        intro_clean = min(16.0, dur * 0.15)

    # Find last audible point (> -35 dB below median) and safe mix-out point (8-20s before tail)
    last_audible = dur
    for i in range(n_win - 1, -1, -1):
        if rms_arr[i] >= 0.06 * med_rms:
            last_audible = min(dur, float((i + 1) * 2.0))
            break

    # Look in the last 35s before last_audible for an outro drop (low vocal or dropping RMS)
    bar_sec = (60.0 / bpm) * 4.0 if bpm > 0 else 2.0
    target_outro = max(dur * 0.65, last_audible - max(4.0 * bar_sec, 10.0))
    # Snap to nearest 4-bar phrase from first_beat if possible
    phrase_sec = 4.0 * bar_sec
    if phrase_sec > 2.0:
        n_phrases = round((target_outro - first_beat) / phrase_sec)
        snapped = first_beat + n_phrases * phrase_sec
        if dur * 0.60 <= snapped <= last_audible - 4.0:
            target_outro = snapped

    return round(first_beat, 2), round(intro_clean, 2), round(target_outro, 2)


def probe_metadata(path: Path) -> dict[str, Any]:
    cmd = [
        "ffprobe", "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=True)
    data = json.loads(res.stdout)
    fmt = data.get("format", {})
    tags = {k.lower(): v for k, v in (fmt.get("tags") or {}).items()}
    audio_stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), {})
    return {
        "duration_sec": float(fmt["duration"]) if fmt.get("duration") else None,
        "sample_rate": int(audio_stream["sample_rate"]) if audio_stream.get("sample_rate") else None,
        "channels": int(audio_stream["channels"]) if audio_stream.get("channels") else None,
        "artist": tags.get("artist"),
        "title": tags.get("title"),
    }


def detect_key(y: np.ndarray, sr: int) -> tuple[str | None, str | None]:
    chroma = librosa.feature.chroma_cqt(y=y, sr=sr)
    chroma_mean = np.mean(chroma, axis=1)
    if float(np.sum(chroma_mean)) <= 1e-9:
        return None, None
    best_corr = -2.0
    best_key = None
    for shift in range(12):
        maj = np.roll(_MAJOR_PROFILE, shift)
        minp = np.roll(_MINOR_PROFILE, shift)
        c_maj = float(np.corrcoef(chroma_mean, maj)[0, 1])
        c_min = float(np.corrcoef(chroma_mean, minp)[0, 1])
        if c_maj > best_corr:
            best_corr = c_maj
            best_key = f"{_PITCH_NAMES[shift]} major"
        if c_min > best_corr:
            best_corr = c_min
            best_key = f"{_PITCH_NAMES[shift]} minor"
    return best_key, _CAMELOT.get(best_key) if best_key else None


def analyze_track(path: Path) -> dict[str, Any]:
    out: dict[str, Any] = {
        "duration_sec": None, "sample_rate": None, "channels": None,
        "artist": None, "title": None,
        "bpm": None, "bpm_source": None,
        "musical_key": None, "camelot": None, "key_source": None,
        "energy_lufs": None, "rms_db": None, "peak_dbfs": None,
        "energy_score": None, "energy_source": None,
        "first_beat_sec": None, "intro_clean_sec": None, "outro_start_sec": None,
        "analysis_error": None,
    }
    try:
        meta = probe_metadata(path)
        out.update(meta)
    except Exception as exc:
        out["analysis_error"] = f"ffprobe failed: {exc}"
        return out

    try:
        # Decode via FFmpeg pipe for 100% MP3/FLAC/VBR/cover-art reliability
        cmd_dec = ["ffmpeg", "-v", "error", "-i", str(path), "-ac", "2", "-ar", "44100", "-f", "f32le", "pipe:1"]
        dec = subprocess.run(cmd_dec, capture_output=True, check=True)
        raw = np.frombuffer(dec.stdout, dtype=np.float32)
        y_2d = raw.reshape(-1, 2).copy()
        sr = 44100
        y_mono = np.mean(y_2d, axis=1)

        # Energy via pyloudnorm + RMS
        meter = pyln.Meter(sr)
        lufs = float(meter.integrated_loudness(y_2d))
        rms = float(np.sqrt(np.mean(y_mono ** 2)))
        rms_db = float(20.0 * np.log10(rms + 1e-12))
        peak_db = float(20.0 * np.log10(float(np.max(np.abs(y_2d))) + 1e-12))
        # Normalized 0.0-1.0 energy score mapped cleanly from [-20 LUFS .. -6 LUFS]
        energy_score = float(np.clip((lufs + 20.0) / 14.0, 0.0, 1.0))

        out["energy_lufs"] = round(lufs, 2)
        out["rms_db"] = round(rms_db, 2)
        out["peak_dbfs"] = round(peak_db, 2)
        out["energy_score"] = round(energy_score, 3)
        out["energy_source"] = "local_pyloudnorm"

        out["bpm"] = None
        out["bpm_source"] = None
        out["first_beat_sec"] = None
        out["intro_clean_sec"] = None
        out["outro_start_sec"] = None

        # Analyze middle 120s (or full track if shorter) for steady BPM & Key
        seg_len = min(len(y_mono), int(120 * sr))
        start = max(0, (len(y_mono) - seg_len) // 2)
        y_seg = y_mono[start : start + seg_len]

        onset_env = librosa.onset.onset_strength(y=y_seg, sr=sr)
        tempo, _ = librosa.beat.beat_track(onset_envelope=onset_env, sr=sr)
        bpm_val = float(np.atleast_1d(tempo)[0])
        if bpm_val > 0:
            # Keep natural Open-Format BPM range [68, 165] (do NOT force 70-94 BPM Hip-Hop/R&B up)
            while bpm_val < 68.0:
                bpm_val *= 2.0
            while bpm_val > 165.0:
                bpm_val /= 2.0
            out["bpm"] = round(bpm_val, 2)
            out["bpm_source"] = "local_librosa"
            fb, ic, os_sec = analyze_structure(y_mono, sr, out["bpm"])
            out["first_beat_sec"] = fb
            out["intro_clean_sec"] = ic
            out["outro_start_sec"] = os_sec

        mkey, cam = detect_key(y_seg, sr)
        if mkey:
            out["musical_key"] = mkey
            out["camelot"] = cam
            out["key_source"] = "local_librosa_ks"
    except Exception as exc:
        out["analysis_error"] = f"audio analysis failed: {exc}"

    return out


def build_or_update_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute(SCHEMA_SQL)
    _ensure_columns(conn)

    audio_exts = {".flac", ".mp3", ".wav", ".m4a", ".ogg"}
    candidates: list[tuple[Path, str | None, str | None, str, int]] = []
    for p in sorted(LIB_DIR.iterdir()):
        if p.is_file() and p.suffix.lower() in audio_exts:
            candidates.append((p, None, None, "User local library", 0))
    for p, artist, title, lic, is_orig in ORIGINAL_TRACKS:
        if p.is_file():
            candidates.append((p, artist, title, lic, is_orig))

    # Remove stale entries whose files no longer exist on disk
    valid_paths = {str(p) for p, *_ in candidates}
    existing_paths = [r[0] for r in conn.execute("SELECT file_path FROM tracks").fetchall()]
    for ep in existing_paths:
        if ep not in valid_paths:
            conn.execute("DELETE FROM tracks WHERE file_path = ?", (ep,))
    conn.commit()

    now = datetime.now(timezone.utc).isoformat()
    existing_ok = {
        r[0]
        for r in conn.execute(
            "SELECT file_path FROM tracks WHERE bpm IS NOT NULL AND energy_lufs IS NOT NULL AND analysis_error IS NULL"
        ).fetchall()
    }
    for path, fb_artist, fb_title, lic, is_orig in candidates:
        if str(path) in existing_ok:
            print(f"[SKIP] Already analyzed: {path.name}", flush=True)
            continue
        print(f"Analyzing: {path.name} ...", flush=True)
        info = analyze_track(path)
        artist = info["artist"] or fb_artist or "Unknown"
        title = info["title"] or fb_title or path.stem
        conn.execute(
            """
            INSERT INTO tracks (
                file_path, file_name, artist, title, license, is_original,
                duration_sec, sample_rate, channels,
                bpm, bpm_source, musical_key, camelot, key_source,
                energy_lufs, rms_db, peak_dbfs, energy_score, energy_source,
                first_beat_sec, intro_clean_sec, outro_start_sec,
                analysis_error, analyzed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(file_path) DO UPDATE SET
                artist=excluded.artist, title=excluded.title, license=excluded.license,
                is_original=excluded.is_original, duration_sec=excluded.duration_sec,
                sample_rate=excluded.sample_rate, channels=excluded.channels,
                bpm=excluded.bpm, bpm_source=excluded.bpm_source,
                musical_key=excluded.musical_key, camelot=excluded.camelot,
                key_source=excluded.key_source, energy_lufs=excluded.energy_lufs,
                rms_db=excluded.rms_db, peak_dbfs=excluded.peak_dbfs,
                energy_score=excluded.energy_score, energy_source=excluded.energy_source,
                first_beat_sec=excluded.first_beat_sec, intro_clean_sec=excluded.intro_clean_sec,
                outro_start_sec=excluded.outro_start_sec,
                analysis_error=excluded.analysis_error, analyzed_at=excluded.analyzed_at
            """,
            (
                str(path), path.name, artist, title, lic, is_orig,
                info["duration_sec"], info["sample_rate"], info["channels"],
                info["bpm"], info["bpm_source"], info["musical_key"], info["camelot"], info["key_source"],
                info["energy_lufs"], info["rms_db"], info["peak_dbfs"], info["energy_score"], info["energy_source"],
                info["first_beat_sec"], info["intro_clean_sec"], info["outro_start_sec"],
                info["analysis_error"], now,
            ),
        )
        conn.commit()

    print("\n=== SQLITE MUSIC LIBRARY SUMMARY ===")
    rows = conn.execute(
        "SELECT id, artist, title, file_name, duration_sec, bpm, camelot, musical_key, energy_lufs, energy_score, first_beat_sec, intro_clean_sec, outro_start_sec, is_original, analysis_error FROM tracks ORDER BY is_original ASC, bpm ASC"
    ).fetchall()
    for r in rows:
        dur_str = f"{int(r[4]//60)}:{int(r[4]%60):02d}" if r[4] else "?"
        label = f"{r[1]} - {r[2]}"
        bpm_s = f"{r[5]:6.2f}" if r[5] is not None else "   N/A"
        lufs_s = f"{r[8]:6.2f}" if r[8] is not None else "   N/A"
        e_s = f"{r[9]:.3f}" if r[9] is not None else "  N/A"
        print(
            f"  [{r[0]:2d}] {label:48s} | {dur_str} | {bpm_s} BPM | {str(r[6] or '?'):3s} ({str(r[7] or '?'):9s}) | "
            f"{lufs_s} LUFS (E={e_s}) | orig={r[13]} | err={r[14]}"
        )
    conn.close()


if __name__ == "__main__":
    build_or_update_db()
