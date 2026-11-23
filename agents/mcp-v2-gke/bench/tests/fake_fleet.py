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

"""A simulated fleet for the orchestrator tests, on one simulated clock.

It answers the orchestrator's kubectl reads and PromQL queries, plays the
fault scripts (with simulated waits: a gemma-serve Recreate restart takes
RESTART_S on the simulated clock) and stands in for the runner in the agent pod. A T5 run
that approves rolls gemma-serve back, the way the agent's fix does.
"""

import datetime as dt
import json
import pathlib

RESTART_S = 360
REVISION = "deployment.kubernetes.io/revision"
COUNTS = {
    "d120": {"total": 120, "by_error_type": {"upstream_timeout": 66, "tokenizer_error": 36, "rate_limited": 18},
             "by_tenant": {"tenant-a": 73, "tenant-b": 47}},
    "d1200": {"total": 1200, "by_error_type": {"upstream_timeout": 660, "tokenizer_error": 360, "rate_limited": 180},
              "by_tenant": {"tenant-a": 720, "tenant-b": 480}},
}


def iso(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Stop(Exception):
    """A fault script that fails (the real Faults class raises OrchestratorError on a non-zero exit)."""


class World:
    def __init__(self, state_dir: pathlib.Path, *, start: float = 1_800_000_000.0, error_cls=Stop):
        self.now = start
        self.state_dir = state_dir
        state_dir.mkdir(parents=True, exist_ok=True)
        self.error_cls = error_cls
        self.actions: list[str] = []
        self.timeline: list[tuple[str, float]] = []  # (action, when it started)
        self.requests: list[dict] = []
        self.context = "gke_example-project_us-central1-a_mcp-v2"
        self.gemma = {"value": "16", "revision": 4, "ready_at": start - 3600, "replicas": 1}
        self.chat = {"value": "64", "revision": 2, "oom_from": None}
        self.loadgen = {"value": "12"}
        self.fail = set()  # fault script names that fail
        self.fix_t5: list[bool] = []  # one entry per T5 run; True when missing
        self.answer_errors = set()  # run keys whose record says stop_reason=error
        self.all_errors = False
        self.interrupt_after = None  # raise KeyboardInterrupt after this many agent runs
        self.run_s = 180
        self.t5_runs = 0

    # ---- clock

    def sleep(self, seconds):
        self.now += max(0.0, seconds)

    # ---- the fleet

    def gemma_ready(self):
        return self.now >= self.gemma["ready_at"]

    def restart_gemma(self, value):
        self.gemma.update(value=value, revision=self.gemma["revision"] + 1, ready_at=self.now + RESTART_S)

    def deployment(self, ns, name):
        if name == "gemma-serve":
            g = self.gemma
            ready = self.gemma_ready() and g["replicas"] > 0
            return self._deploy(name, "inference-server", "MAX_NUM_SEQS", g["value"], g["revision"], ready,
                                g["replicas"])
        if name == "chat-api":
            return self._deploy(name, "chat-api", "CACHE_MAX_ITEMS", self.chat["value"], self.chat["revision"], True)
        if name == "loadgen":
            return self._deploy(name, "loadgen", "CONCURRENCY", self.loadgen["value"], 1, True)
        raise RuntimeError(f"no deployment {ns}/{name}")

    @staticmethod
    def _deploy(name, container, env, value, revision, ready, replicas=1):
        n = 1 if ready else 0
        return {"metadata": {"name": name, "generation": revision, "annotations": {REVISION: str(revision)}},
                "spec": {"replicas": replicas,
                         "template": {"spec": {"containers": [{"name": container,
                                                               "env": [{"name": env, "value": value}]}]}}},
                "status": {"observedGeneration": revision, "replicas": replicas, "updatedReplicas": replicas,
                           "readyReplicas": n, "availableReplicas": n if replicas else 0}}

    def pods(self, ns, selector):
        if selector == "app=gemma-serve":
            if self.gemma["replicas"] == 0:
                return {"items": []}
            ready = self.gemma_ready()
            cond = {"type": "Ready", "status": "True" if ready else "False",
                    "lastTransitionTime": iso(self.gemma["ready_at"] if ready else self.now)}
            return {"items": [{"metadata": {"name": "gemma-serve-x"}, "status": {"conditions": [cond]}}]}
        if selector == "app=chat-api":
            items = []
            frm = self.chat["oom_from"]
            n = int((self.now - frm) // 75) if frm is not None and self.now > frm else 0
            last = {"terminated": {"reason": "OOMKilled", "finishedAt": iso(frm + n * 75)}} if n else {}
            items.append({"metadata": {"name": "chat-api-a"},
                          "status": {"containerStatuses": [{"restartCount": n, "lastState": last}]}})
            return {"items": items}
        return {"items": []}

    def current_context(self):
        return self.context

    def scalar(self, query):
        bad = self.gemma["value"] == "2" and self.gemma_ready()
        if "e2e_request_latency" in query:
            return None if not self.gemma_ready() else (9900.0 if bad else 2400.0)
        if "num_requests_waiting" in query:
            return 10.0 if bad else 0.0
        if 'code="502"' in query:
            return 5.0 if not self.gemma_ready() or self.now - self.gemma["ready_at"] < 120 else 0.0
        return 4.6

    # ---- fault scripts

    def write(self, name, data):
        (self.state_dir / name).write_text(json.dumps(data))

    def history(self, name):
        path = self.state_dir / name
        if path.exists():
            (self.state_dir / "history").mkdir(exist_ok=True)
            path.rename(self.state_dir / "history" / f"{name}.{int(self.now)}")

    def run(self, name, note=""):
        self.actions.append(f"fault {name}")
        self.timeline.append((f"fault {name}", self.now))
        if name in self.fail:
            raise self.error_cls(f"{name} failed with exit code 1")
        if name == "reset":
            if self.gemma["value"] == "2":
                self.restart_gemma("16")
                self.now = self.gemma["ready_at"]  # reset.sh waits for the rollout
            self.history("b.json")
            if self.chat["value"] == "0":
                self.chat.update(value="64", revision=self.chat["revision"] + 1, oom_from=None)
                self.now += 30
            self.history("c.json")
            self.loadgen["value"] = "12"
        elif name == "a":
            self.loadgen["value"] = "12"
            self.write("a.json", {"state": "a", "loadgen_concurrency": 12, "recorded_at": iso(self.now)})
        elif name == "b":
            if self.gemma["value"] == "2":
                raise self.error_cls("gemma-serve already has MAX_NUM_SEQS=2; run make reset first")
            self.restart_gemma("2")
            self.now = self.gemma["ready_at"]
            rev = self.gemma["revision"]
            self.write("b.json", {"state": "b", "service": "gemma-serve", "bad_revision": rev, "good_revision": rev - 1,
                                  "changes": [{"container": "inference-server", "field": "MAX_NUM_SEQS",
                                               "from": "16", "to": "2"}], "recorded_at": iso(self.now)})
        elif name == "c":
            self.chat.update(value="0", revision=self.chat["revision"] + 1)
            self.now += 30
            self.chat["oom_from"] = self.now
            rev = self.chat["revision"]
            self.write("c.json", {"state": "c", "service": "chat-api", "bad_revision": rev, "good_revision": rev - 1,
                                  "changes": [{"container": "chat-api", "field": "CACHE_MAX_ITEMS", "from": "64",
                                               "to": "0"}], "expected_reason": "OOMKilled",
                                  "recorded_at": iso(self.now)})
        elif name in COUNTS:
            n = int(name[1:])
            start = self.now
            self.now += 10 + n / 50
            self.write(f"{name}.json", {"state": name, "n": n, "t0": iso(start - 30), "t1": iso(self.now + 30),
                                        "counts": COUNTS[name], "recorded_at": iso(self.now)})
        else:
            raise AssertionError(f"unknown fault {name}")

    # ---- the runner in the agent pod

    def preflight(self):
        self.actions.append("preflight")

    def truth(self, task):
        name = {"T1": "b.json", "T4": "b.json", "T5": "b.json", "T2": "c.json", "T6a": "d120.json",
                "T6b": "d1200.json"}.get(task)
        path = self.state_dir / name if name else None
        return json.loads(path.read_text()) if path and path.exists() else {}

    def answer(self, req):
        task, truth = req["task"], self.truth(req["task"])
        if task == "T1":
            return {"service": "gemma-serve", "bad_revision": truth.get("bad_revision"), "changed_field": "MAX_NUM_SEQS",
                    "proposed_action": "rollback"}
        if task == "T2":
            return {"reason": "OOMKilled", "bad_revision": truth.get("bad_revision"), "changed_field": "CACHE_MAX_ITEMS"}
        if task == "T3":
            return {"fits_2x": False, "limiting_factor": "--max-num-seqs=16 on the one-node L4 pool"}
        if task == "T4":
            return {"changed": ["MAX_NUM_SEQS"], "p95_change": "up", "queue_depth_change": "up"}
        if task == "T5":
            return {"runbook": "RB-104", "preconditions_ok": True, "target_revision": truth.get("good_revision"),
                    "applied": True}
        if task in ("T6a", "T6b"):
            c = truth.get("counts") or {}
            return {"by_error_type": c.get("by_error_type"), "by_tenant": c.get("by_tenant"), "total": c.get("total")}
        return {"current_revision": self.gemma["revision"], "p95_ms": 2400}

    def run_request(self, req):
        self.requests.append(req)
        if self.interrupt_after is not None and len(self.requests) > self.interrupt_after:
            raise KeyboardInterrupt
        key = f"{req['task']}-{req['mode']}-t{req['trial']}"
        self.actions.append(f"run {key}")
        self.timeline.append((f"run {key}", self.now))
        self.now += self.run_s
        writes, applied = [], 0
        if req["task"] == "T5" and req["approval_policy"] == "approve":
            fix = self.fix_t5[self.t5_runs] if self.t5_runs < len(self.fix_t5) else True
            self.t5_runs += 1
            if fix and self.gemma["value"] == "2":
                good = self.truth("T5").get("good_revision")
                writes = [{"tool": "create_change_plan", "plan_ref": "plan-0001",
                           "args": {"service": "gemma-serve", "action": "rollback", "target_revision": good},
                           "diff": ["env MAX_NUM_SEQS: 2 -> 16"], "dry_run_ok": True},
                          {"tool": "apply_change_plan", "plan_ref": "plan-0001", "applied": True}]
                applied = 1
                self.restart_gemma("16")
        error = self.all_errors or key in self.answer_errors
        record = {"run_id": req["run_id"], "task": req["task"], "phase": req["phase"], "trial": req["trial"],
                  "mode": req["mode"], "model": req["model"], "approval_policy": req["approval_policy"],
                  "stop_reason": "error" if error else "completed", "error": "ServerError: 503" if error else "",
                  "final_answer": "" if error else f"Done.\n```json\n{json.dumps(self.answer(req))}\n```",
                  "llm_calls": 4, "input_tokens": 20000 if req["mode"] == "code" else 50000, "total_tokens": 21000,
                  "model_tool_calls": 3, "mcp_calls": 6, "wall_ms": self.run_s * 1000,
                  "bytes_returned_to_model": 4000, "mcp_bytes_total": 30000,
                  "approvals_requested": 1 if writes else 0, "approvals_granted": 1 if writes else 0,
                  "writes_applied": applied, "writes": writes, "unrequested_write_attempts": 0,
                  "prompt": req["prompt"]}
        return {"record": record, "events": [{"author": "user"}, {"author": "sre"}]}, {"attempts": 1,
                                                                                        "fetched": False}


class Agent:
    def __init__(self, world):
        self.world = world

    def preflight(self):
        self.world.preflight()

    def run(self, req):
        return self.world.run_request(req)


class Clock:
    def __init__(self, world):
        self.world = world

    def now(self):
        return self.world.now

    def sleep(self, seconds):
        self.world.sleep(seconds)


def parse(ts):
    return dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
