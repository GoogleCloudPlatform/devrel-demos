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

SHELL := /bin/bash
.DEFAULT_GOAL := help

DEMO_DIR := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
-include $(DEMO_DIR)/.env
export

PY ?= python3
VENV := $(DEMO_DIR)/.venv
VPY := $(VENV)/bin/python
VSTAMP := $(VENV)/.installed
# kubectl and kubeconform often live in ~/.local/bin.
export PATH := $(HOME)/.local/bin:$(PATH)
# Every gcloud call uses the dedicated configuration, never your default one.
export CLOUDSDK_ACTIVE_CONFIG_NAME := $(or $(GCLOUD_CONFIG),mcp-v2)

.PHONY: help venv verify

help: ## Show the targets
	@grep -E '^[a-zA-Z0-9_%-]+:.*## ' $(firstword $(MAKEFILE_LIST)) | awk -F ':.*## ' '{ printf "  %s\t%s\n", $$1, $$2 }'

venv: $(VSTAMP) ## Create .venv with the pinned tools for local checks and smoke scripts

$(VSTAMP): tools/requirements-dev.txt agent/requirements.txt
	$(PY) -m venv $(VENV)
	$(VPY) -m pip install -q --upgrade pip
	$(VPY) -m pip install -q -r tools/requirements-dev.txt
	@touch $@

verify: ## Local checks: scripts, headers, leaks, gcloud flags, YAML, Go and Python tests, manifests
	./tools/verify.sh

# ---- Cloud setup. Read-only targets never change anything; the others print their
# ---- commands first with DRY_RUN=1 (for example: make infra DRY_RUN=1).
# ---- Each target also keeps a redacted copy of its output in out/ (gitignored).

LOGGED := ./tools/run_logged.sh
DRY := $(if $(filter 1,$(DRY_RUN)),-dry-run,)

.PHONY: preflight status smoke-mcp infra down

preflight: ## Read-only: local tools, the gcloud configuration, APIs, quotas and GKE versions
	$(LOGGED) preflight ./infra/preflight.sh

status: ## Read-only: cluster, node pools, nodes and workloads
	$(LOGGED) status ./infra/status.sh

smoke-mcp: venv ## Read-only: list tools and schemas on the Google-managed MCP servers, one read call each; save tools/list to out/fixtures
	$(LOGGED) smoke-mcp $(VPY) tools/mcp_smoke.py --project "$(PROJECT_ID)" --out out/fixtures/tools_list

INFRA_STEPS := 10-apis 20-network 30-cluster 40-iam 50-artifacts

infra: ## APIs, network, cluster, service accounts and Artifact Registry repository, in order
	@for s in $(INFRA_STEPS); do $(LOGGED) infra-$$s$(DRY) ./infra/$$s.sh || exit 1; done

infra-%: ## One setup script, for example make infra-60-cloudsql
	$(LOGGED) infra-$*$(DRY) ./infra/$*.sh

down: ## Delete the cluster, Cloud SQL, Artifact Registry repository and network (asks first unless CONFIRM=yes; DELETE_SERVICE_ACCOUNTS=1 deletes the service accounts too)
	./infra/99-down.sh

# ---- The inference fleet (inference and apps namespaces)
# ---- One image, fleet, holds every Go binary. Its tag is the git tree hash of fleet/,
# ---- plus -dirty when fleet/ has uncommitted changes, so it changes only when the Go
# ---- code does. DRY_RUN=1 prints the commands instead.

REGION ?= us-central1
FLEET_TREE := $(shell git -C $(DEMO_DIR) rev-parse --short HEAD:./fleet 2>/dev/null || echo dev)
FLEET_DIRTY := $(shell git -C $(DEMO_DIR) status --porcelain -- fleet 2>/dev/null | head -n1)
TAG ?= $(FLEET_TREE)$(if $(FLEET_DIRTY),-dirty,)
REGISTRY := $(REGION)-docker.pkg.dev/$(PROJECT_ID)/mcp-v2
IMAGE_FLEET := $(REGISTRY)/fleet:$(TAG)
# The agent image is tagged the same way, with the git tree hash of agent/.
AGENT_TREE := $(shell git -C $(DEMO_DIR) rev-parse --short HEAD:./agent 2>/dev/null || echo dev)
AGENT_DIRTY := $(shell git -C $(DEMO_DIR) status --porcelain -- agent 2>/dev/null | head -n1)
AGENT_TAG ?= $(AGENT_TREE)$(if $(AGENT_DIRTY),-dirty,)
IMAGE_AGENT := $(REGISTRY)/agent:$(AGENT_TAG)
# The agent image installs its pinned packages from PyPI. If this machine has a
# pip configuration (for example a package proxy), the build borrows it as a
# BuildKit secret, which never lands in the image, and uses the host network,
# where such a proxy is reachable. PIP_CONF= turns that off.
comma := ,
PIP_CONF ?= $(firstword $(wildcard $(HOME)/.config/pip/pip.conf $(HOME)/.pip/pip.conf /etc/pip.conf))
PIP_BUILD_ARGS := $(if $(PIP_CONF),--secret id=pip.conf$(comma)src=$(PIP_CONF) --network=host,)
ECHO := $(if $(filter 1,$(DRY_RUN)),echo +,)
APPS_OVERLAY := out/deploy/apps
FAULT_a := state-a-baseline.sh
FAULT_b := state-b-bad-model-rollout.sh
FAULT_c := state-c-unbounded-cache.sh
FAULT_d120 := state-d-log-burst.sh 120
FAULT_d1200 := state-d-log-burst.sh 1200

.PHONY: require-project images deploy-namespaces deploy-inference deploy-apps smoke-inference diagnose-gpu fleet-health smoke-apps gpu-off gpu-on fault reset

require-project:
	@[ -n "$(PROJECT_ID)" ] || { echo "PROJECT_ID is not set (copy env.example to .env and fill it in)"; exit 1; }

images: require-project ## Build and push the fleet image (chat-api, loadgen, fleet-ops, mcpload) and the agent image, for linux/amd64
	$(LOGGED) images$(DRY) $(ECHO) docker buildx build --platform linux/amd64 --push -t $(IMAGE_FLEET) fleet
	$(LOGGED) images-agent$(DRY) $(ECHO) docker buildx build --platform linux/amd64 --push $(PIP_BUILD_ARGS) -t $(IMAGE_AGENT) agent

deploy-namespaces: ## Create the sample's namespaces
	$(LOGGED) deploy-namespaces$(DRY) $(ECHO) kubectl apply -f k8s/namespaces.yaml

deploy-inference: deploy-namespaces ## Deploy vLLM with Gemma 4 E2B (the autoscaler adds the L4 node; the first start downloads the model)
	$(LOGGED) deploy-inference$(DRY) $(if $(filter 1,$(DRY_RUN)),kubectl kustomize,kubectl apply -k) k8s/inference

smoke-inference: ## Read-only: model server rollout, pod, one chat completion through a port-forward, vLLM metrics
	$(LOGGED) smoke-inference ./tools/smoke_inference.sh

diagnose-gpu: ## Read-only: why gemma-serve is Pending (pod events, L4 pool and instance group errors, autoscaler decisions, GPU quota)
	$(LOGGED) diagnose-gpu ./infra/diagnose-gpu.sh

fleet-health: ## Read-only: vLLM latency and queue, loadgen traffic, chat-api cache and memory, restarts (PromQL; WINDOW=2m shortens the rate window)
	$(LOGGED) fleet-health python3 tools/fleet_health.py --project "$(PROJECT_ID)" $(if $(WINDOW),--window $(WINDOW),)

# Printed when kubectl fails: an HTML 403 page from the cluster's DNS endpoint
# usually means the credentials behind kubectl have expired.
KUBE_AUTH_HINT := kubectl failed. If it printed an HTML 403 page, refresh your credentials and run the target again: gcloud auth login (or gcloud auth application-default login if your kubeconfig uses Application Default Credentials), then gcloud container clusters get-credentials $(or $(CLUSTER),mcp-v2) --location=$(or $(ZONE),$(REGION)-a) --project=$(PROJECT_ID) --dns-endpoint

gpu-off: ## Scale the model server to zero; the autoscaler removes the L4 node about 10 minutes later
	@$(LOGGED) gpu-off$(DRY) $(ECHO) kubectl -n inference scale deploy/gemma-serve --replicas=0 || { echo "$(KUBE_AUTH_HINT)"; exit 1; }

gpu-on: ## Scale the model server back to one; the autoscaler adds the L4 node again
	@$(LOGGED) gpu-on$(DRY) $(ECHO) kubectl -n inference scale deploy/gemma-serve --replicas=1 || { echo "$(KUBE_AUTH_HINT)"; exit 1; }

# deploy-apps writes an overlay in out/ that sets the image. It starts with the license
# header of k8s/apps/kustomization.yaml, because make verify checks out/ too.
deploy-apps: require-project deploy-namespaces ## Deploy chat-api and loadgen with this commit's fleet image (DRY_RUN=1 prints the manifest)
	@mkdir -p $(APPS_OVERLAY)
	@{ sed '/^$$/q' k8s/apps/kustomization.yaml; printf '%s\n' '# Generated by make deploy-apps; do not edit.' \
	  'apiVersion: kustomize.config.k8s.io/v1beta1' 'kind: Kustomization' \
	  'resources:' '  - ../../../k8s/apps' \
	  'images:' '  - name: fleet' '    newName: $(REGISTRY)/fleet' '    newTag: "$(TAG)"'; } >$(APPS_OVERLAY)/kustomization.yaml
	$(LOGGED) deploy-apps$(DRY) $(if $(filter 1,$(DRY_RUN)),kubectl kustomize,kubectl apply -k) $(APPS_OVERLAY)

smoke-apps: ## Read-only: chat-api and loadgen rollout status, pods and the last loadgen log lines
	$(LOGGED) smoke-apps ./tools/smoke_apps.sh

fault: ## Inject a fault state and record its ground truth in bench/state: make fault STATE=a|b|c|d120|d1200
	@[ -n "$(FAULT_$(STATE))" ] || { echo "usage: make fault STATE=a|b|c|d120|d1200"; exit 1; }
	$(LOGGED) fault-$(STATE)$(DRY) ./bench/faults/$(FAULT_$(STATE))

reset: ## Undo the fault states: gemma-serve and chat-api back to their good revisions, loadgen at baseline, finished log-burst Jobs deleted
	$(LOGGED) reset$(DRY) ./bench/faults/reset.sh

# ---- The fleet-ops MCP server behind the internal Gateway (fleet-ops namespace)
# ---- deploy-fleet-ops writes an overlay in out/deploy/fleet-ops with this commit's
# ---- fleet image, and creates the HMAC key Secret if it is missing (never printed).

.PHONY: deploy-fleet-ops smoke-fleet-ops stateless-test

deploy-fleet-ops: require-project deploy-namespaces ## Deploy fleet-ops: read and write backends, RBAC, internal Gateway, policies, HMAC Secret (DRY_RUN=1 prints it all)
	$(LOGGED) deploy-fleet-ops$(DRY) ./tools/deploy_fleet_ops.sh $(REGISTRY)/fleet $(TAG)

smoke-fleet-ops: ## Read-only: rollouts, Gateway status and address, HPA, then tools/list and one read call through the Gateway
	$(LOGGED) smoke-fleet-ops ./tools/smoke_fleet_ops.sh

stateless-test: require-project ## Proofs S1, S1b, S2 (Jobs) and S3, S4 (sandbox can't write, sandbox egress; execs in the agent pod), logs in out/stateless (PROOF=s1|s1b|s2|s3|s4 for one)
	$(LOGGED) stateless-test$(DRY) ./bench/stateless/stateless-test.sh $(or $(PROOF),all)

# ---- MCP Toolbox for Databases on Cloud SQL, behind the same internal Gateway
# ---- (toolbox namespace). Run make infra-60-cloudsql first (instance, database,
# ---- IAM database user, postgres password Secret). deploy-toolbox writes an overlay
# ---- in out/deploy/toolbox; TOOLBOX_ROUTE=prefix uses a plain prefix route on /mcp/sre
# ---- (k8s/toolbox/httproute.yaml), and smoke-toolbox and stateless-test read it too.

.PHONY: deploy-toolbox seed smoke-toolbox

deploy-toolbox: require-project deploy-namespaces ## Deploy MCP Toolbox: 2 replicas, tools.yaml ConfigMap, HTTPRoute on the fleet-ops Gateway, policies (DRY_RUN=1 prints it all)
	$(LOGGED) deploy-toolbox$(DRY) ./tools/deploy_toolbox.sh

seed: require-project ## Load toolbox/seed.sql into the runbook database with a Job (Cloud SQL Auth Proxy, postgres user), log in out/seed
	$(LOGGED) seed$(DRY) ./tools/seed_toolbox.sh

smoke-toolbox: ## Read-only: Toolbox rollout, route and policy status, then tools/list and one search_runbooks call through the Gateway
	$(LOGGED) smoke-toolbox ./tools/smoke_toolbox.sh

# ---- The SRE agent (agent namespace) and Agent Sandbox (sandbox namespace).
# ---- deploy-sandbox applies k8s/sandbox as is (every image is pinned by digest);
# ---- deploy-agent writes an overlay in out/deploy/agent with this commit's agent
# ---- image, the project and model settings and the Gateway URLs. chat and web
# ---- reach the agent pod through kubectl; adk web and the REPL ask you before
# ---- the approval tool applies any change.

.PHONY: deploy-sandbox deploy-agent smoke-agent chat web

MODE ?= $(or $(AGENT_MODE),code)

deploy-sandbox: deploy-namespaces ## Deploy Agent Sandbox for code mode: code-runner template and warm pool, sandbox router, network policies (DRY_RUN=1 prints it all)
	$(LOGGED) deploy-sandbox$(DRY) ./tools/deploy_sandbox.sh

deploy-agent: require-project deploy-namespaces ## Deploy the SRE agent (adk web and the tool bridge) with this commit's agent image (DRY_RUN=1 prints it all)
	$(LOGGED) deploy-agent$(DRY) ./tools/deploy_agent.sh $(REGISTRY)/agent $(AGENT_TAG)

smoke-agent: ## Checks: agent and sandbox rollouts, each MCP server's read tools, and a tiny program in a sandbox through the bridge (claims and releases one sandbox)
	$(LOGGED) smoke-agent ./tools/smoke_agent.sh

chat: ## Terminal REPL in the agent pod: make chat MODE=code|direct
	@[ "$(MODE)" = code ] || [ "$(MODE)" = direct ] || { echo "usage: make chat MODE=code|direct"; exit 1; }
	$(ECHO) kubectl -n agent exec -it deploy/sre-agent -c agent -- python -m sre_agent.chat --mode $(MODE)

web: ## adk web on http://localhost:8000 through a port-forward to the agent pod (Ctrl-C stops it)
	@echo "adk web: open http://localhost:8000 and pick sre_code or sre_direct; Ctrl-C stops the port-forward"
	$(ECHO) kubectl -n agent port-forward deploy/sre-agent 8000:8000

# ---- The benchmark. bench/orchestrate.py drives the fault states and the state
# ---- guard from this machine and runs each task inside the agent server (kubectl
# ---- exec), so it needs make deploy-agent with this commit's agent image. Results
# ---- stay in bench/results/<run id>/ (gitignored); there is nothing to pull, and
# ---- make bench-report grades and reports them here.

.PHONY: bench bench-smoke bench-report

bench: require-project venv ## Benchmark phase (live writes in T5): make bench PHASE=pilot|main|frontier; RESUME=<run id> continues one; TASKS=T5 and MODES=direct narrow it; DRY_RUN=1 prints the schedule and every command
	@case "$(PHASE)" in pilot|main|frontier) ;; *) echo "usage: make bench PHASE=pilot|main|frontier [RESUME=<run id>] [TASKS=T1,T5] [MODES=code,direct] [DRY_RUN=1]"; exit 1 ;; esac
	$(LOGGED) bench-$(PHASE)$(DRY) $(VPY) -u bench/orchestrate.py --phase $(PHASE) $(if $(RESUME),--resume $(RESUME),) $(if $(TASKS),--tasks $(TASKS),) $(if $(MODES),--modes $(MODES),)

bench-smoke: require-project venv ## Model check: one short read-only run per mode with MODEL (make bench-smoke MODEL=<id>); changes nothing
	$(LOGGED) bench-smoke$(DRY) $(VPY) -u bench/orchestrate.py --phase smoke --model "$(MODEL)"

bench-report: venv ## Local: grade bench/results/<RUN> and write report.md there (RUN="<main id> <frontier id>" puts both in one report)
	@[ -n "$(RUN)" ] || { echo "usage: make bench-report RUN=<run id> (or RUN=\"<run id> <run id>\")"; exit 1; }
	$(VPY) bench/graders.py $(addprefix bench/results/,$(RUN))
	$(VPY) bench/report.py $(addprefix bench/results/,$(RUN))
