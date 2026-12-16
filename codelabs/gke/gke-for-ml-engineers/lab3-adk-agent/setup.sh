#!/usr/bin/env bash
# One-time setup for Lab 3: Python environment, BigQuery access and the
# customer dataset.
#
# Run from the lab3-adk-agent folder after loading the shared environment:
#   source ../env.sh
#   ./setup.sh
#
# Safe to run more than once.
set -euo pipefail
cd "$(dirname "$0")"

# Run a command without its progress output, but show everything if it fails.
quiet() {
  local out
  if ! out="$("$@" 2>&1)"; then
    echo "${out}" >&2
    return 1
  fi
}

for v in PROJECT_ID BQ_DATASET BQ_LOCATION WI_PRINCIPAL; do
  if [[ -z "${!v:-}" ]]; then
    echo "${v} is not set. Run 'source ../env.sh' first." >&2
    exit 1
  fi
done

echo "==> Creating the Python environment (.venv)"
python3 -m venv .venv
.venv/bin/pip install --quiet --upgrade pip
.venv/bin/pip install --quiet -r requirements.txt

echo "==> Granting BigQuery access to the agent's service account"
for role in roles/bigquery.dataViewer roles/bigquery.jobUser; do
  quiet gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
    --member="${WI_PRINCIPAL}" --role="${role}" --condition=None --quiet
  echo "    ${role}"
done

echo "==> Loading the customer dataset into ${PROJECT_ID}:${BQ_DATASET}"
quiet bq --location="${BQ_LOCATION}" mk -f --dataset "${PROJECT_ID}:${BQ_DATASET}"
tmpdir="$(mktemp -d)"
trap 'rm -rf "${tmpdir}"' EXIT
for t in customers products orders order_items; do
  # bq load reads newline-delimited JSON, so convert each file first.
  python3 -c "import json,sys; [print(json.dumps(r)) for r in json.load(open(sys.argv[1]))]" \
    "data/agent/${t}.json" > "${tmpdir}/${t}.jsonl"
  quiet bq load --replace --source_format=NEWLINE_DELIMITED_JSON --autodetect \
    "${PROJECT_ID}:${BQ_DATASET}.${t}" "${tmpdir}/${t}.jsonl"
done

echo "==> Checking row counts"
bq query --quiet --use_legacy_sql=false --format=pretty \
  "SELECT 'customers' AS table_name, COUNT(*) AS row_count FROM \`${PROJECT_ID}.${BQ_DATASET}.customers\`
   UNION ALL SELECT 'products', COUNT(*) FROM \`${PROJECT_ID}.${BQ_DATASET}.products\`
   UNION ALL SELECT 'orders', COUNT(*) FROM \`${PROJECT_ID}.${BQ_DATASET}.orders\`
   UNION ALL SELECT 'order_items', COUNT(*) FROM \`${PROJECT_ID}.${BQ_DATASET}.order_items\`"

echo "Setup complete."
