# Upgrade, Recover, and Harden Stateful AI Agents on Agent Substrate on GKE

Companion sample repository for the Google Cloud Codelab **Upgrade, recover, and harden stateful AI agents on Agent Substrate on GKE** (`agent-substrate-upgrade-recovery-gke`).

This repository is a **pure `v1` starter workspace** built to be driven directly by **Antigravity CLI (`agy`)** equipped with [**`agent-substrate-kit` (`ate-kit`)**](https://github.com/edwardc-gcp/agent-substrate-kit).

## What's Inside

- `agent/` — Starting **`v1`** Python ADK **Code Triage Assistant (`triage-bot`)**
  - `Dockerfile` (`v1`): starts `uvicorn` directly, intentionally missing the Agent Substrate `SIGTERM` non-exit eviction contract. During the lab, `agy` refactors this into `v2` so PID 1 survives Worker eviction and reports `eviction_pending: true` on `GET /state`.
  - `seed_repo/billing.py`: tiny buggy module copied into durable `/workspace/repo` on first boot so each Actor can run checks and save `fix.patch`.
- `manifests/` — Starting `v1` manifests (`WorkerPool`, `ActorTemplate v1`, `EgressPolicy`, `token-refresher`, `namespace-policy`) plus `broken-manifest-sample.yaml` for testing static validation.
- `scripts/` — Idempotent dual-track `bootstrap.sh`, `deploy-v1.sh`, `inject-incident.sh` (compound `CRASHED` + broken `EgressPolicy` drill), and fallback `cleanup.sh`.
- `reference/` — Optional reference solutions (`server.py`, `Dockerfile.v2`, `actor-template-v2.yaml.tmpl`, `idle_gateway.py`) kept out of the starter directories so `agy` generates and operates the Day 2 upgrades itself.
- `tests/test_offline.py` — Offline unit tests verifying the `v1` starter, `reference/` `v2` `handle_exit` contract, `reference/idle_gateway.py`, and shell script syntax.

## Quick Verification (Offline)

```bash
python3 -B -W error -m unittest discover -s tests -v
```
