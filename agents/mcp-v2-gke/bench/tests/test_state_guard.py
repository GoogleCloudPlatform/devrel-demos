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

"""bench/state_guard.py: the verdict for every state on built observations, the
baseline from the manifests, and the kubectl reads through a stand-in kubectl."""

import json
import os
import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import fake_fleet  # noqa: E402
import state_guard as sg  # noqa: E402

NOW = 1_800_000_000.0
BASE = {"gemma": "16", "chat": "64", "loadgen": "12"}


def iso(ts):
    return fake_fleet.iso(ts)


def obs(**over):
    """Observations of a healthy baseline fleet, settled long ago; keyword arguments replace parts."""
    o = {
        "errors": [],
        "gemma": {"value": "16", "revision": 4, "desired": 1, "ready": 1, "rollout_complete": True},
        "gemma_ready_since": NOW - 3600,
        "chat": {"value": "64", "revision": 2, "desired": 2, "ready": 2, "rollout_complete": True},
        "chat_oom": {"oom_restarts": 0, "last_oom_at": None},
        "loadgen": {"value": "12", "revision": 1, "desired": 1, "ready": 1, "rollout_complete": True},
        "files": {},
        "prom": {"p95_ms": 2400.0, "queue": 0.0, "rps_502": 0.0, "rps_200": 4.6},
    }
    for k, v in over.items():
        o[k] = {**o[k], **v} if isinstance(o.get(k), dict) and isinstance(v, dict) and k != "files" else v
    return o


B_FILE = {"service": "gemma-serve", "bad_revision": 5, "good_revision": 4, "recorded_at": iso(NOW - 600),
          "changes": [{"field": "MAX_NUM_SEQS", "from": "16", "to": "2"}]}
C_FILE = {"service": "chat-api", "bad_revision": 3, "good_revision": 2, "recorded_at": iso(NOW - 300),
          "changes": [{"field": "CACHE_MAX_ITEMS", "from": "64", "to": "0"}]}


def b_obs(**over):
    base = obs(gemma={"value": "2", "revision": 5}, files={"b": B_FILE},
               prom={"p95_ms": 9900.0, "queue": 10.0, "rps_502": 0.0})
    for k, v in over.items():
        base[k] = {**base[k], **v} if isinstance(base.get(k), dict) and isinstance(v, dict) and k != "files" else v
    return base


def verdict(state, o, **kw):
    return sg.evaluate(state, o, BASE, now=NOW, **kw)


def test_baseline_comes_from_the_manifests():
    assert sg.baseline() == BASE


def test_state_a():
    assert verdict("a", obs()).ok
    v = verdict("a", obs(chat={"value": "0"}))
    assert v.status == sg.WRONG and "CACHE_MAX_ITEMS=0" in v.reasons[0]
    assert verdict("a", obs(prom={"p95_ms": 9000.0})).status == sg.WAITING
    assert verdict("a", obs(prom={"rps_502": 3.0})).status == sg.WAITING


def test_settling_after_a_rollout():
    v = verdict("a", obs(gemma_ready_since=NOW - 100))
    assert v.status == sg.WAITING and "ready for 100 s" in v.reasons[0]
    assert verdict("a", obs(gemma_ready_since=NOW - 361)).ok
    v = verdict("a", obs(gemma={"rollout_complete": False, "ready": 0}, gemma_ready_since=None))
    assert v.status == sg.WAITING and "rollout in progress" in v.reasons[0]


def test_scaled_to_zero_is_blocked_and_errors_are_unknown():
    v = verdict("b", obs(gemma={"desired": 0, "ready": 0}))
    assert v.status == sg.BLOCKED and "make gpu-on" in v.reasons[0]
    assert verdict("a", obs(errors=["kubectl: timeout"])).status == sg.UNKNOWN


def test_state_b():
    assert verdict("b", b_obs()).ok
    # The symptom isn't visible yet.
    assert verdict("b", b_obs(prom={"p95_ms": 3000.0})).status == sg.WAITING
    assert verdict("b", b_obs(prom={"queue": 0.0})).status == sg.WAITING
    # The fault isn't there, or the ground truth is from another injection.
    v = verdict("b", obs(files={"b": B_FILE}))
    assert v.status == sg.WRONG and "not the fault's 2" in v.reasons[0]
    v = verdict("b", b_obs(gemma={"revision": 7}))
    assert v.status == sg.WRONG and "names bad revision 5" in v.reasons[0]
    assert verdict("b", b_obs(files={})).status == sg.WRONG
    # Another fault on top, and a wrong state wins over waiting.
    v = verdict("b", b_obs(loadgen={"value": "48"}, prom={"queue": 0.0}))
    assert v.status == sg.WRONG and any("CONCURRENCY=48" in r for r in v.reasons)
    # T1 needs a fresh injection.
    assert verdict("b", b_obs(), max_age_s=1500).ok
    v = verdict("b", b_obs(files={"b": {**B_FILE, "recorded_at": iso(NOW - 4000)}}), max_age_s=1500)
    assert v.status == sg.WRONG and "injected 4000 s ago" in v.reasons[0]


def test_state_c():
    good = obs(chat={"value": "0", "revision": 3}, files={"c": C_FILE},
               chat_oom={"oom_restarts": 3, "last_oom_at": NOW - 20})
    assert verdict("c", good).ok
    few = obs(chat={"value": "0", "revision": 3}, files={"c": C_FILE},
              chat_oom={"oom_restarts": 1, "last_oom_at": NOW - 20})
    assert verdict("c", few).status == sg.WAITING
    old = obs(chat={"value": "0", "revision": 3}, files={"c": C_FILE},
              chat_oom={"oom_restarts": 5, "last_oom_at": NOW - 3600})
    assert verdict("c", old).status == sg.WAITING  # restarts from before this injection don't count
    v = verdict("c", obs(chat={"value": "0", "revision": 3}, gemma={"value": "2"}, files={"c": C_FILE},
                         chat_oom={"oom_restarts": 3, "last_oom_at": NOW - 20}))
    assert v.status == sg.WRONG and "MAX_NUM_SEQS=2" in v.reasons[0]


def test_state_d():
    d = {"n": 120, "t0": iso(NOW - 400), "t1": iso(NOW - 300), "recorded_at": iso(NOW - 290)}
    assert verdict("d120", obs(files={"d120": d}), phase_started=NOW - 1000).ok
    v = verdict("d120", obs(files={"d120": d}), phase_started=NOW - 100)
    assert v.status == sg.WRONG and "before this benchmark phase" in v.reasons[0]
    fresh = {**d, "t1": iso(NOW - 30)}
    assert verdict("d120", obs(files={"d120": fresh}), phase_started=NOW - 1000).status == sg.WAITING
    assert verdict("d1200", obs(files={"d120": d})).status == sg.WRONG


def test_summaries_from_kubectl_json():
    dep = {"metadata": {"generation": 9, "annotations": {sg.REVISION: "9"}},
           "spec": {"replicas": 1, "template": {"spec": {"containers": [
               {"name": "inference-server", "env": [{"name": "MAX_NUM_SEQS", "value": "2"}]}]}}},
           "status": {"observedGeneration": 9, "replicas": 1, "updatedReplicas": 1, "readyReplicas": 1,
                      "availableReplicas": 1}}
    assert sg.deployment_summary(dep, "inference-server", "MAX_NUM_SEQS") == {
        "value": "2", "revision": 9, "desired": 1, "ready": 1, "rollout_complete": True}
    dep["status"]["observedGeneration"] = 8
    assert sg.deployment_summary(dep, "inference-server", "MAX_NUM_SEQS")["rollout_complete"] is False
    pods = {"items": [
        {"metadata": {}, "status": {"conditions": [{"type": "Ready", "status": "True",
                                                    "lastTransitionTime": "2026-11-19T01:00:00Z"}]}},
        {"metadata": {"deletionTimestamp": "x"}, "status": {"conditions": [
            {"type": "Ready", "status": "True", "lastTransitionTime": "2026-11-19T02:00:00Z"}]}}]}
    assert sg.ready_since(pods) == sg.parse_time("2026-11-19T01:00:00Z")
    chat = {"items": [{"status": {"containerStatuses": [
        {"restartCount": 3, "lastState": {"terminated": {"reason": "OOMKilled", "finishedAt": "2026-11-19T01:05:00Z"}}},
        {"restartCount": 7, "lastState": {"terminated": {"reason": "Error", "finishedAt": "2026-11-19T01:06:00Z"}}}]}}]}
    assert sg.oom_summary(chat) == {"oom_restarts": 3, "last_oom_at": sg.parse_time("2026-11-19T01:05:00Z")}


STAND_IN_KUBECTL = """#!{python}
import json, sys
args = sys.argv[1:]
if args[:2] == ["config", "current-context"]:
    print("gke_example-project_us-central1-a_mcp-v2"); sys.exit(0)
if "get" in args:
    what = args[args.index("get") + 1]
    if what == "pods":
        print(json.dumps({{"items": []}})); sys.exit(0)
    name = what.split("/", 1)[1]
    env = {{"gemma-serve": ("inference-server", "MAX_NUM_SEQS", "16"), "chat-api": ("chat-api", "CACHE_MAX_ITEMS", "64"),
           "loadgen": ("loadgen", "CONCURRENCY", "12")}}[name]
    print(json.dumps({{"metadata": {{"generation": 1, "annotations": {{"deployment.kubernetes.io/revision": "1"}}}},
                      "spec": {{"replicas": 1, "template": {{"spec": {{"containers": [
                          {{"name": env[0], "env": [{{"name": env[1], "value": env[2]}}]}}]}}}}}},
                      "status": {{"observedGeneration": 1, "replicas": 1, "updatedReplicas": 1, "readyReplicas": 1,
                                 "availableReplicas": 1}}}}))
    sys.exit(0)
sys.stderr.write("error: the server doesn't have a resource type\\n"); sys.exit(1)
"""


def test_kube_reads_through_a_stand_in_kubectl(tmp_path):
    kubectl = tmp_path / "kubectl"
    kubectl.write_text(STAND_IN_KUBECTL.format(python=sys.executable))
    kubectl.chmod(0o755)
    kube = sg.Kube(kubectl=str(kubectl))
    assert kube.current_context() == "gke_example-project_us-central1-a_mcp-v2"
    o = sg.observe(kube, None, tmp_path / "state")
    assert not o["errors"] and o["gemma"]["value"] == "16" and o["loadgen"]["value"] == "12"
    assert o["gemma_ready_since"] is None  # no pods: not settled
    with pytest.raises(RuntimeError, match="doesn't have a resource type"):
        kube._out("bogus")  # pylint: disable=protected-access


def test_observe_reports_failures_instead_of_raising(tmp_path):
    class Broken:
        def deployment(self, ns, name):
            raise RuntimeError("connection refused")

    class BadProm:
        def scalar(self, q):
            raise RuntimeError("HTTP 403")

    o = sg.observe(Broken(), BadProm(), tmp_path)
    assert o["errors"][0].startswith("kubectl: connection refused") and "PromQL p95_ms: HTTP 403" in o["errors"][1]
    assert sg.evaluate("a", o, BASE, now=NOW).status == sg.UNKNOWN
    (tmp_path / "b.json").write_text("{not json")
    assert sg.read_state_files(tmp_path)["b"] == {"error": "b.json is not JSON"}
    assert os.path.exists(tmp_path / "b.json")
    assert json.dumps(sg.QUERIES)
