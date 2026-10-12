#!/usr/bin/env python3
"""Convert Codelab 1 output into MaxText's conversational SFT format."""
import argparse
import glob
import json
import os
import random

# Matches the price rendering produced by Codelab 1's qa_formatter.py.
ZERO_PRICE_MARKER = "\u20b90.00"


def load_records(input_dir):
    files = sorted(glob.glob(os.path.join(input_dir, "*.json")))
    if not files:
        raise SystemExit(f"No .json shards found under {input_dir!r}")
    for path in files:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if line:
                    yield json.loads(line)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", required=True)
    parser.add_argument("--out-dir", default="data/sft")
    parser.add_argument("--eval-fraction", type=float, default=0.02)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()

    total = dropped_zero_price = dropped_duplicate = dropped_incomplete = 0
    seen_prompts = set()
    pairs = []

    for rec in load_records(args.input_dir):
        total += 1
        instruction = (rec.get("instruction") or "").strip()
        context = (rec.get("input") or "").strip()
        answer = (rec.get("output") or "").strip()

        if not instruction or not answer:
            dropped_incomplete += 1
            continue
        if ZERO_PRICE_MARKER in context:
            dropped_zero_price += 1
            continue

        prompt = f"{instruction}\n\n{context}" if context else instruction
        if prompt in seen_prompts:
            dropped_duplicate += 1
            continue
        seen_prompts.add(prompt)

        # Each column must be a list of {role, content} dicts.
        pairs.append({
            "prompt": [{"role": "user", "content": prompt}],
            "completion": [{"role": "assistant", "content": answer}],
        })

    if not pairs:
        raise SystemExit("Produced 0 SFT pairs; refusing to write an empty dataset.")

    random.Random(args.seed).shuffle(pairs)
    n_eval = max(1, int(len(pairs) * args.eval_fraction))
    splits = {"eval": pairs[:n_eval], "train": pairs[n_eval:]}

    os.makedirs(args.out_dir, exist_ok=True)
    for name in ("train", "eval"):
        path = os.path.join(args.out_dir, f"{name}.jsonl")
        with open(path, "w", encoding="utf-8") as handle:
            for row in splits[name]:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"wrote {len(splits[name]):>6,} records -> {path}")

    print(f"\ninput records      : {total:,}")
    print(f"dropped zero-price : {dropped_zero_price:,}")
    print(f"dropped duplicate  : {dropped_duplicate:,}")
    print(f"dropped incomplete : {dropped_incomplete:,}")
    print(f"retained           : {len(pairs):,}")


if __name__ == "__main__":
    main()
