"""Club Live & Native 4-Stem Python MIDI Adapter for Mixxx 2.5+ over loopMIDI (v3).

Provides real-time, deterministic Club DJ control over Mixxx 2.5.6:
  - Deck 1/2 transport, sync, phase snap, 14-bit (~10ms) seek, volume, pregain, 3-band EQ
  - Native 4-Stem control ([ChannelN_Stem1..4]: 1=Drums, 2=Bass, 3=Other, 4=Vocals) volume & mute
  - QuickEffect High/Low-Pass Filter sweep (super1), EffectUnit Echoverb HP (Echo Out)
  - Club Performance FX: Beatloop, Fractional Loop Roll (4->2->1->0.5->0.25), Vinyl Brake, Spinback
  - Live State Telemetry reader from mixxx.log ([AIMusicStudio] STATE {...})
  - Pro Club Stem & Open-Format Transition Routines
"""

from __future__ import annotations

import json
import math
import threading
import time
from pathlib import Path
from typing import Any, Optional

import rtmidi

from config import MIXXX_LOG, MIDI_PORT_SUBSTRING

STEM_NAMES = {"drums": 1, "bass": 2, "other": 3, "vocals": 4}
ROLL_MAP = {0: 0, 0.25: 1, 0.5: 2, 1.0: 3, 2.0: 4, 4.0: 5}


def _clamp_cc(val: float) -> int:
    return max(0, min(127, int(round(val))))


class MixxxController:
    def __init__(self, port_substring: str = MIDI_PORT_SUBSTRING) -> None:
        self._midi_lock = threading.RLock()
        self._state_lock = threading.Lock()
        self._out = rtmidi.MidiOut()
        ports = self._out.get_ports()
        idx = next((i for i, name in enumerate(ports) if port_substring.lower() in name.lower()), None)
        if idx is None:
            raise RuntimeError(f"MIDI port matching {port_substring!r} not found. Available: {ports}")
        self._port_name = ports[idx]
        self._out.open_port(idx)

    def close(self) -> None:
        with self._midi_lock:
            self._out.close_port()

    def __enter__(self) -> "MixxxController":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def cc(self, number: int, value: int) -> None:
        msg = [0xB0, number & 0x7F, _clamp_cc(value)]
        with self._midi_lock:
            self._out.send_message(msg)

    def _base(self, deck: int) -> int:
        if deck not in (1, 2):
            raise ValueError(f"deck must be 1 or 2, got {deck}")
        return 10 if deck == 1 else 20

    def _fx_base(self, deck: int) -> int:
        if deck not in (1, 2):
            raise ValueError(f"deck must be 1 or 2, got {deck}")
        return 40 if deck == 1 else 50

    def _stem_base(self, deck: int) -> int:
        if deck not in (1, 2):
            raise ValueError(f"deck must be 1 or 2, got {deck}")
        return 60 if deck == 1 else 70

    def _perf_base(self, deck: int) -> int:
        if deck not in (1, 2):
            raise ValueError(f"deck must be 1 or 2, got {deck}")
        return 80 if deck == 1 else 90

    # --- Basic Transport & Mixer ---

    def play(self, deck: int, playing: bool = True) -> None:
        self.cc(self._base(deck) + 0, 127 if playing else 0)

    def jump_to_start(self, deck: int) -> None:
        self.cc(self._base(deck) + 1, 127)

    def sync(self, deck: int, enabled: bool = True) -> None:
        self.cc(self._base(deck) + 2, 127 if enabled else 0)

    def set_volume(self, deck: int, volume: float) -> None:
        self.cc(self._base(deck) + 3, volume * 127.0)

    def set_eq(
        self,
        deck: int,
        *,
        low: Optional[float] = None,
        mid: Optional[float] = None,
        high: Optional[float] = None,
    ) -> None:
        base = self._base(deck)
        if low is not None:
            self.cc(base + 4, low * 64.0)
        if mid is not None:
            self.cc(base + 5, mid * 64.0)
        if high is not None:
            self.cc(base + 6, high * 64.0)

    def set_position(self, deck: int, pos: float) -> None:
        self.seek_fraction(deck, pos)

    def seek_fraction(self, deck: int, frac: float) -> None:
        """14-bit precision seek (~10 ms accuracy on a 3-min track)."""
        f = max(0.0, min(0.999, frac))
        val14 = int(round(f * 16383.0))
        hi = (val14 >> 7) & 0x7F
        lo = val14 & 0x7F
        pb = self._perf_base(deck)
        with self._midi_lock:
            self._out.send_message([0xB0, (pb + 3) & 0x7F, hi])
            self._out.send_message([0xB0, (pb + 4) & 0x7F, lo])

    def seek_seconds(self, deck: int, sec: float, duration_sec: float) -> None:
        if duration_sec > 0:
            self.seek_fraction(deck, sec / duration_sec)

    def set_rate(self, deck: int, rate: float) -> None:
        self.cc(self._base(deck) + 8, 64 + rate * 63.0)

    def load_selected(self, deck: int) -> None:
        self.cc(self._base(deck) + 9, 127)

    # --- Open-Format FX, Loop, Pregain, Keylock ---

    def set_filter(self, deck: int, value: float = 0.5) -> None:
        cc_val = 64 if abs(value - 0.5) < 0.005 else _clamp_cc(value * 127.0)
        self.cc(self._fx_base(deck) + 0, cc_val)

    def set_echo_out(self, deck: int, amount: float = 0.0) -> None:
        cc_val = 0 if amount <= 0.005 else max(1, _clamp_cc(amount * 127.0))
        self.cc(self._fx_base(deck) + 1, cc_val)

    def beatloop(self, deck: int, beats: int = 0, toggle: bool = False) -> None:
        if beats == 0:
            self.cc(self._fx_base(deck) + 2, 0)
        elif toggle and beats in (4, 8):
            self.cc(self._fx_base(deck) + 2, 100 + beats)
        else:
            self.cc(self._fx_base(deck) + 2, beats)

    def set_pregain(self, deck: int, gain: float = 1.0) -> None:
        self.cc(self._fx_base(deck) + 3, gain * 64.0)

    def set_pregain_db(self, deck: int, db: float = 0.0) -> None:
        clamped = max(-12.0, min(5.8, db))
        self.set_pregain(deck, math.pow(10.0, clamped / 20.0))

    def set_keylock(self, deck: int, enabled: bool = True) -> None:
        self.cc(self._fx_base(deck) + 4, 127 if enabled else 0)

    def set_quantize(self, deck: int, enabled: bool = True) -> None:
        self.cc(self._fx_base(deck) + 5, 127 if enabled else 0)

    def set_sync_leader(self, deck: int, enabled: bool = True) -> None:
        self.cc(self._fx_base(deck) + 6, 127 if enabled else 0)

    # --- Native 4-Stem Controls (1=Drums, 2=Bass, 3=Other, 4=Vocals) ---

    def _resolve_stem(self, stem: int | str) -> int:
        if isinstance(stem, str):
            return STEM_NAMES[stem.lower()]
        if stem not in (1, 2, 3, 4):
            raise ValueError(f"stem must be 1..4 or name, got {stem}")
        return stem

    def set_stem_volume(self, deck: int, stem: int | str, volume: float) -> None:
        s = self._resolve_stem(stem)
        self.cc(self._stem_base(deck) + (s - 1), volume * 127.0)

    def set_stem_mute(self, deck: int, stem: int | str, muted: bool) -> None:
        s = self._resolve_stem(stem)
        self.cc(self._stem_base(deck) + 4 + (s - 1), 127 if muted else 0)

    def set_stems(
        self,
        deck: int,
        *,
        drums: Optional[float] = None,
        bass: Optional[float] = None,
        other: Optional[float] = None,
        vocals: Optional[float] = None,
    ) -> None:
        """Set any subset of the 4 stems (0.0 automatically mutes cleanly, >0 unmutes & sets volume)."""
        for name, val in [("drums", drums), ("bass", bass), ("other", other), ("vocals", vocals)]:
            if val is None:
                continue
            if val <= 0.005:
                self.set_stem_volume(deck, name, 0.0)
                self.set_stem_mute(deck, name, True)
            else:
                self.set_stem_mute(deck, name, False)
                self.set_stem_volume(deck, name, val)

    def reset_stems(self, deck: int) -> None:
        self.set_stems(deck, drums=1.0, bass=1.0, other=1.0, vocals=1.0)

    # --- Club Live Performance FX ---

    def vinyl_brake(self, deck: int, active: bool = True, factor: float = 1.2) -> None:
        self.cc(self._perf_base(deck) + 0, _clamp_cc(factor * 32.0) if active else 0)

    def vinyl_spinback(self, deck: int, active: bool = True, factor: float = 1.4) -> None:
        self.cc(self._perf_base(deck) + 1, _clamp_cc(factor * 32.0) if active else 0)

    def loop_roll(self, deck: int, beats: float = 0) -> None:
        """beats in {0, 0.25, 0.5, 1, 2, 4}."""
        code = ROLL_MAP.get(float(beats), 0)
        self.cc(self._perf_base(deck) + 2, code)

    def phase_sync(self, deck: int) -> None:
        self.cc(self._perf_base(deck) + 5, 127)

    def soft_start(self, deck: int, active: bool = True, factor: float = 1.4) -> None:
        self.cc(self._perf_base(deck) + 6, _clamp_cc(factor * 32.0) if active else 0)

    def reset_deck(self, deck: int, pregain_db: float = 0.0) -> None:
        self.vinyl_brake(deck, False)
        self.vinyl_spinback(deck, False)
        self.soft_start(deck, False)
        self.loop_roll(deck, 0)
        self.beatloop(deck, 0)
        self.set_eq(deck, low=1.0, mid=1.0, high=1.0)
        self.set_filter(deck, 0.5)
        self.set_echo_out(deck, 0.0)
        self.reset_stems(deck)
        self.set_keylock(deck, True)
        self.set_rate(deck, 0.0)
        self.set_pregain_db(deck, pregain_db)
        self.set_volume(deck, 1.0)

    # --- Master / Recording / Library / AutoDJ / Telemetry ---

    def set_crossfader(self, pos: float) -> None:
        self.cc(30, 64 + pos * 63.0)

    def set_master_gain(self, gain: float = 0.58) -> None:
        self.cc(31, gain * 64.0)

    def start_recording(self) -> None:
        self.cc(32, 127)

    def stop_recording(self) -> None:
        self.cc(32, 0)

    def library_move(self, delta: int) -> None:
        if delta == 0:
            return
        rem = int(delta)
        while rem != 0:
            step = max(-63, min(63, rem))
            self.cc(33, 64 + step)
            rem -= step
            if rem != 0:
                time.sleep(0.015)

    def prep_tracks_view(self) -> None:
        self.cc(37, 1)

    def probe_preview_deck(self) -> None:
        self.cc(37, 2)

    def show_autodj_view(self) -> None:
        self.cc(37, 3)

    def autodj_add_selected(self, mode: str = "bottom") -> None:
        val = 127 if mode == "top" else (64 if mode == "replace" else 10)
        self.cc(38, val)

    def set_autodj(self, enabled: bool) -> None:
        self.cc(34, 127 if enabled else 0)

    def autodj_fade_now(self) -> None:
        self.cc(35, 127)

    def autodj_skip_next(self) -> None:
        self.cc(36, 127)

    def ping(self) -> None:
        self.cc(99, 127)

    def read_live_state(self, wait_sec: float = 0.08) -> dict[str, Any] | None:
        """Thread-safe request for fresh JSON state snapshot from Mixxx."""
        with self._state_lock:
            self.ping()
            time.sleep(wait_sec)
            if not MIXXX_LOG.is_file():
                return None
            try:
                with MIXXX_LOG.open("rb") as f:
                    f.seek(0, 2)
                    size = f.tell()
                    f.seek(max(0, size - 24576))
                    tail = f.read().decode("utf-8", errors="replace")
                marker = "[AIMusicStudio] STATE "
                idx = tail.rfind(marker)
                if idx < 0:
                    return None
                line = tail[idx + len(marker) :].splitlines()[0].strip()
                return json.loads(line)
            except Exception:
                return None

    # --- Pro Club Stem & Open-Format Transition Routines ---

    def _deck_xf(self, deck: int) -> float:
        return -1.0 if deck == 1 else 1.0

    def transition_stem_acapella_bridge(
        self,
        from_deck: int,
        to_deck: int,
        to_pregain_db: float = 0.0,
        overlap_sec: float = 8.0,
        to_start_frac: float = 0.0,
        use_sync: bool = False,
    ) -> None:
        """Signature Club Stem Transition — Acapella Over New Beat:
        1. Strips outgoing deck down to pure Acapella Vocals (mutes Drums+Bass, tucks Other)
           with airy Echoverb HP tail.
        2. Brings incoming deck in as pure Instrumental (Vocals MUTED, Drums+Bass+Other UP!)
           underneath the outgoing singer/rapper.
        3. Sweeps outgoing acapella into Echo decay and unmutes incoming Vocals cleanly on the drop!
        """
        self.reset_deck(to_deck, pregain_db=to_pregain_db)
        self.seek_fraction(to_deck, to_start_frac)
        # Incoming starts instrumental-only (Vocals muted, zero vocal clash!)
        self.set_stems(to_deck, drums=1.0, bass=0.75, other=0.95, vocals=0.0)
        self.set_volume(to_deck, 0.0)
        if use_sync:
            self.sync(to_deck, True)
        self.set_crossfader(0.0)
        self.play(to_deck, True)

        # Immediately strip outgoing beat so outgoing Vocals float cleanly over incoming Drums!
        self.set_stems(from_deck, drums=0.0, bass=0.0, other=0.35, vocals=1.0)
        self.set_echo_out(from_deck, 0.55)

        steps = max(16, int(overlap_sec * 4))
        dt = overlap_sec / steps
        for i in range(1, steps + 1):
            frac = i / steps
            self.set_volume(to_deck, min(1.0, frac / 0.35))
            if frac >= 0.40:
                self.set_stem_volume(to_deck, "bass", 1.0)
            if frac >= 0.55:
                p = (frac - 0.55) / 0.45
                self.set_echo_out(from_deck, 0.55 + 0.30 * p)
                self.set_filter(from_deck, 0.50 + 0.28 * p)
                self.set_volume(from_deck, max(0.0, 1.0 - p))
            time.sleep(dt)

        # Drop incoming vocals in cleanly at full power!
        self.set_stems(to_deck, drums=1.0, bass=1.0, other=1.0, vocals=1.0)
        self.play(from_deck, False)
        self.set_volume(from_deck, 0.0)
        if use_sync:
            self.sync(to_deck, False)
            self.set_rate(to_deck, 0.0)
        time.sleep(1.0)
        self.set_crossfader(self._deck_xf(to_deck))
        self.reset_deck(from_deck)

    def transition_stem_drum_bass_swap(
        self,
        from_deck: int,
        to_deck: int,
        to_pregain_db: float = 0.0,
        overlap_sec: float = 10.0,
        swap_at: float = 0.55,
        to_start_frac: float = 0.0,
        use_sync: bool = False,
    ) -> None:
        """Club 4-Stem Surgical Swap:
        Layers incoming Drums+Other (Bass+Vocals muted!) over outgoing groove, then executes
        simultaneous 4-stem Bass+Vocal Swap right at the phrase boundary!
        """
        self.reset_deck(to_deck, pregain_db=to_pregain_db)
        self.seek_fraction(to_deck, to_start_frac)
        self.set_stems(to_deck, drums=0.9, bass=0.0, other=0.85, vocals=0.0)
        self.set_volume(to_deck, 0.0)
        if use_sync:
            self.sync(to_deck, True)
        self.set_crossfader(0.0)
        self.play(to_deck, True)

        steps = max(20, int(overlap_sec * 4))
        dt = overlap_sec / steps
        swapped = False
        for i in range(1, steps + 1):
            frac = i / steps
            self.set_volume(to_deck, min(1.0, frac / 0.35))
            if not swapped and frac >= swap_at:
                # Surgical 4-stem swap: kill outgoing Bass+Drums, bring incoming full 4 stems!
                self.set_stems(from_deck, drums=0.0, bass=0.0, other=0.5, vocals=0.6)
                self.set_echo_out(from_deck, 0.65)
                self.set_stems(to_deck, drums=1.0, bass=1.0, other=1.0, vocals=1.0)
                swapped = True
            if frac >= swap_at:
                p = (frac - swap_at) / max(0.05, 1.0 - swap_at)
                self.set_filter(from_deck, 0.50 + 0.30 * p)
                self.set_volume(from_deck, max(0.0, 1.0 - p))
            time.sleep(dt)

        self.play(from_deck, False)
        self.set_volume(from_deck, 0.0)
        if use_sync:
            self.sync(to_deck, False)
            self.set_rate(to_deck, 0.0)
        time.sleep(1.0)
        self.set_crossfader(self._deck_xf(to_deck))
        self.reset_deck(from_deck)

    def transition_loop_roll_drop(
        self,
        from_deck: int,
        to_deck: int,
        to_pregain_db: float = 0.0,
        bpm: float = 120.0,
        to_start_frac: float = 0.0,
    ) -> None:
        """Club Peak-Time Build-Up: Accelerating Loop Roll (2 -> 1 -> 0.5 -> 0.25 beats)
        + High-Pass Filter Sweep + Echoverb HP -> SLAM Beat 1 Drop Cut!
        """
        beat_sec = 60.0 / max(70.0, min(170.0, bpm))
        self.reset_deck(to_deck, pregain_db=to_pregain_db)
        self.seek_fraction(to_deck, to_start_frac)
        self.set_volume(to_deck, 1.0)
        self.set_crossfader(self._deck_xf(from_deck))

        # 2-bar (8-beat) accelerating loop roll tension climb
        self.set_filter(from_deck, 0.58)
        self.loop_roll(from_deck, 2.0)
        time.sleep(beat_sec * 2.0)

        self.set_filter(from_deck, 0.66)
        self.loop_roll(from_deck, 1.0)
        time.sleep(beat_sec * 2.0)

        self.set_filter(from_deck, 0.74)
        self.set_echo_out(from_deck, 0.65)
        self.loop_roll(from_deck, 0.5)
        time.sleep(beat_sec * 2.0)

        self.set_filter(from_deck, 0.80)
        self.set_echo_out(from_deck, 0.80)
        self.loop_roll(from_deck, 0.25)
        time.sleep(beat_sec * 2.0)

        # SLAM ON BEAT 1!
        self.play(to_deck, True)
        self.set_crossfader(self._deck_xf(to_deck))
        self.loop_roll(from_deck, 0)
        self.play(from_deck, False)
        self.set_volume(from_deck, 0.0)
        time.sleep(1.0)
        self.reset_deck(from_deck)

    def transition_vinyl_brake_slam(
        self,
        from_deck: int,
        to_deck: int,
        to_pregain_db: float = 0.0,
        brake_sec: float = 1.15,
        to_start_frac: float = 0.0,
    ) -> None:
        """Classic Hip-Hop / Open-Format Vinyl Brake -> Instant Beat-1 Slam!"""
        self.reset_deck(to_deck, pregain_db=to_pregain_db)
        self.seek_fraction(to_deck, to_start_frac)
        self.set_volume(to_deck, 1.0)
        self.set_crossfader(self._deck_xf(from_deck))

        self.set_echo_out(from_deck, 0.45)
        self.vinyl_brake(from_deck, True, factor=1.35)
        time.sleep(brake_sec)

        self.play(to_deck, True)
        self.set_crossfader(self._deck_xf(to_deck))
        self.vinyl_brake(from_deck, False)
        self.play(from_deck, False)
        self.set_volume(from_deck, 0.0)
        time.sleep(0.8)
        self.reset_deck(from_deck)

    def transition_hpf_echo_bass_swap(
        self,
        from_deck: int,
        to_deck: int,
        to_pregain_db: float = 0.0,
        overlap_sec: float = 10.0,
        bass_swap_at: float = 0.65,
        to_start_frac: float = 0.0,
        use_sync: bool = False,
    ) -> None:
        self.reset_deck(to_deck, pregain_db=to_pregain_db)
        self.seek_fraction(to_deck, to_start_frac)
        self.set_eq(to_deck, low=0.0, mid=0.85, high=0.95)
        self.set_volume(to_deck, 0.0)
        if use_sync:
            self.sync(to_deck, True)
        self.set_crossfader(0.0)
        self.play(to_deck, True)

        steps = max(16, int(overlap_sec * 4))
        dt = overlap_sec / steps
        swapped = False
        for i in range(1, steps + 1):
            frac = i / steps
            self.set_volume(to_deck, min(1.0, frac / 0.45))
            if frac >= 0.35:
                self.set_filter(from_deck, 0.5 + 0.30 * ((frac - 0.35) / 0.65))
            if frac >= 0.65:
                self.set_echo_out(from_deck, 0.55 + 0.30 * ((frac - 0.65) / 0.35))
            if not swapped and frac >= bass_swap_at:
                self.set_eq(from_deck, low=0.0)
                self.set_eq(to_deck, low=1.0, mid=1.0, high=1.0)
                swapped = True
            if frac >= 0.60:
                self.set_volume(from_deck, max(0.0, 1.0 - (frac - 0.60) / 0.40))
            time.sleep(dt)

        self.play(from_deck, False)
        self.set_volume(from_deck, 0.0)
        if use_sync:
            self.sync(to_deck, False)
            self.set_rate(to_deck, 0.0)
        time.sleep(1.0)
        self.set_crossfader(self._deck_xf(to_deck))
        self.reset_deck(from_deck)

    def transition_echo_out_atmos(
        self,
        from_deck: int,
        to_deck: int,
        to_pregain_db: float = 0.0,
        fade_sec: float = 6.5,
        to_start_frac: float = 0.0,
    ) -> None:
        self.reset_deck(to_deck, pregain_db=to_pregain_db)
        self.seek_fraction(to_deck, to_start_frac)
        self.set_volume(to_deck, 0.0)
        self.set_crossfader(0.0)
        self.play(to_deck, True)

        steps = max(16, int(fade_sec * 4))
        dt = fade_sec / steps
        for i in range(1, steps + 1):
            frac = i / steps
            self.set_echo_out(from_deck, 0.65 + 0.20 * frac)
            self.set_filter(from_deck, 0.50 + 0.26 * frac)
            self.set_volume(from_deck, max(0.0, 1.0 - frac))
            self.set_volume(to_deck, min(1.0, frac / 0.65))
            time.sleep(dt)

        self.play(from_deck, False)
        self.set_volume(from_deck, 0.0)
        time.sleep(1.0)
        self.set_crossfader(self._deck_xf(to_deck))
        self.reset_deck(from_deck)
