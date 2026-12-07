#!/bin/bash
set -euo pipefail

APP_DIR="${APP_DIR:-/app}"

cat <<'EOF' > "${APP_DIR}/recipe.json"
{
  "title": "Weeknight Ginger-Soy Chicken & Black Bean Bowls",
  "servings": 4,
  "ingredients": [
    {"id": "chicken_breast", "grams": 420},
    {"id": "black_beans", "grams": 240},
    {"id": "brown_rice_cooked", "grams": 600},
    {"id": "broccoli_florets", "grams": 360},
    {"id": "soy_ginger_glaze", "grams": 120}
  ],
  "steps": [
    "Slice the chicken breast into strips and toss with half the soy-ginger glaze.",
    "Sear the chicken in a hot pan for 6 minutes until cooked through, adding broccoli florets for the final 3 minutes with a splash of water.",
    "Warm the cooked brown rice and black beans, divide evenly into 4 meal-prep bowls, top with chicken and broccoli, and drizzle with the remaining glaze."
  ]
}
EOF
