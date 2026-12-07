#!/bin/bash
set -euo pipefail

APP_DIR="${APP_DIR:-/app}"

cat <<'EOF' > "${APP_DIR}/recipe.json"
{
  "title": "Crowd-Pleaser Fajita Chicken & Yogurt-Crema Street Tacos",
  "servings": 5,
  "ingredients": [
    {"id": "corn_tortillas", "grams": 350},
    {"id": "chicken_breast", "grams": 500},
    {"id": "black_beans", "grams": 300},
    {"id": "pico_de_gallo", "grams": 350},
    {"id": "bell_pepper", "grams": 250},
    {"id": "greek_yogurt_nonfat", "grams": 250}
  ],
  "steps": [
    "Sear sliced chicken breast and bell peppers in a hot skillet for 7 minutes until charred at the edges.",
    "Warm the corn tortillas and black beans, assemble tacos for 5 servings, and top generously with fresh pico de gallo and tangy Greek yogurt crema."
  ]
}
EOF
