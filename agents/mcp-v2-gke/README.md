# An SRE agent on GKE that writes programs over MCP tools

This sample runs an SRE agent on Google Kubernetes Engine (GKE) that looks after a small inference fleet: vLLM serving Gemma 4 E2B on one NVIDIA L4 GPU, a chat API in front of it, and a load generator. The agent is built with the Agent Development Kit (ADK) and Gemini 3.8 Flash (`gemini-3.8-flash`). It reads through Model Context Protocol (MCP) servers: fleet-ops, a Go server in the cluster; MCP Toolbox for Databases, backed by Cloud SQL; and the Google-managed GKE, Cloud Monitoring, Cloud Logging and Cloud Trace MCP servers. In code mode, the model writes Python programs over typed tool stubs, and GKE Agent Sandbox runs them. In direct mode, the model calls the MCP tools as functions. In both modes the agent changes the fleet only after an approval, and a benchmark compares the two modes on the same faults.

## What it shows

| Feature | Shown with |
|---|---|
| Stateless MCP servers | fleet-ops and MCP Toolbox run several replicas each behind one internal GKE Gateway, with no session affinity. Any replica of a backend can answer that backend's requests, and the fleet-ops read backend scales from 2 to 10 replicas with load. |
| Elicitation with multi round-trip requests (MRTR) | fleet-ops `apply_change_plan` asks for approval, and the agent's approval tool asks the human. |
| Output schemas | fleet-ops and the Google-managed servers publish an output schema for every tool. The MCP Python SDK in the agent checks each result against it. |
| Code mode | The agent turns output schemas into typed Python stubs. The model writes programs against the stubs, Agent Sandbox runs each one, and the model sees what a program prints, not the raw tool data (it also gets the exit code, a stderr tail and call counts). |

The benchmark runs 7 task variants (find a root cause, explain errors, check capacity, compare two revisions, follow a runbook to a fix that needs approval, and count log errors at 120 and at 1,200 lines) in both modes, 3 times each in the main phase, with caps of 30 model calls, 10 minutes and 3M input tokens per run. Results stay in `bench/results/` (gitignored).

## How it works

| Namespace | What runs there |
|---|---|
| `inference` | `gemma-serve`: vLLM serving Gemma 4 E2B on one L4 GPU. The cluster autoscaler adds the L4 node when the model server needs it. |
| `apps` | `chat-api`, a Go API in front of vLLM, and `loadgen`, which sends requests at a constant concurrency |
| `fleet-ops` | The fleet-ops MCP server: a read backend that a HorizontalPodAutoscaler (HPA) scales from 2 to 10 replicas, a write backend with 2 replicas, and the internal Gateway `mcp-internal` (a regional internal Application Load Balancer) |
| `toolbox` | MCP Toolbox for Databases with runbook and incident tools (2 replicas), backed by Cloud SQL for PostgreSQL with IAM database login, reached through the same Gateway at `/toolbox/mcp` |
| `sandbox` | Agent Sandbox: the `code-runner` template on a gVisor node pool, a warm pool of 2, and the sandbox router |
| `agent` | `sre-agent`: the ADK agent (`adk web` and a terminal REPL), the tool bridge and the approval tool |

The agent makes every MCP call, in both modes. Calls to the Google-managed servers use its Google service account through Workload Identity Federation for GKE, and calls to fleet-ops and Toolbox go through the internal Gateway. The agent's MCP client negotiates the protocol revision with each server. Both modes read the same 30 tools: 15 from GKE, 5 from Monitoring, 2 each from Logging and Trace, and 3 each from fleet-ops and Toolbox. GKE's four server-side diagnosis tools stay out of that set so both modes start from the same building blocks; set `GKE_DIAGNOSIS_TOOLS=1` in `.env` before `make deploy-agent` to add them.

**Code mode.** The model sees an index of the read tools, one line per tool, asks `get_tool_stubs` for typed stubs of the tools it needs, and sends a program to `run_program`. The program runs in the session's sandbox, which holds no credentials and can reach only the tool bridge in the agent pod. Each run gets its own run token. The bridge accepts a call only with that token, only for a tool on the read allowlist, and only within the run's call budget (200 calls) and deadline. It then makes the MCP call with the agent's identity and returns the decoded result. The token stops working when the program ends. The model gets back what the program printed (up to 8 KB), its exit code, the end of its error output and call counts.

**Changes.** `create_change_plan` asks fleet-ops for a plan. fleet-ops checks the patch with a server-side dry run and returns the plan as a signed handle that carries the patch and expires after 15 minutes. The agent keeps the handle in the session and gives the model a short `plan_ref`. `apply_change_plan` runs the MRTR round trip with the MCP Python SDK: fleet-ops answers `input_required` with the approval question and a signed `requestState`, and the approval tool asks the human through ADK's tool confirmation (in `adk web` or the REPL), then sends the answer back with the state. Any fleet-ops write replica can finish the round trip, because the state is signed and nothing is stored on the server. The Gateway sends these two tools to the write backend on exact `Mcp-Name` header matches, and the write backend accepts only the agent's projected service account token (and the proof Jobs' token), which it checks with TokenReview. The write tools aren't on the bridge's allowlist, so a program in the sandbox can't call them. In the benchmark, a policy answers instead of a human: it approves in T5 and declines in every other task.

## Before you start

- A Google Cloud project with billing and a budget with alerts. `infra/00-project.reference.sh` prints these steps as gcloud commands.
- A gcloud configuration for the project, with your account and the project set, and credentials for that account (`gcloud auth login`). Its name goes in `.env` as `GCLOUD_CONFIG` (default `mcp-v2`). The scripts pin `CLOUDSDK_ACTIVE_CONFIG_NAME` to it and leave your default configuration alone.
- GPU quota for one NVIDIA L4: `NVIDIA_L4_GPUS` in your region and the global `GPUS_ALL_REGIONS`, plus CPU quota in your region. `make preflight` checks them once the Compute Engine API is on.
- Access to Gemini models on Gemini Enterprise Agent Platform: `MODEL` (default `gemini-3.8-flash`), and `FRONTIER_MODEL` for the frontier pass of the benchmark.
- Local tools: bash 4 or later (on macOS, `brew install bash`), the gcloud CLI with `gke-gcloud-auth-plugin`, kubectl, Docker with Buildx, Go 1.26 or later, Python 3.13 and kubeconform. `make preflight` lists what it finds.
- The sample was tested with GKE 1.37.1-gke.2097000 on the Rapid channel. `CLUSTER_VERSION` in `.env` pins a version; for the versions Agent Sandbox supports, see the [Agent Sandbox docs](https://cloud.google.com/kubernetes-engine/docs/concepts/agent-sandbox).

```bash
cp env.example .env   # set PROJECT_ID; REGION defaults to us-central1, ZONE to us-central1-a, L4_ZONES to ZONE
```

## Run it

Targets marked "Read-only" in `make help` change nothing. The targets that change your project or cluster print their commands and change nothing with `DRY_RUN=1`, so run that first. `make smoke-agent` has no dry run: it claims one sandbox from the warm pool and releases it. `make fault`, `make reset` and `make bench` change the live fleet, and so does any change you approve in `make chat` or `make web`. Most targets keep a redacted log in `out/` (gitignored).

```bash
# Setup
make venv                   # pinned local tools in .venv
make preflight              # read-only: local tools and the gcloud configuration
make infra DRY_RUN=1        # prints every gcloud command, the API enable included
make infra-10-apis          # enables the APIs, so preflight can check quotas and GKE versions
make preflight              # read-only: now also APIs, quotas and GKE versions
make infra                  # APIs, network, cluster and node pools, service accounts, Artifact Registry repository
make images                 # builds and pushes the fleet and agent images

# The fleet
make deploy-inference       # vLLM with Gemma 4 E2B; the first start downloads the model
make smoke-inference
make deploy-apps            # chat-api and loadgen
make smoke-apps

# The MCP servers
make deploy-fleet-ops       # read and write backends, internal Gateway, policies, signing key
make smoke-fleet-ops
make infra-60-cloudsql      # Cloud SQL instance, database and IAM database user
make deploy-toolbox
make seed                   # runbooks and past incidents
make smoke-toolbox

# The agent
make deploy-sandbox         # code-runner template, warm pool, router, network policies
make deploy-agent
make smoke-agent            # each server's read tools, and one program through the bridge
```

The fleet and agent images are tagged with the git tree hashes of `fleet/` and `agent/`. After you change either folder, commit first (uncommitted changes get a `-dirty` tag that stays the same between edits), or set `TAG` or `AGENT_TAG`, then run `make images` and the matching deploy target.

If the model server stays Pending, `make diagnose-gpu` shows why. If a zone has no L4 capacity at the moment, spread the L4 pool over more zones in the region: set `L4_ZONES` (comma-separated) before `make infra`, or set it and run `make infra-35-l4-zones` for an existing pool.

### Try it

```bash
make fault STATE=b          # a bad model server rollout: chat responses get slow
make chat MODE=code         # a terminal REPL in the agent pod; MODE=direct for direct mode
make web                    # adk web on http://localhost:8000; pick sre_code or sre_direct
make reset                  # back to the good revisions
```

Ask, for example, "Chat responses got slow in the last 30 minutes. Find the cause." When the agent calls `apply_change_plan`, `adk web` or the REPL asks you first, and approving applies the change to the live Deployment.

| `STATE` | Fault |
|---|---|
| `a` | Baseline: loadgen at its usual concurrency, no fault |
| `b` | A gemma-serve rollout sets `MAX_NUM_SEQS=2` with a change cause that sounds like routine tuning; latency and the vLLM queue climb |
| `c` | A chat-api rollout sets `CACHE_MAX_ITEMS=0`; its cache grows until the pods are OOMKilled |
| `d120`, `d1200` | A Job writes exactly 120 or 1,200 structured error lines for the log-counting tasks |

Each fault records its ground truth in `bench/state/` (gitignored).

### Proofs

`make stateless-test` runs all five; `PROOF=s1` (or `s1b`, `s2`, `s3`, `s4`) runs one. Output goes to `out/stateless/`.

| Proof | What it checks |
|---|---|
| S1 | One fleet-ops write replica asks for approval, that replica is deleted, and another replica finishes the request. Requests with no token, with a token for another audience, or with a tampered or expired `requestState` are refused. |
| S1b | `search_runbooks` once a second for about two minutes while one of the two Toolbox pods is deleted: every call succeeds, and a call may be retried once after a connection error or a 502, 503 or 504. |
| S2 | `get_pod_status` from 4 to 64 workers over 10 minutes while the HPA scales the fleet-ops read backend. |
| S3 | A program in the sandbox can't write: the bridge refuses `apply_change_plan`, and direct calls to fleet-ops and the GKE MCP endpoint fail. |
| S4 | A program in the sandbox can reach the bridge and nothing else. |

S1 and S1b pin MCP revision 2026-07-28 on purpose, so every request is sessionless and can land on any replica. S1's plan scales chat-api to the replica count it already has, so the fleet doesn't change; S1 and S1b each delete one pod, which its Deployment replaces.

### Benchmark

```bash
make bench-smoke MODEL=gemini-3.8-flash   # one short read-only run per mode
make bench PHASE=main DRY_RUN=1           # prints the schedule and every command
make bench PHASE=pilot                    # 1 trial: 14 runs
make bench PHASE=main                     # 3 trials: 42 runs
make bench PHASE=frontier                 # 1 trial on FRONTIER_MODEL
make bench-report RUN=<run id>            # grades bench/results/<run id> and writes report.md there
```

The orchestrator runs on your machine. It sets up each fault state, checks the live state before every run, and runs each task inside the agent pod. T5 applies a real rollback, so after each T5 run the orchestrator confirms the recovery and injects state B again. A phase takes hours, mostly spent waiting for the model server to restart. `RESUME=<run id>` continues a phase, and `TASKS=T5` or `MODES=direct` narrows one.

### Cost control and teardown

```bash
make gpu-off          # scales the model server to zero; the cluster autoscaler then removes the L4 node
make gpu-on           # scales it back to one
make down DRY_RUN=1   # prints every delete command
make down             # asks you to type yes (CONFIRM=yes skips the question)
```

`make down` deletes the cluster, the Cloud SQL instance, the Artifact Registry repository and the network. The service accounts stay unless you also set `DELETE_SERVICE_ACCOUNTS=1`.

## Costs

The L4 node (`g2-standard-8` with one NVIDIA L4), the Cloud SQL instance (`db-g1-small`) and the cluster (four `e2-standard-4` nodes, the internal load balancer and Cloud NAT) bill while they exist. Gemini calls bill per token, and a benchmark phase makes a lot of them. `make gpu-off` scales the model server to zero between sessions, and `make down` deletes the resources that bill. A budget sends alerts as spending grows; `make gpu-off` and `make down` are what stop it.

## Layout

| Path | What it holds |
|---|---|
| `agent/` | The ADK agent (Python): both modes, the stub generator, the tool bridge, the sandbox client, the approval tool, the benchmark runner, tests |
| `fleet/` | Go module: fleet-ops, chat-api, loadgen, and `mcpload` (smoke checks and proofs S1, S1b and S2) |
| `toolbox/` | `tools.yaml` for MCP Toolbox, and the runbook database seed |
| `k8s/` | Kustomize bases, one folder per namespace |
| `infra/` | gcloud scripts: preflight, setup steps, teardown. `DRY_RUN=1` prints each command instead of running it |
| `bench/` | Tasks, fault scripts, orchestrator, state guard, graders, report, and the proofs script |
| `tools/` | Deploy and smoke scripts, and the local checks behind `make verify` |

## Local checks

```bash
make venv     # pinned tools in .venv
make verify   # nothing here talks to Google Cloud
```

`make verify` runs `bash -n` and shellcheck on the scripts, license header and leak checks, YAML parsing, `go vet` and `go test`, pytest for the agent, the benchmark and the tools (including the MCP Python SDK against a local fleet-ops server), kubeconform on the manifests, and a `DRY_RUN=1` pass of the infra, fault, deploy and benchmark scripts. With gcloud installed, it also checks the gcloud flags in `infra/` against `gcloud help`.

## Versions

| Component | Version |
|---|---|
| ADK (`google-adk`) | 2.14.1 |
| MCP Python SDK (`mcp`) | 2.3.0 |
| MCP Go SDK | v1.8.0 |
| MCP Toolbox for Databases | 1.17.0 |
| Agent Sandbox client (`k8s-agent-sandbox`), runtime and router images | 1.0.7, images pinned by digest |
| vLLM image | `pytorch-vllm-serve:gemma4`, as in [Serve Gemma open models using GPUs on GKE with vLLM](https://cloud.google.com/kubernetes-engine/docs/tutorials/serve-gemma-gpu-vllm) |
| Cloud SQL | PostgreSQL 17 |
| Agent image | `python:3.13.18-slim`, pinned by digest |
| Fleet image | built with Go 1.27.3, runs on `distroless/static-debian12:nonroot` |

This is not an officially supported Google product.
