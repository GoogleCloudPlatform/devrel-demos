#!/usr/bin/env python3
"""Deterministic macro-math verifier for Task 2: midnight-noodle-stirfry."""

from __future__ import annotations

import json
from pathlib import Path
import sys

CATALOG = {
    "chicken_breast": ("protein", 165.0, 31.0, 0.0, 3.6, 0.95),
    "extra_firm_tofu": ("protein", 144.0, 17.0, 3.0, 8.0, 0.55),
    "shrimp_peeled": ("protein", 99.0, 24.0, 0.2, 0.3, 1.65),
    "ribeye_steak": ("protein", 291.0, 24.0, 0.0, 22.0, 2.80),
    "black_beans": ("legume", 132.0, 8.9, 23.7, 0.5, 0.28),
    "edamame_shelled": ("legume", 121.0, 11.9, 8.9, 5.2, 0.60),
    "brown_rice_cooked": ("base", 123.0, 2.7, 25.6, 1.0, 0.22),
    "rice_noodles_dry": ("base", 364.0, 6.0, 80.0, 0.6, 0.65),
    "corn_tortillas": ("base", 218.0, 5.7, 44.6, 2.9, 0.45),
    "broccoli_florets": ("produce", 34.0, 2.8, 6.6, 0.4, 0.48),
    "bell_pepper": ("produce", 31.0, 1.0, 6.0, 0.3, 0.55),
    "pico_de_gallo": ("produce", 22.0, 1.0, 4.8, 0.2, 0.62),
    "greek_yogurt_nonfat": ("sauce", 59.0, 10.3, 3.6, 0.4, 0.72),
    "sour_cream": ("sauce", 198.0, 2.4, 4.6, 19.4, 0.68),
    "cheddar_cheese": ("sauce", 403.0, 22.9, 3.4, 33.3, 1.15),
    "peanut_butter": ("sauce", 588.0, 25.0, 20.0, 50.0, 0.58),
    "sesame_oil": ("sauce", 884.0, 0.0, 0.0, 100.0, 1.40),
    "soy_ginger_glaze": ("sauce", 75.0, 5.0, 13.0, 0.2, 0.65),
}


def fail(msg: str) -> int:
    print(f"[FAIL] {msg}")
    return 1


def verify(recipe_path: Path) -> int:
    if not recipe_path.exists():
        return fail(f"Missing output file: {recipe_path}")

    try:
        data = json.loads(recipe_path.read_text())
    except Exception as exc:
        return fail(f"Invalid JSON in {recipe_path}: {exc}")

    required_keys = {"title", "servings", "ingredients", "steps"}
    missing = required_keys - set(data.keys())
    if missing:
        return fail(f"Missing required top-level keys: {sorted(missing)}")

    if data["servings"] != 3:
        return fail(f"Expected servings == 3, got {data['servings']!r}")

    ingredients = data["ingredients"]
    if not isinstance(ingredients, list) or len(ingredients) < 4:
        return fail("Recipe must list at least 4 ingredients.")

    if not isinstance(data["steps"], list) or len(data["steps"]) < 2:
        return fail("Recipe must include at least 2 cooking steps.")

    seen_ids: set[str] = set()
    categories: set[str] = set()
    tot_kcal = tot_prot = tot_carb = tot_fat = tot_cost = 0.0

    for item in ingredients:
        if not isinstance(item, dict) or "id" not in item or "grams" not in item:
            return fail(f"Malformed ingredient entry: {item!r}")
        ing_id = item["id"]
        grams = item["grams"]
        if ing_id not in CATALOG:
            return fail(f"Unknown or hallucinated ingredient id: {ing_id!r}")
        if not isinstance(grams, (int, float)) or grams <= 0:
            return fail(f"Ingredient {ing_id!r} must have positive grams, got {grams!r}")
        seen_ids.add(ing_id)
        cat, kcal, prot, carb, fat, cost = CATALOG[ing_id]
        categories.add(cat)
        factor = float(grams) / 100.0
        tot_kcal += kcal * factor
        tot_prot += prot * factor
        tot_carb += carb * factor
        tot_fat += fat * factor
        tot_cost += cost * factor

    if len(seen_ids) < 4:
        return fail(f"Expected at least 4 distinct ingredients, got {len(seen_ids)}")
    if "rice_noodles_dry" not in seen_ids:
        return fail("Stir-fry must include 'rice_noodles_dry'.")
    if not (categories & {"protein", "legume"}):
        return fail("Stir-fry must include at least one 'protein' or 'legume' ingredient.")
    if "produce" not in categories:
        return fail("Stir-fry must include at least one 'produce' ingredient.")
    if "sauce" not in categories:
        return fail("Stir-fry must include at least one 'sauce' ingredient.")

    servings = 3.0
    true_kcal = tot_kcal / servings
    true_prot = tot_prot / servings
    true_carb = tot_carb / servings
    true_fat = tot_fat / servings

    if true_prot < 38.0 - 1e-6:
        return fail(f"Protein per serving is {true_prot:.2f}g (must be >= 38.0g)")
    if true_carb < 45.0 - 1e-6:
        return fail(f"Carbs per serving is {true_carb:.2f}g (must be >= 45.0g)")
    if true_fat > 14.0 + 1e-6:
        return fail(f"Fat per serving is {true_fat:.2f}g (must be <= 14.0g)")
    if true_kcal > 520.0 + 1e-6:
        return fail(f"Calories per serving is {true_kcal:.2f} kcal (must be <= 520.0 kcal)")
    if tot_cost > 10.50 + 1e-6:
        return fail(f"Total grocery cost is ${tot_cost:.2f} (must be <= $10.50)")

    print(
        f"[PASS] midnight-noodle-stirfry verified: "
        f"{true_kcal:.1f} kcal, {true_prot:.1f}g prot, {true_carb:.1f}g carb, "
        f"{true_fat:.1f}g fat/serving, ${tot_cost:.2f} total."
    )
    return 0


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/app/recipe.json")
    sys.exit(verify(target))
