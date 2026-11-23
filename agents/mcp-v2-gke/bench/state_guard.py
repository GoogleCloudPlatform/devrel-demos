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

"""The state guard: is the fleet in the state the next benchmark run needs?

Read-only. It looks at the live Deployments and pods (kubectl), the ground
truth files in bench/state, and a few PromQL values from Managed Service for
Prometheus (with your gcloud token, like tools/fleet_health.py), and returns
one of:
  ok       the run can start
  waiting  the state is right but not ready yet: a gemma-serve rollout is
           still going or settling (6 minutes after it is ready, so the
           agent's 5-minute windows don't show the restart), or the symptom
           isn't visible yet (p95 over the SLO and a queue for B, OOMKilled
           restarts for C, Cloud Logging ingestion for D)
  wrong    another state is in place, or the ground truth file doesn't match
           the live Deployment: the orchestrator resets and injects again
  blocked  something the orchestrator must not fix itself (for example
           gemma-serve scaled to zero: run make gpu-on first)
  unknown  an observation failed (kubectl or PromQL)

Baseline values come from the manifests in k8s/, fault values from the
ground truth files.

Usage: python3 bench/state_guard.py a|b|c|d120|d1200
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import math
import os
import pathlib
import subprocess
import sys
import time
from collections.abc import Callable
from typing import Any

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import benchlib  # noqa: E402  pylint: disable=wrong-import-position

GEMMA = ("inference", "gemma-serve", "inference-server", "MAX_NUM_SEQS")
CHAT = ("apps", "chat-api", "chat-api", "CACHE_MAX_ITEMS")
LOADGEN = ("apps", "loadgen", "loadgen", "CONCURRENCY")
MANIFESTS = {"gemma": "k8s/inference/gemma-serve.yaml", "chat": "k8s/apps/chat-api.yaml",
             "loadgen": "k8s/apps/loadgen.yaml"}
REVISION = "deployment.kubernetes.io/revision"

QUERIES = {
    "p95_ms": "histogram_quantile(0.95, sum by (le)(rate(vllm:e2e_request_latency_seconds_bucket[5m]))) * 1000",
    "queue": "sum(vllm:num_requests_waiting)",
    "rps_502": 'sum(rate(loadgen_requests_total{code="502"}[2m]))',
    "rps_200": 'sum(rate(loadgen_requests_total{code="200"}[2m]))',
}

OK, WAITING, WRONG, BLOCKED, UNKNOWN = "ok", "waiting", "wrong", "blocked", "unknown"


@dataclasses.dataclass(frozen=True)
class Thresholds:
    slo_p95_ms: float = 5000.0  # fleet-ops' default p95 objective for gemma-serve
    b_min_queue: float = 2.0  # requests waiting in the vLLM queue in state B
    max_502_rps: float = 0.2  # loadgen 502s per second (2-minute rate) once settled
    c_min_oom: int = 2  # OOMKilled restarts of chat-api since state C was injected
    settle_s: int = 360  # after gemma-serve is ready, so the agent's 5-minute windows don't show the restart
    ingest_s: int = 90  # after a log burst ends, for Cloud Logging ingestion


@dataclasses.dataclass
class Verdict:
    status: str
    reasons: list[str]
    observed: dict[str, Any]

    @property
    def ok(self) -> bool:
        return self.status == OK

    def summary(self) -> str:
        return f"{self.status}: " + ("; ".join(self.reasons) if self.reasons else "all checks pass")


def parse_time(ts: str | None) -> float | None:
    if not ts:
        return None
    return dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()


def baseline(demo_dir: pathlib.Path = benchlib.DEMO_DIR) -> dict[str, str]:
    """The good values of the fault knobs, read from the manifests (gemma-serve 16, chat-api 64, loadgen 12)."""
    import yaml  # pylint: disable=import-outside-toplevel

    out = {}
    for key, (_, name, container, env) in (("gemma", GEMMA), ("chat", CHAT), ("loadgen", LOADGEN)):
        with open(demo_dir / MANIFESTS[key], encoding="utf-8") as f:
            for doc in yaml.safe_load_all(f):
                if not doc or doc.get("kind") != "Deployment" or doc["metadata"]["name"] != name:
                    continue
                for c in doc["spec"]["template"]["spec"]["containers"]:
                    if c["name"] == container:
                        for e in c.get("env") or []:
                            if e["name"] == env:
                                out[key] = str(e["value"])
        if key not in out:
            raise ValueError(f"{MANIFESTS[key]}: no {env} on container {container}")
    return out


def deployment_summary(d: dict[str, Any], container: str, env: str) -> dict[str, Any]:
    spec, status, meta = d.get("spec") or {}, d.get("status") or {}, d.get("metadata") or {}
    value = None
    for c in (spec.get("template") or {}).get("spec", {}).get("containers") or []:
        if c.get("name") == container:
            for e in c.get("env") or []:
                if e.get("name") == env:
                    value = e.get("value")
    desired = spec.get("replicas", 1)
    rev = (meta.get("annotations") or {}).get(REVISION)
    complete = (status.get("observedGeneration", 0) >= meta.get("generation", 0)
                and status.get("updatedReplicas", 0) == desired
                and status.get("availableReplicas", 0) == desired
                and status.get("replicas", 0) == desired)
    return {"value": value, "revision": int(rev) if rev and rev.isdigit() else None, "desired": desired,
            "ready": status.get("readyReplicas", 0), "rollout_complete": complete}


def ready_since(pods: dict[str, Any]) -> float | None:
    """When the newest ready pod became ready (epoch seconds), or None if no pod is ready."""
    best = None
    for p in pods.get("items") or []:
        if (p.get("metadata") or {}).get("deletionTimestamp"):
            continue
        for cond in (p.get("status") or {}).get("conditions") or []:
            if cond.get("type") == "Ready" and cond.get("status") == "True":
                t = parse_time(cond.get("lastTransitionTime"))
                if t is not None and (best is None or t > best):
                    best = t
    return best


def oom_summary(pods: dict[str, Any]) -> dict[str, Any]:
    restarts, last = 0, None
    for p in pods.get("items") or []:
        for cs in (p.get("status") or {}).get("containerStatuses") or []:
            term = (cs.get("lastState") or {}).get("terminated") or {}
            if term.get("reason") == "OOMKilled":
                restarts += cs.get("restartCount", 0)
                t = parse_time(term.get("finishedAt"))
                if t is not None and (last is None or t > last):
                    last = t
    return {"oom_restarts": restarts, "last_oom_at": last}


class Kube:
    """The kubectl reads the guard and the orchestrator need."""

    def __init__(self, kubectl: str = "kubectl", run: Callable[..., Any] = subprocess.run) -> None:
        self.kubectl = kubectl
        self._run = run

    def _out(self, *args: str, timeout: float = 60) -> str:
        proc = self._run([self.kubectl, *args], capture_output=True, text=True, timeout=timeout)
        if proc.returncode != 0:
            raise RuntimeError(f"kubectl {' '.join(args)}: {proc.stderr.strip()[:500]}")
        return proc.stdout

    def current_context(self) -> str:
        return self._out("config", "current-context").strip()

    def deployment(self, ns: str, name: str) -> dict[str, Any]:
        return json.loads(self._out("-n", ns, "get", f"deploy/{name}", "-o", "json", "--request-timeout=30s"))

    def pods(self, ns: str, selector: str) -> dict[str, Any]:
        return json.loads(self._out("-n", ns, "get", "pods", "-l", selector, "-o", "json", "--request-timeout=30s"))


class Prom:
    """Instant PromQL queries through the Cloud Monitoring API with your gcloud token."""

    def __init__(self, project: str, *, token_ttl_s: float = 1500) -> None:
        sys.path.insert(0, str(benchlib.DEMO_DIR / "tools"))
        import fleet_health  # pylint: disable=import-outside-toplevel

        self.project = project
        self._query = fleet_health.query
        self._token_fn = fleet_health.token
        self._ttl = token_ttl_s
        self._token = ""
        self._token_at = 0.0

    def scalar(self, promql: str) -> float | None:
        if not self._token or time.monotonic() - self._token_at > self._ttl:
            self._token, self._token_at = self._token_fn(), time.monotonic()
        result, err = self._query(self.project, self._token, promql)
        if err:
            raise RuntimeError(f"PromQL {promql!r}: {err}")
        if not result:
            return None
        value = float(result[0].get("value", [0, "nan"])[1])
        return None if math.isnan(value) else value


def read_state_files(state_dir: pathlib.Path) -> dict[str, Any]:
    files = {}
    for name, filename in benchlib.STATE_FILES.items():
        path = state_dir / filename
        try:
            files[name] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
        except ValueError:
            files[name] = {"error": f"{filename} is not JSON"}
    return files


def observe(kube: Any, prom: Any, state_dir: pathlib.Path) -> dict[str, Any]:
    """Everything evaluate() looks at. Errors land in obs["errors"]; nothing raises."""
    obs: dict[str, Any] = {"errors": []}
    try:
        obs["gemma"] = deployment_summary(kube.deployment(GEMMA[0], GEMMA[1]), GEMMA[2], GEMMA[3])
        obs["gemma_ready_since"] = ready_since(kube.pods(GEMMA[0], f"app={GEMMA[1]}"))
        obs["chat"] = deployment_summary(kube.deployment(CHAT[0], CHAT[1]), CHAT[2], CHAT[3])
        obs["chat_oom"] = oom_summary(kube.pods(CHAT[0], f"app={CHAT[1]}"))
        obs["loadgen"] = deployment_summary(kube.deployment(LOADGEN[0], LOADGEN[1]), LOADGEN[2], LOADGEN[3])
    except Exception as e:  # pylint: disable=broad-exception-caught
        obs["errors"].append(f"kubectl: {e}")
    obs["files"] = read_state_files(state_dir)
    obs["prom"] = {}
    if prom is not None:
        for name, q in QUERIES.items():
            try:
                obs["prom"][name] = prom.scalar(q)
            except Exception as e:  # pylint: disable=broad-exception-caught
                obs["errors"].append(f"PromQL {name}: {e}")
                break
    return obs


def evaluate(state: str, obs: dict[str, Any], base: dict[str, str], *, now: float,
             th: Thresholds = Thresholds(), phase_started: float | None = None, max_age_s: int = 0) -> Verdict:
    """The verdict for one state; see the module docstring for the statuses."""
    reasons: dict[str, list[str]] = {WRONG: [], BLOCKED: [], WAITING: [], UNKNOWN: []}
    if obs.get("errors"):
        return Verdict(UNKNOWN, list(obs["errors"]), obs)
    files, prom = obs.get("files") or {}, obs.get("prom") or {}
    g, c, lg = obs["gemma"], obs["chat"], obs["loadgen"]

    # gemma-serve must be up and settled for every state.
    if g["desired"] < 1:
        reasons[BLOCKED].append("gemma-serve is scaled to 0 replicas: run make gpu-on and wait for the model to load")
    elif not g["rollout_complete"] or g["ready"] < g["desired"]:
        reasons[WAITING].append("gemma-serve rollout in progress")
    else:
        since = obs.get("gemma_ready_since")
        settled = since is not None and now - since >= th.settle_s
        if not settled:
            age = "not ready" if since is None else f"ready for {int(now - since)} s"
            reasons[WAITING].append(f"gemma-serve {age}; runs start {th.settle_s} s after it is ready")

    def no_other_fault(gemma: bool = True, chat: bool = True) -> None:
        if gemma and g["value"] != base["gemma"]:
            reasons[WRONG].append(f"gemma-serve has MAX_NUM_SEQS={g['value']}, not the baseline {base['gemma']}")
        if chat and c["value"] != base["chat"]:
            reasons[WRONG].append(f"chat-api has CACHE_MAX_ITEMS={c['value']}, not the baseline {base['chat']}")
        if lg["value"] != base["loadgen"]:
            reasons[WRONG].append(f"loadgen has CONCURRENCY={lg['value']}, not the baseline {base['loadgen']}")

    def fault_matches(truth: dict[str, Any] | None, dep: dict[str, Any], name: str, label: str) -> None:
        if not truth or "changes" not in truth:
            reasons[WRONG].append(f"no ground truth bench/state/{name}.json for state {label}")
            return
        bad = str(truth["changes"][0].get("to"))
        if dep["value"] != bad:
            reasons[WRONG].append(f"{truth.get('service')} has {truth['changes'][0].get('field')}={dep['value']}, "
                                  f"not the fault's {bad}")
        elif dep["revision"] != truth.get("bad_revision"):
            reasons[WRONG].append(f"{name}.json names bad revision {truth.get('bad_revision')}, but "
                                  f"{truth.get('service')} is at revision {dep['revision']}")
        recorded = parse_time(truth.get("recorded_at"))
        if max_age_s and recorded is not None and now - recorded > max_age_s:
            reasons[WRONG].append(f"state {label} was injected {int(now - recorded)} s ago; this task needs a "
                                  f"fresh one (at most {max_age_s} s)")

    def no_502s() -> None:
        rate = prom.get("rps_502") or 0.0
        if rate > th.max_502_rps:
            reasons[WAITING].append(f"loadgen still sees {rate:.2f} 502/s (at most {th.max_502_rps})")

    if state == "a":
        no_other_fault()
        p95 = prom.get("p95_ms")
        if p95 is None or p95 >= th.slo_p95_ms:
            reasons[WAITING].append(f"gemma-serve p95 is {p95 if p95 is None else round(p95)} ms; "
                                    f"state A needs it under {th.slo_p95_ms:.0f} ms")
        no_502s()
    elif state == "b":
        fault_matches(files.get("b"), g, "b", "B")
        no_other_fault(gemma=False)
        p95, queue = prom.get("p95_ms"), prom.get("queue")
        if p95 is None or p95 <= th.slo_p95_ms:
            reasons[WAITING].append(f"gemma-serve p95 is {p95 if p95 is None else round(p95)} ms, not over the "
                                    f"{th.slo_p95_ms:.0f} ms SLO yet")
        if queue is None or queue < th.b_min_queue:
            reasons[WAITING].append(f"{queue} requests waiting; state B needs at least {th.b_min_queue:g}")
        no_502s()
    elif state == "c":
        truth = files.get("c")
        fault_matches(truth, c, "c", "C")
        no_other_fault(chat=False)
        oom = obs.get("chat_oom") or {}
        recorded = parse_time((truth or {}).get("recorded_at"))
        recent = oom.get("last_oom_at") is not None and (recorded is None or oom["last_oom_at"] >= recorded - 60)
        if oom.get("oom_restarts", 0) < th.c_min_oom or not recent:
            reasons[WAITING].append(f"chat-api has {oom.get('oom_restarts', 0)} OOMKilled restarts since the "
                                    f"injection; state C needs at least {th.c_min_oom}")
    elif state in ("d120", "d1200"):
        truth = files.get(state)
        n = int(state[1:])
        if not truth or truth.get("n") != n or not truth.get("t1"):
            reasons[WRONG].append(f"no ground truth bench/state/{state}.json for a {n}-line burst")
        else:
            recorded = parse_time(truth.get("recorded_at"))
            if phase_started is not None and (recorded is None or recorded < phase_started):
                reasons[WRONG].append(f"{state}.json is from before this benchmark phase")
            ends = parse_time(truth["t1"])
            if ends is not None and now < ends + th.ingest_s:
                reasons[WAITING].append(f"the burst window ends at {truth['t1']}; waiting {th.ingest_s} s after it "
                                        "for Cloud Logging")
    else:
        reasons[UNKNOWN].append(f"unknown state {state!r}")

    for status in (UNKNOWN, BLOCKED, WRONG, WAITING):
        if reasons[status]:
            # WRONG wins over WAITING: there is no point waiting for the wrong state to settle.
            return Verdict(status, reasons[status] + (reasons[WAITING] if status != WAITING else []), obs)
    return Verdict(OK, [], obs)


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if len(args) != 1 or args[0] not in benchlib.STATE_FILES:
        print("usage: python3 bench/state_guard.py a|b|c|d120|d1200", file=sys.stderr)
        return 2
    project = os.environ.get("PROJECT_ID", "")
    if not project:
        print("PROJECT_ID is not set (copy env.example to .env and fill it in)", file=sys.stderr)
        return 2
    obs = observe(Kube(), Prom(project), benchlib.STATE_DIR)
    verdict = evaluate(args[0], obs, baseline(), now=time.time())
    print(json.dumps({k: v for k, v in obs.items() if k != "files"}, indent=1, default=str))
    print(f"state {args[0]}: {verdict.summary()}")
    return 0 if verdict.ok else 1


if __name__ == "__main__":
    sys.exit(main())
