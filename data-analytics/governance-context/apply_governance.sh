#!/bin/bash
set -e # Exit immediately if a command exits with a non-zero status

# ====================================================
# Environment Configuration
# ====================================================
export PROJECT_ID="${PROJECT_ID:-$(gcloud config get-value project 2>/dev/null)}"
if [ -z "${PROJECT_ID}" ]; then
  echo "❌ Error: Google Cloud Project ID is not set. Run 'gcloud config set project [PROJECT_ID]' first."
  exit 1
fi

export REGION="${REGION:-us-central1}"
ENTRY_GROUP="@bigquery"

# ====================================================
# Function to apply governance aspects
# ====================================================
apply_governance() {
    local DATASET=$1
    local TABLE=$2
    local YAML_FILE=$3
    # Knowledge Catalog Entry ID format
    local ENTRY_ID="bigquery.googleapis.com/projects/${PROJECT_ID}/datasets/${DATASET}/tables/${TABLE}"

    echo "👉 Processing: ${DATASET}.${TABLE}..."

    # Retry briefly in case Knowledge Catalog is still indexing newly created BigQuery entries.
    local MAX_ATTEMPTS=5
    local ATTEMPT=1
    while true; do
        if gcloud dataplex entries update "${ENTRY_ID}" \
            --project="${PROJECT_ID}" \
            --location="${REGION}" \
            --entry-group="${ENTRY_GROUP}" \
            --update-aspects="./aspect_payloads/${YAML_FILE}" \
            --quiet; then
            echo "   -> ✅ Success!"
            break
        fi
        if [ "${ATTEMPT}" -ge "${MAX_ATTEMPTS}" ]; then
            echo "   -> ❌ Failed to apply governance aspect to ${DATASET}.${TABLE} after ${MAX_ATTEMPTS} attempts."
            return 1
        fi
        echo "   -> Waiting for Knowledge Catalog entry indexing (attempt ${ATTEMPT}/${MAX_ATTEMPTS}); retrying in 5s..."
        sleep 5
        ATTEMPT=$((ATTEMPT + 1))
    done
}

echo "🚀 [Start] Applying governance aspects via gcloud (Project: ${PROJECT_ID}, Region: ${REGION})..."

# ====================================================
# Execute application for each scenario
# ====================================================

# Scenario A: CFO Internal
apply_governance "finance_mart" "fin_monthly_closing_internal" "fin_internal.yaml"

# Scenario B: Public Report
apply_governance "finance_mart" "fin_quarterly_public_report" "fin_public.yaml"

# Scenario C: Marketing Realtime
apply_governance "marketing_prod" "mkt_realtime_campaign_performance" "mkt_realtime.yaml"

# Scenario D: Analyst Sandbox (The Trap)
apply_governance "analyst_sandbox" "tmp_data_dump_v2_final_real" "sandbox_dump.yaml"

echo "✨ All governance aspects applied successfully!"
