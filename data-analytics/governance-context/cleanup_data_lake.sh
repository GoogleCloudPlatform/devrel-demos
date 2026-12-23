#!/bin/bash
# ==============================================================================
# cleanup_data_lake.sh
# Cleans up all Knowledge Catalog aspects, Aspect Types, and BigQuery datasets
# and tables created by the setup scripts in reverse-dependency order.
# ==============================================================================
set -e

# --- Configuration ---
export PROJECT_ID="${PROJECT_ID:-$(gcloud config get-value project 2>/dev/null)}"
if [ -z "${PROJECT_ID}" ]; then
  echo "❌ Error: Google Cloud Project ID is not set. Run 'gcloud config set project [PROJECT_ID]' first."
  exit 1
fi

export REGION="${REGION:-us-central1}"
ASPECT_KEY="${PROJECT_ID}.${REGION}.official-data-product-spec"
echo "🗑️ [Start] Cleaning up Data Lake in Project: ${PROJECT_ID}, Region: ${REGION}"

# --- 1. Detach Custom Governance Aspects from BigQuery Table Entries ---
echo "🔓 Detaching Knowledge Catalog aspects from BigQuery table entries..."
for table_path in \
    "finance_mart/tables/fin_monthly_closing_internal" \
    "finance_mart/tables/fin_quarterly_public_report" \
    "marketing_prod/tables/mkt_realtime_campaign_performance" \
    "analyst_sandbox/tables/tmp_data_dump_v2_final_real"; do
  ENTRY_ID="bigquery.googleapis.com/projects/${PROJECT_ID}/datasets/${table_path}"
  if gcloud dataplex entries lookup "${ENTRY_ID}" \
      --entry-group="@bigquery" \
      --location="${REGION}" \
      --project="${PROJECT_ID}" >/dev/null 2>&1; then
    echo "  -> Detaching aspect from ${table_path}..."
    gcloud dataplex entries update "${ENTRY_ID}" \
        --entry-group="@bigquery" \
        --location="${REGION}" \
        --project="${PROJECT_ID}" \
        --remove-aspects="${ASPECT_KEY}" \
        --quiet
  fi
done

# --- 2. Delete Knowledge Catalog Aspect Type ---
echo "🏷️ Deleting Knowledge Catalog Aspect Type 'official-data-product-spec'..."
if gcloud dataplex aspect-types describe official-data-product-spec --location="${REGION}" --project="${PROJECT_ID}" >/dev/null 2>&1; then
  gcloud dataplex aspect-types delete official-data-product-spec \
      --location="${REGION}" \
      --project="${PROJECT_ID}" \
      --quiet
  echo "  -> ✅ Deleted."
else
  echo "  -> Aspect Type 'official-data-product-spec' does not exist."
fi

# --- 3. Delete BigQuery Datasets (and all tables inside) ---
echo "📊 Deleting BigQuery Datasets..."
for dataset in finance_mart marketing_prod analyst_sandbox; do
  if bq show --dataset "${PROJECT_ID}:${dataset}" >/dev/null 2>&1; then
    echo "  -> Deleting dataset ${dataset}..."
    bq rm -r -f -d "${PROJECT_ID}:${dataset}"
    echo "  -> ✅ Deleted."
  else
    echo "  -> Dataset ${dataset} does not exist."
  fi
done

echo "✨ [Success] Data Lake cleanup completed successfully!"
