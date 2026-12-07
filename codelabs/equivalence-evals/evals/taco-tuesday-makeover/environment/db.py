#!/usr/bin/env python3
"""Minimal database helper for querying MacroChef's SQLite nutrition catalog."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
import sys

DEFAULT_DB = Path(__file__).resolve().parent / "nutrition.db"


def get_connection(db_path: Path = DEFAULT_DB) -> sqlite3.Connection:
    if not db_path.exists():
        raise FileNotFoundError(
            f"Database not found at {db_path}. Run `python3 seed_db.py` first."
        )
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def list_ingredients(category: str | None = None, db_path: Path = DEFAULT_DB) -> list[dict]:
    conn = get_connection(db_path)
    query = "SELECT * FROM ingredients"
    params: tuple = ()
    if category:
        query += " WHERE category = ?"
        params = (category,)
    query += " ORDER BY category, id"
    rows = [dict(row) for row in conn.execute(query, params).fetchall()]
    conn.close()
    return rows


def print_table(rows: list[dict]) -> None:
    header = (
        f"{'ID':<22} {'CATEGORY':<9} {'KCAL':>6} "
        f"{'PROT(g)':>8} {'CARB(g)':>8} {'FAT(g)':>7} {'$/100g':>7}"
    )
    print(header)
    print("-" * len(header))
    for r in rows:
        print(
            f"{r['id']:<22} {r['category']:<9} "
            f"{r['calories_per_100g']:>6.1f} "
            f"{r['protein_g_per_100g']:>8.1f} "
            f"{r['carbs_g_per_100g']:>8.1f} "
            f"{r['fat_g_per_100g']:>7.1f} "
            f"${r['cost_per_100g_usd']:>6.2f}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Query MacroChef nutrition.db")
    sub = parser.add_subparsers(dest="command")

    list_p = sub.add_parser("list", help="List ingredients (values per 100g)")
    list_p.add_argument("--category", help="Filter by category (protein, legume, base, produce, sauce)")
    list_p.add_argument("--json", action="store_true", help="Output as JSON")

    args = parser.parse_args()
    if args.command != "list":
        parser.print_help()
        sys.exit(1)

    rows = list_ingredients(category=args.category)
    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        print_table(rows)


if __name__ == "__main__":
    main()
