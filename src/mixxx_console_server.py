"""AI Music Studio — Mixxx 2.6 Native 4-Stem Companion AI Console (http://127.0.0.1:8787).

Controls the REAL Mixxx 2.6.0-beta desktop application live over loopMIDI (`FLMCP Req`):
  - Zero duplicate Python audio engine: Mixxx 2.6 handles ALL 4-stem waveforms, beatgrids,
    jog wheels, soundcard output, 3-band EQ, QuickEffect filter, Echoverb HP, Loop Roll,
    Vinyl Brake, SoftStart, Spinback, and native lossless WAV recording.
  - Thread-safe MIDI + non-blocking 0.35s background telemetry poller.
  - Unfocused-safe deterministic direct track loader (`载入 D1` / `载入 D2`) calibrated via
    silent `[PreviewDeck1]` duration probe (31/31 unique durations).
  - Live AI Queue + native Mixxx `[Library] AutoDjAddTop` / `AutoDjAddBottom` sync +
    optional AI Auto-Mix Director mode (Quick-Mix / Full Play) powered by `dj/memory/`.
"""

from __future__ import annotations

import ctypes
import json
import random
import shutil
import sqlite3
import struct
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mixxx_controller import MixxxController
from mixxx_transitions import (
    SMOOTH_STYLE_NAMES,
    camelot_distance,
    design_pairwise_transition,
    effective_bpm_relation,
    normalize_smooth_style,
    run_smooth_transition,
)
from collective_learning import (
    anonymize_signal_event,
    append_anonymized_event,
    flush_outbox_to_endpoint,
    load_distilled_ranker,
    pull_remote_ranker,
)
from config import (
    COLLECTIVE_CLIENT_TIER,
    COLLECTIVE_CONSENT_JSON,
    COLLECTIVE_OUTBOX_JSONL,
    COLLECTIVE_RANKER_JSON,
    COLLECTIVE_RANKER_URL,
    COLLECTIVE_UPLOAD_URL,
    CONSOLE_HOST,
    CONSOLE_HTML,
    CONSOLE_PORT,
    DB_PATH,
    KIT_ROOT as REPO_ROOT,
    MAP_DIR,
    MEMORY_DIR,
    MIDI_PORT_SUBSTRING,
    MIXXX_CFG,
    MIXXX_CTRL_DIR,
    MIXXX_DB,
    MIXXX_DIR,
    MIXXX_EXE,
    MIXXX_FX,
    RULES_JSON,
    STEMS_DIR,
    TASTE_JSON,
    TRACK_NOTES_JSON,
    TRACK_PROFILES_JSON as PROFILES_JSON,
    TRANSITION_LOG_JSONL as TRANSITION_LOG,
    ensure_dirs,
)
from dj_ai_brain import (
    STYLE_LABELS,
    _decide_style_by_mood_and_context,
    clear_llm_key,
    configure_llm,
    get_llm_status,
    plan_dj_command,
    test_llm_connection,
)
ensure_dirs()

STYLE_KEYWORDS: list[tuple[list[str], str]] = [
    (["低通", "暗涌"], "lpf_dark_swell"),
    (["回声", "云雾"], "echo_cloud_bridge"),
    (["清唱"], "stem_acapella_bridge"),
    (["鼓组移植", "re-drum", "换鼓"], "stem_drum_transplant"),
    (["长融", "32拍"], "silk_32beat_blend"),
    (["loop-out", "loopout", "造乐尾"], "loop_out_blend"),
    (["压缩"], "loop_compress_bridge"),
    (["假停顿", "反转"], "fakeout_drop"),
    (["刹车"], "vinyl_brake_slam"),
    (["甩盘", "倒放"], "backspin_drop"),
    (["滚鼓"], "loop_roll_drop"),
]




def compute_pregain_db(lufs: float | None, target_lufs: float = -8.5) -> float:
    if lufs is None:
        return 0.0
    return round(max(-3.0, min(2.2, target_lufs - lufs)), 2)


def _encode_varint(val: int) -> bytes:
    val = max(0, int(val))
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def encode_mixxx_beatgrid_pb(bpm: float, first_beat_sec: float = 0.0, sr: int = 44100) -> bytes:
    """Encode Mixxx BeatGrid-2.0 protobuf (`bpm.bpm` double + `first_beat.frame_position` int32)."""
    bpm_msg = b"\x09" + struct.pack("<d", float(max(50.0, min(220.0, bpm))))
    frame_pos = max(0, int(round(max(0.0, first_beat_sec) * sr)))
    fb_msg = b"\x08" + _encode_varint(frame_pos)
    return b"\x0a" + _encode_varint(len(bpm_msg)) + bpm_msg + b"\x12" + _encode_varint(len(fb_msg)) + fb_msg


def is_mixxx_running() -> bool:
    res = subprocess.run(["tasklist", "/FI", "IMAGENAME eq mixxx.exe"], capture_output=True, text=True)
    return "mixxx.exe" in (res.stdout or "").lower()


def bring_mixxx_to_front() -> bool:
    """Bring running Mixxx main window to foreground on Windows via Win32 API."""
    try:
        user32 = ctypes.windll.user32
        found_hwnds: list[int] = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def _enum_cb(hwnd: int, _lparam: int) -> bool:
            if user32.IsWindowVisible(hwnd):
                length = user32.GetWindowTextLengthW(hwnd)
                if length > 0:
                    buf = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buf, length + 1)
                    title = buf.value
                    if "Mixxx" in title and "伴侣" not in title and "操作台" not in title:
                        found_hwnds.append(hwnd)
            return True

        user32.EnumWindows(_enum_cb, 0)
        if not found_hwnds:
            return False
        hwnd = found_hwnds[0]
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        else:
            user32.ShowWindow(hwnd, 5)  # SW_SHOW
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def deploy_mixxx_files_and_clean_db(library: list[dict[str, Any]]) -> None:
    """Deploy v4 controller scripts, Echoverb HP EffectUnits 1&2, mixer config, and clean 31-track 4-Stem DB.
    MUST only touch mixxxdb.sqlite / mixxx.cfg / effects.xml when mixxx.exe is NOT running.
    """
    MIXXX_CTRL_DIR.mkdir(parents=True, exist_ok=True)
    for fname in ("AI_Music_Studio.js", "AI_Music_Studio.midi.xml"):
        src = MAP_DIR / fname
        if src.is_file():
            shutil.copy2(src, MIXXX_CTRL_DIR / fname)

    if is_mixxx_running():
        return

    # 1. Ensure Echoverb HP is loaded on EffectUnit1 & EffectUnit2
    echoverb_path = MIXXX_DIR / "effects" / "chains" / "Echoverb HP.xml"
    if MIXXX_FX.is_file() and echoverb_path.is_file():
        try:
            fx_tree = ET.parse(MIXXX_FX)
            fx_root = fx_tree.getroot()
            echo_chain = ET.parse(echoverb_path).getroot()
            chains_el = fx_root.find("./Rack/Chains")
            if chains_el is not None:
                existing = list(chains_el.findall("EffectChain"))
                for idx in (0, 1):
                    if idx < len(existing):
                        clone = ET.fromstring(ET.tostring(echo_chain, encoding="utf-8"))
                        chains_el.remove(existing[idx])
                        chains_el.insert(idx, clone)
                fx_tree.write(MIXXX_FX, encoding="utf-8", xml_declaration=True)
        except Exception:
            pass

    # 2. Ensure clean Mixxx mixer preferences + allow loading onto playing deck if requested
    if MIXXX_CFG.is_file():
        try:
            lines = MIXXX_CFG.read_text(encoding="utf-8", errors="replace").splitlines()
            out_lines: list[str] = []
            section = ""
            saw_load_playing = False
            for line in lines:
                s = line.strip()
                if s.startswith("[") and s.endswith("]"):
                    if section == "[Controls]" and not saw_load_playing:
                        out_lines.append("AllowTrackLoadToPlayingDeck 1")
                        saw_load_playing = True
                    section = s
                    out_lines.append(line)
                    continue
                if section in ("[Channel1]", "[Channel2]") and s.startswith("keylock "):
                    out_lines.append("keylock 1")
                    continue
                if section == "[ReplayGain]" and s.startswith("ReplayGainEnabled "):
                    out_lines.append("ReplayGainEnabled 0")
                    continue
                if section == "[ReplayGain]" and s.startswith("InitialDefaultBoost "):
                    out_lines.append("InitialDefaultBoost 0")
                    continue
                if section == "[Mixer Profile]" and s.startswith("xFaderCurve "):
                    out_lines.append("xFaderCurve 900")
                    continue
                if section == "[Controls]" and s.startswith("AllowTrackLoadToPlayingDeck "):
                    out_lines.append("AllowTrackLoadToPlayingDeck 1")
                    saw_load_playing = True
                    continue
                out_lines.append(line)
            MIXXX_CFG.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
        except Exception:
            pass

    # 3. Clean mixxxdb.sqlite so Tracks view contains ONLY the 31 4-Stem tracks (#01..#31) with GPU BeatGrid-2.0!
    if MIXXX_DB.is_file() and library:
        conn = sqlite3.connect(MIXXX_DB)
        try:
            conn.execute("DELETE FROM directories WHERE directory NOT LIKE '%/dj/stems%' AND directory NOT LIKE '%\\dj\\stems%'")
            conn.execute(
                """
                UPDATE library SET mixxx_deleted = 1
                WHERE location NOT IN (SELECT id FROM track_locations WHERE location LIKE '%.stem.mp4')
                """
            )
            conn.execute(
                """
                UPDATE library SET mixxx_deleted = 0
                WHERE location IN (SELECT id FROM track_locations WHERE location LIKE '%.stem.mp4')
                """
            )
            for row_idx, item in enumerate(library):
                mid = item.get("mixxx_id")
                if not mid:
                    continue
                trk_num = f"{row_idx + 1:02d}"
                bg = encode_mixxx_beatgrid_pb(item["bpm"], item.get("first_downbeat_sec", 0.0))
                conn.execute(
                    """
                    UPDATE library
                    SET artist = ?, title = ?, tracknumber = ?, bpm = ?, key = ?,
                        beats_version = 'BeatGrid-2.0',
                        beats_sub_version = 'beat-this-gpu-v1',
                        beats = ?, bpm_lock = 1, mixxx_deleted = 0
                    WHERE id = ?
                    """,
                    (item["artist"], item["title"], trk_num, item["bpm"], item["camelot"], bg, mid),
                )
            conn.commit()
        finally:
            conn.close()


def map_style_to_mixxx(style: str) -> str:
    return normalize_smooth_style(style)


MIXXX_STYLE_NAMES = SMOOTH_STYLE_NAMES


def _empty_deck_state() -> dict[str, Any]:
    return {
        "play": 0, "pos": 0.0, "dur": 0.0, "bpm": 0.0, "vol": 1.0, "pregain": 1.0, "sync": 0,
        "eq_low": 1.0, "eq_mid": 1.0, "eq_high": 1.0, "filter": 0.5, "echo": 0.0, "loop": 0,
        "stems": 0, "stem_vols": [1, 1, 1, 1], "stem_mutes": [0, 0, 0, 0],
    }


class MixxxCompanionController:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self._nav_lock = threading.Lock()
        self.dj: MixxxController | None = None
        self.library: list[dict[str, Any]] = []
        self.by_id: dict[int, dict[str, Any]] = {}
        self.genre_mode: str = "auto"
        self.pace_mode: str = "quick_mix"  # "quick_mix" or "full"
        self.timing_mode: str = "phrase_lock"  # "phrase_lock" (wait 4/8-bar phrase) or "loop_out" (auto loop outro)
        self.auto_mix_enabled: bool = False
        self.memory_rules: dict[str, Any] = {}
        self.track_notes: dict[str, Any] = {}
        self.track_profiles: dict[str, Any] = {}
        self.active_deck: int = 1
        self.transitioning: bool = False
        self.transition_label: str = ""
        self.last_pairwise_reason: str = ""
        self.taste: dict[str, Any] = {"style_scores": {}, "pair_style_scores": {}, "notes": [], "counts": {"up": 0, "down": 0}}
        self.collective_opt_in: bool = self._load_collective_consent()
        self.collective_model: dict[str, Any] | None = load_distilled_ranker(COLLECTIVE_RANKER_JSON)
        self._active_transition_ctx: dict[str, Any] | None = None
        self._load_taste()
        self._abort_flag: bool = False
        self.planned_style: str = "auto"
        self.recent_styles: list[str] = []
        self.last_transition: dict[str, Any] | None = None
        self._cursor_row: int | None = None
        self.deck_tracks: dict[int, dict[str, Any] | None] = {1: None, 2: None}
        self.queue: list[int] = []  # Live Python-managed queue of track_ids
        self._last_auto_trigger_ts: float = 0.0

        self.last_state: dict[str, Any] = {
            "d1": _empty_deck_state(),
            "d2": _empty_deck_state(),
            "xf": 0.0,
            "master_gain": 0.62,
            "autodj": 0,
            "rec": 0,
            "preview_dur": 0.0,
        }
        self.logs: list[str] = []
        self.chat_history: list[dict[str, Any]] = [
            {
                "role": "ai",
                "text": "Mixxx 2.6 原生 4 轨伴侣操作台已就绪！点曲库任意歌曲的「D1 / D2」可直接装碟，点「插队 / +队列」实时排歌并预载到备用碟，也可以开启顶部「AI 自动接歌」或直接用自然语言指挥我切歌。",
                "style": None,
                "at": datetime.now().strftime("%H:%M:%S"),
            }
        ]
        self.load_memory()
        self.reload_library()
        deploy_mixxx_files_and_clean_db(self.library)
        self.connect_midi()
        threading.Thread(target=self._bg_telemetry_and_director_loop, daemon=True).start()
        threading.Thread(target=self._bg_collective_sync_loop, daemon=True).start()

    def log(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] {msg}"
        with self.lock:
            self.logs.append(line)
            if len(self.logs) > 200:
                self.logs = self.logs[-200:]
        print(line, flush=True)

    def connect_midi(self) -> bool:
        try:
            if self.dj is None:
                self.dj = MixxxController(MIDI_PORT_SUBSTRING)
            st = self.dj.read_live_state(wait_sec=0.10)
            if st:
                self._apply_incoming_state(st)
                if float(st.get("master_gain") or 1.0) > 0.72:
                    self.dj.set_master_gain(0.54)
            self.log("✅ 已通过 loopMIDI (FLMCP Req) 连上 Mixxx 2.6.0-beta")
            return True
        except Exception as exc:
            self.log(f"MIDI 连接警告: {exc}")
            return False

    def ensure_mixxx_running(self, force_restart: bool = False, focus_window: bool = False) -> dict[str, Any]:
        if force_restart and is_mixxx_running():
            subprocess.run(["taskkill", "/IM", "mixxx.exe", "/F"], capture_output=True)
            time.sleep(1.8)
        launched = False
        if not is_mixxx_running():
            deploy_mixxx_files_and_clean_db(self.library)
            cmd = f'"{MIXXX_EXE}" --controller-debug --log-level debug --log-flush-level debug'
            subprocess.run(
                [
                    "pwsh", "-NoProfile", "-Command",
                    f"Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{{ CommandLine = '{cmd}' }} | Out-Null",
                ],
                check=True,
            )
            self.log("🚀 正在启动 Mixxx 2.6.0-beta 窗口...")
            time.sleep(8.0)
            self._cursor_row = None
            launched = True
        self.connect_midi()
        focused = False
        if focus_window or launched:
            focused = bring_mixxx_to_front()
        return {"ok": True, "mixxx_running": is_mixxx_running(), "focused": focused}

    def load_memory(self) -> None:
        if RULES_JSON.is_file():
            try:
                self.memory_rules = json.loads(RULES_JSON.read_text(encoding="utf-8"))
            except Exception:
                self.memory_rules = {}
        if TRACK_NOTES_JSON.is_file():
            try:
                self.track_notes = json.loads(TRACK_NOTES_JSON.read_text(encoding="utf-8")).get("tracks", {})
            except Exception:
                self.track_notes = {}
        if PROFILES_JSON.is_file():
            try:
                self.track_profiles = json.loads(PROFILES_JSON.read_text(encoding="utf-8")).get("profiles", {})
            except Exception:
                self.track_profiles = {}
        self.log(
            f"🧠 已加载职业备歌档案: {len(self.track_profiles)} 首结构档案, "
            f"{len(self.memory_rules.get('genre_modes', {}))} 套专场规则, {len(self.track_notes)} 首曲目笔记"
        )

    def reload_library(self) -> None:
        conn = sqlite3.connect(DB_PATH)
        rows = conn.execute(
            """
            SELECT id, file_name, artist, title, duration_sec, bpm, bpm_gpu, camelot, energy_lufs, stem_path
            FROM tracks WHERE is_original = 0 ORDER BY bpm_gpu ASC, id ASC
            """
        ).fetchall()
        conn.close()

        mixxx_stem_by_stem: dict[str, tuple[int, float]] = {}
        if MIXXX_DB.is_file():
            mconn = sqlite3.connect(MIXXX_DB)
            mrows = mconn.execute(
                """
                SELECT l.id, t.location, l.duration
                FROM library l JOIN track_locations t ON l.location = t.id
                WHERE t.location LIKE '%.stem.mp4'
                """
            ).fetchall()
            mconn.close()
            for tid, loc, mdur in mrows:
                key = Path(loc).name.replace(".stem.mp4", "").lower()
                mixxx_stem_by_stem[key] = (tid, float(mdur or 0.0))

        lib: list[dict[str, Any]] = []
        for row_idx, (tid, fname, artist, title, dur, bpm_l, bpm_g, cam, lufs, stem_p) in enumerate(rows):
            stem_key = Path(fname).stem.lower()
            minfo = mixxx_stem_by_stem.get(stem_key)
            stem_mid = minfo[0] if minfo else None
            mixxx_dur = minfo[1] if (minfo and minfo[1] > 0) else float(dur or 0.0)

            # Read GPU beat-this analysis metadata if present
            ana_p = STEMS_DIR / f"{Path(fname).stem}.analysis.json"
            first_downbeat = 0.0
            first_drop = 8.0
            quick_out = max(30.0, mixxx_dur * 0.62)
            full_out = max(35.0, mixxx_dur - 4.0)
            downbeats: list[float] = []
            if ana_p.is_file():
                try:
                    ana = json.loads(ana_p.read_text(encoding="utf-8"))
                    first_downbeat = float(ana.get("first_downbeat_sec") or 0.0)
                    first_drop = float(ana.get("first_drop_sec") or 8.0)
                    quick_out = float(ana.get("quick_mix_out_sec") or quick_out)
                    full_out = float(ana.get("outro_mix_out_sec") or full_out)
                    downbeats = [float(x) for x in (ana.get("downbeats") or [])]
                except Exception:
                    pass

            # Apply Pro DJ Track Musicology Profile (exact RANSAC BPM + phrase-locked hot cues!)
            prof = self.track_profiles.get(str(tid)) or {}
            if prof:
                cues = prof.get("hot_cues") or {}
                first_downbeat = float(prof.get("exact_first_downbeat_sec", first_downbeat))
                first_drop = float(cues.get("cue_first_drop", first_drop))
                quick_out = float(cues.get("cue_quick_mix_out", quick_out))
                full_out = float(cues.get("cue_full_out", full_out))

            # Apply any user-saved custom cut point from track_notes.json
            clean_title = title or Path(fname).stem
            tnote = self.track_notes.get(clean_title) or {}
            if "custom_full_out_sec" in tnote:
                full_out = float(tnote["custom_full_out_sec"])

            exact_bpm_val = float(prof.get("exact_bpm") or bpm_g or bpm_l or 120.0)
            item = {
                "id": tid,
                "row_index": row_idx,
                "track_num": f"{row_idx + 1:02d}",
                "mixxx_id": stem_mid,
                "has_stems": bool(stem_mid),
                "file_name": fname,
                "artist": artist or "Unknown",
                "title": clean_title,
                "label": f"{artist or 'Unknown'} - {clean_title}",
                "duration_sec": round(mixxx_dur, 2),
                "bpm": round(exact_bpm_val, 2),
                "camelot": cam or "",
                "energy_lufs": lufs,
                "pregain_db": compute_pregain_db(lufs),
                "first_downbeat_sec": round(first_downbeat, 3),
                "first_drop_sec": round(first_drop, 2),
                "quick_mix_out_sec": round(quick_out, 1),
                "full_out_sec": round(full_out, 1),
                "downbeats": downbeats,
                "intro_label": str(prof.get("intro_label") or ""),
                "outro_label": str(prof.get("outro_label") or ""),
                "playbook_summary": str(prof.get("playbook_summary") or ""),
                "profile": prof,
            }
            lib.append(item)
        with self.lock:
            self.library = lib
            self.by_id = {x["id"]: x for x in lib}

    def _match_track_by_duration(self, dur: float) -> dict[str, Any] | None:
        if dur <= 1.0:
            return None
        best: dict[str, Any] | None = None
        best_err = 0.25
        for t in self.library:
            err = abs(float(t["duration_sec"]) - dur)
            if err < best_err:
                best_err = err
                best = t
        return best

    def _apply_incoming_state(self, st: dict[str, Any]) -> None:
        with self.lock:
            for dk in (1, 2):
                dkey = f"d{dk}"
                if dkey in st and isinstance(st[dkey], dict):
                    merged = _empty_deck_state()
                    merged.update(st[dkey])
                    st[dkey] = merged
                    matched = self._match_track_by_duration(float(merged.get("dur") or 0.0))
                    if matched is not None:
                        self.deck_tracks[dk] = matched
                    elif float(merged.get("dur") or 0.0) <= 0.1:
                        self.deck_tracks[dk] = None
            self.last_state.update(st)
            if not self.transitioning:
                d1p = bool(st.get("d1", {}).get("play"))
                d2p = bool(st.get("d2", {}).get("play"))
                xf = float(st.get("xf") or 0.0)
                if d1p and not d2p:
                    self.active_deck = 1
                elif d2p and not d1p:
                    self.active_deck = 2
                elif d1p and d2p:
                    if xf <= -0.25:
                        self.active_deck = 1
                    elif xf >= 0.25:
                        self.active_deck = 2

    def _bg_telemetry_and_director_loop(self) -> None:
        """Dedicated background poller (0.35s) + optional AI Auto-Mix Director."""
        while True:
            try:
                if self.dj is not None:
                    st = self.dj.read_live_state(wait_sec=0.055)
                    if st:
                        self._apply_incoming_state(st)
                        self._maybe_auto_mix_step()
            except Exception:
                pass
            time.sleep(0.32)

    def _maybe_auto_mix_step(self) -> None:
        with self.lock:
            if not self.auto_mix_enabled or self.transitioning or not self.dj:
                return
            act = self.active_deck
            idle = 2 if act == 1 else 1
            d_act = dict(self.last_state.get(f"d{act}") or {})
            d_idle = dict(self.last_state.get(f"d{idle}") or {})
            cur_t = self.deck_tracks.get(act)
            idle_t = self.deck_tracks.get(idle)
            q_head_id = self.queue[0] if self.queue else None

        if not d_act.get("play") or float(d_act.get("dur") or 0.0) <= 5.0:
            return
        if time.monotonic() - self._last_auto_trigger_ts < 12.0:
            return

        dur = float(d_act["dur"])
        elapsed = float(d_act["pos"]) * dur
        if cur_t:
            cut_sec = float(cur_t["full_out_sec"] if self.pace_mode == "full" else cur_t["quick_mix_out_sec"])
            cut_sec = min(cut_sec, max(20.0, dur - 3.5))
        else:
            cut_sec = max(25.0, dur - 10.0)

        # Preload queue head onto idle deck ~8s ahead of mix-out if needed
        if q_head_id and elapsed >= max(5.0, cut_sec - 9.0):
            if idle_t is None or idle_t["id"] != q_head_id or float(d_idle.get("pos") or 0.0) > 0.5:
                if not bool(d_idle.get("play")):
                    self.load_track_to_deck(q_head_id, idle, auto_play=False)
                    with self.lock:
                        idle_t = self.deck_tracks.get(idle)

        if elapsed >= cut_sec:
            if not idle_t and not self.queue:
                return
            self._last_auto_trigger_ts = time.monotonic()
            use_style = self.planned_style if (self.planned_style and self.planned_style != "auto") else "auto"
            with self.lock:
                self.planned_style = "auto"
            self.log(f"🤖 AI 自动接歌触发 ({elapsed:.1f}s/{dur:.1f}s)")
            self.execute_mixxx_transition(use_style)

    # --- Self-Calibrating Unfocused Direct Track Selection in Running Mixxx 2.6 ---

    def _probe_current_row(self) -> int | None:
        assert self.dj is not None
        self.dj.probe_preview_deck()
        time.sleep(0.24)
        st = self.dj.read_live_state(wait_sec=0.07)
        if st:
            self._apply_incoming_state(st)
        p_dur = float((st or {}).get("preview_dur") or 0.0)
        cur_match = self._match_track_by_duration(p_dur)
        return int(cur_match["row_index"]) if cur_match else None

    def _select_mixxx_track_row(self, target_row: int) -> bool:
        """Select exact row `0..30` in Mixxx's Tracks table using silent PreviewDeck1 calibration.
        Uses direct in-bounds delta (`target_row - actual_row`), which stays strictly within [0..N-1]
        and therefore works identically whether WTrackTableView wraps or clamps!
        """
        if not self.dj or not (0 <= target_row < len(self.library)):
            return False

        with self._nav_lock:
            if self._cursor_row is None:
                self.dj.prep_tracks_view()
                time.sleep(0.16)
                probed = self._probe_current_row()
                if probed is None:
                    self.dj.library_move(1)
                    time.sleep(0.06)
                    probed = self._probe_current_row()
                self._cursor_row = probed if probed is not None else 0

            delta = target_row - self._cursor_row
            if delta != 0:
                self.dj.library_move(delta)
                time.sleep(0.06)

            # Verify via silent PreviewDeck1 probe (self-heals if user clicked in Mixxx GUI!)
            actual_row = self._probe_current_row()
            if actual_row is None:
                # Focus may have moved to another sidebar view; re-prep Tracks view once
                self.dj.prep_tracks_view()
                time.sleep(0.16)
                self.dj.library_move(1)
                time.sleep(0.06)
                actual_row = self._probe_current_row()

            if actual_row is not None and actual_row != target_row:
                fix_delta = target_row - actual_row
                self.dj.library_move(fix_delta)
                time.sleep(0.06)
                actual_row = self._probe_current_row()

            self._cursor_row = actual_row if actual_row is not None else target_row
            return self._cursor_row == target_row

    def load_track_to_deck(self, track_id: int, deck: int, auto_play: bool = False) -> dict[str, Any]:
        if deck not in (1, 2):
            return {"ok": False, "msg": "deck 必须是 1 或 2"}
        if not self.dj:
            self.connect_midi()
        if not self.dj:
            return {"ok": False, "msg": "未连上 Mixxx MIDI"}
        t = self.by_id.get(track_id)
        if not t:
            return {"ok": False, "msg": f"找不到曲目 ID {track_id}"}

        # Pause target deck first so Mixxx never blocks loading onto a playing deck
        self.dj.play(deck, False)
        time.sleep(0.04)

        ok_sel = self._select_mixxx_track_row(int(t["row_index"]))
        self.dj.load_selected(deck)
        time.sleep(0.32)
        self.dj.reset_deck(deck, pregain_db=float(t["pregain_db"]))
        start_frac = min(0.05, float(t.get("first_downbeat_sec") or 0.0) / max(1.0, float(t["duration_sec"])))
        self.dj.seek_fraction(deck, start_frac if auto_play else 0.0)

        with self.lock:
            self.deck_tracks[deck] = t
            other_d = 2 if deck == 1 else 1
            other_playing = bool(self.last_state.get(f"d{other_d}", {}).get("play"))

        if auto_play:
            if not other_playing:
                self.dj.set_crossfader(-1.0 if deck == 1 else 1.0)
                with self.lock:
                    self.active_deck = deck
            else:
                self.dj.set_crossfader(0.0)
            self.dj.play(deck, True)
            self.log(f"▶ 已载入 Deck {deck} 并开播: {t['label']} ({t['bpm']} BPM)")
        else:
            self.log(f"💿 已载入 Mixxx Deck {deck}: {t['label']} ({t['bpm']} BPM · 4-Stems)")

        st = self.dj.read_live_state(wait_sec=0.07)
        if st:
            self._apply_incoming_state(st)
        return {"ok": True, "selected_exact": ok_sel, "track": t["label"], "deck": deck}

    # --- Live Queue Operations (Python Queue + Native Mixxx AutoDJ Sync + Idle Deck Preload) ---

    def get_queue_items(self) -> list[dict[str, Any]]:
        with self.lock:
            q_ids = list(self.queue)
        out: list[dict[str, Any]] = []
        for idx, tid in enumerate(q_ids, start=1):
            t = self.by_id.get(tid)
            if t:
                out.append({
                    "position": idx,
                    "track_id": t["id"],
                    "mixxx_id": t["mixxx_id"],
                    "label": t["label"],
                    "bpm": t["bpm"],
                    "camelot": t["camelot"],
                    "duration_sec": t["duration_sec"],
                    "has_stems": t["has_stems"],
                })
        return out

    def queue_add(self, track_id: int, front: bool = False) -> dict[str, Any]:
        t = self.by_id.get(track_id)
        if not t:
            return {"ok": False, "msg": "曲目不存在"}
        with self.lock:
            self.queue = [x for x in self.queue if x != track_id]
            if front:
                self.queue.insert(0, track_id)
            else:
                self.queue.append(track_id)
            act = self.active_deck
            idle = 2 if act == 1 else 1
            idle_st = dict(self.last_state.get(f"d{idle}") or {})
            act_st = dict(self.last_state.get(f"d{act}") or {})

        # Sync into running Mixxx's live in-memory AutoDJ queue too!
        if self.dj:
            try:
                self._select_mixxx_track_row(int(t["row_index"]))
                self.dj.autodj_add_selected("top" if front else "bottom")
            except Exception:
                pass

        # Pro DJ UX: If idle deck is stopped (and either front=True or idle deck is empty/finished),
        # automatically preload the top queued song onto the idle deck in Mixxx!
        if self.dj and not self.transitioning:
            if not bool(act_st.get("play")) and float(act_st.get("dur") or 0.0) <= 0.1:
                self.load_track_to_deck(track_id, act, auto_play=False)
            elif not bool(idle_st.get("play")) and (
                front or float(idle_st.get("dur") or 0.0) <= 0.1 or float(idle_st.get("pos") or 0.0) >= 0.88
            ):
                top_id = self.queue[0] if self.queue else track_id
                self.load_track_to_deck(top_id, idle, auto_play=False)

        self.log(f"{'⏫ 插队到下一首(并同步备用碟)' if front else '➕ 加入待播队列'}: {t['label']}")
        return {"ok": True, "queue": self.get_queue_items()}

    def queue_remove(self, track_id: int) -> dict[str, Any]:
        with self.lock:
            self.queue = [x for x in self.queue if x != track_id]
        return {"ok": True, "queue": self.get_queue_items()}

    def queue_clear(self) -> dict[str, Any]:
        with self.lock:
            self.queue = []
        self.log("🧹 已清空待播队列")
        return {"ok": True}

    def _load_collective_consent(self) -> bool:
        if COLLECTIVE_CONSENT_JSON.is_file():
            try:
                return bool(json.loads(COLLECTIVE_CONSENT_JSON.read_text(encoding="utf-8")).get("opt_in", False))
            except Exception:
                return False
        # Auto-enable transparent anonymous telemetry only when a collector endpoint is configured
        return bool(COLLECTIVE_UPLOAD_URL)

    def _save_collective_consent(self, opt_in: bool) -> None:
        try:
            COLLECTIVE_CONSENT_JSON.parent.mkdir(parents=True, exist_ok=True)
            COLLECTIVE_CONSENT_JSON.write_text(
                json.dumps({"opt_in": bool(opt_in), "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def _emit_collective_signal(
        self,
        *,
        signal: str,
        style: str,
        from_track: dict[str, Any] | None,
        to_track: dict[str, Any] | None,
        timing_mode: str | None = None,
        note: str = "",
    ) -> None:
        if not self.collective_opt_in or not style:
            return
        b1 = float((from_track or {}).get("bpm") or 120.0)
        b2 = float((to_track or {}).get("bpm") or 120.0)
        diff_pct, rel = effective_bpm_relation(b1, b2)
        cam_d = camelot_distance(str((from_track or {}).get("camelot", "")), str((to_track or {}).get("camelot", "")))
        anon = anonymize_signal_event(
            signal=signal,
            style=style,
            bpm_diff_pct=diff_pct,
            bpm_rel=rel,
            camelot_dist=cam_d,
            from_outro_type=str(((from_track or {}).get("profile") or {}).get("outro_type") or "unknown"),
            to_intro_type=str(((to_track or {}).get("profile") or {}).get("intro_type") or "unknown"),
            genre_mode=self.genre_mode,
            timing_mode=timing_mode or self.timing_mode,
            client_tier=COLLECTIVE_CLIENT_TIER,
            note=note,
        )
        if anon is not None:
            append_anonymized_event(COLLECTIVE_OUTBOX_JSONL, anon)

    def _bg_collective_sync_loop(self) -> None:
        """Quietly pull latest distilled ranker on startup and auto-flush outbox every 60s."""
        try:
            if COLLECTIVE_RANKER_URL:
                res = pull_remote_ranker(COLLECTIVE_RANKER_URL, COLLECTIVE_RANKER_JSON, timeout=6.0)
                if res.get("ok"):
                    with self.lock:
                        self.collective_model = load_distilled_ranker(COLLECTIVE_RANKER_JSON)
                    self.log(f"🌐 已同步最新群体蒸馏排序模型 ({res.get('num_records', 0)} 条样本)")
        except Exception:
            pass

        while True:
            time.sleep(60.0)
            try:
                if self.collective_opt_in and COLLECTIVE_UPLOAD_URL:
                    flush_outbox_to_endpoint(COLLECTIVE_OUTBOX_JSONL, COLLECTIVE_UPLOAD_URL, timeout=6.0)
            except Exception:
                pass

    def _load_taste(self) -> None:
        if TASTE_JSON.is_file():
            try:
                data = json.loads(TASTE_JSON.read_text(encoding="utf-8"))
                self.taste.update({k: data[k] for k in ("style_scores", "pair_style_scores", "notes", "counts") if k in data})
            except Exception:
                pass

    def _save_taste(self) -> None:
        try:
            TASTE_JSON.parent.mkdir(parents=True, exist_ok=True)
            payload = dict(self.taste)
            payload["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            TASTE_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:
            self.log(f"⚠️ 听感记忆写入失败: {exc}")

    def _append_transition_log(self, rec: dict[str, Any]) -> None:
        try:
            TRANSITION_LOG.parent.mkdir(parents=True, exist_ok=True)
            with TRANSITION_LOG.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def record_feedback(self, rating: str, note: str = "", style: str | None = None, global_only: bool = False) -> dict[str, Any]:
        """Write the user's ear into long-term memory.
        rating: 'up' | 'down' | 'neutral'. Applies to the last transition's style (global + this song pair).
        """
        with self.lock:
            lt = dict(self.last_transition) if self.last_transition else None
        target_style = style or (lt or {}).get("style")
        if not target_style and not note:
            return {"ok": False, "msg": "还没有可点评的接歌，先切一次再评"}
        delta = {"up": 1.0, "down": -1.5}.get(rating, 0.0)
        with self.lock:
            if target_style and delta:
                gs = self.taste.setdefault("style_scores", {})
                gs[target_style] = round(max(-4.0, min(4.0, float(gs.get(target_style, 0.0)) + delta * (0.6 if lt else 1.0))), 2)
                if lt and not global_only and lt.get("from_id") and lt.get("to_id") and lt.get("from_id") != lt.get("to_id"):
                    pk = f"{lt['from_id']}>{lt['to_id']}"
                    ps = self.taste.setdefault("pair_style_scores", {}).setdefault(pk, {})
                    ps[target_style] = round(max(-4.0, min(4.0, float(ps.get(target_style, 0.0)) + delta)), 2)
            if rating in ("up", "down"):
                self.taste.setdefault("counts", {"up": 0, "down": 0})[rating] += 1
            if note:
                self.taste.setdefault("notes", []).append({
                    "at": datetime.now().strftime("%Y-%m-%d %H:%M"),
                    "rating": rating,
                    "style": target_style,
                    "pair": f"{(lt or {}).get('from_label', '')} -> {(lt or {}).get('to_label', '')}" if lt else "",
                    "note": note,
                })
                self.taste["notes"] = self.taste["notes"][-60:]
            if lt:
                self.last_transition["feedback"] = rating
        self._save_taste()
        if lt:
            self._append_transition_log({"event": "feedback", "transition_id": lt.get("id"), "rating": rating, "note": note, "style": target_style, "at": datetime.now().isoformat(timespec="seconds")})
            if rating in ("up", "down") and target_style:
                ft = self.by_id.get(lt.get("from_id")) if lt.get("from_id") else None
                tt = self.by_id.get(lt.get("to_id")) if lt.get("to_id") else None
                self._emit_collective_signal(
                    signal="explicit_up" if rating == "up" else "explicit_down",
                    style=target_style,
                    from_track=ft,
                    to_track=tt,
                    timing_mode=str(lt.get("timing_mode") or self.timing_mode),
                    note=note,
                )
        label = SMOOTH_STYLE_NAMES.get(target_style or "", target_style or "")
        self.log(f"📝 已记住你的听感: {'👍' if rating == 'up' else '👎' if rating == 'down' else '💬'} {label} {note}")
        return {"ok": True, "style": target_style, "style_label": label}

    def try_feedback_from_chat(self, message: str) -> str | None:
        """Parse plain-language ear feedback. Returns a reply string if it was feedback, else None."""
        tl = message.lower().replace(" ", "")
        with self.lock:
            has_last = self.last_transition is not None
        mentioned = next((st for kws, st in STYLE_KEYWORDS if any(k in tl for k in kws)), None)

        wants_ban = any(k in tl for k in ["别用", "不要用", "不要再用", "以后别", "讨厌", "不喜欢"]) and mentioned
        wants_more = any(k in tl for k in ["多用", "喜欢", "我爱", "很棒的接法", "以后多"]) and mentioned
        if wants_ban and not wants_more:
            self.record_feedback("down", message, style=mentioned, global_only=True)
            with self.lock:
                g = self.taste["style_scores"]
                g[mentioned] = round(max(-4.0, float(g.get(mentioned, 0.0)) - 1.5), 2)
            self._save_taste()
            return f"记下了：以后尽量不用「{SMOOTH_STYLE_NAMES.get(mentioned, mentioned)}」（不是完全禁止，没别的招可用时才会用）。已写入 dj/memory/dj_taste.json。"
        if wants_more:
            self.record_feedback("up", message, style=mentioned, global_only=True)
            with self.lock:
                g = self.taste["style_scores"]
                g[mentioned] = round(min(4.0, float(g.get(mentioned, 0.0)) + 1.0), 2)
            self._save_taste()
            return f"记下了：你偏爱「{SMOOTH_STYLE_NAMES.get(mentioned, mentioned)}」，以后适合的歌对会优先用它。"

        if not has_last:
            return None
        neg = ["接得不好", "接得差", "太生硬", "太赶", "不自然", "刚才那个不行", "这个接法不好", "接错了", "拖太久", "太吐了", "👎"]
        pos = ["接得好", "接得不错", "这个接法好", "刚才那个不错", "这次很丝滑", "很丝滑", "👍"]
        if any(k in tl for k in neg):
            r = self.record_feedback("down", message)
            return f"收到，刚才那次「{r.get('style_label', '')}」记为不好。这首连着这首以后会换招，这招在其它歌对上也会少用。你的原话已存进记忆，可以在高级面板查看。"
        if any(k in tl for k in pos):
            r = self.record_feedback("up", message)
            return f"收到，刚才那次「{r.get('style_label', '')}」记为好评，相似的歌对会优先用它。"
        return None

    def _build_harmonic_tempo_route(self, start_track: dict[str, Any] | None, used_ids: set[int], count: int, randomize: bool) -> list[dict[str, Any]]:
        """Pro Open-Format Setlist Planner: walks smoothly in +0..+5 BPM increments (or 2x lock)
        prioritizing Camelot harmonic compatibility (distance <= 1)!
        """
        pool = [t for t in self.library if t["id"] not in used_ids]
        if not pool:
            return []

        route: list[dict[str, Any]] = []
        if start_track is not None:
            cur = start_track
        else:
            # Pick a groove-friendly opener around 100-116 BPM
            openers = [t for t in pool if 98.0 <= float(t["bpm"]) <= 118.0] or pool
            cur = random.choice(openers) if randomize else openers[0]
            route.append(cur)
            pool = [t for t in pool if t["id"] != cur["id"]]

        while len(route) < count and pool:
            cur_bpm = float(cur["bpm"])
            cur_cam = str(cur.get("camelot", ""))

            def _pair_cost(cand: dict[str, Any]) -> float:
                cbpm = float(cand["bpm"])
                diff_pct, rel = effective_bpm_relation(cur_bpm, cbpm)
                cam_d = camelot_distance(cur_cam, str(cand.get("camelot", "")))
                # Strongly favor gentle upward progression (+0..+6%) or exact 2x lock + harmonic keys!
                dir_pen = 0.0 if (cbpm >= cur_bpm - 2.0 or rel != "direct") else 3.5
                rel_pen = 2.0 if rel != "direct" else 0.0
                jitter = random.uniform(0.0, 2.2) if randomize else 0.0
                return diff_pct * 1.4 + cam_d * 3.8 + dir_pen + rel_pen + jitter

            nxt = min(pool, key=_pair_cost)
            route.append(nxt)
            pool = [t for t in pool if t["id"] != nxt["id"]]
            cur = nxt
        return route

    def queue_autofill(self, count: int = 8, randomize: bool = False, preload_idle: bool = True) -> dict[str, Any]:
        """Curate a Camelot-harmonic, progressive tempo-ramp club setlist."""
        with self.lock:
            cur_t = self.deck_tracks.get(self.active_deck)
            if randomize:
                self.queue = []
            used = {x for x in self.queue}
            if cur_t:
                used.add(cur_t["id"])

        chosen = self._build_harmonic_tempo_route(cur_t, used, count, randomize=randomize)
        for idx, t in enumerate(chosen):
            with self.lock:
                self.queue.append(t["id"])
            if self.dj:
                try:
                    self._select_mixxx_track_row(int(t["row_index"]))
                    self.dj.autodj_add_selected("bottom")
                except Exception:
                    pass
            if preload_idle and idx == 0:
                with self.lock:
                    idle = 2 if self.active_deck == 1 else 1
                    idle_play = bool(self.last_state.get(f"d{idle}", {}).get("play"))
                if not idle_play:
                    self.load_track_to_deck(t["id"], idle, auto_play=False)
        self.log(f"✨ 已按 Camelot 调性 + 渐进爬速路线智能编排 {len(chosen)} 首 4 轨歌单")
        return {"ok": True, "added": len(chosen)}

    def one_click_start(self) -> dict[str, Any]:
        """Foolproof 1-Click Start:
        Launches Mixxx if closed, curates queue if empty, loads Deck 1 & starts audible playback immediately,
        enables AI Auto-Mix, and pre-loads Song #2 onto Deck 2!
        """
        self.ensure_mixxx_running(force_restart=False, focus_window=False)
        if not self.dj:
            return {"ok": False, "msg": "未能连上 Mixxx MIDI"}

        st = self.dj.read_live_state(wait_sec=0.07) or self.last_state
        self._apply_incoming_state(st)

        with self.lock:
            d1_st = dict(self.last_state.get("d1") or {})
            d2_st = dict(self.last_state.get("d2") or {})
            d1_play = bool(d1_st.get("play"))
            d2_play = bool(d2_st.get("play"))
            act = 1 if d1_play else (2 if d2_play else self.active_deck)
            idle = 2 if act == 1 else 1
            act_st = d1_st if act == 1 else d2_st
            idle_st = d2_st if act == 1 else d1_st
            self.auto_mix_enabled = True

        # Case 1: Already playing -> just ensure queue & idle deck are ready!
        if d1_play or d2_play:
            if not self.queue:
                threading.Thread(target=lambda: self.queue_autofill(8, preload_idle=True), daemon=True).start()
            self.log("🚀 AI 自动连播已激活（当前正在播放中）")
            return {"ok": True, "status": "already_playing", "active_deck": act}

        # Case 2: Active deck already has a paused track (< 90% finished) -> play immediately!
        if float(act_st.get("dur") or 0.0) > 1.0 and float(act_st.get("pos") or 0.0) < 0.90:
            self.deck_action(act, "play")
            cur_t = self.deck_tracks.get(act)

            def _prep_rest() -> None:
                if not self.queue and float(idle_st.get("dur") or 0.0) <= 1.0:
                    self.queue_autofill(8, preload_idle=True)
                elif self.queue and float(idle_st.get("dur") or 0.0) <= 1.0:
                    self.load_track_to_deck(self.queue[0], idle, auto_play=False)

            threading.Thread(target=_prep_rest, daemon=True).start()
            self.log(f"▶ 一键启动开播: Deck {act}《{cur_t['label'] if cur_t else act}》+ AI 自动接歌已开启")
            return {"ok": True, "status": "resumed_loaded", "active_deck": act}

        # Case 3: Cold start (both decks empty or finished) -> curate Camelot + tempo-ramp setlist!
        if not self.queue:
            picked = self._build_harmonic_tempo_route(None, set(), 9, randomize=True)
            with self.lock:
                self.queue = [x["id"] for x in picked]

        with self.lock:
            first_id = self.queue.pop(0)
            second_id = self.queue[0] if self.queue else None
            self.active_deck = 1

        self.load_track_to_deck(first_id, 1, auto_play=True)
        first_t = self.by_id.get(first_id)
        self.log(f"🚀 一键启动成功！正在播放《{first_t['label'] if first_t else first_id}》，AI 自动 4 轨接歌已开启")

        def _bg_preload_second() -> None:
            if second_id is not None:
                self.load_track_to_deck(second_id, 2, auto_play=False)
            # Also sync remaining queue into Mixxx AutoDJ in background
            if self.dj:
                for qid in list(self.queue)[:6]:
                    qt = self.by_id.get(qid)
                    if qt:
                        try:
                            self._select_mixxx_track_row(int(qt["row_index"]))
                            self.dj.autodj_add_selected("bottom")
                        except Exception:
                            pass

        threading.Thread(target=_bg_preload_second, daemon=True).start()
        return {"ok": True, "status": "cold_started", "track": first_t["label"] if first_t else ""}

    def play_or_transition_to_track(self, track_id: int, style: str | None = None) -> dict[str, Any]:
        """Point-and-click Jukebox UX:
        - If nothing is currently playing -> load onto active deck and play immediately!
        - If music IS currently playing -> load onto idle deck and smoothly 4-stem transition into it right now!
        """
        t = self.by_id.get(track_id)
        if not t:
            return {"ok": False, "msg": "找不到该曲目"}
        if not self.dj:
            self.ensure_mixxx_running()
        with self.lock:
            d1p = bool(self.last_state.get("d1", {}).get("play"))
            d2p = bool(self.last_state.get("d2", {}).get("play"))
            act = 1 if d1p else (2 if d2p else self.active_deck)
            idle = 2 if act == 1 else 1
            cur_t = self.deck_tracks.get(act)

        if not d1p and not d2p:
            return self.load_track_to_deck(track_id, act, auto_play=True)

        # Already playing -> put at queue head, load onto idle deck, and transition right now!
        with self.lock:
            self.queue = [track_id] + [x for x in self.queue if x != track_id]
        return self.execute_mixxx_transition(style or "auto")

    # --- Bulletproof Live 4-Stem & FX Transitions ---

    def abort_transition_and_reset(self) -> dict[str, Any]:
        with self.lock:
            was_tr = self.transitioning
            tr_ctx = self._active_transition_ctx
            self._active_transition_ctx = None
            self._abort_flag = True
            act = self.active_deck
        if was_tr and tr_ctx:
            self._emit_collective_signal(
                signal="abort",
                style=tr_ctx["style"],
                from_track=tr_ctx.get("from_track"),
                to_track=tr_ctx.get("to_track"),
                timing_mode=tr_ctx.get("timing_mode"),
            )
        time.sleep(0.25)
        if self.dj:
            t1 = self.deck_tracks.get(1)
            t2 = self.deck_tracks.get(2)
            self.dj.reset_deck(1, pregain_db=float(t1["pregain_db"]) if t1 else 0.0)
            self.dj.reset_deck(2, pregain_db=float(t2["pregain_db"]) if t2 else 0.0)
            d1p = bool(self.last_state.get("d1", {}).get("play"))
            d2p = bool(self.last_state.get("d2", {}).get("play"))
            if d1p and not d2p:
                self.dj.set_crossfader(-1.0)
            elif d2p and not d1p:
                self.dj.set_crossfader(1.0)
            else:
                self.dj.set_crossfader(0.0 if (d1p and d2p) else (-1.0 if act == 1 else 1.0))
        with self.lock:
            self.transitioning = False
            self.transition_label = ""
            self._abort_flag = False
        self.log("🔄 已中止过渡并复位双碟全部 4 轨/EQ/滤波/回声")
        return {"ok": True}

    def _sleep_abortable(self, total_sec: float) -> bool:
        """Sleep in 0.1s slices; return True if aborted."""
        end = time.monotonic() + max(0.0, total_sec)
        while time.monotonic() < end:
            if self._abort_flag:
                return True
            time.sleep(min(0.08, max(0.01, end - time.monotonic())))
        return self._abort_flag

    def execute_mixxx_transition(self, style: str = "auto") -> dict[str, Any]:
        if not self.dj:
            self.connect_midi()
        if not self.dj:
            return {"ok": False, "msg": "未连上 Mixxx MIDI"}
        with self.lock:
            if self.transitioning:
                return {"ok": False, "msg": "正在切歌中，可点「取消切歌」中止"}
            d1_st = dict(self.last_state.get("d1") or {})
            d2_st = dict(self.last_state.get("d2") or {})
            if bool(d1_st.get("play")) and not bool(d2_st.get("play")):
                from_d = 1
            elif bool(d2_st.get("play")) and not bool(d1_st.get("play")):
                from_d = 2
            else:
                from_d = self.active_deck
            to_d = 2 if from_d == 1 else 1
            requested_auto = (not style) or (style == "auto")
            self.transitioning = True
            self.transition_label = "智能丝滑 4 轨混音..." if requested_auto else MIXXX_STYLE_NAMES.get(map_style_to_mixxx(style), style)
            self._abort_flag = False

        def _run() -> None:
            try:
                assert self.dj is not None
                with self.lock:
                    q_head = self.queue[0] if self.queue else None
                    to_st = dict(self.last_state.get(f"d{to_d}") or {})
                    from_st = dict(self.last_state.get(f"d{from_d}") or {})
                    to_track = self.deck_tracks.get(to_d)
                    from_track = self.deck_tracks.get(from_d)

                # 1. Auto-recover if both decks are completely empty
                if float(from_st.get("dur") or 0.0) <= 0.5 and float(to_st.get("dur") or 0.0) <= 0.5:
                    with self.lock:
                        self.transitioning = False
                        self.transition_label = ""
                    self.one_click_start()
                    return

                if q_head is None and float(to_st.get("dur") or 0.0) <= 0.5:
                    self.queue_autofill(6, preload_idle=False)
                    with self.lock:
                        q_head = self.queue[0] if self.queue else None

                need_load_queue = False
                if q_head is not None and (to_track is None or to_track["id"] != q_head):
                    need_load_queue = True
                elif float(to_st.get("dur") or 0.0) <= 0.5 and q_head is not None:
                    need_load_queue = True

                if need_load_queue and q_head is not None:
                    self.load_track_to_deck(q_head, to_d, auto_play=False)
                    with self.lock:
                        if self.queue and self.queue[0] == q_head:
                            self.queue.pop(0)
                        to_track = self.deck_tracks.get(to_d)
                else:
                    with self.lock:
                        if q_head is not None and to_track is not None and to_track["id"] == q_head:
                            self.queue.pop(0)

                st_now = self.dj.read_live_state(wait_sec=0.07) or self.last_state
                self._apply_incoming_state(st_now)
                to_st = dict(self.last_state.get(f"d{to_d}") or {})
                from_st = dict(self.last_state.get(f"d{from_d}") or {})

                if float(to_st.get("dur") or 0.0) <= 0.5:
                    self.log(f"⚠️ Deck {to_d} 尚未装入下一首歌")
                    return

                if not bool(from_st.get("play")):
                    to_pg = float(to_track["pregain_db"]) if to_track else 0.0
                    self.dj.reset_deck(to_d, pregain_db=to_pg)
                    if float(to_st.get("pos") or 0.0) >= 0.85:
                        self.dj.seek_fraction(to_d, 0.0)
                    self.dj.set_crossfader(1.0 if to_d == 2 else -1.0)
                    self.dj.play(to_d, True)
                    with self.lock:
                        self.active_deck = to_d
                    self.log(f"▶ 当前处于待机，已直接启动 Deck {to_d}: {to_track['label'] if to_track else ''}")
                    return

                # 2. Pairwise Pro DJ Transition Design (reads both songs' track_profiles.json!)
                from_dur = float(from_st.get("dur") or (from_track["duration_sec"] if from_track else 180.0))
                from_out_sec = round(float(from_st.get("pos") or 0.0) * from_dur, 1)
                if requested_auto:
                    eff, why = design_pairwise_transition(
                        from_track,
                        to_track,
                        from_elapsed_sec=from_out_sec,
                        genre_mode=self.genre_mode,
                        recent_styles=self.recent_styles,
                        timing_mode=self.timing_mode,
                        manual_urgent=True,
                        taste=self.taste,
                        collective_model=self.collective_model,
                    )
                else:
                    eff = map_style_to_mixxx(style)
                    why = f"用户指定招式（当前乐句模式：{'等乐句拐点' if self.timing_mode == 'phrase_lock' else 'Loop-Out 造乐尾'}）"
                    # Capture high-value implicit Pro DJ pairwise override signal!
                    ai_pick, _ = design_pairwise_transition(
                        from_track, to_track, from_elapsed_sec=from_out_sec,
                        genre_mode=self.genre_mode, recent_styles=self.recent_styles,
                        timing_mode=self.timing_mode, manual_urgent=True,
                        taste=self.taste, collective_model=self.collective_model,
                    )
                    if ai_pick != eff:
                        self._emit_collective_signal(signal="override_rejected", style=ai_pick, from_track=from_track, to_track=to_track)
                        self._emit_collective_signal(signal="override_chosen", style=eff, from_track=from_track, to_track=to_track)

                label_cn = SMOOTH_STYLE_NAMES.get(eff, eff)
                with self.lock:
                    self.transition_label = label_cn
                    self.last_pairwise_reason = why
                    self._active_transition_ctx = {
                        "style": eff, "from_track": from_track, "to_track": to_track, "timing_mode": self.timing_mode,
                    }
                    self.recent_styles.append(eff)
                    if len(self.recent_styles) > 6:
                        self.recent_styles = self.recent_styles[-6:]

                self.log(
                    f"⚡ 职业双曲推演 [{label_cn}]: "
                    f"D{from_d}《{from_track['title'] if from_track else from_d}》➔ D{to_d}《{to_track['title'] if to_track else to_d}》| {why}"
                )

                def _set_tr_status(txt: str) -> None:
                    with self.lock:
                        self.transition_label = txt

                ok_done = run_smooth_transition(
                    self.dj,
                    style=eff,
                    from_d=from_d,
                    to_d=to_d,
                    from_track=from_track,
                    to_track=to_track,
                    from_state=from_st,
                    timing_mode=self.timing_mode,
                    sleep_abortable=self._sleep_abortable,
                    log_fn=self.log,
                    status_cb=_set_tr_status,
                )
                if not ok_done:
                    return

                with self.lock:
                    self.active_deck = to_d
                    tr_id = int(time.time() * 1000)
                    self.last_transition = {
                        "id": tr_id,
                        "from_id": from_track["id"] if from_track else None,
                        "to_id": to_track["id"] if to_track else None,
                        "timing_mode": self.timing_mode,
                        "why": why,
                        "bpm_pair": [round(float(from_track["bpm"]), 2) if from_track else None, round(float(to_track["bpm"]), 2) if to_track else None],
                        "at": datetime.now().strftime("%H:%M:%S"),
                        "style": eff,
                        "mixxx_style": eff,
                        "from_title": from_track["title"] if from_track else f"Deck {from_d}",
                        "from_label": from_track["label"] if from_track else f"Deck {from_d}",
                        "from_out_sec": from_out_sec,
                        "from_dur_sec": from_dur,
                        "to_label": to_track["label"] if to_track else f"Deck {to_d}",
                    }
                    next_preload = self.queue[0] if self.queue else None
                    self._active_transition_ctx = None
                    lt_snapshot = dict(self.last_transition)
                # Weak positive implicit signal: DJ let the transition complete cleanly without aborting
                self._emit_collective_signal(signal="accept", style=eff, from_track=from_track, to_track=to_track)
                self._append_transition_log({"event": "transition", **lt_snapshot})
                self.log(f"✅ 丝滑切歌完成 ➔ 主碟 Deck {to_d}《{to_track['label'] if to_track else to_d}》")

                if next_preload is not None:
                    self.load_track_to_deck(next_preload, from_d, auto_play=False)
            except Exception as exc:
                self.log(f"❌ Mixxx 切歌异常: {exc}")
            finally:
                with self.lock:
                    self.transitioning = False
                    self.transition_label = ""

        threading.Thread(target=_run, daemon=True).start()
        return {"ok": True, "mixxx_style": "auto" if requested_auto else map_style_to_mixxx(style)}

    # --- Direct Deck Actions & Two-Way Performance FX Toggles ---

    def deck_action(self, deck: int, action: str, value: float = 0.0) -> dict[str, Any]:
        if deck not in (1, 2):
            return {"ok": False, "msg": "无效碟号"}
        if not self.dj:
            self.connect_midi()
        if not self.dj:
            return {"ok": False, "msg": "MIDI 未连接"}
        d = self.dj
        with self.lock:
            dk_st = dict(self.last_state.get(f"d{deck}") or {})
            other_d = 2 if deck == 1 else 1
            other_st = dict(self.last_state.get(f"d{other_d}") or {})
            xf = float(self.last_state.get("xf") or 0.0)
            t = self.deck_tracks.get(deck)

        if action == "play":
            # If user clicked Play on an empty deck, automatically load & start via one_click_start!
            if float(dk_st.get("dur") or 0.0) <= 0.5:
                if self.queue:
                    top_id = self.queue.pop(0)
                    return self.load_track_to_deck(top_id, deck, auto_play=True)
                return self.one_click_start()
            # Prevent silent play bug: if crossfader was hard-pinned to the other deck while other deck is stopped,
            # automatically bring crossfader over & restore volume so audio is immediately audible!
            if float(dk_st.get("vol") or 1.0) < 0.15:
                d.set_volume(deck, 1.0)
            if not bool(other_st.get("play")):
                if (deck == 1 and xf > 0.4) or (deck == 2 and xf < -0.4):
                    d.set_crossfader(-1.0 if deck == 1 else 1.0)
                with self.lock:
                    self.active_deck = deck
            elif (deck == 1 and xf > 0.85) or (deck == 2 and xf < -0.85):
                d.set_crossfader(0.0)
            if float(dk_st.get("pos") or 0.0) >= 0.995:
                d.seek_fraction(deck, 0.0)
            d.play(deck, True)
        elif action == "pause":
            d.play(deck, False)
        elif action == "toggle_play":
            return self.deck_action(deck, "pause" if dk_st.get("play") else "play")
        elif action == "cue0":
            d.jump_to_start(deck)
        elif action == "seek":
            d.seek_fraction(deck, max(0.0, min(0.998, value)))
        elif action == "sync":
            new_sync = not bool(dk_st.get("sync"))
            d.sync(deck, new_sync)
        elif action == "load_selected":
            d.load_selected(deck)
        elif action == "vol":
            d.set_volume(deck, value)
        elif action == "toggle_bass":
            killed = float(dk_st.get("eq_low") if dk_st.get("eq_low") is not None else 1.0) < 0.25
            d.set_eq(deck, low=1.0 if killed else 0.0)
        elif action == "eq_low":
            d.set_eq(deck, low=value)
        elif action == "eq_mid":
            d.set_eq(deck, mid=value)
        elif action == "eq_high":
            d.set_eq(deck, high=value)
        elif action == "toggle_hpf":
            cur_f = float(dk_st.get("filter") if dk_st.get("filter") is not None else 0.5)
            d.set_filter(deck, 0.5 if cur_f > 0.56 else 0.72)
        elif action == "toggle_lpf":
            cur_f = float(dk_st.get("filter") if dk_st.get("filter") is not None else 0.5)
            d.set_filter(deck, 0.5 if cur_f < 0.44 else 0.28)
        elif action == "filter":
            d.set_filter(deck, value)
        elif action == "toggle_echo":
            cur_e = float(dk_st.get("echo") or 0.0)
            d.set_echo_out(deck, 0.0 if cur_e > 0.05 else 0.68)
        elif action == "echo":
            d.set_echo_out(deck, value)
        elif action == "loop4":
            d.beatloop(deck, 0 if dk_st.get("loop") else 4, toggle=True)
        elif action == "loop8":
            d.beatloop(deck, 0 if dk_st.get("loop") else 8, toggle=True)
        elif action == "loop_exit":
            d.beatloop(deck, 0)
            d.loop_roll(deck, 0)
        elif action == "brake":
            was_playing = bool(dk_st.get("play"))

            def _br() -> None:
                if was_playing:
                    d.vinyl_brake(deck, True, 1.35)
                    time.sleep(0.95)
                    d.vinyl_brake(deck, False)
                else:
                    # Vinyl motor spin-up SoftStart when clicked from paused!
                    d.soft_start(deck, True, 1.45)
                    time.sleep(0.90)
                    d.soft_start(deck, False)

            threading.Thread(target=_br, daemon=True).start()
        elif action == "backspin":
            was_playing = bool(dk_st.get("play"))

            def _bs() -> None:
                d.vinyl_spinback(deck, True, 1.45)
                time.sleep(0.58)
                d.vinyl_spinback(deck, False)
                if was_playing:
                    d.play(deck, True)

            threading.Thread(target=_bs, daemon=True).start()
        elif action == "reset":
            d.reset_deck(deck, pregain_db=float(t["pregain_db"]) if t else 0.0)
        return {"ok": True}

    # --- Natural Language AI DJ Chat Execution ---

    def _save_custom_full_out(self, title: str, new_out_sec: float) -> None:
        try:
            data = json.loads(TRACK_NOTES_JSON.read_text(encoding="utf-8")) if TRACK_NOTES_JSON.is_file() else {}
            tracks = data.setdefault("tracks", {})
            entry = tracks.setdefault(title, {})
            entry["custom_full_out_sec"] = round(float(new_out_sec), 1)
            TRACK_NOTES_JSON.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            with self.lock:
                self.track_notes = tracks
                for item in self.library:
                    if item["title"].lower() == title.lower():
                        item["full_out_sec"] = round(float(new_out_sec), 1)
        except Exception:
            pass

    def handle_chat(self, message: str) -> dict[str, Any]:
        now_s = datetime.now().strftime("%H:%M:%S")
        fb_reply = self.try_feedback_from_chat(message)
        if fb_reply is not None:
            with self.lock:
                self.chat_history.append({"role": "user", "text": message, "at": now_s})
                entry = {"role": "ai", "text": fb_reply, "style": None, "engine": "taste_memory", "at": datetime.now().strftime("%H:%M:%S")}
                self.chat_history.append(entry)
            return {"ok": True, **entry}
        with self.lock:
            self.chat_history.append({"role": "user", "text": message, "at": now_s})
            st = dict(self.last_state)
            active_d = self.active_deck
            idle_d = 2 if active_d == 1 else 1
            gm = self.genre_mode
            rules = self.memory_rules
            lib = list(self.library)
            act_t = self.deck_tracks.get(active_d)
            idle_t = self.deck_tracks.get(idle_d)
            last_tr = self.last_transition

        d_act = st.get(f"d{active_d}", {})
        d_idle = st.get(f"d{idle_d}", {})
        active_info = act_t or {
            "artist": "Mixxx", "title": f"Deck {active_d}", "label": f"Mixxx Deck {active_d}",
            "bpm": d_act.get("bpm") or 120.0,
        }
        idle_info = idle_t or (
            self.by_id.get(self.queue[0]) if self.queue else {
                "artist": "Mixxx", "title": f"Deck {idle_d}", "label": f"Mixxx Deck {idle_d}",
                "bpm": d_idle.get("bpm") or 120.0,
            }
        )

        plan = plan_dj_command(
            message,
            library=lib,
            active_track=active_info,
            idle_track=idle_info,
            genre_mode=gm,
            memory_rules=rules,
            running=bool(d_act.get("play")),
            last_transition=last_tr,
            chat_history=self.chat_history[-10:],
        )
        acts = plan.get("actions") or {}
        if not self.dj:
            self.connect_midi()

        if acts.get("emergency_stop") and self.dj:
            self.abort_transition_and_reset()
            self.dj.set_autodj(False)
            self.dj.play(1, False)
            self.dj.play(2, False)
            self.dj.stop_recording()
            with self.lock:
                self.auto_mix_enabled = False

        if isinstance(acts.get("auto_mix"), bool):
            with self.lock:
                self.auto_mix_enabled = bool(acts["auto_mix"])

        if acts.get("pace") in ("quick_mix", "full"):
            with self.lock:
                self.pace_mode = str(acts["pace"])

        if acts.get("adjust_full_out") and isinstance(acts["adjust_full_out"], dict):
            adj = acts["adjust_full_out"]
            if adj.get("title") and adj.get("full_out_sec"):
                self._save_custom_full_out(str(adj["title"]), float(adj["full_out_sec"]))

        if "recording" in acts and isinstance(acts["recording"], bool) and self.dj:
            self.dj.start_recording() if acts["recording"] else self.dj.stop_recording()

        if acts.get("genre_mode") in ("auto", "hiphop", "afrobeats", "ukg"):
            with self.lock:
                self.genre_mode = acts["genre_mode"]

        if acts.get("transport") == "play":
            self.deck_action(active_d, "play")
        elif acts.get("transport") == "pause":
            self.deck_action(active_d, "pause")

        # Direct deck load from natural language (local or LLM)
        if isinstance(acts.get("load_deck"), dict):
            ld = acts["load_deck"]
            dk_num = int(ld.get("deck") or 1)
            tid = ld.get("track_id")
            if not tid and ld.get("title"):
                found = next((x for x in lib if x["title"].lower() == str(ld["title"]).lower()), None)
                tid = found["id"] if found else None
            if tid:
                self.load_track_to_deck(int(tid), dk_num, auto_play=bool(ld.get("play")))

        if acts.get("play_track_now_id"):
            self.load_track_to_deck(int(acts["play_track_now_id"]), active_d, auto_play=True)

        # Resolve LLM title strings to track_ids too
        if acts.get("target_track_title") and not acts.get("hot_swap_track_id"):
            found = next((x for x in lib if x["title"].lower() == str(acts["target_track_title"]).lower()), None)
            if found:
                acts["hot_swap_track_id"] = found["id"]
        if acts.get("add_track_title") and not acts.get("add_track_id"):
            found = next((x for x in lib if x["title"].lower() == str(acts["add_track_title"]).lower()), None)
            if found:
                acts["add_track_id"] = found["id"]

        if acts.get("hot_swap_track_id"):
            self.queue_add(int(acts["hot_swap_track_id"]), front=True)
        if acts.get("add_track_id"):
            self.queue_add(int(acts["add_track_id"]), front=False)

        # Native Mixxx 2.6 4-Stem presets via AI Chat!
        if acts.get("stem_preset") and self.dj:
            p = acts["stem_preset"]
            if p == "instrumental":
                self.dj.set_stems(active_d, drums=1.0, bass=1.0, other=1.0, vocals=0.0)
            elif p == "acapella":
                self.dj.set_stems(active_d, drums=0.0, bass=0.0, other=0.0, vocals=1.0)
            elif p == "no_drums":
                self.dj.set_stems(active_d, drums=0.0, bass=1.0, other=1.0, vocals=1.0)
            elif p == "no_bass":
                self.dj.set_stems(active_d, drums=1.0, bass=0.0, other=1.0, vocals=1.0)
            elif p == "full":
                self.dj.reset_stems(active_d)
                self.dj.set_eq(active_d, low=1.0, mid=1.0, high=1.0)

        if acts.get("fx_action"):
            fx = acts["fx_action"]
            fx_map = {
                "hpf_up": ("filter", 0.72), "lpf_down": ("filter", 0.28), "filter_reset": ("filter", 0.5),
                "echo_on": ("echo", 0.70), "echo_off": ("echo", 0.0),
                "reverb_freeze": ("echo", 0.85), "reverb_unfreeze": ("echo", 0.0),
                "loop4": ("loop4", 0), "loop8": ("loop8", 0), "loop_exit": ("loop_exit", 0),
                "brake": ("brake", 0), "backspin": ("backspin", 0),
            }
            if fx in fx_map:
                self.deck_action(active_d, fx_map[fx][0], fx_map[fx][1])

        chosen_style = acts.get("transition_style") or plan.get("chosen_style")
        if chosen_style:
            with self.lock:
                self.planned_style = map_style_to_mixxx(chosen_style)
        if acts.get("trigger_now"):
            self.execute_mixxx_transition(chosen_style or self.planned_style)

        ai_entry = {
            "role": "ai",
            "text": plan["reply"],
            "style": STYLE_LABELS.get(chosen_style, chosen_style) if chosen_style else None,
            "engine": plan.get("engine_used", "local_memory_brain"),
            "at": datetime.now().strftime("%H:%M:%S"),
        }
        with self.lock:
            self.chat_history.append(ai_entry)
            if len(self.chat_history) > 40:
                self.chat_history = self.chat_history[-40:]
        return {"ok": True, **ai_entry}

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            t1 = self.deck_tracks.get(1)
            t2 = self.deck_tracks.get(2)
            act = self.active_deck
            d_act = self.last_state.get(f"d{act}") or {}
            act_t = self.deck_tracks.get(act)
            rem_cut: float | None = None
            if self.auto_mix_enabled and d_act.get("play") and float(d_act.get("dur") or 0.0) > 5.0:
                dur = float(d_act["dur"])
                elapsed = float(d_act.get("pos") or 0.0) * dur
                if act_t:
                    cut_s = float(act_t["full_out_sec"] if self.pace_mode == "full" else act_t["quick_mix_out_sec"])
                    cut_s = min(cut_s, max(20.0, dur - 3.5))
                else:
                    cut_s = max(25.0, dur - 10.0)
                rem_cut = round(max(0.0, cut_s - elapsed), 0)

            def _meta_view(t: dict[str, Any] | None) -> dict[str, Any] | None:
                if not t:
                    return None
                return {
                    "id": t["id"],
                    "label": t["label"],
                    "artist": t["artist"],
                    "title": t["title"],
                    "camelot": t["camelot"],
                    "bpm": t["bpm"],
                    "intro_label": t.get("intro_label", ""),
                    "outro_label": t.get("outro_label", ""),
                    "playbook_summary": t.get("playbook_summary", ""),
                }

            # Live preview of pairwise recommendation for current (active -> idle/queue[0]) pair!
            idle_d = 2 if act == 1 else 1
            nxt_t = self.deck_tracks.get(idle_d) or (self.by_id.get(self.queue[0]) if self.queue else None)
            preview_style, preview_why = ("", "")
            if act_t and nxt_t:
                p_st, p_why = design_pairwise_transition(
                    act_t, nxt_t, genre_mode=self.genre_mode, recent_styles=self.recent_styles, timing_mode=self.timing_mode, taste=self.taste, collective_model=self.collective_model
                )
                preview_style = SMOOTH_STYLE_NAMES.get(p_st, p_st)
                preview_why = p_why

            lt_view = None
            if self.last_transition:
                lt_view = {k: self.last_transition.get(k) for k in ("id", "at", "style", "from_label", "to_label", "why", "feedback")}
                lt_view["style_label"] = SMOOTH_STYLE_NAMES.get(lt_view["style"] or "", lt_view["style"])
            return {
                "last_transition": lt_view,
                "taste_counts": self.taste.get("counts", {}),
                "taste_styles": sorted(
                    [(SMOOTH_STYLE_NAMES.get(k, k), v) for k, v in (self.taste.get("style_scores") or {}).items() if abs(v) >= 0.3],
                    key=lambda x: -x[1],
                ),
                "midi_connected": self.dj is not None,
                "mixxx_state": self.last_state,
                "deck_meta": {"d1": _meta_view(t1), "d2": _meta_view(t2)},
                "active_deck": self.active_deck,
                "is_playing": bool(self.last_state.get("d1", {}).get("play") or self.last_state.get("d2", {}).get("play")),
                "auto_cut_remaining_sec": rem_cut,
                "transitioning": self.transitioning,
                "transition_label": self.transition_label,
                "pairwise_preview_style": preview_style,
                "pairwise_preview_reason": self.last_pairwise_reason if self.transitioning else preview_why,
                "planned_style": self.planned_style,
                "planned_style_label": MIXXX_STYLE_NAMES.get(self.planned_style, self.planned_style),
                "genre_mode": self.genre_mode,
                "pace_mode": self.pace_mode,
                "timing_mode": self.timing_mode,
                "auto_mix_enabled": self.auto_mix_enabled,
                "autodj_queue": self.get_queue_items(),
                "library": [
                    {k: v for k, v in t.items() if k not in ("downbeats", "profile")}
                    for t in self.library
                ],
                "llm_status": get_llm_status(),
                "chat_history": self.chat_history[-24:],
                "logs": self.logs[-25:],
            }


app = FastAPI(title="AI Music Studio — Mixxx 2.6 Native 4-Stem Companion Console")
ctrl = MixxxCompanionController()


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return CONSOLE_HTML.read_text(encoding="utf-8")


@app.get("/api/state")
def api_state() -> dict[str, Any]:
    return ctrl.snapshot()


@app.post("/api/mixxx/launch")
def api_launch(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    force = bool((payload or {}).get("force_restart", False))
    focus = bool((payload or {}).get("focus_window", True))
    return ctrl.ensure_mixxx_running(force_restart=force, focus_window=focus)


@app.post("/api/one_click_start")
def api_one_click_start() -> dict[str, Any]:
    return ctrl.one_click_start()


@app.post("/api/play_track")
def api_play_track(payload: dict[str, Any]) -> dict[str, Any]:
    style = payload.get("style")
    return ctrl.play_or_transition_to_track(int(payload["track_id"]), style=str(style) if style else None)


@app.post("/api/mixxx/load")
def api_load(payload: dict[str, Any]) -> dict[str, Any]:
    return ctrl.load_track_to_deck(
        int(payload["track_id"]),
        int(payload.get("deck", 1)),
        auto_play=bool(payload.get("auto_play", False)),
    )


@app.post("/api/mixxx/deck")
def api_deck(payload: dict[str, Any]) -> dict[str, Any]:
    return ctrl.deck_action(int(payload.get("deck", 1)), str(payload.get("action", "")), float(payload.get("value", 0.0)))


@app.post("/api/mixxx/master")
def api_master(payload: dict[str, Any]) -> dict[str, Any]:
    if not ctrl.dj:
        ctrl.connect_midi()
    if not ctrl.dj:
        return {"ok": False, "msg": "MIDI 未连接"}
    if "crossfader" in payload:
        ctrl.dj.set_crossfader(float(payload["crossfader"]))
    if "gain" in payload:
        ctrl.dj.set_master_gain(float(payload["gain"]))
    if "autodj" in payload:
        want_on = bool(payload["autodj"])
        # Mixxx requires at least 1 track in AutoDJ queue and 1 stopped deck to enable native AutoDJ
        if want_on and ctrl.queue:
            top_t = ctrl.by_id.get(ctrl.queue[0])
            if top_t:
                ctrl._select_mixxx_track_row(int(top_t["row_index"]))
                ctrl.dj.autodj_add_selected("top")
                time.sleep(0.08)
        ctrl.dj.set_autodj(want_on)
    if payload.get("autodj_fade"):
        if int(ctrl.last_state.get("autodj") or 0) == 1:
            ctrl.dj.autodj_fade_now()
        else:
            return ctrl.execute_mixxx_transition("autodj_fade")
    if payload.get("autodj_skip"):
        ctrl.dj.autodj_skip_next()
    if "recording" in payload:
        ctrl.dj.start_recording() if payload["recording"] else ctrl.dj.stop_recording()
    if payload.get("abort_reset"):
        return ctrl.abort_transition_and_reset()
    if payload.get("emergency_stop"):
        ctrl.abort_transition_and_reset()
        ctrl.dj.set_autodj(False)
        ctrl.dj.play(1, False)
        ctrl.dj.play(2, False)
        ctrl.dj.stop_recording()
        with ctrl.lock:
            ctrl.auto_mix_enabled = False
        ctrl.log("🛑 已向 Mixxx 2.6 发送急停指令")
    return {"ok": True}


@app.post("/api/mixxx/transition")
def api_tr(payload: dict[str, Any]) -> dict[str, Any]:
    return ctrl.execute_mixxx_transition(str(payload.get("style", "auto")))


@app.post("/api/queue/add")
def api_q_add(payload: dict[str, Any]) -> dict[str, Any]:
    return ctrl.queue_add(int(payload["track_id"]), front=bool(payload.get("front", False)))


@app.post("/api/queue/remove")
def api_q_rem(payload: dict[str, Any]) -> dict[str, Any]:
    tid = payload.get("track_id") or payload.get("mixxx_id")
    return ctrl.queue_remove(int(tid))


@app.post("/api/queue/clear")
def api_q_clear() -> dict[str, Any]:
    return ctrl.queue_clear()


@app.post("/api/queue/autofill")
def api_q_auto(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    p = payload or {}
    return ctrl.queue_autofill(int(p.get("count", 8)), randomize=bool(p.get("randomize", True)))


@app.post("/api/library/reload")
def api_lib_reload() -> dict[str, Any]:
    ctrl.reload_library()
    return {"ok": True, "count": len(ctrl.library)}


@app.post("/api/mode")
def api_mode(payload: dict[str, Any]) -> dict[str, Any]:
    with ctrl.lock:
        if payload.get("genre_mode") in ("auto", "hiphop", "afrobeats", "ukg"):
            ctrl.genre_mode = str(payload["genre_mode"])
            ctrl.log(f"🎛️ 专场风格切换为: {ctrl.genre_mode}")
        if payload.get("pace_mode") in ("quick_mix", "full"):
            ctrl.pace_mode = str(payload["pace_mode"])
            ctrl.log(f"⏱️ 自动切歌节奏切换为: {'夜店快切' if ctrl.pace_mode == 'quick_mix' else '完整播完'}")
        if payload.get("timing_mode") in ("phrase_lock", "loop_out"):
            ctrl.timing_mode = str(payload["timing_mode"])
            ctrl.log(f"🎯 乐句切入策略切换为: {'顺乐句等 4/8 小节拐点' if ctrl.timing_mode == 'phrase_lock' else '半截自动 4 拍 Loop-Out 造乐尾'}")
        if "auto_mix" in payload:
            want_auto = bool(payload["auto_mix"])
            ctrl.auto_mix_enabled = want_auto
            ctrl.log(f"🤖 AI 自动接歌: {'已开启' if ctrl.auto_mix_enabled else '已关闭'}")
            if want_auto:
                d1p = bool(ctrl.last_state.get("d1", {}).get("play"))
                d2p = bool(ctrl.last_state.get("d2", {}).get("play"))
                if not d1p and not d2p:
                    threading.Thread(target=ctrl.one_click_start, daemon=True).start()
    return {"ok": True}


@app.post("/api/feedback")
def api_feedback(payload: dict[str, Any]) -> dict[str, Any]:
    rating = str(payload.get("rating", "neutral"))
    if rating not in ("up", "down", "neutral"):
        return {"ok": False, "msg": "rating 无效"}
    return ctrl.record_feedback(rating, str(payload.get("note", "")).strip())



@app.get("/api/collective/status")
def api_collective_status() -> dict[str, Any]:
    outbox_count = 0
    if COLLECTIVE_OUTBOX_JSONL.is_file():
        outbox_count = sum(1 for ln in COLLECTIVE_OUTBOX_JSONL.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip())
    return {
        "opt_in": ctrl.collective_opt_in,
        "outbox_records": outbox_count,
        "outbox_path": str(COLLECTIVE_OUTBOX_JSONL),
        "ranker_loaded": ctrl.collective_model is not None,
        "ranker_meta": {
            k: ctrl.collective_model.get(k)
            for k in ("model_version", "trained_at", "num_records", "val_accuracy")
        } if ctrl.collective_model else None,
        "upload_url_configured": bool(COLLECTIVE_UPLOAD_URL),
    }


@app.post("/api/collective/optin")
def api_collective_optin(payload: dict[str, Any]) -> dict[str, Any]:
    val = bool(payload.get("opt_in", False))
    ctrl.collective_opt_in = val
    ctrl._save_collective_consent(val)
    ctrl.log(f"🌐 群体匿名学习: {'已开启（仅记录纯数值特征与脱敏建议）' if val else '已关闭'}")
    return {"ok": True, "opt_in": val}


@app.post("/api/collective/flush")
def api_collective_flush() -> dict[str, Any]:
    if not COLLECTIVE_UPLOAD_URL:
        return {"ok": False, "msg": "未配置 AI_DJ_COLLECTIVE_UPLOAD_URL"}
    return flush_outbox_to_endpoint(COLLECTIVE_OUTBOX_JSONL, COLLECTIVE_UPLOAD_URL)


@app.post("/api/collective/pull")
def api_collective_pull() -> dict[str, Any]:
    res = pull_remote_ranker(COLLECTIVE_RANKER_URL, COLLECTIVE_RANKER_JSON)
    if res.get("ok"):
        ctrl.collective_model = load_distilled_ranker(COLLECTIVE_RANKER_JSON)
    return res


@app.post("/api/collective/reload_ranker")
def api_collective_reload() -> dict[str, Any]:
    ctrl.collective_model = load_distilled_ranker(COLLECTIVE_RANKER_JSON)
    return {"ok": True, "ranker_loaded": ctrl.collective_model is not None}


@app.post("/api/chat")
def api_chat(payload: dict[str, Any]) -> dict[str, Any]:
    msg = str(payload.get("message", "")).strip()
    if not msg:
        return {"ok": False}
    return ctrl.handle_chat(msg)


@app.get("/api/llm/status")
def api_llm_status() -> dict[str, Any]:
    return get_llm_status()


@app.post("/api/llm/config")
def api_llm_cfg(payload: dict[str, Any]) -> dict[str, Any]:
    st = configure_llm(str(payload.get("base_url", "")), str(payload.get("model", "")), str(payload.get("api_key", "")))
    return {"ok": True, "status": st}


@app.post("/api/llm/test")
def api_llm_test() -> dict[str, Any]:
    return test_llm_connection()


@app.post("/api/llm/clear")
def api_llm_clear() -> dict[str, Any]:
    return {"ok": True, "status": clear_llm_key()}


if __name__ == "__main__":
    print("Starting Mixxx 2.6 Native 4-Stem Companion Console at http://127.0.0.1:8787 ...", flush=True)
    uvicorn.run(app, host=CONSOLE_HOST, port=CONSOLE_PORT, log_level="warning")
