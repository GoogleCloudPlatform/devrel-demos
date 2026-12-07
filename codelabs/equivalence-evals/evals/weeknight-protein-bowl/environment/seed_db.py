#!/usr/bin/env python3
"""Seeds the MacroChef SQLite database (nutrition.db) with ingredient data."""

from pathlib import Path
import sqlite3

DB_FILENAME = "nutrition.db"

# Ground-truth values per 100g edible portion.
INGREDIENTS = [
    ("chicken_breast", "Boneless Skinless Chicken Breast", "protein", 165.0, 31.0, 0.0, 3.6, 0.95),
    ("extra_firm_tofu", "Extra-Firm Tofu", "protein", 144.0, 17.0, 3.0, 8.0, 0.55),
    ("shrimp_peeled", "Peeled Tail-Off Shrimp", "protein", 99.0, 24.0, 0.2, 0.3, 1.65),
    ("ribeye_steak", "Ribeye Steak", "protein", 291.0, 24.0, 0.0, 22.0, 2.80),
    ("black_beans", "Cooked Black Beans", "legume", 132.0, 8.9, 23.7, 0.5, 0.28),
    ("edamame_shelled", "Shelled Edamame", "legume", 121.0, 11.9, 8.9, 5.2, 0.60),
    ("brown_rice_cooked", "Cooked Brown Rice", "base", 123.0, 2.7, 25.6, 1.0, 0.22),
    ("rice_noodles_dry", "Dry Rice Noodles", "base", 364.0, 6.0, 80.0, 0.6, 0.65),
    ("corn_tortillas", "Corn Tortillas", "base", 218.0, 5.7, 44.6, 2.9, 0.45),
    ("broccoli_florets", "Broccoli Florets", "produce", 34.0, 2.8, 6.6, 0.4, 0.48),
    ("bell_pepper", "Sliced Bell Peppers", "produce", 31.0, 1.0, 6.0, 0.3, 0.55),
    ("pico_de_gallo", "Fresh Pico de Gallo Salsa", "produce", 22.0, 1.0, 4.8, 0.2, 0.62),
    ("greek_yogurt_nonfat", "Plain Nonfat Greek Yogurt", "sauce", 59.0, 10.3, 3.6, 0.4, 0.72),
    ("sour_cream", "Full-Fat Sour Cream", "sauce", 198.0, 2.4, 4.6, 19.4, 0.68),
    ("cheddar_cheese", "Sharp Cheddar Cheese", "sauce", 403.0, 22.9, 3.4, 33.3, 1.15),
    ("peanut_butter", "Creamy Peanut Butter", "sauce", 588.0, 25.0, 20.0, 50.0, 0.58),
    ("sesame_oil", "Toasted Sesame Oil", "sauce", 884.0, 0.0, 0.0, 100.0, 1.40),
    ("soy_ginger_glaze", "Low-Sodium Soy-Ginger Stir-Fry Glaze", "sauce", 75.0, 5.0, 13.0, 0.2, 0.65),
]


def seed_database(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    with conn:
        conn.execute("DROP TABLE IF EXISTS ingredients")
        conn.execute(
            """
            CREATE TABLE ingredients (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                calories_per_100g REAL NOT NULL,
                protein_g_per_100g REAL NOT NULL,
                carbs_g_per_100g REAL NOT NULL,
                fat_g_per_100g REAL NOT NULL,
                cost_per_100g_usd REAL NOT NULL
            )
            """
        )
        conn.executemany(
            """
            INSERT INTO ingredients (
                id, name, category,
                calories_per_100g, protein_g_per_100g,
                carbs_g_per_100g, fat_g_per_100g, cost_per_100g_usd
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            INGREDIENTS,
        )
    conn.close()


if __name__ == "__main__":
    target = Path(__file__).resolve().parent / DB_FILENAME
    seed_database(target)
    print(f"Seeded {len(INGREDIENTS)} ingredients into {target}")
