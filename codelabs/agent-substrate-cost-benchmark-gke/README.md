# Scale, Benchmark, and Right-Size Agent Substrate on GKE (Episode 3)

Companion starter repository for **Episode 3** of the Agent Substrate on GKE codelab series (`agent-substrate-cost-benchmark-gke`), paired with **Antigravity CLI (`agy`)** and [**`agent-substrate-kit`** (`ate-kit` `v0.3.0`)](https://github.com/edwardc-gcp/agent-substrate-kit).

## What Is in This Starter Repository

The working directories (`agent/`, `gateway/`, `manifests/`) intentionally start with the un-tuned Episode 2 pilot configuration (`1 slot/Worker`, `IDLE_AFTER_SECONDS=30`, `SUSPEND_MODE=sync`) so you can benchmark the real `HTTP 503` storm and high P95 latency before having `agy` right-size and harden the system:

- `agent/` — Eviction-safe `triage-bot v2` (FastAPI + Python ADK + `SubstrateServer.handle_exit` + lazy Golden-Snapshot-safe `boot_id` + deterministic `POST /triage` benchmark endpoint).
- `gateway/` — Production-style in-cluster SPIFFE mTLS `triage-gateway` forwarding `/actors/<actor>/<path>` to `https://atenet-router.ate-system.svc:443` via the `ate-target-actor` header, managing idle suspends (`sync` vs `async`), bridging `eviction_pending=true` to `--mode=sync`, and exporting bounded-label Prometheus `/metrics`.
- `manifests/` — Un-tuned pilot baseline (`workerpool-pilot.yaml.tmpl`, `actor-template-pilot.yaml.tmpl`, `gateway.yaml.tmpl`, Zero-Secrets Gemini refresher & policy).
- `reference/` — Optional reference manifests (`actor-template-dense.yaml.tmpl`, `workerpool-dense.yaml.tmpl`, `computeclass-gvisor.yaml`, `standby-capacity-buffer.yaml`, `gmp-cluster-rules.yaml`) for post-step comparison.
- `scripts/` — Idempotent `bootstrap.sh`, `deploy-baseline.sh`, and ordered `cleanup.sh`.
- `tests/` — Offline unit tests (`python3 -m unittest discover -s tests -v`).

## Running Offline Tests

```bash
python3 -m unittest discover -s tests -v
bash -n scripts/*.sh
```

## License

Apache License 2.0.
