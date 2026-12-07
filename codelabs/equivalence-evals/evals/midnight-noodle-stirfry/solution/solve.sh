#!/bin/bash
set -euo pipefail

APP_DIR="${APP_DIR:-/app}"

cat <<'EOF' > "${APP_DIR}/recipe.json"
{
  "title": "Midnight Ginger-Sesame Chicken & Edamame Rice Noodles",
  "servings": 3,
  "ingredients": [
    {"id": "rice_noodles_dry", "grams": 165},
    {"id": "chicken_breast", "grams": 340},
    {"id": "edamame_shelled", "grams": 120},
    {"id": "bell_pepper", "grams": 240},
    {"id": "soy_ginger_glaze", "grams": 90},
    {"id": "sesame_oil", "grams": 9}
  ],
  "steps": [
    "Soak the dry rice noodles in hot water for 8 minutes until tender-firm, then drain well.",
    "Stir-fry sliced chicken breast in a hot wok with sesame oil for 5 minutes, then toss in sliced bell peppers and shelled edamame for 3 minutes.",
    "Add the drained noodles and soy-ginger glaze, toss over high heat for 1 minute until glossy, and divide into 3 bowls."
  ]
}
EOF
