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

"""Shared pieces of the benchmark tools on the operator's machine.

The task list (bench/tasks.yaml), prompt rendering, run keys, model names and
JSON lines files. Used by orchestrate.py, graders.py and report.py; needs
PyYAML (make venv).
"""

from __future__ import annotations

import dataclasses
import json
import os
import pathlib
import re
from typing import Any

BENCH_DIR = pathlib.Path(__file__).resolve().parent
DEMO_DIR = BENCH_DIR.parent
STATE_DIR = BENCH_DIR / "state"
# BENCH_RESULTS_DIR moves the results (the tests use a temporary directory).
RESULTS_DIR = pathlib.Path(os.environ.get("BENCH_RESULTS_DIR") or BENCH_DIR / "results")
TASKS_FILE = BENCH_DIR / "tasks.yaml"

MODES = ("code", "direct")
# Ground truth file of each state in bench/state, written by the fault scripts.
STATE_FILES = {"a": "a.json", "b": "b.json", "c": "c.json", "d120": "d120.json", "d1200": "d1200.json"}


@dataclasses.dataclass(frozen=True)
class Task:
    id: str
    state: str
    prompt: str
    answer_keys: dict[str, str]
    approval_policy: str = "decline"
    caps: dict[str, Any] = dataclasses.field(default_factory=dict)
    # After each run: confirm the fix on the live Deployment, then inject the state again.
    reinject_after: bool = False
    # Runs must start within this many seconds of the state's injection (0: no limit).
    max_state_age_s: int = 0

    @property
    def state_file(self) -> str:
        return STATE_FILES[self.state]

    @property
    def needs_window(self) -> bool:
        return "{t0}" in self.prompt or "{t1}" in self.prompt


@dataclasses.dataclass(frozen=True)
class TaskFile:
    tasks: list[Task]
    smoke: Task
    answer_format: str

    def task(self, task_id: str) -> Task:
        for t in self.tasks:
            if t.id == task_id:
                return t
        raise KeyError(f"no task {task_id!r} in {TASKS_FILE.name}")


def _task(raw: dict[str, Any], defaults: dict[str, Any]) -> Task:
    caps = {**defaults.get("caps", {}), **(raw.get("caps") or {})}
    state = raw.get("state", "a")
    if state not in STATE_FILES:
        raise ValueError(f"task {raw.get('id')}: unknown state {state!r}")
    keys = raw.get("answer_keys") or {}
    if not keys:
        raise ValueError(f"task {raw.get('id')}: answer_keys is empty")
    return Task(
        id=str(raw["id"]),
        state=state,
        prompt=str(raw["prompt"]).strip(),
        answer_keys={str(k): str(v) for k, v in keys.items()},
        approval_policy=raw.get("approval_policy", defaults.get("approval_policy", "decline")),
        caps=caps,
        reinject_after=bool(raw.get("reinject_after", False)),
        max_state_age_s=int(raw.get("max_state_age_s", 0)),
    )


def load_tasks(path: pathlib.Path = TASKS_FILE) -> TaskFile:
    import yaml  # pylint: disable=import-outside-toplevel

    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    defaults = raw.get("defaults") or {}
    tasks = [_task(t, defaults) for t in raw["tasks"]]
    ids = [t.id for t in tasks]
    if len(set(ids)) != len(ids):
        raise ValueError("task ids must be unique")
    return TaskFile(tasks=tasks, smoke=_task(raw["smoke"], defaults), answer_format=str(raw["answer_format"]).strip())


def render_prompt(task: Task, answer_format: str, truth: dict[str, Any] | None = None) -> str:
    """The prompt the model gets: the task, then the JSON block it must end with.

    Only the window of a log burst (t0, t1) comes from the ground truth; the
    model never sees the rest of it.
    """
    prompt = task.prompt
    if task.needs_window:
        if not truth or not truth.get("t0") or not truth.get("t1"):
            raise ValueError(f"{task.id} needs t0 and t1 from {task.state_file}")
        prompt = prompt.replace("{t0}", truth["t0"]).replace("{t1}", truth["t1"])
    keys = "\n".join(f"- {k}: {v}" for k, v in task.answer_keys.items())
    return f"{prompt}\n\n{answer_format}\n{keys}"


def run_key(task_id: str, mode: str, trial: int) -> str:
    return f"{task_id}-{mode}-t{trial}"


def rel(path: pathlib.Path) -> str:
    """path relative to the sample folder when it is inside it, for messages."""
    try:
        return str(path.resolve().relative_to(DEMO_DIR))
    except ValueError:
        return str(path)


def model_display_name(model: str) -> str:
    """A model ID spelled out for reports, for example gemini-4-argon -> Gemini 4 Argon."""
    name = model.rsplit("/", 1)[-1]
    words = [w for w in re.split(r"[-_]", name) if w]
    return " ".join(w if any(c.isdigit() for c in w) else w.capitalize() for w in words) or model


def read_jsonl(path: pathlib.Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out = []
    with open(path, encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except ValueError as e:
                raise ValueError(f"{path}:{lineno}: not JSON: {e}") from e
    return out


def append_jsonl(path: pathlib.Path, obj: dict[str, Any]) -> None:
    """Appends one line and flushes it to disk, so an interruption never loses a finished run."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, sort_keys=True) + "\n")
        f.flush()
        os.fsync(f.fileno())


def write_jsonl(path: pathlib.Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, sort_keys=True) + "\n")
    tmp.replace(path)
