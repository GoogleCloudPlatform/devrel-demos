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

# Shared helpers for the infra scripts. Source it; don't run it.

# The scripts use bash 4 features (mapfile, ${var,,}); stop early on an older bash.
if [ -z "${BASH_VERSINFO[0]:-}" ] || [ "${BASH_VERSINFO[0]}" -lt 4 ]; then
  printf 'error: these scripts need bash 4 or later (this is bash %s). On macOS: brew install bash\n' \
    "${BASH_VERSION:-unknown}" >&2
  exit 1
fi

INFRA_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEMO_DIR="$(cd "$INFRA_DIR/.." && pwd)"
if [ -f "$DEMO_DIR/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  . "$DEMO_DIR/.env"
  set +a
fi

DRY_RUN="${DRY_RUN:-0}"
GCLOUD_CONFIG="${GCLOUD_CONFIG:-mcp-v2}"
REGION="${REGION:-us-central1}"
ZONE="${ZONE:-${REGION}-a}"
CLUSTER="${CLUSTER:-mcp-v2}"
CLUSTER_VERSION="${CLUSTER_VERSION:-}"
# Zones the L4 node pool may use. More than one lets the autoscaler go around a
# zone that has no L4 capacity at the moment.
L4_ZONES="${L4_ZONES:-$ZONE}"

# Names shared by the scripts that source this file.
# shellcheck disable=SC2034
{
  NETWORK="mcp-v2"
  NODE_SUBNET="mcp-v2-nodes"
  PROXY_SUBNET="mcp-v2-proxy"
  ROUTER="mcp-v2-router"
  NAT="mcp-v2-nat"
  VIP_NAME="fleet-ops-vip"
  REPO="mcp-v2"
  SQL_INSTANCE="runbooks"
  LABELS="series=mcp-v2"
  # preflight.sh checks the Rapid channel's default GKE version against
  # MIN_GKE_VERSION. The sample was tested with TESTED_GKE_VERSION; for the
  # versions Agent Sandbox supports, see the Agent Sandbox docs.
  MIN_GKE_VERSION="1.36.3-gke.1767000"
  TESTED_GKE_VERSION="1.37.1-gke.2097000"
  # How MCP Toolbox sits behind the internal Gateway (k8s/toolbox/httproute.yaml):
  # "rewrite" maps /toolbox/mcp to Toolbox's toolset path /mcp/sre; "prefix" is
  # the alternative that routes /mcp/sre as is, with no path rewrite.
  # TOOLBOX_PATH is the path clients call.
  TOOLBOX_ROUTE="${TOOLBOX_ROUTE:-rewrite}"
  case "$TOOLBOX_ROUTE" in
    prefix) TOOLBOX_PATH="/mcp/sre" ;;
    *) TOOLBOX_PATH="/toolbox/mcp" ;;
  esac
}

# Every gcloud call uses the dedicated configuration, never your default one.
export CLOUDSDK_ACTIVE_CONFIG_NAME="$GCLOUD_CONFIG"
# No progress spinners, so long operations keep out/*.log readable.
# The value is case-sensitive.
export CLOUDSDK_CORE_INTERACTIVE_UX_STYLE=OFF

log() { printf '[%s] %s\n' "$(date +%H:%M:%S)" "$*" >&2; }
die() { log "error: $*"; exit 1; }

# quote_cmd ARGS...: the command as one copy-pasteable line.
quote_cmd() {
  local out="" a
  for a in "$@"; do
    if [[ "$a" =~ ^[A-Za-z0-9_./:=,@%+-]+$ ]]; then
      out+="$a "
    else
      out+="'${a//\'/\'\\\'\'}' "
    fi
  done
  printf '%s' "${out% }"
}

# run CMD...: prints the command, then runs it unless DRY_RUN=1.
run() {
  printf '+ %s\n' "$(quote_cmd "$@")" >&2
  if [ "$DRY_RUN" = "1" ]; then return 0; fi
  "$@"
}

# run_masked SECRET CMD...: like run, but prints *** wherever SECRET appears.
run_masked() {
  local secret="$1" line
  shift
  line="$(quote_cmd "$@")"
  printf '+ %s\n' "${line//"$secret"/***}" >&2
  if [ "$DRY_RUN" = "1" ]; then return 0; fi
  "$@"
}

# exists CMD...: true if a read-only describe command succeeds. Always false under DRY_RUN,
# so a dry run prints every create command.
exists() {
  if [ "$DRY_RUN" = "1" ]; then return 1; fi
  "$@" >/dev/null 2>&1
}

# present CMD...: like exists, but always true under DRY_RUN, so a dry run prints every
# delete command.
present() {
  if [ "$DRY_RUN" = "1" ]; then return 0; fi
  "$@" >/dev/null 2>&1
}

# retry N CMD...: run CMD up to N times, 10 seconds apart (new service accounts take a moment to appear).
retry() {
  local n="$1" i
  shift
  for ((i = 1; i <= n; i++)); do
    if "$@"; then return 0; fi
    if [ "$DRY_RUN" = "1" ] || [ "$i" -eq "$n" ]; then return 1; fi
    log "retrying in 10s ($i/$n)"
    sleep 10
  done
}

require() {
  local name
  for name in "$@"; do
    [ -n "${!name:-}" ] || die "$name is not set (copy env.example to .env and fill it in)"
  done
}

# check_target: refuse to run when the gcloud configuration points at another project.
check_target() {
  require PROJECT_ID
  if [ "$DRY_RUN" = "1" ]; then return 0; fi
  local active
  active="$(gcloud config get-value project 2>/dev/null || true)"
  [ "$active" = "$PROJECT_ID" ] ||
    die "gcloud configuration '$GCLOUD_CONFIG' points at project '${active:-<none>}', not '$PROJECT_ID'"
}
