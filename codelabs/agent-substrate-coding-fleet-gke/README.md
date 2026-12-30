# Autonomous MicroVM Coding-Agent Fleet on Agent Substrate on GKE

Companion sample repository for Episode 4 of the Agent Substrate on GKE codelab series:
**Run an autonomous MicroVM coding-agent fleet on Agent Substrate on GKE** (`100% GA v1.1.0`, zero preview gates).

## What This Sample Demonstrates

1. **Hybrid `gVisor` + Cloud Hypervisor KVM `MicroVM` Fleet**:
   - Provisions a nested-virtualization GKE Custom `ComputeClass` (`reference/computeclass-microvm.yaml`) with `enableNestedVirtualization: true` and `minimumCapacity.targetNodeCount: 1` (solving NAP's `ate.dev/kvm` scale-from-zero blind spot).
   - Runs `warm-microvm-coders` (`ateworker-microvm`) alongside `warm-gvisor-fleet` (`ateworker-gvisor`) in the same cluster.
2. **Multi-Container Guest Cgroup OOM Isolation**:
   - `triage-bot-v3-coder` pairs an eviction-safe `agent` container (`320 MiB`) with a memory-capped `test-runner` sidecar (`128 MiB`) sharing `/workspace`.
   - A controlled `POST /oom-test` memory bomb inside `test-runner` triggers a real Linux guest kernel OOM kill (`-9`) inside `test-runner`'s cgroup while `agent` PID 1 stays alive with its `boot_id` unchanged.
3. **Per-Actor OIDC `Actor JWT` + Google Cloud Workload Identity Federation (`tokenExchange`)**:
   - `pr-gate/` cryptographically verifies `ES256`/`RS256` Actor JWTs injected by `atenet-egress` against `https://idp.ate-system.svc/openid/v1/jwks` (checking `iss`, `aud`, `exp`, `nbf`, and `sub.startswith("actor/")`).
   - `POST /upload-gcs` proves per-Actor GCP IAM via RFC 8693 `tokenExchange` against `sts.googleapis.com` — zero CronJobs, zero Kubernetes Secrets, zero credentials inside the sandbox.
4. **Live Coding Fleet & PR-Gate Visualizer (`gateway/`)**:
   - SPIFFE mTLS `fleet-gateway` serves a zero-CDN live visualizer on port `8080` showing runtime badges, kernel releases, OOM isolation, verified `pr-gate` `sub` + color-coded `kid` rotation ledger, and GCS WIF `200`/`403` enforcement.
5. **Zero-Downtime Key Rotation & 4-Phase Control-Plane Upgrades**:
   - Supports rotating `ate-system/actor-id-jwt-pool` keys without restarting any MicroVM Coder and draining `warm-microvm-coders` cleanly via `SubstrateServer.handle_exit` (`eviction_pending: true` → `--mode=sync`).

## Run Offline Unit Tests

```bash
python3 -m unittest discover -s tests -v
```

## License

Apache 2.0 — see `LICENSE` in the repository root.
