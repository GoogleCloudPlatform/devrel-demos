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

# Read-only checks before and during setup: local tools, the gcloud configuration,
# enabled APIs, quotas and GKE versions. It never changes anything.
# Usage: infra/preflight.sh
set -uo pipefail
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
PY="python3"
if [ -x "$DEMO_DIR/.venv/bin/python" ]; then PY="$DEMO_DIR/.venv/bin/python"; fi

n_ok=0 n_warn=0 n_fail=0
pass() { printf '  ok    %s\n' "$*"; n_ok=$((n_ok + 1)); }
note() { printf '  warn  %s\n' "$*"; n_warn=$((n_warn + 1)); }
miss() { printf '  FAIL  %s\n' "$*"; n_fail=$((n_fail + 1)); }
section() { printf '\n%s\n' "$*"; }

tool_version() {
  case "$1" in
    gcloud) gcloud version --format="value(\"Google Cloud SDK\")" 2>/dev/null ;;
    kubectl) kubectl version --client -o json 2>/dev/null | "$PY" -c 'import json,sys; print(json.load(sys.stdin)["clientVersion"]["gitVersion"])' ;;
    gke-gcloud-auth-plugin) gke-gcloud-auth-plugin --version 2>/dev/null | head -n1 ;;
    docker) docker version --format '{{.Client.Version}}' 2>/dev/null ;;
    go) go version 2>/dev/null | cut -d' ' -f3 ;;
    python3) python3 --version 2>/dev/null | cut -d' ' -f2 ;;
    kubeconform) kubeconform -v 2>/dev/null ;;
  esac
}

section "Local tools"
pass "bash $BASH_VERSION"
for t in gcloud kubectl gke-gcloud-auth-plugin docker go python3 kubeconform; do
  if command -v "$t" >/dev/null 2>&1; then
    pass "$t $(tool_version "$t")"
  elif [ "$t" = "gke-gcloud-auth-plugin" ]; then
    miss "gke-gcloud-auth-plugin not found; kubectl needs it for GKE (install the google-cloud-cli-gke-gcloud-auth-plugin package, or run: gcloud components install gke-gcloud-auth-plugin)"
  else
    miss "$t not found"
  fi
done

section "gcloud configuration '$GCLOUD_CONFIG'"
if ! gcloud config configurations describe "$GCLOUD_CONFIG" --format="value(name)" >/dev/null 2>&1; then
  miss "configuration not found (create it: gcloud config configurations create $GCLOUD_CONFIG)"
else
  account="$(gcloud config get-value account 2>/dev/null || true)"
  project="$(gcloud config get-value project 2>/dev/null || true)"
  if [ -n "$account" ]; then pass "account is set"; else miss "no account set in the configuration"; fi
  if [ -z "${PROJECT_ID:-}" ]; then
    miss "PROJECT_ID is not set in .env"
  elif [ "$project" = "$PROJECT_ID" ]; then
    pass "configuration project matches PROJECT_ID"
  else
    miss "configuration project is '${project:-<none>}', but PROJECT_ID is '$PROJECT_ID'"
  fi
fi

if [ "$n_fail" -gt 0 ] || [ -z "${PROJECT_ID:-}" ]; then
  printf '\npreflight: %d ok, %d warnings, %d failures (fix the failures above, then rerun)\n' "$n_ok" "$n_warn" "$n_fail"
  exit 1
fi

section "APIs (infra/10-apis.sh enables them)"
enabled="$(gcloud services list --enabled --project="$PROJECT_ID" --format="value(config.name)" 2>/dev/null || true)"
apis_missing=0
for api in container compute monitoring logging cloudtrace telemetry aiplatform sqladmin artifactregistry iam \
  iamcredentials cloudresourcemanager; do
  if [[ $'\n'"$enabled"$'\n' == *$'\n'"$api.googleapis.com"$'\n'* ]]; then
    pass "$api.googleapis.com"
  else
    note "$api.googleapis.com is not enabled yet"
    apis_missing=1
  fi
done

section "Quotas in $REGION and the global GPU quota (the cluster runs four e2-standard-4 nodes, plus one g2-standard-8 node with an L4 GPU while the model server runs; each line shows the free amount this check asks for)"
if [[ $'\n'"$enabled"$'\n' != *$'\n'"compute.googleapis.com"$'\n'* ]]; then
  note "skipped: enable compute.googleapis.com first"
else
  region_json="$(gcloud compute regions describe "$REGION" --project="$PROJECT_ID" --format="json(quotas)" 2>/dev/null || echo '{}')"
  global_json="$(gcloud compute project-info describe --project="$PROJECT_ID" --format="json(quotas)" 2>/dev/null || echo '{}')"
  quota_report="$(REGION_JSON="$region_json" GLOBAL_JSON="$global_json" "$PY" - <<'PY'
import json, os
need = {"CPUS": 28, "NVIDIA_L4_GPUS": 1, "GPUS_ALL_REGIONS": 1, "IN_USE_ADDRESSES": 2}
rows = {}
for key in ("REGION_JSON", "GLOBAL_JSON"):
    for q in json.loads(os.environ[key] or "{}").get("quotas", []):
        rows[q["metric"]] = (q.get("usage", 0), q.get("limit", 0))
for metric, want in need.items():
    if metric not in rows:
        print(f"warn|{metric}: not reported")
        continue
    usage, limit = rows[metric]
    status = "ok" if limit - usage >= want else ("FAIL" if metric in ("NVIDIA_L4_GPUS", "GPUS_ALL_REGIONS") else "warn")
    print(f"{status}|{metric}: {usage:g} used of {limit:g} (need {want} free)")
PY
)"
  while IFS='|' read -r status text; do
    [ -n "$status" ] || continue
    case "$status" in
      ok) pass "$text" ;;
      FAIL)
        case "$text" in
          GPUS_ALL_REGIONS*) miss "$text (request more of the global GPU quota)" ;;
          *) miss "$text (request more quota for $REGION)" ;;
        esac
        ;;
      *) note "$text" ;;
    esac
  done <<<"$quota_report"
fi

section "GKE versions in $ZONE (tested with $TESTED_GKE_VERSION on the Rapid channel; this check asks for $MIN_GKE_VERSION or later)"
if [[ $'\n'"$enabled"$'\n' != *$'\n'"container.googleapis.com"$'\n'* ]]; then
  note "skipped: enable container.googleapis.com first"
else
  server_json="$(gcloud container get-server-config --location="$ZONE" --project="$PROJECT_ID" --format="json(channels)" 2>/dev/null || echo '{}')"
  version_report="$(SERVER_JSON="$server_json" MIN="$MIN_GKE_VERSION" PIN="$CLUSTER_VERSION" "$PY" - <<'PY'
import json, os, re

def key(v):
    nums = [int(x) for x in re.findall(r"\d+", v)]
    return tuple(nums + [0] * (4 - len(nums)))

data = json.loads(os.environ["SERVER_JSON"] or "{}")
minimum = os.environ["MIN"]
pin = os.environ.get("PIN", "")
for ch in data.get("channels", []):
    if ch.get("channel") != "RAPID":
        continue
    default = ch.get("defaultVersion", "")
    valid = ch.get("validVersions", [])
    status = "ok" if key(default) >= key(minimum) else "FAIL"
    print(f"{status}|rapid channel default {default}")
    if pin:
        ok = pin in valid and key(pin) >= key(minimum)
        print(f"{'ok' if ok else 'FAIL'}|pinned CLUSTER_VERSION {pin}")
    break
else:
    print("warn|no RAPID channel data returned")
PY
)"
  while IFS='|' read -r status text; do
    [ -n "$status" ] || continue
    case "$status" in ok) pass "$text" ;; FAIL) miss "$text" ;; *) note "$text" ;; esac
  done <<<"$version_report"
fi

printf '\npreflight: %d ok, %d warnings, %d failures\n' "$n_ok" "$n_warn" "$n_fail"
if [ "$apis_missing" = "1" ]; then echo "next: infra/10-apis.sh, then rerun preflight for quotas and versions"; fi
[ "$n_fail" -eq 0 ]
