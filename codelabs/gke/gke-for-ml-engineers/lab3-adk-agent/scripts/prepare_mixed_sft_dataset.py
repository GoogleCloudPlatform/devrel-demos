#!/usr/bin/env python3
"""Blend the Flipkart SFT data with Dolly 15k general instruction data."""
import argparse
import json
import os
import random

# Dolly categories about answering from supplied text; these get extra weight.
GROUNDED_CATEGORIES = {"closed_qa", "information_extraction", "summarization"}


def read_jsonl(path):
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def conversational(prompt, completion):
    return {
        "prompt": [{"role": "user", "content": prompt}],
        "completion": [{"role": "assistant", "content": completion}],
    }


def load_dolly(path):
    """Return (grounded, other) lists of records in conversational format."""
    grounded, other = [], []
    for rec in read_jsonl(path):
        instruction = (rec.get("instruction") or "").strip()
        context = (rec.get("context") or "").strip()
        response = (rec.get("response") or "").strip()
        if not instruction or not response:
            continue
        prompt = f"{instruction}\n\n{context}" if context else instruction
        row = conversational(prompt, response)
        (grounded if rec.get("category") in GROUNDED_CATEGORIES else other).append(row)
    return grounded, other


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--flipkart-dir", default="data/sft")
    parser.add_argument("--dolly", default="data/general/dolly-15k.jsonl")
    parser.add_argument("--out-dir", default="data/sft_mixed")
    parser.add_argument("--general-fraction", type=float, default=0.28,
                        help="Share of the training set that is general data")
    parser.add_argument("--grounded-share", type=float, default=0.5,
                        help="Share of the general data taken from the grounded categories")
    parser.add_argument("--eval-general", type=int, default=150)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()
    if not 0.0 < args.general_fraction < 1.0:
        raise SystemExit("--general-fraction must be between 0 and 1")

    rng = random.Random(args.seed)
    flipkart_train = list(read_jsonl(os.path.join(args.flipkart_dir, "train.jsonl")))
    flipkart_eval = list(read_jsonl(os.path.join(args.flipkart_dir, "eval.jsonl")))
    grounded, other = load_dolly(args.dolly)
    rng.shuffle(grounded)
    rng.shuffle(other)

    # Hold out the general eval records first, so they never appear in training.
    n_eval_grounded = min(len(grounded), args.eval_general // 2)
    n_eval_other = min(len(other), args.eval_general - n_eval_grounded)
    eval_general = grounded[:n_eval_grounded] + other[:n_eval_other]
    grounded, other = grounded[n_eval_grounded:], other[n_eval_other:]

    f = args.general_fraction
    n_general = round(len(flipkart_train) * f / (1.0 - f))
    n_grounded = min(len(grounded), round(n_general * args.grounded_share))
    n_other = min(len(other), n_general - n_grounded)
    general_train = grounded[:n_grounded] + other[:n_other]

    train = flipkart_train + general_train
    eval_rows = flipkart_eval + eval_general
    rng.shuffle(train)
    rng.shuffle(eval_rows)

    os.makedirs(args.out_dir, exist_ok=True)
    for name, rows in (("train", train), ("eval", eval_rows)):
        path = os.path.join(args.out_dir, f"{name}.jsonl")
        with open(path, "w", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"wrote {len(rows):>6,} records -> {path}")
    print(f"\nflipkart train : {len(flipkart_train):,}")
    print(f"general train  : {len(general_train):,} ({n_grounded:,} grounded + {n_other:,} other)")
    print(f"general share  : {len(general_train) / len(train):.1%}")


if __name__ == "__main__":
    main()
