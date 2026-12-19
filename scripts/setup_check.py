"""One-command environment doctor for receiving AI agents / users."""

from __future__ import annotations

import importlib
import json
import platform
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import config  # noqa: E402


def main() -> int:
    report = {
        "os": platform.platform(),
        "python": sys.version.split()[0],
        "kit_root": str(config.KIT_ROOT),
        "mixxx_dir": str(config.MIXXX_DIR),
        "mixxx_dir_exists": config.MIXXX_DIR.is_dir(),
        "mixxx_exe": str(config.MIXXX_EXE),
        "mixxx_exe_exists": config.MIXXX_EXE.is_file(),
        "ffmpeg_in_path": shutil.which("ffmpeg") is not None,
        "midi_port_substring": config.MIDI_PORT_SUBSTRING,
        "midi_ports": [],
        "packages": {},
        "library_audio_count": 0,
        "stems_count": 0,
        "profiles_exist": config.TRACK_PROFILES_JSON.is_file(),
        "collective_ranker_loaded": config.COLLECTIVE_RANKER_JSON.is_file(),
    }

    for pkg in ("fastapi", "uvicorn", "rtmidi", "numpy", "soundfile", "librosa", "pyloudnorm"):
        try:
            importlib.import_module(pkg)
            report["packages"][pkg] = "ok"
        except Exception as exc:
            report["packages"][pkg] = f"missing ({exc.__class__.__name__})"

    try:
        import rtmidi
        out = rtmidi.MidiOut()
        report["midi_ports"] = list(out.get_ports())
        out.close_port()
    except Exception:
        pass

    audio_exts = {".mp3", ".flac", ".wav", ".m4a", ".ogg", ".opus"}
    if config.LIBRARY_DIR.is_dir():
        report["library_audio_count"] = sum(
            1 for p in config.LIBRARY_DIR.iterdir() if p.is_file() and p.suffix.lower() in audio_exts
        )
    if config.STEMS_DIR.is_dir():
        report["stems_count"] = sum(
            1 for p in config.STEMS_DIR.iterdir() if p.is_file() and p.name.endswith(".stem.mp4")
        )

    missing_pkgs = [k for k, v in report["packages"].items() if v != "ok"]
    midi_ok = any(config.MIDI_PORT_SUBSTRING.lower() in p.lower() for p in report["midi_ports"])
    report["ready"] = (not missing_pkgs) and report["mixxx_exe_exists"] and midi_ok
    report["next_actions"] = []
    if missing_pkgs:
        report["next_actions"].append(f"Install Python packages: pip install -r requirements.txt (missing: {missing_pkgs})")
    if not report["mixxx_exe_exists"]:
        report["next_actions"].append("Install official Mixxx 2.6+ from https://mixxx.org/download/")
    if not midi_ok:
        report["next_actions"].append(
            f"Create virtual MIDI loopback port matching '{config.MIDI_PORT_SUBSTRING}' "
            "(Windows: loopMIDI; macOS: IAC Driver; Linux: snd-virmidi)"
        )
    if not report["ffmpeg_in_path"]:
        report["next_actions"].append("Install FFmpeg and add to PATH (needed for audio analysis/stems)")

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
