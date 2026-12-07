#!/usr/bin/env python3
"""Minimal MacroChef backend endpoint showing how the app requests a recipe from Gemini."""

import json
import os
from pathlib import Path

from db import list_ingredients
from recipe_card import render_recipe_card

# Production model configuration — downgrade this ONLY after running equivalence evals!
DEFAULT_MODEL = os.environ.get("MACROCHEF_MODEL", "gemini-4-carbon")

SYSTEM_PROMPT = """You are MacroChef, a meal-prep recipe generator.
Use ONLY ingredient IDs from the provided SQLite catalog (values are per 100g).
Choose ingredient gram weights that satisfy the user's per-serving nutrition and grocery budget targets.
Return valid JSON matching this exact schema:
{
  "title": "string",
  "servings": 4,
  "ingredients": [{"id": "ingredient_id", "grams": 100}],
  "steps": ["Step 1...", "Step 2..."]
}
"""


def generate_recipe(user_request: str, output_path: Path, model: str = DEFAULT_MODEL) -> Path:
    """Calls the Gemini API with catalog context and writes recipe.json."""
    from google import genai
    from google.genai import types

    client = genai.Client()
    catalog = list_ingredients()
    prompt = (
        f"Ingredient Catalog (per 100g):\n{json.dumps(catalog, indent=2)}\n\n"
        f"User Request:\n{user_request}"
    )

    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            response_mime_type="application/json",
        ),
    )
    output_path.write_text(response.text)
    return output_path


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Generate a MacroChef recipe")
    parser.add_argument(
        "--prompt",
        default=(
            "Create a 4-serving grain bowl with at least 35g protein per serving, "
            "at most 550 calories per serving, and under $12.00 total grocery cost."
        ),
    )
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--out", default="sample_recipe.json")
    args = parser.parse_args()

    out = generate_recipe(args.prompt, Path(args.out), model=args.model)
    print(render_recipe_card(out))
