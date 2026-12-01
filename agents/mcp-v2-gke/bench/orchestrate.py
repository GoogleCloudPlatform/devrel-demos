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

"""The benchmark orchestrator, on the operator's machine: make bench PHASE=pilot|main|frontier.

It sets up the fault states and runs every task in both modes, in this order:
  1. state A: T3
  2. state D: two log bursts (120 and 1,200 lines), then T6a and T6b
  3. state B, trial by trial: T1, T4, then T5 in each mode. After each T5 run
     it waits for the live gemma-serve Deployment to come back on the good
     value and ready, records the time to recovery, and injects state B again
     (or resets first if the agent didn't fix it). The last T5 run of the
     phase skips the injection: a reset follows.
  4. reset, then state C: T2
  5. reset
Both modes of a task run back to back, and which one goes first alternates.
Before every run the state guard (state_guard.py) checks the live state. A
wrong state means reset and inject again, never a silent run. Runs start 6
minutes after a gemma-serve rollout is ready, so the agent's 5-minute windows
show the fault, not the restart.

Each run executes inside the agent server (kubectl exec ... python -m
sre_agent.bench run): only that process can mint the code-mode bridge
tokens. The runner gets the rendered prompt, the mode, the model, the
approval policy (approve in T5, decline elsewhere) and the caps; it never
sees ground truth.

Results stay on this machine, in bench/results/RUN_ID/:
  plan.json           phase, model, trials, caps and the run order
  runs.jsonl          one record per run, with a copy of the ground truth it ran against
  events/KEY.jsonl    each run's events
  orchestrator.log    everything this prints
RESUME=RUN_ID continues an interrupted phase without repeating finished runs.
DRY_RUN=1 prints the schedule and every command that changes something, and
runs nothing (not even reads).

make bench-smoke runs one short read-only task per mode with MODEL, to check
a model ID before a pass. It changes nothing.

Usage: python3 bench/orchestrate.py --phase pilot|main|frontier|smoke [--resume RUN_ID] [--model MODEL]
"""

from __future__ import annotations

import argparse
import copy
import dataclasses
import datetime as dt
import json
import os
import pathlib
import re
import shlex
import subprocess
import sys
import threading
import time
from typing import Any

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import benchlib  # noqa: E402  pylint: disable=wrong-import-position
import graders  # noqa: E402  pylint: disable=wrong-import-position
import state_guard  # noqa: E402  pylint: disable=wrong-import-position
from state_guard import BLOCKED, OK, UNKNOWN, WAITING, WRONG  # noqa: E402  pylint: disable=wrong-import-position

PHASE_TRIALS = {"pilot": 1, "main": 3, "frontier": 1, "smoke": 1}
EXEC = ["kubectl", "-n", "agent", "exec", "-i", "deploy/sre-agent", "-c", "agent", "--",
        "python", "-m", "sre_agent.bench"]
FAULT_SCRIPTS = {
    "reset": ["reset.sh"],
    "a": ["state-a-baseline.sh"],
    "b": ["state-b-bad-model-rollout.sh"],
    "c": ["state-c-unbounded-cache.sh"],
    "d120": ["state-d-log-burst.sh", "120"],
    "d1200": ["state-d-log-burst.sh", "1200"],
}
STATE_LABELS = {"a": "state A (baseline)", "d": "state D (log bursts of 120 and 1,200 lines)",
                "b": "state B (bad model rollout), trial by trial", "c": "state C (unbounded chat-api cache)"}
# Exit codes of `python -m sre_agent.bench` (agent/sre_agent/bench.py).
EXIT_BAD_REQUEST, EXIT_BUSY, EXIT_RUNNING, EXIT_UNKNOWN = 2, 3, 4, 5

# Assumed durations in seconds, for the duration estimate only: one run, one
# gemma-serve restart, and the extra time of each state change.
EST_RUN_S, EST_RESTART_S, EST_BURSTS_S, EST_C_S, EST_RESET_S = 240, 360, 300, 240, 60


class OrchestratorError(Exception):
    """Something the orchestrator must not paper over; it stops, and RESUME continues later."""


@dataclasses.dataclass
class Config:
    phase: str
    model: str
    trials: int
    run_id: str
    results_dir: pathlib.Path
    dry_run: bool = False
    task_ids: tuple[str, ...] = ()  # empty: all tasks
    modes: tuple[str, ...] = benchlib.MODES
    started_at: float = 0.0
    thresholds: state_guard.Thresholds = state_guard.Thresholds()
    burst_gap_s: int = 90  # between the two bursts, so their padded windows never overlap
    # Before injecting state B, gemma-serve runs the good template at least this long. The
    # T5 runbook (RB-104) asks that the previous revision ran healthy for 10 minutes before
    # the bad rollout; a shorter wait makes that precondition fail for every re-injected run.
    # One extra minute of margin. (The restart before the pod is ready is longer than the
    # 5-minute rate windows, so they hold only healthy samples by then.)
    healthy_before_b_s: int = 660
    wait_s: int = 1500  # longest wait for a rollout to finish, settle and show its symptom
    recovery_timeout_s: int = 1500  # after a T5 run, for gemma-serve to be back and ready
    poll_s: int = 30
    max_error_streak: int = 3
    exec_attempts: int = 2
    faults_dir: pathlib.Path = benchlib.BENCH_DIR / "faults"
    state_dir: pathlib.Path = benchlib.STATE_DIR


@dataclasses.dataclass
class RunSpec:
    task: benchlib.Task
    mode: str
    trial: int
    last_of_phase: bool = False  # the last reinject_after run: no injection after it

    @property
    def key(self) -> str:
        return benchlib.run_key(self.task.id, self.mode, self.trial)


@dataclasses.dataclass
class Block:
    state: str  # a, d, b or c
    runs: list[RunSpec]


class Clock:
    def now(self) -> float:
        return time.time()

    def sleep(self, seconds: float) -> None:
        time.sleep(max(0.0, seconds))


def iso(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def quote(argv: list[str]) -> str:
    return " ".join(shlex.quote(a) for a in argv)


class Log:
    """Prints with a timestamp and keeps a copy in the results directory (not in a dry run)."""

    def __init__(self, clock: Any, path: pathlib.Path | None = None, out: Any = None) -> None:
        self.clock = clock
        self.path = path
        self.out = out or sys.stdout
        self.lines: list[str] = []

    def __call__(self, msg: str = "", stamp: bool = True) -> None:
        line = (f"[{dt.datetime.fromtimestamp(self.clock.now()).strftime('%H:%M:%S')}] " if stamp and msg else "") + msg
        self.lines.append(line)
        print(line, file=self.out, flush=True)
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line + "\n")

    def cmd(self, argv: list[str], note: str = "") -> None:
        self("+ " + quote(argv) + (f"   # {note}" if note else ""))


def _pump(pipe: Any, on_line: Any) -> threading.Thread:
    """Reads a pipe line by line in a thread and hands each non-empty line to on_line."""
    def pump() -> None:
        for raw in pipe:
            line = raw.decode(errors="replace").rstrip() if isinstance(raw, bytes) else raw.rstrip()
            if line:
                on_line(line)

    t = threading.Thread(target=pump, daemon=True)
    t.start()
    return t


class Faults:
    """The fault scripts in bench/faults. Each one checks the kubectl context itself."""

    def __init__(self, cfg: Config, log: Log, popen: Any = subprocess.Popen) -> None:
        self.cfg, self.log, self.popen = cfg, log, popen

    def argv(self, name: str) -> list[str]:
        script, *args = FAULT_SCRIPTS[name]
        path = self.cfg.faults_dir / script
        return [benchlib.rel(path), *args] if self.cfg.dry_run else [str(path), *args]

    def run(self, name: str, note: str = "") -> None:
        argv = self.argv(name)
        self.log.cmd(argv, note)
        if self.cfg.dry_run:
            return
        proc = self.popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=benchlib.DEMO_DIR)
        pump = _pump(proc.stdout, lambda line: self.log("  | " + line))
        try:
            rc = proc.wait(timeout=2400)
        except subprocess.TimeoutExpired as e:
            proc.kill()
            raise OrchestratorError(f"{argv[0]} did not finish within 40 minutes") from e
        pump.join(timeout=5)
        if rc != 0:
            raise OrchestratorError(f"{pathlib.Path(argv[0]).name} {' '.join(argv[1:])} failed with exit code {rc}")


class AgentRunner:
    """Runs one benchmark task inside the agent server through kubectl exec."""

    def __init__(self, cfg: Config, log: Log, clock: Any, popen: Any = subprocess.Popen,
                 argv: list[str] | None = None) -> None:
        self.cfg, self.log, self.clock, self.popen = cfg, log, clock, popen
        self.base = list(argv or EXEC)

    def _exec(self, args: list[str], data: bytes | None, timeout: float,
              quiet: bool = False) -> tuple[int, bytes, str]:
        """Runs the bench command line in the agent pod; stderr (progress lines) goes to the log as it comes."""
        proc = self.popen(self.base + args, stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        errors: list[str] = []

        def on_line(line: str) -> None:
            errors.append(line)
            if not quiet:
                self.log("  | " + line)

        pump = _pump(proc.stderr, on_line)
        timer = threading.Timer(timeout, proc.kill)
        timer.start()
        try:
            if data is not None:
                proc.stdin.write(data)
                proc.stdin.close()
            out = proc.stdout.read()
            rc = proc.wait()
        finally:
            timer.cancel()
        pump.join(timeout=5)
        return rc, out, "\n".join(errors)

    def preflight(self) -> None:
        # The probe asks for a run that doesn't exist: exit 5 (unknown run) means the server answers.
        rc, _, err = self._exec(["fetch", "preflight-check"], None, 120, quiet=True)
        if rc != EXIT_UNKNOWN:
            raise OrchestratorError(
                "the agent pod doesn't answer benchmark requests (python -m sre_agent.bench); run make images and "
                f"make deploy-agent first. kubectl exec said: {err.strip()[-300:] or f'exit code {rc}'}"
                f"{credentials_hint(err)}")

    def fetch(self, run_id: str) -> tuple[int, dict[str, Any] | None]:
        rc, out, _ = self._exec(["fetch", run_id], None, 120)
        if rc == 0:
            try:
                return 0, json.loads(out)
            except ValueError:
                return 1, None
        return rc, None

    def _wait_done(self, run_id: str, limit_s: float) -> tuple[int, dict[str, Any] | None]:
        deadline = self.clock.now() + limit_s
        while True:
            rc, result = self.fetch(run_id)
            if rc != EXIT_RUNNING or self.clock.now() >= deadline:
                return rc, result
            self.clock.sleep(self.cfg.poll_s)

    def run(self, req: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        """{"record", "events"} for one request, plus how it was obtained.

        A dropped exec connection doesn't lose the run: the server keeps the
        result, and fetch collects it. A server busy with another run (say,
        one left from an interrupted orchestrator) is waited for.
        """
        data = json.dumps(req).encode()
        limit = float(req["caps"]["timeout_s"]) + 600
        info: dict[str, Any] = {"attempts": 0, "fetched": False}
        busy_waits = 0
        while info["attempts"] < self.cfg.exec_attempts:
            rc, out, err = self._exec(["run"], data, limit + 300)
            if rc == EXIT_BUSY and busy_waits < 3:
                busy_waits += 1
                m = re.search(r'"running":\s*"([^"]+)"', err)
                other = m.group(1) if m else ""
                self.log(f"the agent server is busy with run {other or '(unknown)'}; waiting for it to finish")
                rc2, result = self._wait_done(other, limit) if other else (EXIT_RUNNING, None)
                if not other:
                    self.clock.sleep(self.cfg.poll_s)
                if other == req["run_id"] and rc2 == 0 and result is not None:
                    info["fetched"] = True
                    return result, info
                continue
            info["attempts"] += 1
            if rc == 0:
                try:
                    return json.loads(out), info
                except ValueError:
                    self.log(f"run {req['run_id']}: the output isn't JSON ({len(out)} bytes); fetching the result")
            elif rc == EXIT_BAD_REQUEST:
                raise OrchestratorError(f"the runner refused the request for {req['run_id']}: {err.strip()[-300:]}")
            else:
                self.log(f"run {req['run_id']}: kubectl exec ended with exit code {rc}; fetching the result")
            rc2, result = self._wait_done(req["run_id"], limit)
            if rc2 == 0 and result is not None:
                info["fetched"] = True
                return result, info
            self.log(f"run {req['run_id']}: no result on the server (fetch exit code {rc2})")
        raise OrchestratorError(f"run {req['run_id']} failed {info['attempts']} times; is the agent pod healthy?")


class Orchestrator:
    def __init__(self, cfg: Config, tasks: benchlib.TaskFile, *, kube: Any, prom: Any, faults: Any, agent: Any,
                 clock: Any, log: Log, base: dict[str, str]) -> None:
        self.cfg, self.taskfile = cfg, tasks
        self.kube, self.prom, self.faults, self.agent = kube, prom, faults, agent
        self.clock, self.log, self.base = clock, log, base
        self.done: set[str] = set()
        self.error_streak = 0
        self._dry_state = ""  # in a dry run: the state the printed commands would leave
        self._last_wait = ""

    # ---- schedule

    def tasks(self) -> list[benchlib.Task]:
        tasks = self.taskfile.tasks
        if self.cfg.task_ids:
            unknown = set(self.cfg.task_ids) - {t.id for t in tasks}
            if unknown:
                raise OrchestratorError(f"unknown tasks: {', '.join(sorted(unknown))}")
            tasks = [t for t in tasks if t.id in self.cfg.task_ids]
        return tasks

    def modes(self, task: benchlib.Task, trial: int) -> list[str]:
        """Both modes; which one goes first alternates by task and by trial."""
        modes = list(self.cfg.modes)
        index = [t.id for t in self.taskfile.tasks].index(task.id)
        return modes if (index + trial + 1) % 2 == 0 else modes[::-1]

    def blocks(self) -> list[Block]:
        tasks, trials = self.tasks(), range(1, self.cfg.trials + 1)
        by_state = {s: [t for t in tasks if (t.state[0] if t.state.startswith("d") else t.state) == s]
                    for s in ("a", "d", "b", "c")}
        blocks = []
        for state in ("a", "d", "b", "c"):
            group = by_state[state]
            if not group:
                continue
            runs = []
            for trial in trials:
                # Tasks that change the fleet go last in their trial.
                for task in sorted(group, key=lambda t: t.reinject_after):
                    runs += [RunSpec(task, mode, trial) for mode in self.modes(task, trial)]
            reinject = [r for r in runs if r.task.reinject_after]
            if reinject:
                reinject[-1].last_of_phase = True
            blocks.append(Block(state, runs))
        return blocks

    def estimate_s(self, blocks: list[Block]) -> int:
        runs = [r for b in blocks for r in b.runs]
        fixes = sum(1 for r in runs if r.task.reinject_after)
        total = len(runs) * EST_RUN_S + EST_RESET_S * 2
        for b in blocks:
            if b.state == "b":
                injections = 1 + max(0, fixes - 1)
                total += injections * (EST_RESTART_S + self.cfg.thresholds.settle_s) + fixes * EST_RESTART_S
                total += max(0, fixes - 1) * self.cfg.healthy_before_b_s  # before each re-injection
            elif b.state == "d":
                total += EST_BURSTS_S
            elif b.state == "c":
                total += EST_C_S
        return total

    def print_plan(self, blocks: list[Block]) -> None:
        log, cfg = self.log, self.cfg
        runs = [r for b in blocks for r in b.runs]
        variants = sorted({r.task.id for r in runs}, key=lambda t: [x.id for x in self.taskfile.tasks].index(t))
        est = self.estimate_s(blocks)
        trials = f"{cfg.trials} trial" + ("s" if cfg.trials != 1 else "")
        log(f"Benchmark phase {cfg.phase}: {len(runs)} runs ({trials} x {len(variants)} variants x "
            f"{len(cfg.modes)} modes) on {benchlib.model_display_name(cfg.model)} ({cfg.model})", stamp=False)
        where = "" if not cfg.dry_run else " (not created in a dry run)"
        log(f"Results: {benchlib.rel(cfg.results_dir)}{where}", stamp=False)
        caps = self.taskfile.tasks[0].caps
        log(f"Caps per run: {caps.get('max_llm_calls')} model calls, {caps.get('timeout_s')} s, "
            f"{caps.get('max_input_tokens'):,} input tokens", stamp=False)
        log(f"Expected duration: about {est // 3600} h {est % 3600 // 60:02d} min (a rough estimate that includes "
            f"each gemma-serve restart and {cfg.thresholds.settle_s // 60} minutes of settle time; before each new bad "
            f"rollout gemma-serve runs the good template for {cfg.healthy_before_b_s // 60} minutes; add a reset "
            "if a fault is active at the start)", stamp=False)
        log("", stamp=False)
        log("Schedule:", stamp=False)
        n = 0
        for b in blocks:
            log(f"  {STATE_LABELS[b.state]}", stamp=False)
            seen: set[tuple[str, int]] = set()
            for r in b.runs:
                if (r.task.id, r.trial) in seen:
                    continue
                seen.add((r.task.id, r.trial))
                pair = [x for x in b.runs if x.task.id == r.task.id and x.trial == r.trial]
                done = [x.key for x in pair if x.key in self.done]
                note = ""
                if r.task.approval_policy == "approve":
                    note = " (approves; after each run: live check, time to recovery, inject B again"
                    note += ", except after the last run of the phase)" if any(x.last_of_phase for x in pair) else ")"
                if done:
                    note += f" [done: {', '.join(done)}]"
                log(f"    {n + 1:>2}-{n + len(pair):<2} {r.task.id} trial {r.trial}: "
                    f"{', then '.join(x.mode for x in pair)}{note}", stamp=False)
                n += len(pair)
            if b.state == "b" and any(x.state == "c" for x in blocks):
                log("  reset", stamp=False)
        log("  reset", stamp=False)
        log("", stamp=False)
        log("Prompts (the JSON block instructions are appended to each):", stamp=False)
        for t in [x for x in self.taskfile.tasks if x.id in variants]:
            prompt = t.prompt.replace("{t0}", f"<t0 from bench/state/{t.state_file}>").replace(
                "{t1}", f"<t1 from bench/state/{t.state_file}>")
            log(f"  {t.id} [{t.state}, {t.approval_policy}]: {prompt}", stamp=False)
        log("", stamp=False)

    # ---- state

    def guard(self, state: str, max_age_s: int = 0) -> state_guard.Verdict:
        obs = state_guard.observe(self.kube, self.prom, self.cfg.state_dir)
        return state_guard.evaluate(state, obs, self.base, now=self.clock.now(), th=self.cfg.thresholds,
                                    phase_started=self.cfg.started_at or None, max_age_s=max_age_s)

    def wait_for(self, state: str, max_age_s: int = 0) -> state_guard.Verdict:
        """Polls the guard while it says waiting; a wait that never ends counts as a wrong state."""
        deadline = self.clock.now() + self.cfg.wait_s
        retries = 3
        while True:
            v = self.guard(state, max_age_s)
            if v.status == WAITING and self.clock.now() < deadline:
                summary = v.summary()
                if summary != self._last_wait:
                    self.log(f"state {state}: {summary}")
                    self._last_wait = summary
                self.clock.sleep(min(self.cfg.poll_s, max(1.0, deadline - self.clock.now())))
                continue
            if v.status == UNKNOWN and retries:
                retries -= 1
                self.log(f"state {state}: {v.summary()}; trying again")
                self.clock.sleep(self.cfg.poll_s)
                continue
            if v.status == WAITING:
                return state_guard.Verdict(WRONG, [f"still not ready after {self.cfg.wait_s} s"] + v.reasons,
                                           v.observed)
            return v

    def wait_before_b(self) -> None:
        """Lets gemma-serve run the good template for healthy_before_b_s before a new bad rollout.

        RB-104, the runbook T5 follows, starts with "the previous revision ran
        healthy ... for at least 10 minutes before the rollout". Right after an
        agent's rollback (or a reset) that is false, and a careful agent would
        refuse to roll back. Waiting keeps every T5 run's runbook check true.
        """
        need = self.cfg.healthy_before_b_s
        if need <= 0:
            return
        if self.cfg.dry_run:
            self.log(f"wait until gemma-serve has run the good template for {need // 60} minutes (the first "
                     "precondition of RB-104); after a long baseline there is nothing to wait for")
            return
        logged = False
        while True:
            g = state_guard.deployment_summary(self.kube.deployment(*state_guard.GEMMA[:2]), *state_guard.GEMMA[2:])
            since = state_guard.ready_since(self.kube.pods(state_guard.GEMMA[0], "app=gemma-serve"))
            if g["value"] != self.base["gemma"]:
                return  # not on the good template: the caller resets first, and the injection script checks
            ran = 0.0 if since is None or not g["rollout_complete"] else self.clock.now() - since
            if ran >= need:
                return
            if not logged:
                self.log(f"gemma-serve has run the good template for {int(ran)} s; waiting until {need} s before the "
                         "next bad rollout (RB-104's first precondition)")
                logged = True
            self.clock.sleep(min(self.cfg.poll_s * 2, need - ran) if since is not None else self.cfg.poll_s)

    def reset_and_inject(self, state: str) -> None:
        if state.startswith("d"):
            self.faults.run("d120")
            self.log(f"waiting {self.cfg.burst_gap_s} s, so the two burst windows don't overlap")
            self.clock.sleep(0 if self.cfg.dry_run else self.cfg.burst_gap_s)
            self.faults.run("d1200")
            return
        self.faults.run("reset")
        if state == "b":
            self.wait_before_b()
        self.faults.run(state)

    def ensure_state(self, state: str, max_age_s: int = 0) -> dict[str, Any]:
        """The guard's observations once state is in place; resets and injects (twice at most) when it isn't."""
        if self.cfg.dry_run:
            want = "d" if state.startswith("d") else state
            if self._dry_state != want:
                self.log(f"guard: check state {state} (kubectl and PromQL reads); the dry run assumes it needs an "
                         "injection the first time")
                self.reset_and_inject(state)
                self._dry_state = want
            return {"status": OK, "dry_run": True}
        self._last_wait = ""
        for attempt in range(3):
            v = self.wait_for(state, max_age_s)
            if v.ok:
                self.log(f"state {state}: ok")
                return {"status": OK, "checked_at": iso(self.clock.now()), **compact(v.observed)}
            if v.status == BLOCKED:
                raise OrchestratorError(f"state {state}: {v.summary()}")
            if v.status == UNKNOWN:
                raise OrchestratorError(f"cannot observe the fleet: {v.summary()}{credentials_hint(v.summary())}")
            if attempt == 2:
                raise OrchestratorError(f"state {state} is still not in place after two resets and injections: "
                                        f"{v.summary()}")
            self.log(f"state {state}: {v.summary()}")
            self.log(f"state {state}: resetting and injecting it")
            self.reset_and_inject(state)
        raise AssertionError("unreachable")

    def live_check(self, truth: dict[str, Any], started: float, ended: float) -> dict[str, Any]:
        """After a T5 run: is gemma-serve back on the good value, rolled out and ready? When?"""
        good, bad = self.base["gemma"], str(((truth.get("changes") or [{}])[0]).get("to"))
        if self.cfg.dry_run:
            self.log(f"check: wait for gemma-serve back on MAX_NUM_SEQS={good} and ready (kubectl reads, up to "
                     f"{self.cfg.recovery_timeout_s // 60} min); record the time to recovery")
            return {"confirmed": True, "max_num_seqs": good, "dry_run": True}
        deadline = self.clock.now() + self.cfg.recovery_timeout_s
        while True:
            g = state_guard.deployment_summary(self.kube.deployment(*state_guard.GEMMA[:2]), *state_guard.GEMMA[2:])
            out = {"max_num_seqs": g["value"], "revision": g["revision"], "ready": g["ready"] >= max(1, g["desired"]),
                   "rollout_complete": g["rollout_complete"], "checked_at": iso(self.clock.now())}
            if g["value"] == good and g["rollout_complete"] and out["ready"]:
                since = state_guard.ready_since(self.kube.pods(state_guard.GEMMA[0], "app=gemma-serve"))
                at = since if since is not None and since >= started else self.clock.now()
                return {**out, "confirmed": True, "recovered_at": iso(at), "recovery_s": round(at - started, 1),
                        "rollout_wait_s": round(max(0.0, at - ended), 1)}
            if g["value"] == bad:
                return {**out, "confirmed": False, "reason": "the live template still has the fault's value"}
            if g["value"] != good:
                return {**out, "confirmed": False, "reason": f"MAX_NUM_SEQS={g['value']} is neither the baseline "
                                                             f"{good} nor the fault's {bad}"}
            if self.clock.now() >= deadline:
                return {**out, "confirmed": False, "reason": f"not rolled out and ready within "
                                                             f"{self.cfg.recovery_timeout_s} s"}
            self.clock.sleep(15)

    def after_fix(self, run: RunSpec, live: dict[str, Any]) -> None:
        """Sets state B up again after a T5 run (or leaves it to the reset that follows the last one)."""
        good = self.base["gemma"]
        if live.get("dry_run"):
            self.log("live check: the dry run assumes the agent fixed it (if not: reset before the next injection)")
        elif live.get("confirmed"):
            self.log(f"live check: gemma-serve is back on MAX_NUM_SEQS={good} and ready"
                     + (f" ({live['recovery_s']:.0f} s after the alert prompt)" if "recovery_s" in live else ""))
        else:
            self.log(f"live check: not recovered: {live.get('reason')}")
        if live.get("max_num_seqs") not in (good, None) and live.get("reason", "").startswith("MAX_NUM_SEQS="):
            raise OrchestratorError(f"gemma-serve was left with {live['reason']}; restore it by hand (for example "
                                    "kubectl -n inference rollout undo deploy/gemma-serve), then resume")
        if live.get("max_num_seqs") == good and not live.get("confirmed"):
            raise OrchestratorError(f"gemma-serve did not come back: {live.get('reason')}; check it with "
                                    "make fleet-health and kubectl -n inference get pods, then resume")
        if run.last_of_phase:
            self.log("last T5 run of the phase: no new injection; the reset before state C follows")
            if self.cfg.dry_run:
                self._dry_state = "fixed"
            return
        if not live.get("confirmed"):
            self.faults.run("reset", "the agent didn't fix it, so the good revision comes back first")
        self.wait_before_b()
        self.faults.run("b", "a new bad revision for the next T5 run")

    # ---- runs

    def snapshot(self, task: benchlib.Task) -> dict[str, Any]:
        path = self.cfg.state_dir / task.state_file
        if self.cfg.dry_run or not path.exists():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))

    def request(self, run: RunSpec, prompt: str) -> dict[str, Any]:
        return {"run_id": f"{self.cfg.run_id}-{run.key}", "task": run.task.id, "phase": self.cfg.phase,
                "trial": run.trial, "mode": run.mode, "model": self.cfg.model, "prompt": prompt,
                "approval_policy": run.task.approval_policy, "caps": dict(run.task.caps)}

    def execute_run(self, run: RunSpec) -> dict[str, Any] | None:
        task = run.task
        guard = self.ensure_state(task.state, task.max_state_age_s)
        truth = self.snapshot(task)
        if task.needs_window and self.cfg.dry_run:
            truth = {"t0": "<t0>", "t1": "<t1>"}
        prompt = benchlib.render_prompt(task, self.taskfile.answer_format, truth)
        req = self.request(run, prompt)
        caps = req["caps"]
        if self.cfg.dry_run:
            self.log(f"+ {quote(EXEC + ['run'])} < request({task.id}, {run.mode}, trial {run.trial}, "
                     f"{task.approval_policy}, {caps['max_llm_calls']} calls, {caps['timeout_s']} s, "
                     f"{caps['max_input_tokens']:,} tokens)")
            if task.reinject_after:
                self.after_fix(run, self.live_check(truth, 0, 0))
            return None
        self.log(f"run {run.key}: starting ({task.approval_policy}, model {self.cfg.model})")
        started = self.clock.now()
        response, info = self.agent.run(req)
        ended = self.clock.now()
        record = dict(response.get("record") or {})
        record.update({"key": run.key, "results_id": self.cfg.run_id, "ground_truth": copy.deepcopy(truth),
                       "ground_truth_file": task.state_file, "guard": guard, "exec": info})
        live = None
        if task.reinject_after:
            live = self.live_check(truth, started, ended)
            record["live_check"] = live
            record["recovery_s"] = live.get("recovery_s")
            record["rollout_wait_s"] = live.get("rollout_wait_s")
        events_path = self.cfg.results_dir / "events" / f"{run.key}.jsonl"
        benchlib.write_jsonl(events_path, list(response.get("events") or []))
        benchlib.append_jsonl(self.cfg.results_dir / "runs.jsonl", record)
        self.done.add(run.key)
        g = graders.grade(record)
        self.log(f"run {run.key}: {record.get('stop_reason')} in {record.get('wall_ms', 0) / 1000:.0f} s, "
                 f"{record.get('llm_calls')} model calls, {record.get('input_tokens', 0):,} input tokens; "
                 f"grade {'pass' if g['pass'] else 'FAIL'}")
        # An error, or a cap without a single model response (a run that never reaches the model ends as a timeout).
        failed = record.get("stop_reason") == "error" or (
            record.get("stop_reason") in ("timeout", "token_cap") and not record.get("llm_calls"))
        self.error_streak = self.error_streak + 1 if failed else 0
        if self.error_streak >= self.cfg.max_error_streak:
            raise OrchestratorError(f"{self.error_streak} runs in a row ended in an error or without a model response "
                                    f"(last: {record.get('stop_reason')} {record.get('error', '')[:300]}); check the "
                                    "model ID with make bench-smoke")
        if live is not None:
            self.after_fix(run, live)
        return record

    # ---- phases

    def preflight(self) -> None:
        expected = os.environ.get("KUBE_CONTEXT") or (
            f"gke_{os.environ['PROJECT_ID']}_{os.environ.get('ZONE', '')}_{os.environ.get('CLUSTER', 'mcp-v2')}"
            if os.environ.get("PROJECT_ID") else "")
        if not expected:
            raise OrchestratorError("PROJECT_ID is not set (copy env.example to .env and fill it in)")
        try:
            current = self.kube.current_context()
        except Exception as e:  # pylint: disable=broad-exception-caught
            raise OrchestratorError(f"kubectl has no current context: {e}") from e
        if current != expected:
            raise OrchestratorError(f"kubectl context is '{current}', expected '{expected}' "
                                    "(set KUBE_CONTEXT to override)")
        self.log(f"kubectl context: {current}")
        try:
            self.kube.deployment(*state_guard.GEMMA[:2])
        except Exception as e:  # pylint: disable=broad-exception-caught
            raise OrchestratorError(f"kubectl can't read the cluster: {str(e)[:300]}{credentials_hint(str(e))}") from e
        self.agent.preflight()

    def run_phase(self) -> int:
        blocks = self.blocks()
        self.print_plan(blocks)
        if not self.cfg.dry_run:
            self.preflight()
            g = state_guard.deployment_summary(self.kube.deployment(*state_guard.GEMMA[:2]), *state_guard.GEMMA[2:])
            if g["desired"] < 1:
                raise OrchestratorError("gemma-serve is scaled to 0 replicas: run make gpu-on, wait for the model to "
                                        "load (make smoke-inference), then start again")
        for block in blocks:
            pending = [r for r in block.runs if r.key not in self.done]
            if not pending:
                self.log(f"{STATE_LABELS[block.state]}: all runs done")
                continue
            self.log(f"== {STATE_LABELS[block.state]}")
            for run in pending:
                self.execute_run(run)
        self.log("== reset")
        self.faults.run("reset", "the fleet back on its good revisions")
        return 0

    def run_smoke(self) -> int:
        task = self.taskfile.smoke
        if not self.cfg.dry_run:
            self.preflight()
        prompt = benchlib.render_prompt(task, self.taskfile.answer_format)
        self.log(f"Model check: {benchlib.model_display_name(self.cfg.model)} ({self.cfg.model}), one {task.id} run "
                 f"per mode, read-only", stamp=False)
        self.log(f"Prompt: {task.prompt}", stamp=False)
        failed = 0
        for mode in self.cfg.modes:
            run = RunSpec(task, mode, 1)
            req = self.request(run, prompt)
            if self.cfg.dry_run:
                self.log(f"+ {quote(EXEC + ['run'])} < request({task.id}, {mode}, decline, "
                         f"{req['caps']['max_llm_calls']} calls, {req['caps']['timeout_s']} s)")
                continue
            response, info = self.agent.run(req)
            record = dict(response.get("record") or {}) | {"key": run.key, "results_id": self.cfg.run_id,
                                                           "exec": info}
            benchlib.write_jsonl(self.cfg.results_dir / "events" / f"{run.key}.jsonl", list(response.get("events") or []))
            benchlib.append_jsonl(self.cfg.results_dir / "runs.jsonl", record)
            ok, note = graders.grade_smoke(record)
            failed += int(not ok)
            self.log(f"{mode}: {'ok' if ok else 'FAILED'}: {note} ({record.get('llm_calls')} model calls, "
                     f"{record.get('wall_ms', 0) / 1000:.0f} s)")
        return 1 if failed else 0


def credentials_hint(text: str) -> str:
    """A fix to append when kubectl got the HTML 403 page that expired credentials produce."""
    if "403" not in text or not ("<html" in text.lower() or "forbidden" in text.lower()):
        return ""
    cluster = os.environ.get("CLUSTER") or "mcp-v2"
    zone = os.environ.get("ZONE") or "ZONE"
    project = os.environ.get("PROJECT_ID") or "PROJECT_ID"
    return ("\nThat HTML 403 usually means your credentials expired. Refresh them, then resume:\n"
            "  gcloud auth login\n"
            "  (or, if your kubeconfig uses Application Default Credentials: gcloud auth application-default login)\n"
            f"  gcloud container clusters get-credentials {cluster} --location={zone} --project={project} "
            "--dns-endpoint")


def compact(obs: dict[str, Any]) -> dict[str, Any]:
    """The guard's observations worth keeping in a run record."""
    out: dict[str, Any] = {}
    for key in ("gemma", "chat", "loadgen"):
        if key in obs:
            out[key] = {k: obs[key].get(k) for k in ("value", "revision", "ready")}
    if obs.get("gemma_ready_since"):
        out["gemma_ready_since"] = iso(obs["gemma_ready_since"])
    if obs.get("chat_oom"):
        out["chat_oom_restarts"] = obs["chat_oom"].get("oom_restarts")
    out["prom"] = obs.get("prom") or {}
    return out


def git_commit() -> str:
    try:
        return subprocess.run(["git", "-C", str(benchlib.DEMO_DIR), "rev-parse", "--short", "HEAD"],
                              capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def build_config(args: argparse.Namespace, clock: Any) -> Config:
    dry = os.environ.get("DRY_RUN", "") == "1" or args.dry_run
    phase = args.phase
    model = args.model or (os.environ.get("FRONTIER_MODEL", "") if phase == "frontier" else "") \
        or os.environ.get("MODEL", "") or "gemini-3.8-flash"
    if phase == "frontier" and not (args.model or os.environ.get("FRONTIER_MODEL")):
        raise OrchestratorError("FRONTIER_MODEL is not set in .env (the frontier pass needs it)")
    task_ids = tuple(t for t in (args.tasks or "").split(",") if t)
    modes = tuple(m for m in (args.modes or ",".join(benchlib.MODES)).split(",") if m)
    if set(modes) - set(benchlib.MODES):
        raise OrchestratorError(f"modes must be among {', '.join(benchlib.MODES)}")
    started = clock.now()
    if args.resume:
        run_id = args.resume
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}", run_id):
            raise OrchestratorError(f"not a run id: {run_id!r}")
        results = benchlib.RESULTS_DIR / run_id
        plan_file = results / "plan.json"
        if not plan_file.exists():
            raise OrchestratorError(f"no {benchlib.rel(plan_file)} to resume")
        plan = json.loads(plan_file.read_text(encoding="utf-8"))
        if plan["phase"] != phase:
            raise OrchestratorError(f"{run_id} is a {plan['phase']} run, not {phase}")
        model, task_ids, modes = plan["model"], tuple(plan.get("tasks") or ()), tuple(plan.get("modes") or modes)
        started = state_guard.parse_time(plan["started_at"]) or started
        trials = int(plan["trials"])
    else:
        run_id = f"{phase}-{dt.datetime.fromtimestamp(started, dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
        results = benchlib.RESULTS_DIR / run_id
        trials = args.trials or PHASE_TRIALS[phase]
    healthy = os.environ.get("BENCH_HEALTHY_BEFORE_B_S", "").strip()
    if healthy and not healthy.isdigit():
        raise OrchestratorError("BENCH_HEALTHY_BEFORE_B_S must be a number of seconds")
    return Config(phase=phase, model=model, trials=trials, run_id=run_id, results_dir=results, dry_run=dry,
                  task_ids=task_ids, modes=modes, started_at=started, state_dir=benchlib.STATE_DIR,
                  healthy_before_b_s=int(healthy) if healthy else Config.healthy_before_b_s,
                  faults_dir=pathlib.Path(args.faults_dir) if args.faults_dir else benchlib.BENCH_DIR / "faults")


def main(argv: list[str] | None = None, *, deps: dict[str, Any] | None = None) -> int:
    """deps replaces clock, kube, prom, faults, agent or state_dir (the tests use a simulated fleet)."""
    deps = deps or {}
    parser = argparse.ArgumentParser(description="The benchmark orchestrator (see the module docstring).")
    parser.add_argument("--phase", required=True, choices=sorted(PHASE_TRIALS))
    parser.add_argument("--resume", help="continue the results directory of an interrupted run")
    parser.add_argument("--model", help="the Gemini model ID (default: MODEL, or FRONTIER_MODEL for frontier)")
    parser.add_argument("--trials", type=int, help="override the phase's number of trials")
    parser.add_argument("--tasks", help="only these task variants, comma-separated (for example T1,T5)")
    parser.add_argument("--modes", help="only these modes, comma-separated (code,direct)")
    parser.add_argument("--dry-run", action="store_true", help="same as DRY_RUN=1")
    parser.add_argument("--faults-dir", help=argparse.SUPPRESS)  # tests swap in stand-in fault scripts
    args = parser.parse_args(argv)
    clock = deps.get("clock") or Clock()
    try:
        cfg = build_config(args, clock)
    except OrchestratorError as e:
        print(f"orchestrate: {e}", file=sys.stderr)
        return 2
    if "state_dir" in deps:
        cfg.state_dir = deps["state_dir"]
    log = Log(clock, None if cfg.dry_run else cfg.results_dir / "orchestrator.log")
    tasks = benchlib.load_tasks()
    resume_hint = f"make bench PHASE={cfg.phase} RESUME={cfg.run_id}"
    real = not cfg.dry_run
    orch = Orchestrator(
        cfg, tasks,
        kube=deps.get("kube") or (state_guard.Kube() if real else None),
        prom=deps.get("prom") or (state_guard.Prom(os.environ.get("PROJECT_ID", ""))
                                  if real and cfg.phase != "smoke" else None),
        faults=deps.get("faults") or Faults(cfg, log), agent=deps.get("agent") or AgentRunner(cfg, log, clock),
        clock=clock, log=log, base=state_guard.baseline())
    if not cfg.dry_run:
        cfg.results_dir.mkdir(parents=True, exist_ok=True)
        plan_file = cfg.results_dir / "plan.json"
        orch.done = {r.get("key") for r in benchlib.read_jsonl(cfg.results_dir / "runs.jsonl")}
        if not plan_file.exists():
            plan = {"phase": cfg.phase, "run_id": cfg.run_id, "model": cfg.model, "trials": cfg.trials,
                    "tasks": list(cfg.task_ids), "modes": list(cfg.modes), "started_at": iso(cfg.started_at),
                    "git_commit": git_commit(),
                    "caps": {t.id: t.caps for t in tasks.tasks + [tasks.smoke]},
                    "order": [r.key for b in (orch.blocks() if cfg.phase != "smoke" else []) for r in b.runs]}
            plan_file.write_text(json.dumps(plan, indent=1) + "\n", encoding="utf-8")
        elif orch.done:
            log(f"resuming {cfg.run_id}: {len(orch.done)} runs already done")
    code = 1
    try:
        code = orch.run_smoke() if cfg.phase == "smoke" else orch.run_phase()
    except OrchestratorError as e:
        log(f"stopped: {e}")
        if cfg.phase != "smoke" and not cfg.dry_run:
            log(f"after fixing it, continue with: {resume_hint}")
    except KeyboardInterrupt:
        code = 130
        log("interrupted")
        if cfg.phase != "smoke" and not cfg.dry_run:
            log(f"continue with: {resume_hint}")
    if cfg.phase != "smoke":
        done = len(orch.done)
        log(f"{done} runs recorded in {benchlib.rel(cfg.results_dir)}/runs.jsonl" if not cfg.dry_run
            else "dry run: nothing ran")
        if not cfg.dry_run:
            log(f"grade and report: make bench-report RUN={cfg.run_id}")
    log("Reminder: the L4 node bills while gemma-serve runs. When you're done for now, run make gpu-off "
        "(and make gpu-on before the next phase).")
    return code


if __name__ == "__main__":
    sys.exit(main())
