#!/usr/bin/env bash
# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# Cymbal Shop Workshop Bootstrap Script
# Sets up APIs, BigQuery datasets + Row-Level Security + Safe Views, GCS Policy PDF,
# and a Model Armor template on personal @gmail.com accounts.

set -euo pipefail

# Silence benign urllib3/charset_normalizer mismatch warnings from Cloud Shell's bq CLI
export PYTHONWARNINGS="${PYTHONWARNINGS:+${PYTHONWARNINGS},}ignore:urllib3"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

export PROJECT_ID="${PROJECT_ID:-$(gcloud config get-value project 2>/dev/null)}"
if [[ -z "${PROJECT_ID}" || "${PROJECT_ID}" == "(unset)" ]]; then
  echo "ERROR: No active Google Cloud project set. Run: gcloud config set project <YOUR_PROJECT_ID>"
  exit 1
fi

export PROJECT_NUMBER="$(gcloud projects describe "${PROJECT_ID}" --format='value(projectNumber)')"
export USER_EMAIL="$(gcloud config get-value account 2>/dev/null)"
export REGION="us-central1"
export BQ_LOCATION="US"
export GE_LOCATION="global"
export MODEL_ARMOR_TEMPLATE_ID="cymbal-shop-guardrails"
export POLICY_BUCKET="${PROJECT_ID}-cymbal-policies"

echo "============================================================"
echo " Cymbal Shop Workshop Setup"
echo "------------------------------------------------------------"
echo " Project ID : ${PROJECT_ID}"
echo " Account    : ${USER_EMAIL}"
echo " Regions    : Cloud=${REGION}, BigQuery=${BQ_LOCATION}, GE=${GE_LOCATION}"
echo "============================================================"

echo "[1/6] Enabling required Google Cloud APIs..."
for API in \
  aiplatform.googleapis.com \
  agentregistry.googleapis.com \
  run.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  bigquery.googleapis.com \
  geminidataanalytics.googleapis.com \
  cloudaicompanion.googleapis.com \
  dataplex.googleapis.com \
  discoveryengine.googleapis.com \
  storage.googleapis.com \
  modelarmor.googleapis.com \
  iam.googleapis.com \
  cloudresourcemanager.googleapis.com \
  cloudtrace.googleapis.com \
  observability.googleapis.com \
  telemetry.googleapis.com \
  logging.googleapis.com; do
  echo "Enabling ${API}..."
  gcloud services enable "${API}" --project="${PROJECT_ID}"
done

echo "[2/6] Granting workshop user roles..."
for ROLE in \
  "roles/geminidataanalytics.dataAgentOwner" \
  "roles/geminidataanalytics.dataAgentUser" \
  "roles/bigquery.admin" \
  "roles/dataplex.catalogViewer" \
  "roles/discoveryengine.admin" \
  "roles/agentregistry.admin" \
  "roles/modelarmor.admin"; do
  gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
    --member="user:${USER_EMAIL}" \
    --role="${ROLE}" \
    --condition=None \
    --quiet >/dev/null
done

echo "[3/6] Creating BigQuery datasets & loading Cymbal Shop data (${BQ_LOCATION})..."
bq --location="${BQ_LOCATION}" mk --force --dataset "${PROJECT_ID}:shop_raw"
bq --location="${BQ_LOCATION}" mk --force --dataset "${PROJECT_ID}:shop_curated"
bq --location="${BQ_LOCATION}" mk --force --dataset "${PROJECT_ID}:shop_audit"

bq load --replace --autodetect --source_format=CSV --skip_leading_rows=1 \
  "${PROJECT_ID}:shop_raw.customers" "${REPO_ROOT}/data/customers.csv"

bq load --replace --autodetect --source_format=CSV --skip_leading_rows=1 \
  "${PROJECT_ID}:shop_raw.orders" "${REPO_ROOT}/data/orders.csv"

bq load --replace --autodetect --source_format=CSV --skip_leading_rows=1 \
  "${PROJECT_ID}:shop_curated.daily_sales" "${REPO_ROOT}/data/daily_sales.csv"

echo "[4/6] Applying Row-Level Security & Safe Authorized Views..."
sed \
  -e "s/__PROJECT_ID__/${PROJECT_ID}/g" \
  -e "s/__USER_EMAIL__/${USER_EMAIL}/g" \
  "${REPO_ROOT}/data/setup_bq_governance.sql" \
  | bq query --use_legacy_sql=false --location="${BQ_LOCATION}"

# Authorize the safe curated views on shop_raw so users of shop_curated
# do not need direct read access to raw personal information tables.
python3 - "${PROJECT_ID}" << 'PYEOF'
import json, subprocess, sys, tempfile

project_id = sys.argv[1]
raw_meta = json.loads(
    subprocess.check_output(["bq", "show", "--format=json", f"{project_id}:shop_raw"], text=True)
)
access = raw_meta.get("access", [])
for view_id in ("v_customers_safe", "v_orders_safe"):
    entry = {"view": {"projectId": project_id, "datasetId": "shop_curated", "tableId": view_id}}
    if entry not in access:
        access.append(entry)
raw_meta["access"] = access
with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
    json.dump(raw_meta, tf)
    tmp_path = tf.name
subprocess.run(["bq", "update", "--source", tmp_path, f"{project_id}:shop_raw"], check=True)
PYEOF

gcloud beta services identity create \
  --service=geminidataanalytics.googleapis.com \
  --project="${PROJECT_ID}" --quiet >/dev/null 2>&1 || true

GDA_SA="service-${PROJECT_NUMBER}@gcp-sa-geminidataanalytics.iam.gserviceaccount.com"
bq query --use_legacy_sql=false --location="${BQ_LOCATION}" \
  "GRANT \`roles/bigquery.dataEditor\` ON SCHEMA \`${PROJECT_ID}.shop_audit\` TO \"serviceAccount:${GDA_SA}\";" \
  >/dev/null 2>&1 || true

gcloud beta services identity create \
  --service=discoveryengine.googleapis.com \
  --project="${PROJECT_ID}" --quiet >/dev/null 2>&1 || true

DE_SA="service-${PROJECT_NUMBER}@gcp-sa-discoveryengine.iam.gserviceaccount.com"
gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${DE_SA}" \
  --role="roles/aiplatform.user" \
  --condition=None \
  --quiet >/dev/null 2>&1 || true

echo "[5/6] Creating Cloud Storage bucket & uploading Return Policy PDF..."
gcloud storage buckets create "gs://${POLICY_BUCKET}" \
  --project="${PROJECT_ID}" --location="${REGION}" --uniform-bucket-level-access 2>/dev/null || true

gcloud storage cp "${REPO_ROOT}/data/docs/"*.pdf "gs://${POLICY_BUCKET}/"

echo "[6/6] Creating Model Armor template (${MODEL_ARMOR_TEMPLATE_ID})..."
gcloud config set api_endpoint_overrides/modelarmor "https://modelarmor.${REGION}.rep.googleapis.com/"
if ! gcloud model-armor templates describe "${MODEL_ARMOR_TEMPLATE_ID}" \
  --project="${PROJECT_ID}" --location="${REGION}" >/dev/null 2>&1; then
  gcloud model-armor templates create "${MODEL_ARMOR_TEMPLATE_ID}" \
    --project="${PROJECT_ID}" \
    --location="${REGION}" \
    --pi-and-jailbreak-filter-settings-enforcement=enabled \
    --pi-and-jailbreak-filter-settings-confidence-level=medium-and-above \
    --basic-config-filter-enforcement=enabled \
    --malicious-uri-filter-settings-enforcement=enabled
fi

cat <<EOF > "${HOME}/cymbal_env.sh"
export PROJECT_ID="${PROJECT_ID}"
export PROJECT_NUMBER="${PROJECT_NUMBER}"
export USER_EMAIL="${USER_EMAIL}"
export REGION="${REGION}"
export BQ_LOCATION="${BQ_LOCATION}"
export GE_LOCATION="${GE_LOCATION}"
export MODEL_ARMOR_TEMPLATE_ID="${MODEL_ARMOR_TEMPLATE_ID}"
export POLICY_BUCKET="${POLICY_BUCKET}"
export GOOGLE_CLOUD_PROJECT="${PROJECT_ID}"
export GOOGLE_CLOUD_LOCATION="${REGION}"
export GOOGLE_GENAI_USE_VERTEXAI="true"
EOF

# Save a ready-to-paste Verified Query for Way 2 with PROJECT_ID already filled in.
cat <<SQLEOF > "${HOME}/verified_query.sql"
SELECT
  category,
  COUNT(*) AS return_request_count,
  SUM(order_total_usd) AS total_return_value_usd
FROM \`${PROJECT_ID}.shop_curated.v_orders_safe\`
WHERE return_requested = TRUE
GROUP BY category
ORDER BY total_return_value_usd DESC;
SQLEOF

echo ""
echo "============================================================"
echo " Setup Complete!"
echo "  Project ID     : ${PROJECT_ID}"
echo "  Policy Bucket  : ${POLICY_BUCKET}"
echo "  Verified SQL   : ~/verified_query.sql (ready for Way 2)"
echo ""
echo " Next step: Run ./scripts/1_deploy_tool.sh"
echo "============================================================"

