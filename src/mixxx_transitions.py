"""Pro Club Pairwise Phrase-Locked & Master-Synced 4-Stem Transition Engine for Mixxx 2.6.

Upgrades over v5:
  1. True Pairwise Musicology Design: reads BOTH outgoing & incoming tracks' `track_profiles.json`
     (`exact_bpm`, `camelot`, `intro_type`, `outro_type`, `phrase_4_bars`, `phrase_8_bars`, `hot_cues`)
     to choose the musically optimal transition + Back-Timed entry cue for THAT exact pair.
  2. Two Authentic Pro Phrase Timing Modes:
       - `phrase_lock`: waits cleanly for the outgoing track's next 4-bar / 8-bar structural phrase
         boundary (never interrupts mid-sentence!).
       - `loop_out`: when cutting manually mid-verse, locks a clean 4-beat / 8-beat Loop on outgoing
         Beat 1 while gliding outgoing vocals out over 2 beats -> creates an authentic clean drum
         Outro before gliding incoming Beat 1 in!
  3. True Mixxx 2.6 Master Sync + Quantize + 10-Second Invisible Tempo Ramp-Back:
     Works for same-speed (<= 7.5%) AND 2x / 0.5x half/double-time pairs (e.g. 67 <-> 134 BPM),
     then silently S-curve glides `to_d`'s rate back to 0.0 over 10s with Key Lock ON.
  4. New Big-BPM Open-Format `loop_compress_bridge` (4 -> 2 -> 1 -> 0.5 -> 0.25 beat compression +
     Echoverb build -> Beat-1 Drop) alongside all 28 Hz S-curve 4-stem blends.
"""

from __future__ import annotations

import math
import re
import threading
import time
from typing import Any, Callable

from mixxx_controller import MixxxController
from collective_learning import score_candidate_with_ranker


def clamp01(x: float) -> float:
    return 0.0 if x <= 0.0 else (1.0 if x >= 1.0 else x)


def smoothstep(x: float) -> float:
    t = clamp01(x)
    return t * t * (3.0 - 2.0 * t)


def eq_in(x: float) -> float:
    return math.sin(clamp01(x) * math.pi * 0.5)


def eq_out(x: float) -> float:
    return math.cos(clamp01(x) * math.pi * 0.5)


def slerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * smoothstep(t)


def seg(f: float, start: float, end: float) -> float:
    if end <= start:
        return 1.0 if f >= end else 0.0
    return clamp01((f - start) / (end - start))


SMOOTH_STYLE_NAMES: dict[str, str] = {
    "silk_32beat_blend": "32拍极丝滑长融 (8小节)",
    "loop_out_blend": "Loop-Out 造乐尾平滑接 (6小节)",
    "stem_acapella_bridge": "4轨清唱叠新鼓 (6小节)",
    "stem_drum_transplant": "Re-Drum 鼓组移植 (8小节)",
    "lpf_dark_swell": "低通暗涌浮出 (6小节)",
    "echo_cloud_bridge": "回声云雾跨速桥 (5小节)",
    "loop_compress_bridge": "Loop 压缩滚鼓跨速桥 (4小节)",
    "loop_roll_drop": "渐强滚鼓 Drop (4小节)",
    "fakeout_drop": "假停顿反转 Drop (3小节)",
    "vinyl_brake_slam": "黑胶刹车硬切",
    "backspin_drop": "高速倒放甩盘",
}


def normalize_smooth_style(style: str) -> str:
    s = (style or "").strip().lower()
    if s in ("silk_32beat_blend", "stem_drum_bass_swap", "hpf_echo_bass_swap", "autodj_fade"):
        return "silk_32beat_blend"
    if s in ("loop_out_blend",):
        return "loop_out_blend"
    if s in ("stem_acapella_bridge", "vocal_throw_cut"):
        return "stem_acapella_bridge"
    if s in ("stem_drum_transplant", "mashup_bed_drop"):
        return "stem_drum_transplant"
    if s in ("lpf_dark_swell", "pitch_riser_drop"):
        return "lpf_dark_swell"
    if s in ("echo_cloud_bridge", "echo_out_atmos", "reverb_freeze_drop"):
        return "echo_cloud_bridge"
    if s in ("loop_compress_bridge",):
        return "loop_compress_bridge"
    if s in ("loop_roll_drop", "transform_chop_drop"):
        return "loop_roll_drop"
    if s in ("fakeout_drop",):
        return "fakeout_drop"
    if s in ("vinyl_brake_slam",):
        return "vinyl_brake_slam"
    if s in ("backspin_drop",):
        return "backspin_drop"
    return "silk_32beat_blend"


def parse_camelot(cam: str) -> tuple[int, str] | None:
    m = re.match(r"^\s*(\d{1,2})\s*([ABab])\s*$", cam or "")
    if not m:
        return None
    return int(m.group(1)), m.group(2).upper()


def camelot_distance(cam_a: str, cam_b: str) -> int:
    """Return harmonic distance on Camelot wheel: 0=exact, 1=adjacent/relative (harmonic!), >=2=clash."""
    pa = parse_camelot(cam_a)
    pb = parse_camelot(cam_b)
    if not pa or not pb:
        return 1
    na, ma = pa
    nb, mb = pb
    wheel_d = min((na - nb) % 12, (nb - na) % 12)
    if ma == mb:
        return wheel_d
    return 1 if wheel_d == 0 else wheel_d + 1


def effective_bpm_relation(bpm_a: float, bpm_b: float) -> tuple[float, str]:
    """Return `(diff_pct, relation)` where relation in {'direct', 'double_time', 'half_time'}."""
    if bpm_a <= 1.0 or bpm_b <= 1.0:
        return 0.0, "direct"
    cands = [
        (abs(bpm_a - bpm_b) / bpm_a * 100.0, "direct"),
        (abs(bpm_a - bpm_b * 2.0) / bpm_a * 100.0, "double_time"),
        (abs(bpm_a - bpm_b * 0.5) / bpm_a * 100.0, "half_time"),
    ]
    return min(cands, key=lambda x: x[0])


def design_pairwise_transition(
    from_track: dict[str, Any] | None,
    to_track: dict[str, Any] | None,
    *,
    from_elapsed_sec: float = 0.0,
    genre_mode: str = "auto",
    recent_styles: list[str] | None = None,
    timing_mode: str = "phrase_lock",
    manual_urgent: bool = False,
    taste: dict[str, Any] | None = None,
    collective_model: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Pro DJ Pairwise Transition Designer:
    Inspects BOTH songs' exact RANSAC BPM, Camelot key, intro/outro structure, and current phrase position
    to select the most musical, non-repetitive transition for THIS specific song pair.
    """
    recent = recent_styles or []
    b1 = float((from_track or {}).get("bpm") or 120.0)
    b2 = float((to_track or {}).get("bpm") or 120.0)
    diff_pct, rel = effective_bpm_relation(b1, b2)
    cam_d = camelot_distance(str((from_track or {}).get("camelot", "")), str((to_track or {}).get("camelot", "")))

    from_prof = (from_track or {}).get("profile") or {}
    to_prof = (to_track or {}).get("profile") or {}
    from_outro = str(from_prof.get("outro_type") or "clean_drums_outro")
    to_intro = str(to_prof.get("intro_type") or "clean_drums_intro")
    avoid_in = set(to_prof.get("avoid_in") or [])

    rel_txt = "2倍速锁拍" if rel != "direct" else f"差 {diff_pct:.1f}%"
    key_txt = "调性和谐" if cam_d <= 1 else "跨调性"

    # Build prioritized musical candidates specifically tailored to (from_track -> to_track)!
    pool: list[tuple[str, str]] = []

    if diff_pct <= 7.5:
        # Check if manual mid-verse cut needs Loop-Out Outro synthesis!
        if manual_urgent and timing_mode == "loop_out":
            pool.append(("loop_out_blend", f"半截急切保护({rel_txt})：先锁4拍纯鼓 Loop-Out 造自然乐尾，再同步落新歌第1拍"))

        # Golden Combo 1: Clean Drums Outro + Ambient No-Drums Intro -> Live Mashup Blend!
        if from_outro == "clean_drums_outro" and to_intro == "ambient_no_drums":
            pool.append(("silk_32beat_blend", f"绝配结构({rel_txt}·{key_txt})：旧歌纯鼓尾奏直接托住新歌无鼓氛围前奏做 32 拍长融"))
            pool.append(("lpf_dark_swell", f"结构匹配({rel_txt})：新歌无鼓前奏从低通暗涌浮出，旧歌高通回声自然退场"))

        # Golden Combo 2: Incoming Instant Drop
        if to_intro == "instant_drop":
            pool.append(("stem_acapella_bridge", f"新歌第1拍直炸重鼓({rel_txt})：先留旧歌清唱平滑叠入新歌纯伴奏，零冲突进歌"))
            pool.append(("loop_out_blend", f"新歌第1拍直炸({rel_txt})：锁旧歌纯鼓 Loop 造出乐尾再无缝交接"))
            pool.append(("fakeout_drop", f"新歌直炸重鼓({rel_txt})：短促假停顿留半拍空气再砸进新歌第 1 拍"))

        # Golden Combo 3: Incoming Vocal Intro (must isolate vocals!)
        if to_intro == "vocal_intro":
            pool.append(("stem_acapella_bridge", f"新歌开场即人声({rel_txt})：叠轨先压住新人声，乐句第 1 拍再精准交接防打架"))
            pool.append(("echo_cloud_bridge", f"新歌开场即人声({key_txt})：旧歌化作回声云雾清空人声空间后再进新歌"))

        # Genre-specific & harmonic smooth options
        if genre_mode == "afrobeats" or to_intro == "clean_drums_intro":
            pool.append(("stem_drum_transplant", f"律动衔接({rel_txt}·{key_txt})：提前平滑移植新歌鼓组(Re-Drum)，再交接旋律与人声"))

        if cam_d <= 1:
            pool.append(("silk_32beat_blend", f"同速且{key_txt}({rel_txt})：32 拍 Master Sync 等功率长融丝滑过渡"))
            pool.append(("lpf_dark_swell", f"同速且{key_txt}({rel_txt})：低通暗涌浮出配高通回声退场"))
        else:
            # Clashing keys -> avoid long melodic overlap; use drum/vocal/echo separation!
            pool.append(("stem_acapella_bridge", f"同速但{key_txt}({rel_txt})：抽离旧伴奏仅留人声叠新鼓，避免和声打架"))
            pool.append(("loop_out_blend", f"同速但{key_txt}({rel_txt})：用纯鼓 Loop-Out 清空旧和声后再进新曲"))
            pool.append(("lpf_dark_swell", f"同速({rel_txt})：低通暗涌与高通滤波错开频段平滑换调"))

        pool.append(("stem_drum_transplant", f"律动换轨({rel_txt})：8 小节平滑鼓组移植"))
    else:
        # Large BPM jump (>7.5% even after 2x/0.5x): NEVER force-sync vocals! Use authentic Open-Format bridges
        if to_intro == "ambient_no_drums":
            pool.append(("echo_cloud_bridge", f"大跨速({b1:.0f}→{b2:.0f} BPM)+新歌无鼓前奏：旧歌回声云雾完美过渡到新歌氛围前奏"))
            pool.append(("lpf_dark_swell", f"跨速({b1:.0f}→{b2:.0f} BPM)：旧歌高通化雾+新歌低通暗涌自然浮现"))
        if to_intro == "instant_drop":
            pool.append(("loop_compress_bridge", f"大跨速({b1:.0f}→{b2:.0f} BPM)+新歌直炸重鼓：1小节→1/4拍 Loop 压缩抹掉旧拍速直砸新歌第1拍"))
            pool.append(("fakeout_drop", f"大跨速({b1:.0f}→{b2:.0f} BPM)：假停顿留白清空旧节奏，直接砸进新歌 Drop"))
            pool.append(("backspin_drop", f"大跨速({b1:.0f}→{b2:.0f} BPM)：高速甩盘重置舞池能量，干净切进新歌"))
            pool.append(("vinyl_brake_slam", f"大跨速({b1:.0f}→{b2:.0f} BPM)：黑胶刹车急停直接进新歌重鼓"))
        pool.append(("echo_cloud_bridge", f"跨速({b1:.0f}→{b2:.0f} BPM)：回声云雾气闸不变调平滑换速"))
        pool.append(("loop_compress_bridge", f"跨速({b1:.0f}→{b2:.0f} BPM)：Loop 压缩滚鼓模糊旧拍速后落地新歌第 1 拍"))
        pool.append(("backspin_drop", f"跨速({b1:.0f}→{b2:.0f} BPM)：高速倒放甩盘重置节奏"))

    # Filter out avoid_in moves and deduplicate preserving priority
    dedup: list[tuple[str, str]] = []
    seen: set[str] = set()
    for st, why in pool:
        if st in avoid_in or st in seen:
            continue
        seen.add(st)
        dedup.append((st, why))
    if not dedup:
        dedup = [("echo_cloud_bridge", "安全平滑回声云雾过渡")]

    # Apply the user's learned taste (global style score + per-song-pair score).
    # Lower rank value = chosen first. Priority order from musicology is the base rank.
    taste = taste or {}
    g_scores = taste.get("style_scores") or {}
    pair_key = f"{(from_track or {}).get('id')}>{(to_track or {}).get('id')}"
    p_scores = (taste.get("pair_style_scores") or {}).get(pair_key) or {}

    def _taste(st: str) -> float:
        return float(g_scores.get(st, 0.0)) + float(p_scores.get(st, 0.0)) * 1.5

    banned = {st for st, _ in dedup if _taste(st) <= -2.5}
    def _collective(st: str) -> float:
        return score_candidate_with_ranker(
            collective_model,
            style=st,
            bpm_diff_pct=diff_pct,
            bpm_rel=rel,
            camelot_dist=cam_d,
            from_outro_type=from_outro,
            to_intro_type=to_intro,
            genre_mode=genre_mode,
            timing_mode=timing_mode,
        )

    def _rank_val(idx: int, st: str) -> float:
        # Combine musicology base rank + distilled collective ranker (9.0x, spans ~[-4.5, +4.5])
        # + personal taste (2.5x, always wins over the crowd!)
        return idx - 9.0 * _collective(st) - 2.5 * _taste(st)

    ranked = [(_rank_val(i, st), st, why) for i, (st, why) in enumerate(dedup) if st not in banned]
    if not ranked:  # everything banned -> least-bad fallback
        ranked = [(_rank_val(i, st), st, why) for i, (st, why) in enumerate(dedup)]
    ranked.sort(key=lambda x: x[0])
    ordered = [
        (
            st,
            why
            + (" · 群体蒸馏推荐" if _collective(st) > 0.08 else "")
            + (" · 已按你的喜好加权" if _taste(st) > 0.4 else ""),
        )
        for _, st, why in ranked
    ]

    recent_set = set(recent[-3:])
    for st, why in ordered:
        if st not in recent_set:
            return st, why
    for st, why in ordered:
        if not recent or st != recent[-1]:
            return st, why
    return ordered[0]


def compute_smart_cue_sec(to_track: dict[str, Any] | None, style: str, bar_sec: float) -> float:
    """Back-Timed Musical Cue-In using per-track `hot_cues` from `track_profiles.json`."""
    if not to_track:
        return 0.0
    prof = to_track.get("profile") or {}
    cues = prof.get("hot_cues") or {}
    intro_type = str(prof.get("intro_type") or "")
    first_drop = float(cues.get("cue_first_drop", to_track.get("first_drop_sec") or 0.0))
    intro_start = float(cues.get("cue_intro_start", to_track.get("first_downbeat_sec") or 0.0))
    pre_drop_4 = float(cues.get("cue_pre_drop_4bar", intro_start))
    pre_drop_8 = float(cues.get("cue_pre_drop_8bar", intro_start))

    # Hard-drop / slam / compression styles: land straight on Beat-1 Drop (or 0:00 if already instant drop)
    if style in ("loop_roll_drop", "loop_compress_bridge", "fakeout_drop", "vinyl_brake_slam", "backspin_drop"):
        if intro_type == "instant_drop":
            return intro_start
        return first_drop if first_drop > 2.5 else intro_start

    # 8-bar long blends (`silk_32beat_blend`, `stem_drum_transplant`): Back-Time 8 bars before Drop!
    if style in ("silk_32beat_blend", "stem_drum_transplant"):
        if first_drop > bar_sec * 8.5:
            return pre_drop_8
        return intro_start

    # 5-6 bar blends (`stem_acapella_bridge`, `lpf_dark_swell`, `loop_out_blend`, `echo_cloud_bridge`):
    # Back-Time 4 bars before Drop if intro is very long (>16s)!
    if first_drop > 16.0:
        return pre_drop_4
    return intro_start


class _SmoothMidiCache:
    """Delta-deduplicated 28 Hz MIDI writer: eliminates stair-stepping and mute-pop clicks."""

    def __init__(self, dj: MixxxController) -> None:
        self.dj = dj
        self._cache: dict[tuple[str, int, str], int] = {}

    def _q127(self, val: float) -> int:
        return max(0, min(127, int(round(clamp01(val) * 127.0))))

    def vol(self, deck: int, v: float) -> None:
        q = self._q127(v)
        k = ("vol", deck, "")
        if self._cache.get(k) != q:
            self._cache[k] = q
            self.dj.set_volume(deck, q / 127.0)

    def stem(self, deck: int, name: str, v: float) -> None:
        q = self._q127(v)
        k = ("stem", deck, name)
        if self._cache.get(k) != q:
            self._cache[k] = q
            self.dj.set_stem_volume(deck, name, q / 127.0)

    def stems(self, deck: int, *, drums: float | None = None, bass: float | None = None, other: float | None = None, vocals: float | None = None) -> None:
        if drums is not None:
            self.stem(deck, "drums", drums)
        if bass is not None:
            self.stem(deck, "bass", bass)
        if other is not None:
            self.stem(deck, "other", other)
        if vocals is not None:
            self.stem(deck, "vocals", vocals)

    def unmute_all_stems(self, deck: int) -> None:
        for name in ("drums", "bass", "other", "vocals"):
            self.dj.set_stem_mute(deck, name, False)

    def flt(self, deck: int, v: float) -> None:
        q = 64 if abs(v - 0.5) < 0.008 else self._q127(v)
        k = ("flt", deck, "")
        if self._cache.get(k) != q:
            self._cache[k] = q
            self.dj.set_filter(deck, 0.5 if q == 64 else q / 127.0)

    def echo(self, deck: int, v: float) -> None:
        q = 0 if v <= 0.01 else max(1, self._q127(v))
        k = ("echo", deck, "")
        if self._cache.get(k) != q:
            self._cache[k] = q
            self.dj.set_echo_out(deck, q / 127.0)

    def xf(self, pos: float) -> None:
        q = max(0, min(127, int(round(64.0 + pos * 63.0))))
        k = ("xf", 0, "")
        if self._cache.get(k) != q:
            self._cache[k] = q
            self.dj.set_crossfader((q - 64.0) / 63.0)


def wait_for_phrase_or_downbeat(
    from_track: dict[str, Any] | None,
    from_elapsed_sec: float,
    from_dur_sec: float,
    eff_bpm: float,
    timing_mode: str,
    sleep_abortable: Callable[[float], bool],
    status_cb: Callable[[str], None] | None = None,
) -> bool:
    """Wait cleanly for a COMPLETE musical section before starting the transition:
      - `phrase_lock`: ALWAYS waits for the next FULL 8-bar phrase boundary (up to 26s,
        never cutting mid-phrase on a random single bar!). Only uses 4-bar if the song
        has less than 8s left after the 8-bar boundary.
      - `loop_out`: waits for the next Bar-1 downbeat so the 4-beat drum loop snaps cleanly.
    Emits live countdown updates via `status_cb` every 0.25s. Returns True if aborted.
    """
    prof = (from_track or {}).get("profile") or {}
    p4 = prof.get("phrase_4_bars") or []
    p8 = prof.get("phrase_8_bars") or []
    downbeats = (from_track or {}).get("downbeats") or []

    safe_end = max(from_elapsed_sec + 1.0, from_dur_sec - 8.0) if from_dur_sec > 15.0 else from_elapsed_sec + 30.0
    wait_s = 0.0
    target_kind = "当前小节"

    if timing_mode == "phrase_lock" and (p8 or p4):
        nxt8 = next((t for t in p8 if from_elapsed_sec + 0.15 <= t <= safe_end), None)
        nxt4 = next((t for t in p4 if from_elapsed_sec + 0.15 <= t <= safe_end), None)
        if nxt8 is not None and (nxt8 - from_elapsed_sec) <= 26.0:
            wait_s = nxt8 - from_elapsed_sec
            target_kind = "完整 8 小节段落"
        elif nxt4 is not None and (nxt4 - from_elapsed_sec) <= 14.0:
            wait_s = nxt4 - from_elapsed_sec
            target_kind = "完整 4 小节段落"

    if wait_s <= 0.0 and downbeats:
        nxt_db = next((db for db in downbeats if db >= from_elapsed_sec + 0.06), None)
        if nxt_db is not None:
            cand = nxt_db - from_elapsed_sec
            if 0.05 <= cand <= 4.5:
                wait_s = cand
                target_kind = "本小节结束"
            elif cand > 4.5:
                beat_s = 60.0 / max(75.0, min(165.0, eff_bpm))
                wait_s = cand % beat_s
                target_kind = "下一拍"

    if wait_s < 0.06:
        return False

    end_t = time.monotonic() + wait_s
    while True:
        rem = end_t - time.monotonic()
        if rem <= 0.01:
            return False
        if status_cb:
            status_cb(f"⏳ 已预约：等{target_kind}播完（剩 {rem:.1f}s）")
        if sleep_abortable(min(0.25, rem)):
            return True


def _spawn_invisible_tempo_ramp(dj: MixxxController, deck: int, start_rate: float, ramp_sec: float = 10.0) -> None:
    """Silently glide `deck`'s pitch fader (`rate`) from `start_rate` -> `0.0` over `ramp_sec` at 20 Hz
    with Key Lock ON so the crowd never notices the tempo returning to original BPM!
    """
    if abs(start_rate) < 0.008:
        dj.set_rate(deck, 0.0)
        return

    def _ramp() -> None:
        t0 = time.monotonic()
        last_q = None
        while True:
            f = clamp01((time.monotonic() - t0) / max(1.0, ramp_sec))
            cur = start_rate * (1.0 - smoothstep(f))
            q = max(0, min(127, int(round(64.0 + cur * 63.0))))
            if q != last_q:
                last_q = q
                dj.set_rate(deck, (q - 64.0) / 63.0)
            if f >= 1.0:
                break
            time.sleep(0.05)

    threading.Thread(target=_ramp, daemon=True).start()


def run_smooth_transition(
    dj: MixxxController,
    *,
    style: str,
    from_d: int,
    to_d: int,
    from_track: dict[str, Any] | None,
    to_track: dict[str, Any] | None,
    from_state: dict[str, Any],
    timing_mode: str = "phrase_lock",
    sleep_abortable: Callable[[float], bool],
    log_fn: Callable[[str], None],
    status_cb: Callable[[str], None] | None = None,
) -> bool:
    """Execute a 28 Hz S-curve, Phrase-Locked, Master-Synced Mixxx 2.6 transition."""
    eff = normalize_smooth_style(style)
    from_bpm = float(from_state.get("bpm") or (from_track or {}).get("bpm") or 120.0)
    to_bpm = float((to_track or {}).get("bpm") or from_bpm or 120.0)
    eff_bpm = from_bpm * 2.0 if from_bpm < 82.0 else (from_bpm * 0.5 if from_bpm > 165.0 else from_bpm)
    beat_sec = 60.0 / max(82.0, min(160.0, eff_bpm))
    bar_sec = beat_sec * 4.0

    from_pg = float((from_track or {}).get("pregain_db") or 0.0)
    to_pg = float((to_track or {}).get("pregain_db") or 0.0)
    to_dur = float((to_track or {}).get("duration_sec") or 180.0)
    from_dur = float(from_state.get("dur") or (from_track or {}).get("duration_sec") or 180.0)
    from_elapsed = float(from_state.get("pos") or 0.0) * from_dur

    diff_pct, rel = effective_bpm_relation(from_bpm, to_bpm)
    use_sync = (diff_pct <= 7.8) and eff in (
        "silk_32beat_blend", "loop_out_blend", "stem_acapella_bridge", "stem_drum_transplant", "lpf_dark_swell"
    )

    mc = _SmoothMidiCache(dj)
    to_xf = 1.0 if to_d == 2 else -1.0
    from_xf = -to_xf

    # 1. Cue incoming deck cleanly to Back-Timed Hot Cue
    cue_sec = compute_smart_cue_sec(to_track, eff, bar_sec)
    dj.reset_deck(to_d, pregain_db=to_pg)
    dj.seek_fraction(to_d, clamp01(cue_sec / max(1.0, to_dur)))
    dj.set_keylock(from_d, True)
    dj.set_keylock(to_d, True)
    dj.set_quantize(from_d, True)
    dj.set_quantize(to_d, True)
    mc.unmute_all_stems(to_d)
    mc.unmute_all_stems(from_d)

    def _engage_master_sync() -> None:
        if not use_sync:
            return
        # Proper Mixxx 2.6 Master Sync: make outgoing deck Sync Leader first, then lock incoming deck!
        dj.set_sync_leader(from_d, True)
        dj.sync(from_d, True)
        dj.sync(to_d, True)

    def _release_master_sync_with_ramp() -> None:
        if not use_sync:
            return
        st_live = dj.read_live_state(wait_sec=0.06) or {}
        cur_rate = float(st_live.get(f"d{to_d}", {}).get("rate") or 0.0)
        dj.set_sync_leader(from_d, False)
        dj.sync(from_d, False)
        dj.sync(to_d, False)
        if abs(cur_rate) >= 0.008:
            dj.set_rate(to_d, cur_rate)
            log_fn(f"🎚️ 已释放对拍锁，正在 10 秒内无感缓拉原速 (rate {cur_rate:+.3f} ➔ 0.000)")
            _spawn_invisible_tempo_ramp(dj, to_d, cur_rate, ramp_sec=10.0)

    def _run_loop(total_sec: float, frame_fn: Callable[[float], None]) -> bool:
        t0 = time.monotonic()
        dt = 1.0 / 28.0
        while True:
            elapsed = time.monotonic() - t0
            f = clamp01(elapsed / max(0.05, total_sec))
            frame_fn(f)
            if f >= 1.0:
                return False
            if sleep_abortable(min(dt, max(0.008, total_sec - elapsed))):
                return True

    def _finish_with_natural_tail(tail_sec: float = 2.2) -> bool:
        mc.vol(from_d, 0.0)
        mc.vol(to_d, 1.0)
        mc.stems(to_d, drums=1.0, bass=1.0, other=1.0, vocals=1.0)
        mc.flt(to_d, 0.5)

        if sleep_abortable(tail_sec):
            return True

        dj.beatloop(from_d, 0)
        dj.play(from_d, False)
        if _run_loop(0.50, lambda f: mc.xf(slerp(0.0, to_xf, f))):
            return True
        dj.reset_deck(from_d, pregain_db=from_pg)
        _release_master_sync_with_ramp()
        return False

    # 2. Phrase-Lock OR Bar-1 Quantize Wait before launching ANY transition!
    wait_mode = "loop_out" if eff == "loop_out_blend" else timing_mode
    if wait_for_phrase_or_downbeat(from_track, from_elapsed, from_dur, eff_bpm, wait_mode, sleep_abortable, status_cb=status_cb):
        return False

    if status_cb:
        status_cb(SMOOTH_STYLE_NAMES.get(eff, eff))

    # === STYLE 0: Loop-Out 造乐尾平滑接 (Pro Mid-Verse Rescue -> Clean Drum Outro -> Sync Blend!) ===
    if eff == "loop_out_blend":
        # Phase A (1 bar): Lock clean 4-beat Loop on outgoing deck & smoothly melt vocals into Echo -> instant clean Drum Outro!
        dj.beatloop(from_d, 4, toggle=False)
        if _run_loop(bar_sec, lambda f: (
            mc.stem(from_d, "vocals", eq_out(f)),
            mc.stem(from_d, "other", slerp(1.0, 0.35, f)),
            mc.echo(from_d, slerp(0.0, 0.45, f)),
        )):
            return False

        # Phase B (5 bars): Launch incoming dead-on Beat 1 with Master Sync over the clean Drum Loop Outro!
        total_sec = max(8.0, min(13.0, bar_sec * 5.0))
        mc.stems(to_d, drums=0.80, bass=0.0, other=0.85, vocals=0.0)
        mc.flt(to_d, 0.36)
        mc.vol(to_d, 0.0)
        mc.xf(0.0)
        _engage_master_sync()
        dj.play(to_d, True)
        if use_sync:
            dj.phase_sync(to_d)

        def _f_lo(f: float) -> None:
            p_in = seg(f, 0.0, 0.35)
            mc.vol(to_d, eq_in(p_in))
            mc.flt(to_d, slerp(0.36, 0.50, p_in))
            mc.stem(to_d, "drums", slerp(0.80, 1.0, seg(f, 0.15, 0.45)))
            mc.stem(to_d, "other", slerp(0.85, 1.0, seg(f, 0.15, 0.45)))

            # Equal-power bass swap at bars 2-3
            p_b = seg(f, 0.28, 0.56)
            mc.stem(from_d, "bass", eq_out(p_b))
            mc.stem(to_d, "bass", eq_in(p_b))
            mc.stem(to_d, "vocals", eq_in(seg(f, 0.50, 0.70)))

            # Smooth loop fade-out with HPF + Echo
            p_out = seg(f, 0.48, 1.0)
            mc.flt(from_d, slerp(0.50, 0.78, p_out))
            mc.echo(from_d, slerp(0.45, 0.75, p_out))
            mc.vol(from_d, eq_out(p_out))

        if _run_loop(total_sec, _f_lo):
            return False
        return not _finish_with_natural_tail(2.2)

    # === STYLE 1: 32-Beat Silky Equal-Power Blend (8 Bars, Master Sync) ===
    if eff == "silk_32beat_blend":
        total_sec = max(10.0, min(16.5, bar_sec * 8.0))
        mc.stems(to_d, drums=0.72, bass=0.0, other=0.78, vocals=0.0)
        mc.flt(to_d, 0.34)
        mc.vol(to_d, 0.0)
        mc.xf(0.0)
        _engage_master_sync()
        dj.play(to_d, True)
        if use_sync:
            dj.phase_sync(to_d)

        def _f_silk(f: float) -> None:
            p_in = seg(f, 0.0, 0.30)
            mc.vol(to_d, eq_in(p_in))
            mc.flt(to_d, slerp(0.34, 0.50, p_in))
            mc.stem(to_d, "drums", slerp(0.72, 1.0, seg(f, 0.15, 0.45)))
            mc.stem(to_d, "other", slerp(0.78, 1.0, seg(f, 0.15, 0.45)))

            p_bass = seg(f, 0.30, 0.56)
            mc.stem(from_d, "bass", eq_out(p_bass))
            mc.stem(to_d, "bass", eq_in(p_bass))
            mc.stem(from_d, "drums", slerp(1.0, 0.25, seg(f, 0.32, 0.62)))
            mc.flt(from_d, slerp(0.50, 0.62, seg(f, 0.25, 0.58)))

            mc.stem(to_d, "vocals", eq_in(seg(f, 0.52, 0.72)))
            p_out = seg(f, 0.55, 1.0)
            mc.echo(from_d, slerp(0.0, 0.68, seg(f, 0.45, 0.88)))
            mc.flt(from_d, slerp(0.62, 0.78, p_out))
            mc.stem(from_d, "drums", slerp(0.25, 0.0, seg(f, 0.60, 0.82)))
            mc.stem(from_d, "other", slerp(1.0, 0.0, seg(f, 0.55, 0.90)))
            mc.vol(from_d, eq_out(p_out))

        if _run_loop(total_sec, _f_silk):
            return False
        return not _finish_with_natural_tail(2.2)

    # === STYLE 2: Smooth 4-Stem Acapella Bridge (6 Bars, Master Sync) ===
    if eff == "stem_acapella_bridge":
        total_sec = max(8.5, min(14.0, bar_sec * 6.0))
        mc.stems(to_d, drums=0.90, bass=0.0, other=0.88, vocals=0.0)
        mc.flt(to_d, 0.38)
        mc.vol(to_d, 0.0)
        mc.xf(0.0)
        _engage_master_sync()
        dj.play(to_d, True)
        if use_sync:
            dj.phase_sync(to_d)

        def _f_aca(f: float) -> None:
            p_swap = seg(f, 0.0, 0.32)
            mc.vol(to_d, eq_in(p_swap))
            mc.flt(to_d, slerp(0.38, 0.50, p_swap))
            mc.stem(from_d, "drums", eq_out(p_swap))
            mc.stem(from_d, "bass", eq_out(p_swap))
            mc.stem(from_d, "other", slerp(1.0, 0.28, p_swap))
            mc.stem(to_d, "bass", eq_in(seg(f, 0.12, 0.42)))
            mc.stem(to_d, "drums", slerp(0.90, 1.0, seg(f, 0.15, 0.40)))
            mc.stem(to_d, "other", slerp(0.88, 1.0, seg(f, 0.15, 0.40)))
            mc.echo(from_d, slerp(0.0, 0.52, seg(f, 0.10, 0.40)))

            mc.stem(to_d, "vocals", eq_in(seg(f, 0.56, 0.74)))
            p_out = seg(f, 0.56, 1.0)
            mc.echo(from_d, slerp(0.52, 0.80, p_out))
            mc.flt(from_d, slerp(0.50, 0.78, p_out))
            mc.vol(from_d, eq_out(p_out))

        if _run_loop(total_sec, _f_aca):
            return False
        return not _finish_with_natural_tail(2.4)

    # === STYLE 3: Smooth Re-Drum / Drum Transplant (8 Bars, Master Sync) ===
    if eff == "stem_drum_transplant":
        total_sec = max(10.0, min(16.0, bar_sec * 8.0))
        mc.stems(to_d, drums=0.0, bass=0.0, other=0.0, vocals=0.0)
        mc.vol(to_d, 1.0)
        mc.xf(0.0)
        _engage_master_sync()
        dj.play(to_d, True)
        if use_sync:
            dj.phase_sync(to_d)

        def _f_redrum(f: float) -> None:
            p_dr = seg(f, 0.0, 0.36)
            mc.stem(to_d, "drums", eq_in(p_dr))
            mc.stem(from_d, "drums", eq_out(p_dr))

            p_bm = seg(f, 0.30, 0.62)
            mc.stem(to_d, "bass", eq_in(p_bm))
            mc.stem(from_d, "bass", eq_out(p_bm))
            mc.stem(to_d, "other", eq_in(seg(f, 0.36, 0.66)))
            mc.stem(from_d, "other", slerp(1.0, 0.20, seg(f, 0.40, 0.70)))

            mc.stem(to_d, "vocals", eq_in(seg(f, 0.60, 0.78)))
            p_out = seg(f, 0.60, 1.0)
            mc.echo(from_d, slerp(0.0, 0.72, seg(f, 0.48, 0.90)))
            mc.flt(from_d, slerp(0.50, 0.76, p_out))
            mc.vol(from_d, eq_out(p_out))

        if _run_loop(total_sec, _f_redrum):
            return False
        return not _finish_with_natural_tail(2.2)

    # === STYLE 4: Opposing Spectral Sweep — LPF Dark Swell (6 Bars) ===
    if eff == "lpf_dark_swell":
        total_sec = max(8.5, min(13.5, bar_sec * 6.0))
        mc.stems(to_d, drums=0.85, bass=0.0, other=1.0, vocals=0.0)
        mc.flt(to_d, 0.18)
        mc.vol(to_d, 0.0)
        mc.xf(0.0)
        _engage_master_sync()
        dj.play(to_d, True)
        if use_sync:
            dj.phase_sync(to_d)

        def _f_lpf(f: float) -> None:
            mc.vol(to_d, eq_in(seg(f, 0.0, 0.35)))
            mc.flt(to_d, slerp(0.18, 0.50, seg(f, 0.05, 0.72)))
            mc.stem(to_d, "drums", slerp(0.85, 1.0, seg(f, 0.25, 0.55)))
            mc.stem(to_d, "bass", eq_in(seg(f, 0.42, 0.64)))
            mc.stem(to_d, "vocals", eq_in(seg(f, 0.58, 0.78)))

            mc.stem(from_d, "bass", eq_out(seg(f, 0.38, 0.60)))
            mc.flt(from_d, slerp(0.50, 0.80, seg(f, 0.20, 0.95)))
            mc.echo(from_d, slerp(0.0, 0.74, seg(f, 0.35, 0.88)))
            mc.vol(from_d, eq_out(seg(f, 0.50, 1.0)))

        if _run_loop(total_sec, _f_lpf):
            return False
        return not _finish_with_natural_tail(2.3)

    # === STYLE 5: Silky Echo Cloud Cross-BPM Bridge (5 Bars, zero pitch warp!) ===
    if eff == "echo_cloud_bridge":
        total_sec = max(7.0, min(11.5, bar_sec * 5.0))
        mc.stems(to_d, drums=0.80, bass=0.65, other=1.0, vocals=0.90)
        mc.flt(to_d, 0.30)
        mc.vol(to_d, 0.0)
        mc.xf(0.0)
        started_to = False

        def _f_cloud(f: float) -> None:
            nonlocal started_to
            mc.stem(from_d, "drums", eq_out(seg(f, 0.0, 0.40)))
            mc.stem(from_d, "bass", eq_out(seg(f, 0.0, 0.38)))
            mc.echo(from_d, slerp(0.0, 0.82, seg(f, 0.0, 0.65)))
            mc.flt(from_d, slerp(0.50, 0.78, seg(f, 0.08, 0.92)))
            mc.vol(from_d, eq_out(seg(f, 0.32, 0.95)))

            if f >= 0.36 and not started_to:
                started_to = True
                dj.play(to_d, True)
            if started_to:
                p_in = seg(f, 0.36, 0.92)
                mc.vol(to_d, eq_in(p_in))
                mc.flt(to_d, slerp(0.30, 0.50, p_in))
                mc.stem(to_d, "drums", slerp(0.80, 1.0, p_in))
                mc.stem(to_d, "bass", slerp(0.65, 1.0, p_in))
                mc.stem(to_d, "vocals", slerp(0.90, 1.0, p_in))

        if _run_loop(total_sec, _f_cloud):
            return False
        return not _finish_with_natural_tail(2.4)

    # === STYLE 6: Open-Format Big-BPM Loop Compression Bridge (4 -> 2 -> 1 -> 0.5 -> 0.25 -> Echo -> Drop!) ===
    if eff in ("loop_compress_bridge", "loop_roll_drop"):
        total_build = beat_sec * (10.0 if eff == "loop_compress_bridge" else 8.0)
        mc.vol(to_d, 1.0)
        mc.xf(from_xf)
        cur_roll = [0.0]

        def _f_roll(f: float) -> None:
            mc.flt(from_d, slerp(0.50, 0.84, f))
            mc.echo(from_d, slerp(0.12, 0.84, f))
            mc.stem(from_d, "bass", eq_out(seg(f, 0.25, 0.75)))
            if eff == "loop_compress_bridge":
                target_r = 4.0 if f < 0.32 else (2.0 if f < 0.52 else (1.0 if f < 0.70 else (0.5 if f < 0.85 else 0.25)))
            else:
                target_r = 2.0 if f < 0.25 else (1.0 if f < 0.50 else (0.5 if f < 0.75 else 0.25))
            if cur_roll[0] != target_r:
                cur_roll[0] = target_r
                dj.loop_roll(from_d, target_r)

        if _run_loop(total_build, _f_roll):
            return False

        # Brief 1/2-beat Echo-only air gap so old tempo dissolves right before Beat-1 Slam!
        dj.loop_roll(from_d, 0)
        mc.vol(from_d, 0.0)
        if sleep_abortable(beat_sec * 0.45):
            return False

        dj.play(to_d, True)
        mc.xf(to_xf)
        dj.play(from_d, False)
        if sleep_abortable(0.6):
            return False
        dj.reset_deck(from_d, pregain_db=from_pg)
        return True

    # === STYLE 7: Fakeout Drop (Tension -> 1-Beat Silent Echo Air Gap -> Beat-1 Drop!) ===
    if eff == "fakeout_drop":
        build_sec = beat_sec * 4.0
        mc.vol(to_d, 1.0)
        mc.xf(from_xf)
        stage_r = [0.0]

        def _f_fake(f: float) -> None:
            mc.flt(from_d, slerp(0.52, 0.80, f))
            mc.echo(from_d, slerp(0.20, 0.78, f))
            mc.stem(from_d, "bass", eq_out(seg(f, 0.0, 0.55)))
            tr = 1.0 if f < 0.55 else 0.5
            if stage_r[0] != tr:
                stage_r[0] = tr
                dj.loop_roll(from_d, tr)

        if _run_loop(build_sec, _f_fake):
            return False

        dj.loop_roll(from_d, 0)
        mc.vol(from_d, 0.0)
        if sleep_abortable(beat_sec * 0.85):
            return False

        dj.play(to_d, True)
        mc.xf(to_xf)
        dj.play(from_d, False)
        if sleep_abortable(0.6):
            return False
        dj.reset_deck(from_d, pregain_db=from_pg)
        return True

    # === STYLE 8 & 9: Smooth-Prep Vinyl Brake / Backspin Slam into Drop ===
    mc.vol(to_d, 1.0)
    mc.xf(from_xf)
    if _run_loop(beat_sec * 1.5, lambda f: (mc.echo(from_d, slerp(0.0, 0.58, f)), mc.flt(from_d, slerp(0.50, 0.62, f)))):
        return False

    if eff == "backspin_drop":
        dj.vinyl_spinback(from_d, True, 1.45)
        if sleep_abortable(0.58):
            return False
        dj.play(to_d, True)
        mc.xf(to_xf)
        dj.vinyl_spinback(from_d, False)
    else:
        dj.vinyl_brake(from_d, True, 1.35)
        if sleep_abortable(0.92):
            return False
        dj.play(to_d, True)
        mc.xf(to_xf)
        dj.vinyl_brake(from_d, False)

    dj.play(from_d, False)
    if sleep_abortable(0.6):
        return False
    dj.reset_deck(from_d, pregain_db=from_pg)
    return True
