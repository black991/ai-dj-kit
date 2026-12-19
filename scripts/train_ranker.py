"""Aggregate anonymized feedback bundles from multiple users and distill `collective_ranker.json`.

Usage:
  python scripts/train_ranker.py --inbox collective_inbox/ --out memory/collective_ranker.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import config  # noqa: E402
from collective_learning import load_jsonl_records, train_distilled_ranker  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Train distilled collective DJ transition ranker")
    parser.add_argument("--inbox", type=Path, default=config.KIT_ROOT / "collective_inbox", help="Folder of *.jsonl bundles")
    parser.add_argument("--out", type=Path, default=config.COLLECTIVE_RANKER_JSON, help="Output distilled model JSON")
    parser.add_argument("--epochs", type=int, default=28)
    args = parser.parse_args()

    files = sorted(args.inbox.glob("*.jsonl")) if args.inbox.is_dir() else ([args.inbox] if args.inbox.is_file() else [])
    if not files:
        print(f"No .jsonl feedback bundles found in {args.inbox}")
        return 1

    records = load_jsonl_records(files)
    if len(records) < 4:
        print(f"Found only {len(records)} valid records (need >= 4)")
        return 1

    model, metrics = train_distilled_ranker(records, epochs=args.epochs)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(model, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Distilled ranker saved -> {args.out}")
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
