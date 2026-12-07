#!/usr/bin/env python3
"""Renders a MacroChef recipe.json file as a terminal recipe card."""

import json
from pathlib import Path
import sys

from db import get_connection, DEFAULT_DB


def render_recipe_card(recipe_path: Path, db_path: Path = DEFAULT_DB) -> str:
    recipe = json.loads(recipe_path.read_text())
    conn = get_connection(db_path)
    catalog = {
        row["id"]: dict(row)
        for row in conn.execute("SELECT * FROM ingredients").fetchall()
    }
    conn.close()

    servings = recipe["servings"]
    totals = {"calories": 0.0, "protein_g": 0.0, "carbs_g": 0.0, "fat_g": 0.0, "cost": 0.0}
    ingredient_lines = []
    for item in recipe["ingredients"]:
        ing_id = item["id"]
        grams = item["grams"]
        info = catalog.get(ing_id)
        if not info:
            ingredient_lines.append(f"  - [UNKNOWN ID: {ing_id}] ({grams}g)")
            continue
        factor = grams / 100.0
        item_cost = info["cost_per_100g_usd"] * factor
        totals["calories"] += info["calories_per_100g"] * factor
        totals["protein_g"] += info["protein_g_per_100g"] * factor
        totals["carbs_g"] += info["carbs_g_per_100g"] * factor
        totals["fat_g"] += info["fat_g_per_100g"] * factor
        totals["cost"] += item_cost
        ingredient_lines.append(f"  - {grams:>4}g  {info['name']} (${item_cost:.2f})")

    lines = [
        "=" * 64,
        f"  {recipe['title']}",
        f"  Servings: {servings}   |   Total Cost: ${totals['cost']:.2f}",
        "=" * 64,
        "",
        "Ingredients:",
        *ingredient_lines,
        "",
        "Nutrition Per Serving:",
        f"  Calories : {totals['calories'] / servings:>6.1f} kcal",
        f"  Protein  : {totals['protein_g'] / servings:>6.1f} g",
        f"  Carbs    : {totals['carbs_g'] / servings:>6.1f} g",
        f"  Fat      : {totals['fat_g'] / servings:>6.1f} g",
        "",
        "Steps:",
    ]
    for idx, step in enumerate(recipe.get("steps", []), start=1):
        lines.append(f"  {idx}. {step}")
    lines.append("=" * 64)
    return "\n".join(lines)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("Usage: python3 app/recipe_card.py <path/to/recipe.json>")
        sys.exit(1)
    print(render_recipe_card(Path(sys.argv[1])))
