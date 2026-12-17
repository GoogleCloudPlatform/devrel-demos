#!/usr/bin/env bash
# Cymbal Shop Workshop Bootstrap Script (Build AI Agents 3 Ways)
# Enables required APIs, loads BigQuery tables (orders, customers, refunds),
# uploads the Return Policy PDF to Cloud Storage, and saves helper files.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

export PROJECT_ID="${PROJECT_ID:-$(gcloud config get-value project 2>/dev/null)}"
if [[ -z "${PROJECT_ID}" || "${PROJECT_ID}" == "(unset)" ]]; then
  echo "ERROR: No active Google Cloud project set. Run: gcloud config set project YOUR_PROJECT_ID"
  exit 1
fi

export USER_EMAIL="$(gcloud config get-value account 2>/dev/null)"
export REGION="us-central1"
export BQ_LOCATION="US"
export BQ_DATASET="cymbal_shop"
export POLICY_BUCKET="${PROJECT_ID}-cymbal-policies"

echo "============================================================"
echo " Cymbal Shop Workshop Setup"
echo "------------------------------------------------------------"
echo " Project ID : ${PROJECT_ID}"
echo " Account    : ${USER_EMAIL}"
echo " Regions    : Cloud=${REGION}, BigQuery=${BQ_LOCATION}"
echo "============================================================"

echo "[1/5] Enabling required Google Cloud APIs..."
gcloud services enable \
  aiplatform.googleapis.com \
  bigquery.googleapis.com \
  geminidataanalytics.googleapis.com \
  cloudaicompanion.googleapis.com \
  dataplex.googleapis.com \
  discoveryengine.googleapis.com \
  storage.googleapis.com \
  telemetry.googleapis.com \
  --project="${PROJECT_ID}"

echo "[2/5] Granting workshop user roles..."
for ROLE in \
  "roles/mcp.toolUser" \
  "roles/serviceusage.serviceUsageConsumer" \
  "roles/geminidataanalytics.dataAgentOwner" \
  "roles/geminidataanalytics.dataAgentUser" \
  "roles/bigquery.admin" \
  "roles/dataplex.catalogViewer" \
  "roles/discoveryengine.admin"; do
  gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
    --member="user:${USER_EMAIL}" \
    --role="${ROLE}" \
    --condition=None \
    --quiet >/dev/null
done

echo "[3/5] Creating BigQuery dataset (${BQ_DATASET}) & loading Cymbal Shop tables..."
bq --location="${BQ_LOCATION}" mk --force --dataset "${PROJECT_ID}:${BQ_DATASET}"

bq load --replace --autodetect --source_format=CSV --skip_leading_rows=1 \
  "${PROJECT_ID}:${BQ_DATASET}.orders" "${REPO_ROOT}/data/orders.csv"

bq load --replace --autodetect --source_format=CSV --skip_leading_rows=1 \
  "${PROJECT_ID}:${BQ_DATASET}.customers" "${REPO_ROOT}/data/customers.csv"

bq query --use_legacy_sql=false --location="${BQ_LOCATION}" \
  "CREATE TABLE IF NOT EXISTS \`${PROJECT_ID}.${BQ_DATASET}.refunds\` (
     refund_id STRING,
     order_id STRING,
     amount_usd FLOAT64,
     reason STRING,
     status STRING,
     created_at TIMESTAMP
   );" >/dev/null

echo "[4/5] Creating Cloud Storage bucket & uploading Return Policy PDF..."
gcloud storage buckets create "gs://${POLICY_BUCKET}" \
  --project="${PROJECT_ID}" --location="${REGION}" --uniform-bucket-level-access 2>/dev/null || true

gcloud storage cp "${REPO_ROOT}/data/docs/"*.pdf "gs://${POLICY_BUCKET}/"

echo "[5/5] Writing helper environment and Verified SQL files..."
cat <<EOF > "${HOME}/cymbal_env.sh"
export PROJECT_ID="${PROJECT_ID}"
export USER_EMAIL="${USER_EMAIL}"
export REGION="${REGION}"
export BQ_LOCATION="${BQ_LOCATION}"
export BQ_DATASET="${BQ_DATASET}"
export POLICY_BUCKET="${POLICY_BUCKET}"
export GOOGLE_CLOUD_PROJECT="${PROJECT_ID}"
export GOOGLE_CLOUD_LOCATION="global"
export GOOGLE_GENAI_USE_ENTERPRISE="1"
EOF

cat <<SQLEOF > "${HOME}/verified_query.sql"
SELECT
  category,
  COUNT(*) AS return_request_count,
  SUM(order_total_usd) AS total_return_value_usd
FROM \`${PROJECT_ID}.${BQ_DATASET}.orders\`
WHERE return_requested = TRUE
GROUP BY category
ORDER BY total_return_value_usd DESC;
SQLEOF

echo ""
echo "============================================================"
echo " Cymbal Shop Setup Complete!"
echo "  Project ID    : ${PROJECT_ID}"
echo "  BQ Dataset    : ${PROJECT_ID}.${BQ_DATASET} (orders, customers, refunds)"
echo "  Policy Bucket : ${POLICY_BUCKET}"
echo "  Verified SQL  : ~/verified_query.sql (ready for Way 2)"
echo ""
echo " Next step: Open cymbal_refund_agent/agent.py for Way 1."
echo "============================================================"
