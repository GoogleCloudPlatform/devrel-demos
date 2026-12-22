#!/usr/bin/env python3
"""Evaluate the recommendation agent across a set of customers.

Usage:
    PYTHONPATH=. python3 tests/test_recommendations.py --users 25 --json /tmp/eval.json
"""
import argparse
import asyncio
import json
import re
import statistics
import sys

from adk_agent import bq_tools
from adk_agent.config import config
from scripts.run_agent import run_once

EXPECTED_TOOLS = {"get_customer_profile", "get_purchase_history", "search_product_catalog"}

# "1. <name> - <price> - <reason>", lenient about separators and currency symbols.
LINE_RE = re.compile(
    r"^\s*\d+[.)]\s*(?P<name>.+?)\s*[-\u2013]\s*"
    r"(?:[$\u20b9]|Rs\.?)?\s*(?P<price>[\d.,]+)\s*[-\u2013]\s*\S"
)
# Signs the model fell back to the Codelab 2 description template.
LEAKAGE_MARKERS = ["features and description", "key features of", "specifications of", "in the box"]
# Signs the model copied raw tool output.
ECHO_MARKERS = ['name="', "rating=", "| price ", "price="]


def canon(name: str) -> str:
    """Normalise a product name for lookup: strip quotes, <...>, a trailing (Category), extra spaces."""
    s = name.strip().strip('"').strip().strip("<>").strip()
    s = re.sub(r"\s*\([^)]*\)\s*$", "", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip().lower()


def catalog_index() -> dict:
    rows = bq_tools._run(  # noqa: SLF001
        f"SELECT name, discounted_price, stock_count FROM "
        f"`{config.project_id}.{config.bq_dataset}.products`",
        [],
    )
    return {canon(r["name"]): r for r in rows}


def score(result: dict, catalog: dict) -> dict:
    text = (result["response"] or "").strip()
    parsed = [m for m in (LINE_RE.match(ln) for ln in text.splitlines() if ln.strip()) if m]
    grounded, ungrounded = 0, []
    for m in parsed:
        name = canon(m.group("name"))
        hit = catalog.get(name)
        if hit is None and len(name) >= 15:
            # Accept truncated long names.
            hit = next((v for k, v in catalog.items() if k.startswith(name[:40])), None)
        if hit:
            grounded += 1
        else:
            ungrounded.append(m.group("name").strip()[:60])
    lowered = text.lower()
    return {
        "tool_recall": len(set(result["tools_called"]) & EXPECTED_TOOLS) / len(EXPECTED_TOOLS),
        # A tool call only helps if it returned data, so count successful results too.
        "tool_success": len({t["name"] for t in result["trace"] if t["type"] == "result"
                             and (t["response"] or {}).get("status") == "success"}
                            & EXPECTED_TOOLS) / len(EXPECTED_TOOLS),
        "n_recommendations": len(parsed),
        "format_ok": len(parsed) >= 2,
        "grounded": grounded,
        "ungrounded": ungrounded,
        "grounding_ok": bool(parsed) and not ungrounded,
        "leakage": [m for m in LEAKAGE_MARKERS if m in lowered],
        "echo": [m for m in ECHO_MARKERS if m in text],
        "latency_s": result["latency_s"],
    }


def passed(s: dict) -> bool:
    return s["format_ok"] and s["grounding_ok"] and not s["leakage"] and not s["echo"]


async def evaluate(user_ids: list, query: str) -> list:
    catalog = catalog_index()
    rows = []
    for uid in user_ids:
        result = await run_once(query.format(user=uid), uid)
        s = score(result, catalog)
        s.update(user_id=uid, response=result["response"], tools_called=result["tools_called"])
        rows.append(s)
        print(f"[{'PASS' if passed(s) else 'FAIL'}] {uid}  tools={s['tool_recall']:.0%} "
              f"recs={s['n_recommendations']} grounded={s['grounded']} "
              f"leak={len(s['leakage'])} echo={len(s['echo'])} {s['latency_s']}s")
    return rows


def summarise(rows: list) -> dict:
    n = len(rows)
    return {
        "runs": n,
        "pass_rate": round(sum(passed(r) for r in rows) / n, 3),
        "tool_recall_mean": round(statistics.mean(r["tool_recall"] for r in rows), 3),
        "tool_success_mean": round(statistics.mean(r["tool_success"] for r in rows), 3),
        "format_ok_rate": round(sum(r["format_ok"] for r in rows) / n, 3),
        "grounding_ok_rate": round(sum(r["grounding_ok"] for r in rows) / n, 3),
        "leakage_rate": round(sum(bool(r["leakage"]) for r in rows) / n, 3),
        "echo_rate": round(sum(bool(r["echo"]) for r in rows) / n, 3),
        "latency_p50": round(statistics.median(r["latency_s"] for r in rows), 2),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--users", type=int, default=25)
    ap.add_argument("--start", type=int, default=101)
    ap.add_argument("--query", default="Hi, I am {user}. What should I buy next?")
    ap.add_argument("--json", help="Write the full results to this file")
    args = ap.parse_args()
    config.validate()

    user_ids = [f"user_{args.start + i}" for i in range(args.users)]
    print(f"model    : {config.model_name}")
    print(f"endpoint : {config.model_endpoint}")
    print("-" * 72)
    rows = asyncio.run(evaluate(user_ids, args.query))
    summary = summarise(rows)
    print("-" * 72)
    for k, v in summary.items():
        print(f"  {k:.<22} {v}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump({"model": config.model_name, "summary": summary, "runs": rows},
                      fh, indent=2, ensure_ascii=False)
        print(f"\nwrote {args.json}")
    return 0 if summary["pass_rate"] >= 0.5 else 1


if __name__ == "__main__":
    sys.exit(main())
