# Deploy a stateful ADK agent with Agent Substrate on GKE

Sample source code, manifests, and helper scripts for the Google Cloud codelab **[Deploy a stateful ADK agent with Agent Substrate on GKE](https://codelabs.developers.google.com/adk-agent-substrate-gke)**.

> **Demo Disclaimer:** This repository contains educational sample code designed for hands-on learning and workshops. Review security, IAM scoping, and multi-tenant isolation settings before adapting it for production workloads.

## What this demo shows

Interactive AI agents retain conversation history in live memory and files on disk while spending roughly 95% of their lifetime waiting on users, models, or external tools. This sample demonstrates how **Agent Substrate on Google Kubernetes Engine (GKE)** decouples stateful agent sessions (**Actors**) from Kubernetes Pods (**Workers**):

- **Stateful Python ADK agent (`agent/`)**: Uses `google-adk` (`InMemorySessionService`) with two `/workspace` tools (`save_note`, `read_notes`), a FastAPI wrapper (`/readyz`, `/chat`, `/state`), and non-expiring placeholder `Credentials` so zero keys or metadata lookups occur inside the sandbox.
- **Prebuilt Cloud Shell–friendly install (`scripts/`)**: Provisions a uniform-CPU GKE Standard `1.37+` cluster (`c3-standard-4`, with automatic CPU-pinned `n2-standard-4` fallback), installs Agent Substrate `v1.1.0` using published `ghcr.io/agent-substrate/substrate` images and the SHA-256 verified prebuilt `kubectl-ate` binary, and packages the agent remotely via Cloud Build (`< 5 GB` Cloud Shell disk).
- **Single-Pod multi-tenant multiplexing (`manifests/`)**: Runs two isolated Actors (`alice` and `bob`) sequentially on a single warm gVisor Worker Pod (`replicas: 1`) backed by an immutable `ActorTemplate` Golden Snapshot.
- **Zero-Secrets Egress to Gemini**: Enforces default-deny outbound networking and injects short-lived Gemini platform OAuth tokens outside gVisor using `EgressPolicy`, `k8s-credential-provider`, and a lightweight Python Workload Identity token refresher.

## Directory layout

The following file tree lists the agent source code, Kubernetes and Agent Substrate manifests, and automation scripts included in this sample:

```text
codelabs/adk-agent-substrate-gke/
├── agent/
│   ├── Dockerfile                   # Python 3.12 container listening on port 80
│   ├── requirements.txt             # Pinned google-adk, fastapi, uvicorn versions
│   ├── agent.py                     # ADK Agent (gemini-3.8-flash), placeholder Credentials, and workspace tools
│   └── app.py                       # FastAPI server (/readyz, /chat, /state) + Runner
├── manifests/
│   ├── workerpool.yaml.tmpl         # 1-Pod warm gVisor WorkerPool (ate.dev/v1)
│   ├── actor-template.yaml.tmpl     # MEMORY snapshot fidelity, durableDir, MITM trust bundle
│   ├── token-refresher.yaml.tmpl    # External Workload Identity OAuth token refresher
│   ├── namespace-policy.yaml        # k8s-credential-provider ConfigMap policy
│   └── egress-policy.yaml           # Default-deny rule allowing aiplatform.googleapis.com:443
├── scripts/
│   ├── setup-gke.sh                 # Idempotent GKE 1.37+, GCS, Artifact Registry, and IAM setup
│   ├── install-substrate.sh         # Deploys ate-system v1.1.0 (prebuilt images) + verified kubectl-ate
│   └── cleanup.sh                   # Ordered teardown releasing the 500 GiB PostgreSQL disk first
├── .env.example
└── README.md
```

## Prerequisites

Before running the quickstart commands, verify that you have the following access and tools:

- **Google Cloud project and billing**: An active Google Cloud project with billing enabled and the **Owner** role (`roles/owner`) so `scripts/setup-gke.sh` can enable the 13 required APIs (`container`, `compute`, `storage`, `artifactregistry`, `cloudbuild`, `aiplatform`, `iam`, `monitoring`, `logging`, `cloudtrace`, `telemetry`, `cloudresourcemanager`, and `serviceusage`) and grant workload IAM roles (`roles/storage.objectAdmin`, `roles/storage.bucketViewer`, `roles/iam.serviceAccountTokenCreator`, `roles/aiplatform.user`, `roles/iam.workloadIdentityUser`, and `roles/artifactregistry.reader`).
- **CLI tools**: `gcloud`, `kubectl`, `go` (`1.24+`), `git`, `curl`, `jq`, and `envsubst` (all preinstalled in Google Cloud Shell).

## Quickstart

Follow these steps to download this folder, provision the GKE Standard cluster, install Agent Substrate, and deploy the stateful ADK agent.

### 1. Download this folder

Download only this demo directory (~92 KB, ~1.3 s) via shallow sparse partial clone into `/tmp`, keeping Cloud Shell's 5 GB home disk clean:

```bash
git clone --depth 1 --filter=blob:none --sparse \
  https://github.com/GoogleCloudPlatform/devrel-demos.git /tmp/devrel-demos
git -C /tmp/devrel-demos sparse-checkout set codelabs/adk-agent-substrate-gke
mv /tmp/devrel-demos/codelabs/adk-agent-substrate-gke ~/adk-substrate-lab
rm -rf /tmp/devrel-demos
cd ~/adk-substrate-lab
```

### 2. Configure `.env` and provision GKE

Verify your active `gcloud` project, create `.env` (`REGION` expects a compute region such as `us-central1`; `ZONE` and `CLUSTER_LOCATION` expect a single zone such as `us-central1-a`), and run `scripts/setup-gke.sh` to provision the uniform-CPU GKE Standard `1.37+` cluster, Cloud Storage bucket, Artifact Registry repository, and IAM bindings:

```bash
PROJECT_ID="${DEVSHELL_PROJECT_ID:-$(gcloud config get-value project 2>/dev/null)}"
gcloud config set project "$PROJECT_ID" --quiet
PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"

cat > .env <<EOF
PROJECT_ID=${PROJECT_ID}
PROJECT_NUMBER=${PROJECT_NUMBER}
REGION=us-central1
ZONE=us-central1-a
CLUSTER_LOCATION=us-central1-a
CLUSTER_NAME=ate-cluster
BUCKET_NAME=ate-snap-${PROJECT_NUMBER}
AR_REPO=adk-agents
SUBSTRATE_VERSION=v1.1.0
EOF

set -a && source .env && set +a
./scripts/setup-gke.sh
```

> **Note:** Never use `e2-*` machine types for Agent Substrate node pools; mixed CPU architectures break cross-worker gVisor `MEMORY` snapshot restores.

### 3. Install Agent Substrate and build the agent

Fetch GKE credentials, install Agent Substrate `v1.1.0` plus `kubectl-ate`, build the ADK agent container remotely with Cloud Build, and pin its immutable `@sha256` digest into `.env`:

```bash
gcloud container clusters get-credentials "$CLUSTER_NAME" \
  --location="$CLUSTER_LOCATION" --project="$PROJECT_ID"

./scripts/install-substrate.sh
export PATH="$HOME/.local/bin:$PATH"

IMAGE_URI="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/adk-notes-agent:v1"
gcloud builds submit ./agent --project="$PROJECT_ID" --region="$REGION" --tag="$IMAGE_URI" --quiet
IMAGE_DIGEST="$(gcloud artifacts docker images describe "$IMAGE_URI" --format='value(image_summary.digest)')"
echo "AGENT_IMAGE=${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/adk-notes-agent@${IMAGE_DIGEST}" >> .env
set -a && source .env && set +a
```

### 4. Deploy `WorkerPool`, `ActorTemplate`, Zero-Secrets Egress, and Actors

Render the manifests with `envsubst`, deploy the single-Pod warm gVisor `WorkerPool`, pre-warm the `adk-notes-v1` Golden Snapshot, configure the out-of-sandbox Workload Identity token refresher and namespace policy, and create Actor `alice` with a least-privilege `EgressPolicy`:

```bash
envsubst '${SUBSTRATE_VERSION}' < manifests/workerpool.yaml.tmpl | kubectl apply -f -
kubectl -n agent-lab rollout status deployment --timeout=180s

kubectl ate create atespace agent-lab
envsubst '${AGENT_IMAGE} ${PROJECT_ID}' < manifests/actor-template.yaml.tmpl \
  | kubectl ate create actor-template -f -

until kubectl ate get actor-template adk-notes-v1 -a agent-lab -o json 2>/dev/null \
  | jq -e '.status.goldenSnapshotStatus | (.goldenTag.name // .errorMessage)' >/dev/null; do
  sleep 3
done

envsubst '${PROJECT_ID}' < manifests/token-refresher.yaml.tmpl | kubectl apply -f -
kubectl -n agent-secrets rollout status deploy/gemini-token-refresher --timeout=180s
timeout 120 bash -c 'until kubectl -n agent-secrets get secret vertex-creds >/dev/null 2>&1; do sleep 2; done'

kubectl apply -f manifests/namespace-policy.yaml
kubectl -n ate-system rollout restart deploy/k8s-credential-provider
kubectl -n ate-system rollout status deploy/k8s-credential-provider --timeout=120s

kubectl ate create actor alice --template=adk-notes-v1 -a agent-lab
kubectl ate create egress-policy alice -a agent-lab -f manifests/egress-policy.yaml
```

Proxy traffic to `alice` via `kubectl ate proxy actor alice 8000:80 -a agent-lab` and follow the full suspend, multi-tenant sharing (`bob`), and sub-second resume walkthrough in the [codelab guide](https://codelabs.developers.google.com/adk-agent-substrate-gke).

## Clean up

> **Important:** Deleting a GKE cluster does **not** delete the 500 GiB persistent disk (`data-postgres-0`) backing Agent Substrate's PostgreSQL instance. Always run `./scripts/cleanup.sh` (which removes `ate-system` first and verifies zero orphaned disks) to avoid ongoing storage charges.

Run the cleanup script to delete `ate-system`, release the PostgreSQL PersistentVolume, and remove all Google Cloud resources created by this demo:

```bash
./scripts/cleanup.sh
```

## License

Licensed under the Apache License, Version 2.0. See the repository [LICENSE](../../LICENSE) for details.
