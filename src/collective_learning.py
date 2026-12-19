"""Collective Anonymous Feedback Learning & Lightweight Strategy Distillation Engine.

Privacy-by-design:
  - NEVER records audio, lyrics, file paths, artist names, song titles, or user identities.
  - Emits ONLY coarse numeric/categorical musicology features:
      schema_version, ts_month, style, bpm_bucket, bpm_rel, camelot_bucket,
      from_outro_type, to_intro_type, genre_mode, timing_mode, rating (+1 / -1)
  - Trains a zero-dependency (pure Python/math) L2-regularized logistic ranking model
    (`collective_ranker.json`) from many users' anonymized JSONL bundles, distilling
    crowd DJ ear feedback back into every user's local `design_pairwise_transition()`.
"""

from __future__ import annotations

import json
import math
import random
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1


def bucket_bpm_diff(diff_pct: float) -> str:
    if diff_pct <= 2.0:
        return "d_0_2"
    if diff_pct <= 5.0:
        return "d_2_5"
    if diff_pct <= 8.0:
        return "d_5_8"
    if diff_pct <= 15.0:
        return "d_8_15"
    return "d_15_plus"


def bucket_camelot(dist: int) -> str:
    if dist <= 0:
        return "k_exact"
    if dist == 1:
        return "k_harm"
    return "k_clash"


def anonymize_feedback_event(
    *,
    style: str,
    bpm_diff_pct: float,
    bpm_rel: str,
    camelot_dist: int,
    from_outro_type: str,
    to_intro_type: str,
    genre_mode: str,
    timing_mode: str,
    rating: str,
) -> dict[str, Any] | None:
    """Convert one rated transition into a strictly anonymized feature record."""
    if rating not in ("up", "down"):
        return None
    if not style:
        return None
    return {
        "schema_version": SCHEMA_VERSION,
        "ts_month": datetime.now(timezone.utc).strftime("%Y-%m"),
        "style": str(style),
        "bpm_bucket": bucket_bpm_diff(float(bpm_diff_pct)),
        "bpm_rel": str(bpm_rel or "direct"),
        "camelot_bucket": bucket_camelot(int(camelot_dist)),
        "from_outro_type": str(from_outro_type or "unknown"),
        "to_intro_type": str(to_intro_type or "unknown"),
        "genre_mode": str(genre_mode or "auto"),
        "timing_mode": str(timing_mode or "phrase_lock"),
        "label": 1 if rating == "up" else 0,
    }


def extract_features(rec: dict[str, Any]) -> list[str]:
    """Crossed categorical features linking transition style to musical context."""
    st = str(rec.get("style", "unknown"))
    bpm_b = str(rec.get("bpm_bucket", "unknown"))
    rel = str(rec.get("bpm_rel", "direct"))
    cam = str(rec.get("camelot_bucket", "k_harm"))
    outro = str(rec.get("from_outro_type", "unknown"))
    intro = str(rec.get("to_intro_type", "unknown"))
    genre = str(rec.get("genre_mode", "auto"))
    timing = str(rec.get("timing_mode", "phrase_lock"))
    return [
        "__bias__",
        f"s={st}",
        f"s={st}|b={bpm_b}",
        f"s={st}|r={rel}",
        f"s={st}|k={cam}",
        f"s={st}|o={outro}",
        f"s={st}|i={intro}",
        f"s={st}|o={outro}|i={intro}",
        f"s={st}|g={genre}",
        f"s={st}|t={timing}",
    ]


def _sigmoid(z: float) -> float:
    if z >= 20.0:
        return 1.0
    if z <= -20.0:
        return 0.0
    return 1.0 / (1.0 + math.exp(-z))


def append_anonymized_event(outbox_path: Path, record: dict[str, Any]) -> None:
    outbox_path.parent.mkdir(parents=True, exist_ok=True)
    with outbox_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def load_jsonl_records(paths: list[Path]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for p in paths:
        if not p.is_file():
            continue
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if (
                    isinstance(obj, dict)
                    and obj.get("schema_version") == SCHEMA_VERSION
                    and obj.get("style")
                    and obj.get("label") in (0, 1)
                ):
                    records.append(obj)
            except Exception:
                continue
    return records


def train_distilled_ranker(
    records: list[dict[str, Any]],
    *,
    epochs: int = 28,
    lr: float = 0.22,
    l2_reg: float = 0.06,
    min_feature_count: int = 2,
    seed: int = 42,
) -> tuple[dict[str, Any], dict[str, float]]:
    """Train a tiny, portable L2-regularized logistic transition ranker (zero external deps).
    Returns: `(model_dict, metrics_dict)`.
    """
    if len(records) < 4:
        raise ValueError(f"Need at least 4 anonymized feedback records to train, got {len(records)}")

    rng = random.Random(seed)
    shuffled = list(records)
    rng.shuffle(shuffled)

    # Hold out 20% for honest validation metrics when enough data exists
    if len(shuffled) >= 20:
        cut = max(4, int(round(len(shuffled) * 0.2)))
        val_set = shuffled[:cut]
        train_set = shuffled[cut:]
    else:
        train_set = shuffled
        val_set = shuffled

    feat_counts = Counter()
    for r in train_set:
        for fk in extract_features(r):
            feat_counts[fk] += 1

    active_feats = {fk for fk, c in feat_counts.items() if c >= min_feature_count or fk == "__bias__" or fk.startswith("s=")}
    weights: dict[str, float] = {fk: 0.0 for fk in active_feats}

    # SGD with gentle learning rate decay & L2 regularization
    for ep in range(epochs):
        rng.shuffle(train_set)
        step_lr = lr / (1.0 + 0.08 * ep)
        for r in train_set:
            y = float(r["label"])
            feats = [fk for fk in extract_features(r) if fk in weights]
            z = sum(weights[fk] for fk in feats)
            p = _sigmoid(z)
            err = y - p
            for fk in feats:
                reg = 0.0 if fk == "__bias__" else l2_reg * weights[fk]
                weights[fk] += step_lr * (err - reg)

    # Evaluate validation accuracy & Brier score
    correct = 0
    brier_sum = 0.0
    for r in val_set:
        feats = [fk for fk in extract_features(r) if fk in weights]
        p = _sigmoid(sum(weights[fk] for fk in feats))
        y = float(r["label"])
        if (p >= 0.5 and y == 1.0) or (p < 0.5 and y == 0.0):
            correct += 1
        brier_sum += (p - y) ** 2

    val_acc = correct / max(1, len(val_set))
    val_brier = brier_sum / max(1, len(val_set))

    # Drop near-zero weights so the distilled JSON stays ultra-compact
    pruned = {k: round(v, 4) for k, v in sorted(weights.items()) if k == "__bias__" or abs(v) >= 0.01}

    model = {
        "model_version": "collective_ranker_v1",
        "schema_version": SCHEMA_VERSION,
        "trained_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "num_records": len(records),
        "num_train": len(train_set),
        "num_val": len(val_set),
        "val_accuracy": round(val_acc, 4),
        "val_brier": round(val_brier, 4),
        "weights": pruned,
    }
    metrics = {
        "num_records": float(len(records)),
        "num_features": float(len(pruned)),
        "val_accuracy": round(val_acc, 4),
        "val_brier": round(val_brier, 4),
    }
    return model, metrics


def score_candidate_with_ranker(
    model: dict[str, Any] | None,
    *,
    style: str,
    bpm_diff_pct: float,
    bpm_rel: str,
    camelot_dist: int,
    from_outro_type: str,
    to_intro_type: str,
    genre_mode: str,
    timing_mode: str,
) -> float:
    """Return probability-centered score in `[-0.5, +0.5]` (0.0 if no distilled model loaded)."""
    if not model or not isinstance(model.get("weights"), dict):
        return 0.0
    weights: dict[str, float] = model["weights"]
    fake_rec = {
        "style": style,
        "bpm_bucket": bucket_bpm_diff(float(bpm_diff_pct)),
        "bpm_rel": str(bpm_rel or "direct"),
        "camelot_bucket": bucket_camelot(int(camelot_dist)),
        "from_outro_type": str(from_outro_type or "unknown"),
        "to_intro_type": str(to_intro_type or "unknown"),
        "genre_mode": str(genre_mode or "auto"),
        "timing_mode": str(timing_mode or "phrase_lock"),
    }
    z = sum(float(weights.get(fk, 0.0)) for fk in extract_features(fake_rec))
    return _sigmoid(z) - 0.5


def load_distilled_ranker(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("weights"), dict):
            return data
    except Exception:
        return None
    return None
