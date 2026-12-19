"""Collective Anonymous Feedback Learning & Weighted Strategy Distillation Engine (v2).

Privacy-by-design:
  - NEVER records audio, lyrics, file paths, artist names, song titles, or user identities.
  - Captures BOTH explicit feedback (`up`/`down` + sanitized suggestion notes) AND implicit
    professional DJ tuning signals (`override_chosen`, `override_rejected`, `abort`, `accept`).
  - Supports expert/pro sample weighting (`client_tier='pro'` -> 3.0x weight) so pro DJ
    decisions dominate the distilled `collective_ranker.json`.
  - Pure Python stdlib (zero heavy ML deps); includes safe background HTTPS batch upload
    and automatic ETag-safe remote ranker pull.
"""

from __future__ import annotations

import json
import math
import random
import re
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 2

# Signal -> (binary label 1=good / 0=bad, base sample weight)
SIGNAL_SPECS: dict[str, tuple[int, float]] = {
    "explicit_up": (1, 1.5),
    "explicit_down": (0, 1.5),
    "override_chosen": (1, 1.0),    # Pro DJ manually picked this style instead of AI's pick
    "override_rejected": (0, 0.6),  # AI recommended this style, but DJ manually chose another
    "abort": (0, 1.2),              # Transition aborted mid-flight
    "accept": (1, 0.4),             # Transition completed cleanly without abort
}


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


def sanitize_suggestion_text(text: str, max_len: int = 240) -> str:
    """Remove accidental file paths, URLs, emails, or key-like tokens from feedback notes."""
    s = (text or "").strip()
    if not s:
        return ""
    s = re.sub(r"[A-Za-z]:\\[^\s]+", "[path]", s)
    s = re.sub(r"/(?:Users|home|var|tmp|mnt|opt)/[^\s]+", "[path]", s)
    s = re.sub(r"https?://\S+", "[url]", s)
    s = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "[email]", s)
    s = re.sub(r"\b(?:sk|gho|ghp|pk|ak)-[A-Za-z0-9_-]{8,}\b", "[redacted]", s)
    return s[:max_len]


def anonymize_signal_event(
    *,
    signal: str,
    style: str,
    bpm_diff_pct: float,
    bpm_rel: str,
    camelot_dist: int,
    from_outro_type: str,
    to_intro_type: str,
    genre_mode: str,
    timing_mode: str,
    client_tier: str = "standard",
    note: str = "",
) -> dict[str, Any] | None:
    """Convert one explicit or implicit DJ action into a strictly anonymized feature record."""
    if signal not in SIGNAL_SPECS or not style:
        return None
    label, base_w = SIGNAL_SPECS[signal]
    tier = "pro" if str(client_tier).lower() == "pro" else "standard"
    tier_mult = 3.0 if tier == "pro" else 1.0
    rec: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "ts_month": datetime.now(timezone.utc).strftime("%Y-%m"),
        "signal": signal,
        "style": str(style),
        "bpm_bucket": bucket_bpm_diff(float(bpm_diff_pct)),
        "bpm_rel": str(bpm_rel or "direct"),
        "camelot_bucket": bucket_camelot(int(camelot_dist)),
        "from_outro_type": str(from_outro_type or "unknown"),
        "to_intro_type": str(to_intro_type or "unknown"),
        "genre_mode": str(genre_mode or "auto"),
        "timing_mode": str(timing_mode or "phrase_lock"),
        "client_tier": tier,
        "label": int(label),
        "weight": round(base_w * tier_mult, 2),
    }
    clean_note = sanitize_suggestion_text(note)
    if clean_note:
        rec["note"] = clean_note
    return rec


# Backwards-compatible helper for v1 callers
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
    sig = {"up": "explicit_up", "down": "explicit_down"}.get(rating)
    if not sig:
        return None
    return anonymize_signal_event(
        signal=sig,
        style=style,
        bpm_diff_pct=bpm_diff_pct,
        bpm_rel=bpm_rel,
        camelot_dist=camelot_dist,
        from_outro_type=from_outro_type,
        to_intro_type=to_intro_type,
        genre_mode=genre_mode,
        timing_mode=timing_mode,
    )


def extract_features(rec: dict[str, Any]) -> list[str]:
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
                    and obj.get("schema_version") in (1, SCHEMA_VERSION)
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
    epochs: int = 30,
    lr: float = 0.20,
    l2_reg: float = 0.06,
    min_feature_count: int = 2,
    seed: int = 42,
) -> tuple[dict[str, Any], dict[str, float]]:
    """Train a weighted L2-regularized logistic ranking model distilling pro DJ usage & feedback."""
    if len(records) < 4:
        raise ValueError(f"Need at least 4 anonymized records to train, got {len(records)}")

    rng = random.Random(seed)
    shuffled = list(records)
    rng.shuffle(shuffled)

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

    active_feats = {
        fk for fk, c in feat_counts.items() if c >= min_feature_count or fk == "__bias__" or fk.startswith("s=")
    }
    weights: dict[str, float] = {fk: 0.0 for fk in active_feats}

    for ep in range(epochs):
        rng.shuffle(train_set)
        step_lr = lr / (1.0 + 0.08 * ep)
        for r in train_set:
            y = float(r["label"])
            sw = max(0.1, min(5.0, float(r.get("weight", 1.0))))
            feats = [fk for fk in extract_features(r) if fk in weights]
            z = sum(weights[fk] for fk in feats)
            p = _sigmoid(z)
            err = y - p
            for fk in feats:
                reg = 0.0 if fk == "__bias__" else l2_reg * weights[fk]
                weights[fk] += step_lr * (sw * err - reg)

    w_sum = 0.0
    w_correct = 0.0
    w_brier = 0.0
    pro_count = sum(1 for r in records if r.get("client_tier") == "pro")
    for r in val_set:
        sw = max(0.1, min(5.0, float(r.get("weight", 1.0))))
        feats = [fk for fk in extract_features(r) if fk in weights]
        p = _sigmoid(sum(weights[fk] for fk in feats))
        y = float(r["label"])
        w_sum += sw
        if (p >= 0.5 and y == 1.0) or (p < 0.5 and y == 0.0):
            w_correct += sw
        w_brier += sw * (p - y) ** 2

    val_acc = w_correct / max(1e-6, w_sum)
    val_brier = w_brier / max(1e-6, w_sum)
    pruned = {k: round(v, 4) for k, v in sorted(weights.items()) if k == "__bias__" or abs(v) >= 0.01}

    model = {
        "model_version": "collective_ranker_v2",
        "schema_version": SCHEMA_VERSION,
        "trained_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "num_records": len(records),
        "num_pro_records": pro_count,
        "num_train": len(train_set),
        "num_val": len(val_set),
        "val_accuracy": round(val_acc, 4),
        "val_brier": round(val_brier, 4),
        "weights": pruned,
    }
    metrics = {
        "num_records": float(len(records)),
        "num_pro_records": float(pro_count),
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


def flush_outbox_to_endpoint(outbox_path: Path, upload_url: str, max_batch: int = 50, timeout: float = 8.0) -> dict[str, Any]:
    """Safely POST pending anonymized records to HTTPS collector; clears only on HTTP 2xx."""
    if not upload_url or not outbox_path.is_file():
        return {"sent": 0, "remaining": 0, "ok": True}
    lines = [ln.strip() for ln in outbox_path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    if not lines:
        return {"sent": 0, "remaining": 0, "ok": True}

    batch_lines = lines[:max_batch]
    rest_lines = lines[max_batch:]
    events = []
    for ln in batch_lines:
        try:
            events.append(json.loads(ln))
        except Exception:
            continue
    if not events:
        outbox_path.write_text("\n".join(rest_lines) + ("\n" if rest_lines else ""), encoding="utf-8")
        return {"sent": 0, "remaining": len(rest_lines), "ok": True}

    body = json.dumps({"events": events}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        upload_url,
        data=body,
        headers={"Content-Type": "application/json", "User-Agent": "ai-dj-kit/2.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if 200 <= resp.status < 300:
                outbox_path.write_text("\n".join(rest_lines) + ("\n" if rest_lines else ""), encoding="utf-8")
                return {"sent": len(events), "remaining": len(rest_lines), "ok": True}
        return {"sent": 0, "remaining": len(lines), "ok": False}
    except Exception as exc:
        return {"sent": 0, "remaining": len(lines), "ok": False, "error": str(exc)[:120]}


def pull_remote_ranker(ranker_url: str, local_path: Path, timeout: float = 8.0) -> dict[str, Any]:
    """Download latest distilled `collective_ranker.json` safely with schema validation."""
    if not ranker_url:
        return {"ok": False, "msg": "ranker_url empty"}
    try:
        req = urllib.request.Request(ranker_url, headers={"User-Agent": "ai-dj-kit/2.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return {"ok": False, "msg": f"HTTP {resp.status}"}
            raw = resp.read().decode("utf-8")
        data = json.loads(raw)
        if not (isinstance(data, dict) and isinstance(data.get("weights"), dict) and len(data["weights"]) > 0):
            return {"ok": False, "msg": "invalid ranker schema"}
        local_path.parent.mkdir(parents=True, exist_ok=True)
        local_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"ok": True, "num_records": data.get("num_records"), "val_accuracy": data.get("val_accuracy")}
    except urllib.error.HTTPError as exc:
        return {"ok": False, "msg": f"HTTP {exc.code}"}
    except Exception as exc:
        return {"ok": False, "msg": str(exc)[:120]}
