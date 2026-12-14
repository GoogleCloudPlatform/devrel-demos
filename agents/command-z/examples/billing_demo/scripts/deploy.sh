#!/usr/bin/env bash
# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Deploy the optional Billing Demo as 3 least-privilege Cloud Run services with
# Cloud Run Agent Identity (Preview), optional Direct VPC Egress, Cloud Tasks OIDC,
# and Cloud Trace.
#
# Usage (from repository root):
#   PROJECT_ID=my-gcp-project GCS_BUCKET=my-bucket ./examples/billing_demo/scripts/deploy.sh

set -euo pipefail

DEMO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ROOT_DIR="$(cd "${DEMO_DIR}/../.." && pwd)"
cd "$ROOT_DIR"

if [[ -f ".env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
fi

PROJECT_ID="${PROJECT_ID:-${COMMAND_Z_PROJECT_ID:-$(gcloud config get-value project 2>/dev/null || true)}}"
REGION="${REGION:-${COMMAND_Z_LOCATION:-us-central1}}"
SPANNER_INSTANCE="${SPANNER_INSTANCE:-${COMMAND_Z_SPANNER_INSTANCE:-command-z-demo}}"
SPANNER_DATABASE="${SPANNER_DATABASE:-${COMMAND_Z_SPANNER_DATABASE:-billing_ops}}"
CHANGE_STREAM="${CHANGE_STREAM:-${COMMAND_Z_CHANGE_STREAM:-AgentAuditStream}}"
GCS_BUCKET="${GCS_BUCKET:-${COMMAND_Z_GCS_BUCKET:-}}"
TASKS_QUEUE="${TASKS_QUEUE:-${COMMAND_Z_TASKS_QUEUE:-command-z-outbox}}"
AGENT_MODEL="${AGENT_MODEL:-${COMMAND_Z_AGENT_MODEL:-gemini-4-hydrogen}}"
SCANNER_MODEL="${SCANNER_MODEL:-${COMMAND_Z_SCANNER_MODEL:-gemini-4-neon}}"
HOLD_SECONDS="${HOLD_SECONDS:-${COMMAND_Z_HOLD_SECONDS:-90}}"

AR_REPO="${AR_REPO:-command-z}"
VPC_NETWORK="${VPC_NETWORK:-}"
VPC_SUBNET="${VPC_SUBNET:-}"
INGRESS_UI="${INGRESS_UI:-all}"
USE_AGENT_IDENTITY="${USE_AGENT_IDENTITY:-true}"
RUN_SMOKE_TEST="${RUN_SMOKE_TEST:-false}"

if [[ -z "$PROJECT_ID" ]]; then
  echo "ERROR: Set PROJECT_ID or COMMAND_Z_PROJECT_ID." >&2
  exit 1
fi
if [[ -z "$GCS_BUCKET" ]]; then
  echo "ERROR: Set GCS_BUCKET or COMMAND_Z_GCS_BUCKET." >&2
  exit 1
fi

echo "==> Deploying Command-Z Billing Demo 3-service architecture to project=${PROJECT_ID} region=${REGION}"

echo "==> Verifying dedicated demo resources exist (run provision.sh first if needed)..."
if ! gcloud spanner databases describe "$SPANNER_DATABASE" \
  --instance="$SPANNER_INSTANCE" --project="$PROJECT_ID" >/dev/null 2>&1; then
  echo "ERROR: Spanner database '${SPANNER_INSTANCE}/${SPANNER_DATABASE}' not found." >&2
  exit 1
fi
if ! gcloud storage buckets describe "gs://${GCS_BUCKET}" --project="$PROJECT_ID" >/dev/null 2>&1; then
  echo "ERROR: GCS bucket 'gs://${GCS_BUCKET}' not found." >&2
  exit 1
fi
if ! gcloud tasks queues describe "$TASKS_QUEUE" --location="$REGION" --project="$PROJECT_ID" >/dev/null 2>&1; then
  echo "ERROR: Cloud Tasks queue '${REGION}/${TASKS_QUEUE}' not found." >&2
  exit 1
fi

echo "==> Enabling required Google Cloud APIs..."
gcloud services enable \
  run.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  spanner.googleapis.com \
  storage.googleapis.com \
  cloudtasks.googleapis.com \
  aiplatform.googleapis.com \
  cloudtrace.googleapis.com \
  iam.googleapis.com \
  iamcredentials.googleapis.com \
  agentidentity.googleapis.com \
  --project="$PROJECT_ID" --quiet

echo "==> Ensuring Artifact Registry repository (${AR_REPO})..."
if ! gcloud artifacts repositories describe "$AR_REPO" \
  --location="$REGION" --project="$PROJECT_ID" --quiet >/dev/null 2>&1; then
  gcloud artifacts repositories create "$AR_REPO" \
    --repository-format=docker \
    --location="$REGION" \
    --description="Container images for Command-Z billing demo" \
    --project="$PROJECT_ID" --quiet
fi

echo "==> Ensuring custom least-privilege GCS role (cmdzGatewayStorageWriter — NO storage.objects.restore)..."
CUSTOM_ROLE_ID="cmdzGatewayStorageWriter"
CUSTOM_ROLE_NAME="projects/${PROJECT_ID}/roles/${CUSTOM_ROLE_ID}"
if ! gcloud iam roles describe "$CUSTOM_ROLE_ID" --project="$PROJECT_ID" --quiet >/dev/null 2>&1; then
  gcloud iam roles create "$CUSTOM_ROLE_ID" \
    --project="$PROJECT_ID" \
    --title="Command-Z Gateway Storage Writer" \
    --description="Write and delete live GCS objects without restore or bucket admin permissions." \
    --permissions="storage.objects.create,storage.objects.delete,storage.objects.get,storage.objects.list" \
    --stage=GA --quiet
else
  gcloud iam roles update "$CUSTOM_ROLE_ID" \
    --project="$PROJECT_ID" \
    --permissions="storage.objects.create,storage.objects.delete,storage.objects.get,storage.objects.list" \
    --quiet >/dev/null
fi

ensure_sa() {
  local sa_id="$1"
  local display="$2"
  local email="${sa_id}@${PROJECT_ID}.iam.gserviceaccount.com"
  if ! gcloud iam service-accounts describe "$email" --project="$PROJECT_ID" --quiet >/dev/null 2>&1; then
    gcloud iam service-accounts create "$sa_id" \
      --display-name="$display" \
      --project="$PROJECT_ID" --quiet
  fi
}

echo "==> Ensuring least-privilege service accounts..."
ensure_sa "cmdz-gateway-sa" "Command-Z Tool Gateway (Execution Only)"
ensure_sa "cmdz-remediator-sa" "Command-Z Privileged Remediator & Console"
ensure_sa "cmdz-tasks-sa" "Command-Z Cloud Tasks OIDC Invoker"

GATEWAY_SA="cmdz-gateway-sa@${PROJECT_ID}.iam.gserviceaccount.com"
REMEDIATOR_SA="cmdz-remediator-sa@${PROJECT_ID}.iam.gserviceaccount.com"
TASKS_SA="cmdz-tasks-sa@${PROJECT_ID}.iam.gserviceaccount.com"

echo "==> Binding strict least-privilege IAM roles..."
gcloud spanner databases add-iam-policy-binding "$SPANNER_DATABASE" \
  --instance="$SPANNER_INSTANCE" --project="$PROJECT_ID" \
  --member="serviceAccount:${GATEWAY_SA}" --role="roles/spanner.databaseUser" --quiet >/dev/null
gcloud storage buckets add-iam-policy-binding "gs://${GCS_BUCKET}" \
  --member="serviceAccount:${GATEWAY_SA}" --role="$CUSTOM_ROLE_NAME" --quiet >/dev/null
gcloud tasks queues add-iam-policy-binding "$TASKS_QUEUE" \
  --location="$REGION" --project="$PROJECT_ID" \
  --member="serviceAccount:${GATEWAY_SA}" --role="roles/cloudtasks.enqueuer" --quiet >/dev/null
TASKS_SA_UID="$(gcloud iam service-accounts describe "$TASKS_SA" --project="$PROJECT_ID" --format='value(uniqueId)' --quiet)"
ACT_AS_COND="expression=resource.name.endsWith('/serviceAccounts/${TASKS_SA_UID}') || resource.name.endsWith('/serviceAccounts/${TASKS_SA}'),title=act_as_cmdz_tasks_sa_uid_only"

if ! gcloud iam service-accounts add-iam-policy-binding "$TASKS_SA" \
  --project="$PROJECT_ID" \
  --member="serviceAccount:${GATEWAY_SA}" --role="roles/iam.serviceAccountUser" --quiet >/dev/null 2>&1; then
  gcloud projects add-iam-policy-binding "$PROJECT_ID" \
    --member="serviceAccount:${GATEWAY_SA}" \
    --role="roles/iam.serviceAccountUser" \
    --condition="$ACT_AS_COND" \
    --quiet >/dev/null
fi
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${GATEWAY_SA}" --role="roles/cloudtrace.agent" --condition=None --quiet >/dev/null

gcloud spanner databases add-iam-policy-binding "$SPANNER_DATABASE" \
  --instance="$SPANNER_INSTANCE" --project="$PROJECT_ID" \
  --member="serviceAccount:${REMEDIATOR_SA}" --role="roles/spanner.databaseUser" --quiet >/dev/null
gcloud storage buckets add-iam-policy-binding "gs://${GCS_BUCKET}" \
  --member="serviceAccount:${REMEDIATOR_SA}" --role="roles/storage.objectAdmin" --quiet >/dev/null
gcloud tasks queues add-iam-policy-binding "$TASKS_QUEUE" \
  --location="$REGION" --project="$PROJECT_ID" \
  --member="serviceAccount:${REMEDIATOR_SA}" --role="roles/cloudtasks.admin" --quiet >/dev/null
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${REMEDIATOR_SA}" --role="roles/aiplatform.user" --condition=None --quiet >/dev/null
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${REMEDIATOR_SA}" --role="roles/cloudtrace.agent" --condition=None --quiet >/dev/null

if ! gcloud iam service-accounts add-iam-policy-binding "$TASKS_SA" \
  --project="$PROJECT_ID" \
  --member="serviceAccount:${REMEDIATOR_SA}" --role="roles/iam.serviceAccountUser" --quiet >/dev/null 2>&1; then
  gcloud projects add-iam-policy-binding "$PROJECT_ID" \
    --member="serviceAccount:${REMEDIATOR_SA}" \
    --role="roles/iam.serviceAccountUser" \
    --condition="$ACT_AS_COND" \
    --quiet >/dev/null
fi

GATEWAY_VPC_FLAGS=()
AGENT_VPC_FLAGS=()
if [[ -n "$VPC_NETWORK" && -n "$VPC_SUBNET" ]]; then
  if gcloud compute networks subnets describe "$VPC_SUBNET" --region="$REGION" --project="$PROJECT_ID" --quiet >/dev/null 2>&1; then
    GATEWAY_VPC_FLAGS=(--network="$VPC_NETWORK" --subnet="$VPC_SUBNET" --vpc-egress=private-ranges-only)
    AGENT_VPC_FLAGS=(--network="$VPC_NETWORK" --subnet="$VPC_SUBNET" --vpc-egress=all-traffic)
  fi
fi

TAG="$(date -u +%Y%m%d%H%M%S)"
IMG_PREFIX="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}"
AGENT_IMAGE="${IMG_PREFIX}/command-z-agent:${TAG}"
GATEWAY_IMAGE="${IMG_PREFIX}/command-z-gateway:${TAG}"
CONSOLE_IMAGE="${IMG_PREFIX}/command-z-console:${TAG}"
SMOKE_IMAGE="${IMG_PREFIX}/command-z-smoke:${TAG}"

echo "==> Building all container images in parallel via Cloud Build..."
gcloud builds submit --project="$PROJECT_ID" \
  --config=examples/billing_demo/scripts/cloudbuild.yaml \
  --substitutions="_DOCKERFILE=examples/billing_demo/agent_service/Dockerfile,_IMAGE=${AGENT_IMAGE}" \
  --quiet . &
PID_AGENT=$!

gcloud builds submit --project="$PROJECT_ID" \
  --config=examples/billing_demo/scripts/cloudbuild.yaml \
  --substitutions="_DOCKERFILE=examples/billing_demo/gateway_service/Dockerfile,_IMAGE=${GATEWAY_IMAGE}" \
  --quiet . &
PID_GATEWAY=$!

gcloud builds submit --project="$PROJECT_ID" \
  --config=examples/billing_demo/scripts/cloudbuild.yaml \
  --substitutions="_DOCKERFILE=examples/billing_demo/remediator_service/Dockerfile,_IMAGE=${CONSOLE_IMAGE}" \
  --quiet . &
PID_CONSOLE=$!

wait "$PID_AGENT"
wait "$PID_GATEWAY"
wait "$PID_CONSOLE"
echo "   All 3 service images built cleanly."

PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)' --quiet)"
ORG_ID="$(gcloud projects get-ancestors "$PROJECT_ID" --format='value(id,type)' --quiet 2>/dev/null | awk '$2=="organization"{print $1; exit}')"

if [[ "$USE_AGENT_IDENTITY" == "true" ]]; then
  if [[ -n "$ORG_ID" ]]; then
    AGENT_PRINCIPAL="principal://agents.global.org-${ORG_ID}.system.id.goog/resources/run/projects/${PROJECT_NUMBER}/locations/${REGION}/services/command-z-agent"
  else
    AGENT_PRINCIPAL="principal://agents.global.project-${PROJECT_NUMBER}.system.id.goog/resources/run/projects/${PROJECT_NUMBER}/locations/${REGION}/services/command-z-agent"
  fi
  AGENT_ID_FLAGS=(--identity-type=agent-identity --functional-type=agent)
else
  ensure_sa "cmdz-agent-sa" "Command-Z Untrusted Agent"
  AGENT_SA="cmdz-agent-sa@${PROJECT_ID}.iam.gserviceaccount.com"
  AGENT_PRINCIPAL="serviceAccount:${AGENT_SA}"
  AGENT_ID_FLAGS=(--service-account="$AGENT_SA")
fi

echo "==> Deploying Service 2: command-z-gateway..."
gcloud run deploy command-z-gateway \
  --image="$GATEWAY_IMAGE" \
  --region="$REGION" \
  --project="$PROJECT_ID" \
  --ingress=internal \
  --no-allow-unauthenticated \
  --service-account="$GATEWAY_SA" \
  "${GATEWAY_VPC_FLAGS[@]}" \
  --set-env-vars="COMMAND_Z_RUNTIME_MODE=cloud_run,COMMAND_Z_AUTH_MODE=oidc,COMMAND_Z_TRUST_CLOUD_RUN_IAM=true,COMMAND_Z_PROJECT_ID=${PROJECT_ID},COMMAND_Z_LOCATION=${REGION},COMMAND_Z_SPANNER_INSTANCE=${SPANNER_INSTANCE},COMMAND_Z_SPANNER_DATABASE=${SPANNER_DATABASE},COMMAND_Z_CHANGE_STREAM=${CHANGE_STREAM},COMMAND_Z_GCS_BUCKET=${GCS_BUCKET},COMMAND_Z_TASKS_QUEUE=${TASKS_QUEUE},COMMAND_Z_HOLD_SECONDS=${HOLD_SECONDS},COMMAND_Z_TASKS_OIDC_SA=${TASKS_SA},COMMAND_Z_ENABLE_CLOUD_TRACE=true" \
  --quiet

GATEWAY_URL="$(gcloud run services describe command-z-gateway --region="$REGION" --project="$PROJECT_ID" --format='value(status.url)' --quiet)"

AGENT_MATCH="${AGENT_PRINCIPAL#serviceAccount:}"
gcloud run services update command-z-gateway \
  --region="$REGION" \
  --project="$PROJECT_ID" \
  --update-env-vars="COMMAND_Z_OIDC_AUDIENCE=${GATEWAY_URL},COMMAND_Z_OUTBOX_WEBHOOK_URL=${GATEWAY_URL}/v1/outbox/dispatch,COMMAND_Z_TASKS_OIDC_AUDIENCE=${GATEWAY_URL},COMMAND_Z_ALLOWED_AGENT_PRINCIPALS=${AGENT_MATCH},COMMAND_Z_ALLOWED_ADMIN_PRINCIPALS=${REMEDIATOR_SA},COMMAND_Z_ALLOWED_TASKS_PRINCIPALS=${TASKS_SA}" \
  --quiet >/dev/null

echo "==> Deploying Service 1: command-z-agent (${AGENT_PRINCIPAL})..."
gcloud beta run deploy command-z-agent \
  --image="$AGENT_IMAGE" \
  --region="$REGION" \
  --project="$PROJECT_ID" \
  --ingress=internal \
  --no-allow-unauthenticated \
  "${AGENT_ID_FLAGS[@]}" \
  "${AGENT_VPC_FLAGS[@]}" \
  --set-env-vars="COMMAND_Z_RUNTIME_MODE=cloud_run,COMMAND_Z_AUTH_MODE=oidc,COMMAND_Z_TRUST_CLOUD_RUN_IAM=true,COMMAND_Z_PROJECT_ID=${PROJECT_ID},COMMAND_Z_LOCATION=${REGION},COMMAND_Z_AGENT_MODEL=${AGENT_MODEL},COMMAND_Z_GATEWAY_URL=${GATEWAY_URL},COMMAND_Z_ALLOWED_ADMIN_PRINCIPALS=${REMEDIATOR_SA},COMMAND_Z_ENABLE_CLOUD_TRACE=true" \
  --quiet

AGENT_URL="$(gcloud run services describe command-z-agent --region="$REGION" --project="$PROJECT_ID" --format='value(status.url)' --quiet)"
gcloud run services update command-z-agent \
  --region="$REGION" \
  --project="$PROJECT_ID" \
  --update-env-vars="COMMAND_Z_OIDC_AUDIENCE=${AGENT_URL}" \
  --quiet >/dev/null

echo "==> Binding Agent Identity SPIFFE principal (Vertex AI + Gateway invoker + Trace ONLY)..."
gcloud run services add-iam-policy-binding command-z-gateway \
  --region="$REGION" --project="$PROJECT_ID" \
  --member="$AGENT_PRINCIPAL" --role="roles/run.invoker" --quiet >/dev/null
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="$AGENT_PRINCIPAL" --role="roles/aiplatform.user" --condition=None --quiet >/dev/null
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="$AGENT_PRINCIPAL" --role="roles/cloudtrace.agent" --condition=None --quiet >/dev/null

gcloud run services add-iam-policy-binding command-z-gateway \
  --region="$REGION" --project="$PROJECT_ID" \
  --member="serviceAccount:${TASKS_SA}" --role="roles/run.invoker" --quiet >/dev/null

gcloud run services add-iam-policy-binding command-z-agent \
  --region="$REGION" --project="$PROJECT_ID" \
  --member="serviceAccount:${REMEDIATOR_SA}" --role="roles/run.invoker" --quiet >/dev/null
gcloud run services add-iam-policy-binding command-z-gateway \
  --region="$REGION" --project="$PROJECT_ID" \
  --member="serviceAccount:${REMEDIATOR_SA}" --role="roles/run.invoker" --quiet >/dev/null

echo "==> Deploying Service 3: command-z-console..."
gcloud run deploy command-z-console \
  --image="$CONSOLE_IMAGE" \
  --region="$REGION" \
  --project="$PROJECT_ID" \
  --ingress="$INGRESS_UI" \
  --no-allow-unauthenticated \
  --service-account="$REMEDIATOR_SA" \
  --min-instances=1 \
  --max-instances=1 \
  --no-cpu-throttling \
  "${GATEWAY_VPC_FLAGS[@]}" \
  --set-env-vars="COMMAND_Z_RUNTIME_MODE=cloud_run,COMMAND_Z_AUTH_MODE=oidc,COMMAND_Z_TRUST_CLOUD_RUN_IAM=true,COMMAND_Z_PROJECT_ID=${PROJECT_ID},COMMAND_Z_LOCATION=${REGION},COMMAND_Z_SPANNER_INSTANCE=${SPANNER_INSTANCE},COMMAND_Z_SPANNER_DATABASE=${SPANNER_DATABASE},COMMAND_Z_CHANGE_STREAM=${CHANGE_STREAM},COMMAND_Z_GCS_BUCKET=${GCS_BUCKET},COMMAND_Z_TASKS_QUEUE=${TASKS_QUEUE},COMMAND_Z_AGENT_MODEL=${AGENT_MODEL},COMMAND_Z_SCANNER_MODEL=${SCANNER_MODEL},COMMAND_Z_HOLD_SECONDS=${HOLD_SECONDS},COMMAND_Z_AGENT_URL=${AGENT_URL},COMMAND_Z_GATEWAY_URL=${GATEWAY_URL},COMMAND_Z_OUTBOX_WEBHOOK_URL=${GATEWAY_URL}/v1/outbox/dispatch,COMMAND_Z_TASKS_OIDC_SA=${TASKS_SA},COMMAND_Z_TASKS_OIDC_AUDIENCE=${GATEWAY_URL},COMMAND_Z_DEPLOYED_AGENT_PRINCIPAL=${AGENT_PRINCIPAL},COMMAND_Z_DEPLOYED_GATEWAY_SA=${GATEWAY_SA},COMMAND_Z_DEPLOYED_REMEDIATOR_SA=${REMEDIATOR_SA},COMMAND_Z_DEPLOYED_TASKS_SA=${TASKS_SA},COMMAND_Z_ENABLE_CLOUD_TRACE=true" \
  --quiet

CONSOLE_URL="$(gcloud run services describe command-z-console --region="$REGION" --project="$PROJECT_ID" --format='value(status.url)' --quiet)"
gcloud run services update command-z-console \
  --region="$REGION" \
  --project="$PROJECT_ID" \
  --update-env-vars="COMMAND_Z_CONSOLE_URL=${CONSOLE_URL}" \
  --quiet >/dev/null

gcloud run services add-iam-policy-binding command-z-console \
  --region="$REGION" --project="$PROJECT_ID" \
  --member="serviceAccount:${REMEDIATOR_SA}" --role="roles/run.invoker" --quiet >/dev/null

if [[ "$RUN_SMOKE_TEST" == "true" ]]; then
  echo "==> Building & running live E2E Smoke Test Job (command-z-smoke-test)..."
  gcloud builds submit --project="$PROJECT_ID" \
    --config=examples/billing_demo/scripts/cloudbuild.yaml \
    --substitutions="_DOCKERFILE=examples/billing_demo/scripts/Dockerfile.smoke,_IMAGE=${SMOKE_IMAGE}" \
    --quiet .
  gcloud run jobs deploy command-z-smoke-test \
    --image="$SMOKE_IMAGE" \
    --region="$REGION" \
    --project="$PROJECT_ID" \
    --service-account="$REMEDIATOR_SA" \
    --task-timeout=300s \
    --max-retries=0 \
    "${GATEWAY_VPC_FLAGS[@]}" \
    --set-env-vars="CONSOLE_URL=${CONSOLE_URL},GATEWAY_URL=${GATEWAY_URL},AGENT_URL=${AGENT_URL}" \
    --quiet
  gcloud run jobs execute command-z-smoke-test \
    --region="$REGION" \
    --project="$PROJECT_ID" \
    --wait \
    --quiet
fi

echo ""
echo "================================================================="
echo "Command-Z Billing Demo Cloud Run Deployment Complete!"
echo "  Console : ${CONSOLE_URL}"
echo "  Gateway : ${GATEWAY_URL}"
echo "  Agent   : ${AGENT_URL}"
echo "  SPIFFE  : ${AGENT_PRINCIPAL}"
echo "================================================================="
