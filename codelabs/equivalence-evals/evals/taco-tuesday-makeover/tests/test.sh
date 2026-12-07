#!/bin/bash
set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOG_DIR="${VERIFIER_LOG_DIR:-/logs/verifier}"
RECIPE_PATH="${RECIPE_PATH:-/app/recipe.json}"

mkdir -p "${LOG_DIR}"

if python3 "${SCRIPT_DIR}/verify_macros.py" "${RECIPE_PATH}"; then
    echo "1.0" > "${LOG_DIR}/reward.txt"
    echo '{"reward": 1.0}' > "${LOG_DIR}/reward.json"
else
    echo "0.0" > "${LOG_DIR}/reward.txt"
    echo '{"reward": 0.0}' > "${LOG_DIR}/reward.json"
fi
