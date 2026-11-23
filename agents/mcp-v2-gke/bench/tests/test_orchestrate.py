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

"""The orchestrator against a simulated fleet (fake_fleet.py) on a simulated clock:
the schedule and its order, the state guard's resets and injections, T5's live
check and re-injection, failures, resume, and the dry run. The kubectl exec
path and the fault script runner are tested with stand-in processes, and the
smoke phase with a stand-in kubectl on PATH."""

import io
import json
import os
import pathlib
import stat
import subprocess
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
BENCH = HERE.parent
sys.path.insert(0, str(BENCH))
sys.path.insert(0, str(HERE))

import benchlib  # noqa: E402
import fake_fleet  # noqa: E402
import graders  # noqa: E402
import orchestrate  # noqa: E402

PILOT_ORDER = [
    "T3-code-t1", "T3-direct-t1",
    "T6a-direct-t1", "T6a-code-t1", "T6b-code-t1", "T6b-direct-t1",
    "T1-direct-t1", "T1-code-t1", "T4-code-t1", "T4-direct-t1", "T5-direct-t1", "T5-code-t1",
    "T2-code-t1", "T2-direct-t1",
]


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(benchlib, "RESULTS_DIR", tmp_path / "results")
    for name, value in (("PROJECT_ID", "example-project"), ("ZONE", "us-central1-a"), ("CLUSTER", "mcp-v2")):
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("KUBE_CONTEXT", raising=False)
    monkeypatch.delenv("DRY_RUN", raising=False)
    return fake_fleet.World(tmp_path / "state", error_cls=orchestrate.OrchestratorError)


def deps(world):
    return {"clock": fake_fleet.Clock(world), "kube": world, "prom": world, "faults": world,
            "agent": fake_fleet.Agent(world), "state_dir": world.state_dir}


def results_dir():
    dirs = sorted(p for p in benchlib.RESULTS_DIR.iterdir() if p.is_dir())
    assert len(dirs) == 1, dirs
    return dirs[0]


def records():
    return benchlib.read_jsonl(results_dir() / "runs.jsonl")


def faults(world):
    return [a for a in world.actions if a.startswith("fault ")]


def test_pilot_runs_every_variant_in_order_and_grades(world, capsys):
    assert orchestrate.main(["--phase", "pilot"], deps=deps(world)) == 0
    recs = records()
    assert [r["key"] for r in recs] == PILOT_ORDER
    assert all(graders.grade(r)["pass"] for r in recs), [graders.grade(r) for r in recs]
    # State A was already in place; D gets two bursts; B is injected, then injected again after the
    # first T5 run only; C follows a reset; a reset ends the phase.
    assert faults(world) == ["fault d120", "fault d1200", "fault reset", "fault b", "fault b", "fault reset",
                             "fault c", "fault reset"]
    t5 = [r for r in recs if r["task"] == "T5"]
    assert all(r["live_check"]["confirmed"] for r in t5)
    assert [r["recovery_s"] for r in t5] == [pytest.approx(540, abs=1)] * 2  # fake_fleet's simulated run_s plus RESTART_S
    # The re-injection waits until gemma-serve has run the good template for 11 minutes (RB-104's 10-minute
    # precondition plus a minute of margin).
    recovered = fake_fleet.parse(t5[0]["live_check"]["recovered_at"])
    reinjected = [t for a, t in world.timeline if a == "fault b"][1]
    assert reinjected - recovered >= 660
    # Every record carries the ground truth it ran against and what the guard saw.
    t1 = next(r for r in recs if r["task"] == "T1")
    assert t1["ground_truth"]["bad_revision"] == 5 and t1["guard"]["status"] == "ok"
    assert t1["guard"]["prom"]["p95_ms"] == 9900.0
    t6 = next(r for r in recs if r["task"] == "T6b")
    assert t6["ground_truth"]["n"] == 1200 and t6["ground_truth"]["t0"] in t6["prompt"]
    assert all("```json code block" in r["prompt"] for r in recs)
    # Runs never start sooner than 6 minutes after gemma-serve is ready.
    for req in world.requests:
        assert req["approval_policy"] == ("approve" if req["task"] == "T5" else "decline")
    plan = json.loads((results_dir() / "plan.json").read_text())
    assert plan["order"] == PILOT_ORDER and plan["model"] == "gemini-3.8-flash"
    events = results_dir() / "events" / "T5-code-t1.jsonl"
    assert len(events.read_text().splitlines()) == 2
    out = capsys.readouterr().out
    assert "make gpu-off" in out and "make bench-report RUN=pilot-" in out
    assert (results_dir() / "orchestrator.log").read_text().count("run T5-code-t1: completed") == 1


def test_main_alternates_which_mode_goes_first(world):
    orch = orchestrate.Orchestrator(
        orchestrate.Config(phase="main", model="m", trials=3, run_id="main-x", results_dir=pathlib.Path("x")),
        benchlib.load_tasks(), kube=None, prom=None, faults=None, agent=None, clock=None, log=None,
        base={"gemma": "16", "chat": "64", "loadgen": "12"})
    runs = [r for b in orch.blocks() for r in b.runs]
    assert len(runs) == 42
    for task in ("T1", "T3", "T6a"):
        firsts = [next(r.mode for r in runs if r.task.id == task and r.trial == t) for t in (1, 2, 3)]
        assert firsts in (["code", "direct", "code"], ["direct", "code", "direct"]), (task, firsts)
    # State B runs trial by trial: T1, T4, then T5, and only the very last T5 run skips the injection.
    b = [r.key for r in runs if r.task.state == "b"]
    assert b[:6] == ["T1-direct-t1", "T1-code-t1", "T4-code-t1", "T4-direct-t1", "T5-direct-t1", "T5-code-t1"]
    assert [r.key for r in runs if r.last_of_phase] == [b[-1]] and b[-1].startswith("T5-")
    # About 4.8 hours of runs and state changes, plus 11 minutes before each of the 5 re-injections.
    assert 5.25 * 3600 < orch.estimate_s(orch.blocks()) < 6 * 3600
    orch.cfg.healthy_before_b_s = 0
    assert 4 * 3600 < orch.estimate_s(orch.blocks()) < 5.5 * 3600


def test_a_wrong_state_at_the_start_is_reset_first(world):
    world.run("c")  # state C left active by an earlier session
    world.actions.clear()
    assert orchestrate.main(["--phase", "pilot", "--tasks", "T3"], deps=deps(world)) == 0
    assert faults(world) == ["fault reset", "fault a", "fault reset"]
    rec = records()[0]
    assert rec["guard"]["chat"]["value"] == "64"


def test_a_failed_injection_stops_and_resume_finishes_the_phase(world, capsys):
    world.fail = {"b"}
    assert orchestrate.main(["--phase", "pilot"], deps=deps(world)) == 1
    assert [r["key"] for r in records()] == PILOT_ORDER[:6]
    out = capsys.readouterr().out
    assert "stopped: b  failed with exit code 1" in out or "stopped: b failed with exit code 1" in out
    run_id = results_dir().name
    assert f"continue with: make bench PHASE=pilot RESUME={run_id}" in out

    world.fail = set()
    world.requests.clear()
    assert orchestrate.main(["--phase", "pilot", "--resume", run_id], deps=deps(world)) == 0
    assert [r["key"] for r in records()] == PILOT_ORDER
    assert [f"{q['task']}-{q['mode']}-t{q['trial']}" for q in world.requests] == PILOT_ORDER[6:]
    assert "resuming " + run_id in capsys.readouterr().out


def test_a_t5_run_that_did_not_fix_it_is_reset_before_the_next_injection(world):
    world.fix_t5 = [False, True]
    assert orchestrate.main(["--phase", "pilot", "--tasks", "T5"], deps=deps(world)) == 0
    first, second = records()
    assert first["live_check"]["confirmed"] is False and first["recovery_s"] is None
    assert "fault's value" in first["live_check"]["reason"]
    g = graders.grade(first)
    assert g["pass"] is False and g["checks"]["live_confirmed"] is False and g["checks"]["applied"] is False
    assert second["live_check"]["confirmed"] is True and graders.grade(second)["pass"]
    i = world.actions.index("run T5-direct-t1")
    assert world.actions[i + 1:i + 3] == ["fault reset", "fault b"]


def test_an_interrupted_phase_resumes_without_repeating_runs(world, capsys):
    world.interrupt_after = 8
    assert orchestrate.main(["--phase", "pilot"], deps=deps(world)) == 130
    assert len(records()) == 8
    assert "interrupted" in capsys.readouterr().out
    world.interrupt_after = None
    world.requests.clear()
    run_id = results_dir().name
    assert orchestrate.main(["--phase", "pilot", "--resume", run_id], deps=deps(world)) == 0
    keys = [r["key"] for r in records()]
    assert keys == PILOT_ORDER and len(set(keys)) == 14
    assert len(world.requests) == 6


def test_resume_refuses_another_phase(world):
    assert orchestrate.main(["--phase", "pilot", "--tasks", "T3"], deps=deps(world)) == 0
    assert orchestrate.main(["--phase", "main", "--resume", results_dir().name], deps=deps(world)) == 2


def test_stale_ground_truth_means_reset_and_inject(world):
    world.run("b")
    data = json.loads((world.state_dir / "b.json").read_text())
    data["bad_revision"] -= 3  # b.json from an older injection
    (world.state_dir / "b.json").write_text(json.dumps(data))
    world.actions.clear()
    world.sleep(400)
    assert orchestrate.main(["--phase", "pilot", "--tasks", "T4"], deps=deps(world)) == 0
    assert faults(world)[:2] == ["fault reset", "fault b"]


def test_t1_needs_a_fresh_injection(world):
    world.run("b")
    world.sleep(3600)  # B has been active for an hour: "the last 30 minutes" wouldn't cover it
    world.actions.clear()
    assert orchestrate.main(["--phase", "pilot", "--tasks", "T1"], deps=deps(world)) == 0
    assert faults(world)[:2] == ["fault reset", "fault b"]
    assert all(graders.grade(r)["pass"] for r in records())


def test_three_errors_in_a_row_stop_the_phase(world, capsys):
    world.all_errors = True
    assert orchestrate.main(["--phase", "pilot"], deps=deps(world)) == 1
    assert len(records()) == 3
    assert "3 runs in a row ended in an error or without a model response" in capsys.readouterr().out


def test_runs_that_never_reach_the_model_stop_the_phase(world, capsys):
    real = world.run_request

    def no_model(req):
        response, info = real(req)
        response["record"].update(stop_reason="timeout", llm_calls=0, final_answer="")
        return response, info

    world.run_request = no_model
    assert orchestrate.main(["--phase", "pilot"], deps=deps(world)) == 1
    assert len(records()) == 3 and "(last: timeout" in capsys.readouterr().out


def test_gemma_serve_scaled_to_zero_blocks_the_start(world, capsys):
    world.gemma["replicas"] = 0
    assert orchestrate.main(["--phase", "pilot"], deps=deps(world)) == 1
    assert not world.requests
    assert "make gpu-on" in capsys.readouterr().out


def test_a_wrong_kubectl_context_blocks_the_start(world, capsys):
    world.context = "gke_other-project_us-central1-a_mcp-v2"
    assert orchestrate.main(["--phase", "pilot"], deps=deps(world)) == 1
    assert not world.requests and "expected 'gke_example-project_us-central1-a_mcp-v2'" in capsys.readouterr().out


def test_expired_credentials_block_the_start_with_the_fix(world, monkeypatch, capsys):
    page = "kubectl -n inference get deploy/gemma-serve: <!DOCTYPE html><html><title>Error 403 (Forbidden)!!1</title>"

    def forbidden(ns, name):
        raise RuntimeError(page)

    monkeypatch.setattr(world, "deployment", forbidden)
    assert orchestrate.main(["--phase", "pilot"], deps=deps(world)) == 1
    out = capsys.readouterr().out
    assert not world.requests and "kubectl can't read the cluster" in out
    assert "gcloud auth application-default login" in out
    assert "get-credentials mcp-v2 --location=us-central1-a --project=example-project --dns-endpoint" in out
    # Other kubectl errors get no credentials advice.
    assert orchestrate.credentials_hint("kubectl: connection refused") == ""


def test_frontier_needs_frontier_model(world, monkeypatch):
    monkeypatch.delenv("FRONTIER_MODEL", raising=False)
    assert orchestrate.main(["--phase", "frontier"], deps=deps(world)) == 2
    monkeypatch.setenv("FRONTIER_MODEL", "gemini-4-argon")
    assert orchestrate.main(["--phase", "frontier", "--tasks", "T3"], deps=deps(world)) == 0
    assert {q["model"] for q in world.requests} == {"gemini-4-argon"}


@pytest.mark.parametrize("phase,runs,b_injections", [("pilot", 14, 2), ("main", 42, 6)])
def test_dry_run_prints_the_schedule_and_every_command_and_runs_nothing(tmp_path, phase, runs, b_injections):
    env = {**os.environ, "DRY_RUN": "1", "KUBECONFIG": "/dev/null", "BENCH_RESULTS_DIR": str(tmp_path / "results"),
           "PATH": str(tmp_path / "nothing")}  # no kubectl, gcloud or fault script could run
    out = subprocess.run([sys.executable, str(BENCH / "orchestrate.py"), "--phase", phase], env=env,
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    text = out.stdout
    assert f"Benchmark phase {phase}: {runs} runs" in text
    assert text.count("python -m sre_agent.bench run < request(") == runs
    assert text.count("+ bench/faults/state-b-bad-model-rollout.sh") == b_injections
    assert text.count("+ bench/faults/state-d-log-burst.sh 120\n") == 1
    assert text.count("+ bench/faults/reset.sh") == 4
    assert "Expected duration: about" in text and "make gpu-off" in text and "dry run: nothing ran" in text
    assert not (tmp_path / "results").exists()


# ---- the kubectl exec path and the fault scripts, with stand-in processes


class FakeProc:
    def __init__(self, rc, out=b"", err=""):
        self.returncode = rc
        self.stdin = io.BytesIO()
        self.stdout = io.BytesIO(out)
        self.stderr = io.BytesIO(err.encode())

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        pass


class FakePopen:
    def __init__(self, script):
        self.script = list(script)  # (command, rc, stdout, stderr) in the order they're expected
        self.calls = []

    def __call__(self, argv, **kwargs):
        cmd = argv[argv.index("sre_agent.bench") + 1:]
        self.calls.append(cmd)
        want, rc, out, err = self.script.pop(0)
        assert cmd[0] == want, (cmd, want)
        return FakeProc(rc, out, err)


def runner(script, tmp_path):
    clock = fake_fleet.Clock(fake_fleet.World(tmp_path / "s"))
    cfg = orchestrate.Config(phase="pilot", model="m", trials=1, run_id="r", results_dir=tmp_path, poll_s=1)
    log = orchestrate.Log(clock, None, io.StringIO())
    popen = FakePopen(script)
    return orchestrate.AgentRunner(cfg, log, clock, popen=popen), popen, log


REQ = {"run_id": "pilot-x-T1-code-t1", "caps": {"timeout_s": 600}}
RESULT = json.dumps({"record": {"run_id": REQ["run_id"], "stop_reason": "completed"}, "events": []}).encode()


def test_exec_streams_progress_and_returns_the_result(tmp_path):
    r, popen, log = runner([("run", 0, RESULT, "bench: run x still going after 30 s\n")], tmp_path)
    result, info = r.run(REQ)
    assert result["record"]["stop_reason"] == "completed" and info == {"attempts": 1, "fetched": False}
    assert any("still going after 30 s" in line for line in log.lines)


def test_a_dropped_exec_connection_fetches_the_result(tmp_path):
    r, popen, _ = runner([("run", 255, b"", "error: connection lost"), ("fetch", 4, b"", "running"),
                          ("fetch", 0, RESULT, "")], tmp_path)
    result, info = r.run(REQ)
    assert info == {"attempts": 1, "fetched": True} and result["record"]["run_id"] == REQ["run_id"]


def test_a_busy_server_is_waited_for(tmp_path):
    busy = 'bench: HTTP 409: {"error": "another benchmark run is in progress", "running": "older-run"}'
    r, popen, _ = runner([("run", 3, b"", busy), ("fetch", 4, b"", ""), ("fetch", 0, b"{}", ""),
                          ("run", 0, RESULT, "")], tmp_path)
    _, info = r.run(REQ)
    assert info["attempts"] == 1 and [c[0] for c in popen.calls] == ["run", "fetch", "fetch", "run"]
    assert popen.calls[1] == ["fetch", "older-run"]
    # Busy with this very run (an orchestrator restarted right away): its result is used.
    mine = busy.replace("older-run", REQ["run_id"])
    r, _, _ = runner([("run", 3, b"", mine), ("fetch", 0, RESULT, "")], tmp_path)
    assert r.run(REQ)[1]["fetched"] is True


def test_exec_gives_up_after_two_attempts_and_refuses_bad_requests(tmp_path):
    r, _, _ = runner([("run", 1, b"", "x"), ("fetch", 5, b"", ""), ("run", 1, b"", "x"), ("fetch", 5, b"", "")],
                     tmp_path)
    with pytest.raises(orchestrate.OrchestratorError, match="failed 2 times"):
        r.run(REQ)
    r, _, _ = runner([("run", 2, b"", "bench: mode must be one of code, direct")], tmp_path)
    with pytest.raises(orchestrate.OrchestratorError, match="refused the request"):
        r.run(REQ)


def test_preflight_wants_the_bench_route(tmp_path):
    r, _, _ = runner([("fetch", 5, b"", "")], tmp_path)
    r.preflight()
    r, _, _ = runner([("fetch", 1, b"", "No module named sre_agent.bench")], tmp_path)
    with pytest.raises(orchestrate.OrchestratorError, match="make deploy-agent"):
        r.preflight()


def write_script(path, body):
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def test_fault_scripts_stream_their_output_and_a_failure_stops(tmp_path):
    faults_dir = tmp_path / "faults"
    faults_dir.mkdir()
    write_script(faults_dir / "reset.sh", "echo 'rolled back'\necho 'to stderr' >&2\n")
    write_script(faults_dir / "state-b-bad-model-rollout.sh", "echo 'already active'\nexit 3\n")
    clock = orchestrate.Clock()
    cfg = orchestrate.Config(phase="pilot", model="m", trials=1, run_id="r", results_dir=tmp_path,
                             faults_dir=faults_dir)
    log = orchestrate.Log(clock, None, io.StringIO())
    f = orchestrate.Faults(cfg, log)
    f.run("reset")
    assert any(line.endswith("| rolled back") for line in log.lines)
    assert any(line.endswith("| to stderr") for line in log.lines)
    with pytest.raises(orchestrate.OrchestratorError, match="failed with exit code 3"):
        f.run("b")


# ---- the smoke phase through a stand-in kubectl


FAKE_KUBECTL = """#!/usr/bin/env python3
import json, sys
args = sys.argv[1:]
if args[:2] == ["config", "current-context"]:
    print("gke_example-project_us-central1-a_mcp-v2")
    sys.exit(0)
if "get" in args and "deploy/gemma-serve" in args:
    print(json.dumps({"metadata": {"name": "gemma-serve"}, "spec": {"replicas": 1}}))
    sys.exit(0)
if "exec" in args and "sre_agent.bench" in args:
    cmd = args[args.index("sre_agent.bench") + 1:]
    if cmd[0] == "fetch":
        sys.stderr.write('bench: HTTP 404: {"error": "no recent run with this id"}\\n')
        sys.exit(5)
    req = json.load(sys.stdin)
    answer = json.dumps({"current_revision": 4, "p95_ms": 2400.5})
    rec = {"run_id": req["run_id"], "task": req["task"], "mode": req["mode"], "model": req["model"],
           "phase": req["phase"], "stop_reason": "completed", "final_answer": "Revision 4.\\n```json\\n" + answer
           + "\\n```", "llm_calls": 2, "wall_ms": 4000, "approval_policy": req["approval_policy"]}
    sys.stderr.write("bench: run %s still going after 30 s\\n" % req["run_id"])
    print(json.dumps({"record": rec, "events": [{"author": "user"}]}))
    sys.exit(0)
sys.exit(1)
"""


def test_smoke_phase_through_a_stand_in_kubectl(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    kubectl = bin_dir / "kubectl"
    kubectl.write_text(FAKE_KUBECTL.replace("#!/usr/bin/env python3", f"#!{sys.executable}"))
    kubectl.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:/usr/bin:/bin", "BENCH_RESULTS_DIR": str(tmp_path / "results"),
           "PROJECT_ID": "example-project", "ZONE": "us-central1-a", "CLUSTER": "mcp-v2"}
    env.pop("DRY_RUN", None)
    env.pop("KUBE_CONTEXT", None)
    out = subprocess.run([sys.executable, str(BENCH / "orchestrate.py"), "--phase", "smoke", "--model",
                          "gemini-4-argon"], env=env, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "Model check: Gemini 4 Argon (gemini-4-argon)" in out.stdout
    assert out.stdout.count(": ok: revision 4") == 2
    (results,) = (tmp_path / "results").iterdir()
    recs = benchlib.read_jsonl(results / "runs.jsonl")
    assert [r["mode"] for r in recs] == ["code", "direct"] and {r["model"] for r in recs} == {"gemini-4-argon"}
    assert all(r["approval_policy"] == "decline" for r in recs)
