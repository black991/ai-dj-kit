"""Step 1 & 2 Pro DJ Prep Work: RANSAC Precision BPM (±0.02 BPM) + 4-Stem Structural Track Musicology Profiler.

Reads all 31 separated tracks (`dj/stems/*.analysis.json` + `dj/music_library.db`):
  1. Fits exact constant-tempo BPM & first-downbeat phase via RANSAC + OLS across all `downbeats`
     (eliminating the 50 FPS / 20ms median-diff quantization error of ±0.6..±2.4 BPM!).
  2. Analyzes each song's 4-stem per-bar energy table (`drums_db`, `bass_db`, `other_db`, `vocals_db`)
     to classify:
       - `intro_type`: `ambient_no_drums` | `vocal_intro` | `clean_drums_intro` | `instant_drop`
       - `outro_type`: `clean_drums_outro` | `ambient_vocal_outro` | `abrupt_vocal_end`
       - True 4-bar / 8-bar structural phrase boundaries anchored to `first_drop_bar`
       - Mid-track drumless breakdowns (`breakdowns_sec`)
       - Pro DJ Hot Cues (`cue_intro_start`, `cue_pre_drop_8bar`, `cue_pre_drop_4bar`,
         `cue_first_drop`, `cue_quick_mix_out`, `cue_full_out`)
       - Per-track recommended mix-in, mix-out, avoid-moves, and energy rating (1..10)
  3. Persists `dj/memory/track_profiles.json` and updates `dj/music_library.db` (`bpm_gpu` = exact BPM).
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

from config import DB_PATH, STEMS_DIR, TRACK_PROFILES_JSON as PROFILES_JSON


def fit_exact_bpm_ransac(downbeats: list[float], fallback_bpm: float = 120.0) -> tuple[float, float, float, float]:
    """Fit exact bar period & phase via RANSAC + OLS over `downbeats` (immune to 20ms frame quantization
    and mid-song 2-bar breaks/pickups!).

    Returns: `(exact_bpm, exact_bar_sec, exact_first_downbeat_sec, inlier_ratio)`
    """
    dbs = np.array([float(x) for x in downbeats if x is not None and x >= 0.0], dtype=np.float64)
    if len(dbs) < 6:
        bar_s = 240.0 / max(55.0, min(190.0, fallback_bpm))
        return round(fallback_bpm, 2), bar_s, float(dbs[0]) if len(dbs) else 0.0, 0.0

    diffs = np.diff(dbs)
    valid_diffs = diffs[(diffs >= 1.1) & (diffs <= 4.6)]
    if len(valid_diffs) < 4:
        bar_s = 240.0 / max(55.0, min(190.0, fallback_bpm))
        return round(fallback_bpm, 2), bar_s, float(dbs[0]), 0.0

    med_bar = float(np.median(valid_diffs))
    # Search candidate bar periods finely around med_bar (±0.07s in 0.001s steps)
    # and anchor phase on several representative interior downbeats (immune to weird bar-1 intros!)
    cand_bars = np.arange(max(1.1, med_bar - 0.07), min(4.6, med_bar + 0.0705), 0.001)
    anchor_indices = np.linspace(min(4, len(dbs) - 1), max(4, len(dbs) - 5), min(10, len(dbs)), dtype=int)
    anchors = np.unique(dbs[anchor_indices])

    best_score = -1.0
    best_bar = med_bar
    best_anchor = float(dbs[0])
    tol = 0.042  # ±42ms (slightly above 2x 20ms beat-this frame quantize)

    for b in cand_bars:
        for a in anchors:
            rel = (dbs - a) / b
            err = np.abs(rel - np.round(rel)) * b
            inliers = err <= tol
            cnt = int(np.sum(inliers))
            if cnt == 0:
                continue
            # Prefer more inliers, breaking ties by lower mean residual
            score = cnt - float(np.mean(err[inliers])) * 2.0
            if score > best_score:
                best_score = score
                best_bar = float(b)
                best_anchor = float(a)

    # Refine with OLS linear regression on the consensus inlier set
    rel_k = np.round((dbs - best_anchor) / best_bar)
    err = np.abs((dbs - best_anchor) - rel_k * best_bar)
    mask = err <= tol
    if int(np.sum(mask)) >= 5:
        k_in = rel_k[mask]
        t_in = dbs[mask]
        slope, intercept = np.polyfit(k_in, t_in, 1)
        if 1.1 <= slope <= 4.6:
            exact_bar = float(slope)
            # Re-evaluate inliers after OLS refinement
            k_all = np.round((dbs - intercept) / exact_bar)
            err_all = np.abs(dbs - (intercept + k_all * exact_bar))
            inlier_ratio = float(np.mean(err_all <= 0.045))
            # Project phase back cleanly to first downbeat >= 0.0
            first_db = float(intercept % exact_bar)
            if first_db < 0:
                first_db += exact_bar
            exact_bpm = 240.0 / exact_bar
            return round(exact_bpm, 2), exact_bar, round(first_db, 4), round(inlier_ratio, 3)

    exact_bpm = 240.0 / best_bar
    first_db = float(best_anchor % best_bar)
    return round(exact_bpm, 2), best_bar, round(first_db, 4), round(float(np.mean(mask)), 3)


def analyze_track_musicology(
    *,
    tid: int,
    file_name: str,
    artist: str,
    title: str,
    camelot: str,
    lufs: float | None,
    ana: dict[str, Any],
) -> dict[str, Any]:
    dur = float(ana.get("duration_sec") or 0.0)
    downbeats = [float(x) for x in (ana.get("downbeats") or [])]
    bars = ana.get("bars") or []
    raw_bpm = float(ana.get("bpm_beat_this") or 120.0)

    exact_bpm, exact_bar_sec, exact_first_db, inlier_ratio = fit_exact_bpm_ransac(downbeats, raw_bpm)
    club_bpm = round(exact_bpm * 2.0, 2) if exact_bpm < 82.0 else (round(exact_bpm * 0.5, 2) if exact_bpm > 165.0 else exact_bpm)

    # Helper: snap any timestamp to nearest RANSAC bar grid
    def snap_to_bar(t_sec: float) -> float:
        k = round((t_sec - exact_first_db) / exact_bar_sec)
        return round(max(0.0, min(dur - 0.5, exact_first_db + k * exact_bar_sec)), 3)

    # 1. Determine true first_drop_bar & intro_type from 4-stem bar energy
    first_drop_sec = float(ana.get("first_drop_sec") or exact_first_db)
    first_vocal_sec = float(ana.get("first_vocal_sec") or exact_first_db)

    # Inspect intro bars (first 4 bars)
    intro_bars = bars[:4] if len(bars) >= 4 else bars
    intro_drums_avg = float(np.mean([b.get("drums_db", -40.0) for b in intro_bars])) if intro_bars else -40.0
    intro_bass_avg = float(np.mean([b.get("bass_db", -40.0) for b in intro_bars])) if intro_bars else -40.0
    intro_vox_avg = float(np.mean([b.get("vocals_db", -40.0) for b in intro_bars])) if intro_bars else -40.0
    intro_other_avg = float(np.mean([b.get("other_db", -40.0) for b in intro_bars])) if intro_bars else -40.0

    # Find first true energetic drop bar (drums_db >= -15 and bass_db >= -18)
    body_drums = [b.get("drums_db", -40.0) for b in bars if b.get("drums_db", -40.0) > -28.0]
    drums_ref = float(np.percentile(body_drums, 70)) if body_drums else -12.0

    # Find first true beat-entry drop bar inside opening 36s (drums_db >= drums_ref - 6.5)
    early_bars = [b for b in bars if float(b.get("t_start", 0.0)) <= 36.0]
    drop_bar_obj = next(
        (b for b in early_bars if b.get("drums_db", -40.0) >= drums_ref - 6.5),
        None,
    )
    if drop_bar_obj is not None:
        first_drop_sec = float(drop_bar_obj.get("t_start", first_drop_sec))
    elif first_drop_sec > 36.0:
        first_drop_sec = min(float(ana.get("first_drop_sec") or exact_first_db), 24.0)
    first_drop_snapped = snap_to_bar(first_drop_sec)

    if first_drop_snapped <= exact_bar_sec * 1.5 and intro_drums_avg >= drums_ref - 6.0:
        intro_type = "instant_drop"
        intro_label = "第1拍直炸主鼓"
    elif intro_drums_avg < drums_ref - 9.0 and intro_vox_avg < -18.0:
        intro_type = "ambient_no_drums"
        intro_label = "无鼓氛围/旋律前奏"
    elif intro_vox_avg >= -16.5:
        intro_type = "vocal_intro"
        intro_label = "开场即人声"
    else:
        intro_type = "clean_drums_intro"
        intro_label = "干净纯鼓前奏"

    # 2. Classify outro_type (last 8 active bars before final 2s fade)
    active_bars = [b for b in bars if float(b.get("t_start", 0.0)) < max(10.0, dur - 2.5)]
    outro_bars = active_bars[-8:] if len(active_bars) >= 8 else active_bars
    outro_drums_avg = float(np.mean([b.get("drums_db", -40.0) for b in outro_bars])) if outro_bars else -40.0
    outro_vox_avg = float(np.mean([b.get("vocals_db", -40.0) for b in outro_bars])) if outro_bars else -40.0

    if outro_drums_avg >= drums_ref - 6.5 and outro_vox_avg < -18.5:
        outro_type = "clean_drums_outro"
        outro_label = "无声纯鼓尾奏"
    elif outro_drums_avg < drums_ref - 9.0:
        outro_type = "ambient_vocal_outro"
        outro_label = "无鼓氛围/清唱尾奏"
    else:
        outro_type = "abrupt_vocal_end"
        outro_label = "人声唱满到曲尾"

    # 3. Anchor true 4-bar and 8-bar structural phrase boundaries to `first_drop_snapped`!
    drop_k = round((first_drop_snapped - exact_first_db) / exact_bar_sec)
    total_bars = int(round((dur - exact_first_db) / exact_bar_sec))
    phrase_4_bars: list[float] = []
    phrase_8_bars: list[float] = []
    for k in range(0, total_bars + 1):
        t_k = round(exact_first_db + k * exact_bar_sec, 3)
        if t_k < 0.0 or t_k >= dur - 0.5:
            continue
        if (k - drop_k) % 4 == 0:
            phrase_4_bars.append(t_k)
        if (k - drop_k) % 8 == 0:
            phrase_8_bars.append(t_k)

    # 4. Detect mid-track drumless breakdowns (between 20% and 82% of duration)
    breakdowns_sec: list[float] = []
    in_bd = False
    for b in bars:
        ts = float(b.get("t_start", 0.0))
        if ts < dur * 0.20 or ts > dur * 0.82:
            continue
        if b.get("drums_db", -40.0) < drums_ref - 11.0:
            if not in_bd:
                breakdowns_sec.append(snap_to_bar(ts))
                in_bd = True
        else:
            in_bd = False

    # 5. Compute Pro DJ Hot Cues (exact Back-Timing & Phrase-Locked Mix-Out!)
    cue_intro = round(exact_first_db, 3)
    cue_first_drop = first_drop_snapped
    cue_pre_drop_4bar = round(max(cue_intro, cue_first_drop - exact_bar_sec * 4.0), 3)
    cue_pre_drop_8bar = round(max(cue_intro, cue_first_drop - exact_bar_sec * 8.0), 3)

    # Best Quick-Mix Out: 8-bar phrase boundary in [45%..72%] of track with lowest vocal density right after it!
    def vocal_density_after(t_sec: float, window_sec: float = 8.0) -> float:
        seg_b = [b for b in bars if t_sec <= float(b.get("t_start", 0.0)) < t_sec + window_sec]
        if not seg_b:
            return -10.0
        return float(np.mean([b.get("vocals_db", -20.0) for b in seg_b]))

    qm_cands = [t for t in phrase_8_bars if dur * 0.42 <= t <= dur * 0.75]
    if not qm_cands:
        qm_cands = [t for t in phrase_4_bars if dur * 0.42 <= t <= dur * 0.75]
    if qm_cands:
        cue_quick_out = min(qm_cands, key=lambda t: vocal_density_after(t, exact_bar_sec * 4.0))
    else:
        cue_quick_out = round(dur * 0.60, 2)

    # Best Full-Play Out: 4/8-bar phrase boundary ~12–20s before end (or ~8s if song is short)
    lead_sec = min(18.0, max(8.0, exact_bar_sec * 6.0))
    target_full = max(dur * 0.75, dur - lead_sec)
    full_cands = [t for t in phrase_4_bars if dur * 0.74 <= t <= dur - 4.0]
    if full_cands:
        cue_full_out = min(full_cands, key=lambda t: abs(t - target_full))
    else:
        cue_full_out = round(max(30.0, dur - 10.0), 2)

    # 6. Per-track DJ Playbook recommendations & energy score (1..10)
    lufs_val = float(lufs) if lufs is not None else -9.0
    energy_score = int(round(max(1.0, min(10.0, 5.5 + (lufs_val + 9.0) * 0.75 + (club_bpm - 110.0) * 0.04))))

    if intro_type == "ambient_no_drums":
        rec_in = ["silk_32beat_blend", "echo_cloud_bridge", "lpf_dark_swell"]
        avoid_in = ["vinyl_brake_slam"]
        in_note = f"前奏 {first_drop_snapped:.1f}s 无鼓铺垫，绝配提前叠在旧歌尾奏上做 Mashup，让第 {first_drop_snapped:.0f}s 鼓点精准接管；避免硬刹车砸进 0:00 造成能量塌陷。"
    elif intro_type == "instant_drop":
        rec_in = ["loop_roll_drop", "fakeout_drop", "stem_acapella_bridge", "vinyl_brake_slam", "backspin_drop"]
        avoid_in = []
        in_note = "第 1 拍直接进重鼓，极适合 8 小节清唱叠新鼓、滚鼓/假停顿砸第 1 拍，或 Loop-Out 后直接落地。"
    elif intro_type == "vocal_intro":
        rec_in = ["stem_acapella_bridge", "lpf_dark_swell", "echo_cloud_bridge"]
        avoid_in = ["stem_drum_transplant"]
        in_note = "开场即带人声，叠轨期间必须先静音新歌人声轨（或等旧歌回声清空）再释放人声，杜绝双人声打架。"
    else:
        rec_in = ["silk_32beat_blend", "stem_drum_transplant", "lpf_dark_swell"]
        avoid_in = []
        in_note = "纯鼓前奏非常干净，最适合 32 拍等功率长融或 Re-Drum 鼓组移植，零冲突无缝衔接。"

    if outro_type == "clean_drums_outro":
        rec_out = ["silk_32beat_blend", "stem_drum_transplant", "stem_acapella_bridge"]
        out_note = "尾奏是干净无声纯鼓，可直接作为下一首无鼓前奏的天然 Mashup 伴奏床。"
    elif outro_type == "ambient_vocal_outro":
        rec_out = ["echo_cloud_bridge", "lpf_dark_swell"]
        out_note = "尾奏鼓组退去进入氛围/清唱，最适合挂 Echoverb 化作云雾桥接大跨速新歌。"
    else:
        rec_out = ["loop_out_blend", "stem_acapella_bridge", "echo_cloud_bridge"]
        out_note = "人声一直唱到曲尾，切出时建议用 4/8 拍纯鼓 Loop-Out 造乐尾，或留人声做清唱回声淡出。"

    return {
        "track_id": tid,
        "file_name": file_name,
        "artist": artist,
        "title": title,
        "label": f"{artist} - {title}",
        "camelot": camelot,
        "duration_sec": round(dur, 2),
        "raw_bpm_beat_this": round(raw_bpm, 2),
        "exact_bpm": exact_bpm,
        "club_bpm": club_bpm,
        "exact_bar_sec": round(exact_bar_sec, 5),
        "exact_first_downbeat_sec": exact_first_db,
        "ransac_inlier_ratio": inlier_ratio,
        "energy_lufs": round(lufs_val, 2),
        "energy_score": energy_score,
        "intro_type": intro_type,
        "intro_label": intro_label,
        "outro_type": outro_type,
        "outro_label": outro_label,
        "first_drop_sec": first_drop_snapped,
        "first_vocal_sec": round(first_vocal_sec, 2),
        "hot_cues": {
            "cue_intro_start": cue_intro,
            "cue_pre_drop_8bar": cue_pre_drop_8bar,
            "cue_pre_drop_4bar": cue_pre_drop_4bar,
            "cue_first_drop": cue_first_drop,
            "cue_quick_mix_out": round(cue_quick_out, 3),
            "cue_full_out": round(cue_full_out, 3),
        },
        "phrase_4_bars": phrase_4_bars,
        "phrase_8_bars": phrase_8_bars,
        "breakdowns_sec": breakdowns_sec[:6],
        "recommended_mix_in": rec_in,
        "recommended_mix_out": rec_out,
        "avoid_in": avoid_in,
        "playbook_summary": f"【入】{in_note} 【出】{out_note}",
    }


def main() -> None:
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute(
        """
        SELECT id, file_name, artist, title, camelot, energy_lufs, bpm, bpm_gpu
        FROM tracks WHERE is_original = 0 ORDER BY id ASC
        """
    ).fetchall()

    profiles: dict[str, Any] = {}
    updates: list[tuple[float, int]] = []
    print(f"{'Title':24s} | {'OldBPM':>6s} -> {'ExactBPM':>8s} | {'Inlier':>6s} | {'Intro':16s} | {'Outro':18s} | {'Drop':>5s} | {'QMOut':>5s}")
    print("-" * 112)

    for tid, fname, artist, title, cam, lufs, bpm_l, bpm_g in rows:
        ana_p = STEMS_DIR / f"{Path(fname).stem}.analysis.json"
        if not ana_p.is_file():
            continue
        ana = json.loads(ana_p.read_text(encoding="utf-8"))
        prof = analyze_track_musicology(
            tid=tid,
            file_name=fname,
            artist=artist or "Unknown",
            title=title or Path(fname).stem,
            camelot=cam or "",
            lufs=lufs,
            ana=ana,
        )
        profiles[str(tid)] = prof
        updates.append((prof["exact_bpm"], tid))
        print(
            f"{prof['title'][:24]:24s} | {prof['raw_bpm_beat_this']:6.2f} -> {prof['exact_bpm']:8.2f} | "
            f"{prof['ransac_inlier_ratio']*100:5.1f}% | {prof['intro_type']:16s} | {prof['outro_type']:18s} | "
            f"{prof['first_drop_sec']:5.1f} | {prof['hot_cues']['cue_quick_mix_out']:5.1f}"
        )

    for exact_bpm, tid in updates:
        conn.execute("UPDATE tracks SET bpm_gpu = ? WHERE id = ?", (exact_bpm, tid))
    conn.commit()
    conn.close()

    PROFILES_JSON.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "count": len(profiles),
        "method": "RANSAC+OLS exact constant-tempo BPM + 4-stem per-bar phrase/cue musicology",
        "profiles": profiles,
    }
    PROFILES_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved {len(profiles)} Track Musicology Profiles to {PROFILES_JSON} and updated music_library.db!")


if __name__ == "__main__":
    main()
