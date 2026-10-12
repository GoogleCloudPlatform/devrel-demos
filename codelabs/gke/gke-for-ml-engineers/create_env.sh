#!/usr/bin/env bash
# Creates env.sh, the environment file shared by all three labs.
#
# Usage:
#   export PROJECT_ID="your-project-id" REGION="us-east1" ZONE="us-east1-d"
#   ./create_env.sh
#
# Optionally set SUFFIX (for example SUFFIX=-yourname) to avoid name
# collisions with other people running the labs in the same project.
set -euo pipefail

: "${PROJECT_ID:?Set PROJECT_ID first}"
: "${REGION:?Set REGION first}"
: "${ZONE:?Set ZONE first}"
SUFFIX="${SUFFIX:-}"

PROJECT_NUMBER="$(gcloud projects describe "${PROJECT_ID}" --format='value(projectNumber)')"

cat > env.sh << EOF
export PROJECT_ID="${PROJECT_ID}"
export PROJECT_NUMBER="${PROJECT_NUMBER}"
export REGION="${REGION}"
export ZONE="${ZONE}"
export CLUSTER_NAME="codelab-ray-cluster${SUFFIX}"
export BUCKET_NAME="${PROJECT_ID}-flipkart-dataset${SUFFIX}"
export NAMESPACE="raydata-ns"
export KSA_NAME="ray-gcs-sa"
export WI_PRINCIPAL="principal://iam.googleapis.com/projects/\${PROJECT_NUMBER}/locations/global/workloadIdentityPools/\${PROJECT_ID}.svc.id.goog/subject/ns/\${NAMESPACE}/sa/\${KSA_NAME}"
# Used in Lab 2
export TPU_NODEPOOL="tpu-v6e-8t"
# Used in Lab 3
export BQ_DATASET="flipkart_agent"
export BQ_LOCATION="US"
export MODEL_ENDPOINT="\${MODEL_ENDPOINT:-http://gemma2-vllm.\${NAMESPACE}.svc.cluster.local:8000/v1}"
export MODEL_NAME="\${MODEL_NAME:-gemma2-2b-flipkart}"
EOF

echo "Wrote $(pwd)/env.sh. Load it with: source ./env.sh"
