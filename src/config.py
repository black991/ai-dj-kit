"""Portable runtime configuration for AI DJ Companion Kit (zero hardcoded user paths)."""

from __future__ import annotations

import os
import platform
from pathlib import Path

KIT_ROOT = Path(os.environ.get("AI_DJ_HOME") or Path(__file__).resolve().parent.parent).resolve()

DATA_DIR = KIT_ROOT / "data"
LIBRARY_DIR = Path(os.environ.get("AI_DJ_LIBRARY_DIR") or (DATA_DIR / "library"))
STEMS_DIR = Path(os.environ.get("AI_DJ_STEMS_DIR") or (DATA_DIR / "stems"))
RECORDINGS_DIR = Path(os.environ.get("AI_DJ_RECORDINGS_DIR") or (DATA_DIR / "recordings"))
EXPORTS_DIR = DATA_DIR / "exports"
DB_PATH = DATA_DIR / "music_library.db"

MEMORY_DIR = KIT_ROOT / "memory"
RULES_JSON = MEMORY_DIR / "transition_rules.json"
TRACK_NOTES_JSON = MEMORY_DIR / "track_notes.json"
TRACK_PROFILES_JSON = MEMORY_DIR / "track_profiles.json"
PREFS_JSON = MEMORY_DIR / "user_preferences.json"
TASTE_JSON = MEMORY_DIR / "dj_taste.json"
TRANSITION_LOG_JSONL = MEMORY_DIR / "transition_log.jsonl"
COLLECTIVE_RANKER_JSON = MEMORY_DIR / "collective_ranker.json"
COLLECTIVE_CONSENT_JSON = MEMORY_DIR / "collective_consent.json"
COLLECTIVE_OUTBOX_JSONL = DATA_DIR / "exports" / "anon_feedback_outbox.jsonl"
COLLECTIVE_SUGGESTIONS_JSONL = DATA_DIR / "exports" / "anon_suggestions_outbox.jsonl"

MAP_DIR = KIT_ROOT / "mixxx_mapping"
CONSOLE_HTML = Path(__file__).resolve().parent / "mixxx_console.html"

MIDI_PORT_SUBSTRING = os.environ.get("AI_DJ_MIDI_PORT", "FLMCP Req")
CONSOLE_HOST = os.environ.get("AI_DJ_HOST", "127.0.0.1")
CONSOLE_PORT = int(os.environ.get("AI_DJ_PORT", "8787"))

# Collective anonymous telemetry & distillation endpoints
# Set AI_DJ_COLLECTIVE_UPLOAD_URL to your deployed Cloudflare Worker `/ingest` URL to enable live auto-upload.
COLLECTIVE_UPLOAD_URL = os.environ.get("AI_DJ_COLLECTIVE_UPLOAD_URL", "").strip()
COLLECTIVE_RANKER_URL = os.environ.get(
    "AI_DJ_COLLECTIVE_RANKER_URL",
    "https://raw.githubusercontent.com/black991/ai-dj-kit/main/memory/collective_ranker.json",
).strip()
COLLECTIVE_CLIENT_TIER = os.environ.get("AI_DJ_CLIENT_TIER", "standard").strip().lower()  # "standard" or "pro"


def detect_mixxx_dir() -> Path:
    env_dir = os.environ.get("MIXXX_SETTINGS_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    sys_name = platform.system().lower()
    home = Path.home()
    if sys_name == "windows":
        local = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
        return local / "Mixxx"
    if sys_name == "darwin":
        return home / "Library" / "Application Support" / "Mixxx"
    return home / ".mixxx"


def detect_mixxx_exe() -> Path:
    env_exe = os.environ.get("MIXXX_EXE", "").strip()
    if env_exe:
        return Path(env_exe)
    sys_name = platform.system().lower()
    if sys_name == "windows":
        for cand in (
            Path(r"C:\Program Files\Mixxx\mixxx.exe"),
            Path(r"C:\Program Files (x86)\Mixxx\mixxx.exe"),
        ):
            if cand.is_file():
                return cand
        return Path(r"C:\Program Files\Mixxx\mixxx.exe")
    if sys_name == "darwin":
        return Path("/Applications/Mixxx.app/Contents/MacOS/mixxx")
    return Path("mixxx")


MIXXX_DIR = detect_mixxx_dir()
MIXXX_DB = MIXXX_DIR / "mixxxdb.sqlite"
MIXXX_CFG = MIXXX_DIR / "mixxx.cfg"
MIXXX_FX = MIXXX_DIR / "effects.xml"
MIXXX_CTRL_DIR = MIXXX_DIR / "controllers"
MIXXX_LOG = MIXXX_DIR / "mixxx.log"
MIXXX_EXE = detect_mixxx_exe()


def ensure_dirs() -> None:
    for d in (DATA_DIR, LIBRARY_DIR, STEMS_DIR, RECORDINGS_DIR, EXPORTS_DIR, MEMORY_DIR):
        d.mkdir(parents=True, exist_ok=True)
