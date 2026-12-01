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

"""The benchmark report: Markdown tables (and PNG charts when matplotlib is installed).

Reads runs.jsonl from one or more results directories, grades every run with
graders.py, and writes report.md (and charts/*.png) into the first directory:
- per phase, a table per task variant and mode: success k/n and the medians
  of input, cached and total tokens, model turns, tool calls, MCP calls, wall
  time and bytes returned to the model, with a code/direct ratio row per variant
  (the input-token cap counts cached tokens too);
- a T6a vs T6b panel: how each mode scales from 120 to 1,200 log lines;
- a separate table for the frontier model's pass;
- stop reasons, and the runs that failed with the checks they missed.

Medians are over all runs, failed ones included.

A run in a later results directory replaces a run in an earlier one with the
same phase, task, mode and trial (for example a re-run of one task), and the
report lists what it replaced. A run that ended because a request went over
the model's context window counts as context_limit rather than error.

Usage: python3 bench/report.py RESULTS_DIR [RESULTS_DIR...]
"""

from __future__ import annotations

import collections
import pathlib
import statistics
import sys
from typing import Any

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import benchlib  # noqa: E402  pylint: disable=wrong-import-position
import graders  # noqa: E402  pylint: disable=wrong-import-position

PHASE_ORDER = ("main", "pilot", "frontier", "smoke")
TASK_ORDER = ("T1", "T2", "T3", "T4", "T5", "T6a", "T6b")
# (column title, record field, scale): the metrics with a median per variant and mode.
METRICS = (
    ("Input tokens", "input_tokens", 1),
    ("Cached tokens", "cached_tokens", 1),
    ("Total tokens", "total_tokens", 1),
    ("Model turns", "llm_calls", 1),
    ("Tool calls", "model_tool_calls", 1),
    ("MCP calls", "mcp_calls", 1),
    ("Wall time (s)", "wall_ms", 0.001),
    ("Bytes to model (KB)", "bytes_returned_to_model", 1 / 1024),
)


def _median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def fmt(value: float | None, digits: int = 0) -> str:
    if value is None:
        return "-"
    if digits == 0:
        return f"{value:,.0f}"
    return f"{value:,.{digits}f}"


def ratio(a: float | None, b: float | None) -> str:
    if a is None or b is None or b == 0:
        return "-"
    return f"{a / b:.2f}"


# The model's answer to a request over its context window (HTTP 400 INVALID_ARGUMENT).
CONTEXT_LIMIT_ERROR = "input token count exceeds the maximum"


def stop_reason(rec: dict[str, Any]) -> str:
    """The run's stop reason, with requests over the context window split out of error."""
    reason = rec.get("stop_reason", "")
    if reason == "error" and CONTEXT_LIMIT_ERROR in (rec.get("error") or ""):
        return "context_limit"
    return reason


def _run_key(rec: dict[str, Any]) -> tuple[str, str, str, int]:
    return rec.get("phase", ""), rec.get("task", ""), rec.get("mode", ""), int(rec.get("trial") or 0)


def load(dirs: list[pathlib.Path], replaced: list[str] | None = None) -> list[dict[str, Any]]:
    """The runs of every directory; a later directory replaces runs with the same key."""
    rows: dict[tuple[str, str, str, int], dict[str, Any]] = {}
    for d in dirs:
        for rec in benchlib.read_jsonl(d / "runs.jsonl"):
            rec = dict(rec)
            rec["_grade"] = graders.grade(rec)
            rec.setdefault("phase", "")
            rec["_dir"] = d.name
            key = _run_key(rec)
            old = rows.get(key)
            if old is not None and old["_dir"] != d.name and replaced is not None:
                replaced.append(f"`{old.get('key') or old.get('run_id')}` from {old['_dir']}, by the run in {d.name}")
            rows[key] = rec
    return list(rows.values())


def _task_key(task: str) -> int:
    return TASK_ORDER.index(task) if task in TASK_ORDER else len(TASK_ORDER)


def medians(runs: list[dict[str, Any]]) -> dict[str, float | None]:
    return {field: _median([r.get(field) * scale for r in runs if isinstance(r.get(field), (int, float))])
            for _, field, scale in METRICS}


def phase_table(runs: list[dict[str, Any]]) -> list[str]:
    head = ["Variant", "Mode", "Success"] + [title for title, _, _ in METRICS]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    by = collections.defaultdict(list)
    for r in runs:
        by[(r.get("task", ""), r.get("mode", ""))].append(r)
    for task in sorted({t for t, _ in by}, key=_task_key):
        meds = {}
        for mode in benchlib.MODES:
            group = by.get((task, mode), [])
            if not group:
                continue
            ok = sum(1 for r in group if r["_grade"]["pass"])
            meds[mode] = medians(group)
            digits = {"wall_ms": 1, "bytes_returned_to_model": 1}
            cells = [fmt(meds[mode][f], digits.get(f, 0)) for _, f, _ in METRICS]
            lines.append("| " + " | ".join([task, mode, f"{ok}/{len(group)}"] + cells) + " |")
        if len(meds) == 2:
            cells = [ratio(meds["code"][f], meds["direct"][f]) for _, f, _ in METRICS]
            lines.append("| " + " | ".join([task, "code/direct", ""] + cells) + " |")
    return lines


def t6_panel(runs: list[dict[str, Any]]) -> list[str]:
    fields = (("Input tokens", "input_tokens", 1, 0), ("Bytes to model (KB)", "bytes_returned_to_model", 1 / 1024, 1),
              ("MCP calls", "mcp_calls", 1, 0), ("Wall time (s)", "wall_ms", 0.001, 1))
    lines = ["| Mode | Metric | T6a (120 lines) | T6b (1,200 lines) | T6b/T6a |", "|---|---|---|---|---|"]
    found = False
    for mode in benchlib.MODES:
        a = [r for r in runs if r.get("task") == "T6a" and r.get("mode") == mode]
        b = [r for r in runs if r.get("task") == "T6b" and r.get("mode") == mode]
        if not a and not b:
            continue
        found = True
        ok_a = sum(1 for r in a if r["_grade"]["pass"])
        ok_b = sum(1 for r in b if r["_grade"]["pass"])
        lines.append(f"| {mode} | success | {ok_a}/{len(a)} | {ok_b}/{len(b)} | |")
        for title, field, scale, digits in fields:
            ma = _median([r[field] * scale for r in a if isinstance(r.get(field), (int, float))])
            mb = _median([r[field] * scale for r in b if isinstance(r.get(field), (int, float))])
            lines.append(f"| {mode} | {title} | {fmt(ma, digits)} | {fmt(mb, digits)} | {ratio(mb, ma)} |")
    return lines if found else []


def stop_table(runs: list[dict[str, Any]]) -> list[str]:
    reasons = ("completed", "llm_call_cap", "timeout", "token_cap", "context_limit", "error")
    lines = ["| Variant | Mode | " + " | ".join(reasons) + " |", "|" + "---|" * (len(reasons) + 2)]
    by = collections.defaultdict(collections.Counter)
    for r in runs:
        by[(r.get("task", ""), r.get("mode", ""))][stop_reason(r)] += 1
    for task, mode in sorted(by, key=lambda k: (_task_key(k[0]), k[1])):
        lines.append(f"| {task} | {mode} | " + " | ".join(str(by[(task, mode)].get(x, 0)) for x in reasons) + " |")
    return lines


def failures(runs: list[dict[str, Any]]) -> list[str]:
    out = []
    for r in sorted(runs, key=lambda r: (_task_key(r.get("task", "")), r.get("mode", ""), r.get("trial", 0))):
        g = r["_grade"]
        if g["pass"]:
            continue
        missed = ", ".join(k for k, v in g["checks"].items() if not v)
        answer = " ".join((r.get("final_answer") or "").split())[-300:]
        err = f"; error: {r['error'][:200]}" if r.get("error") else ""
        out.append(f"- `{r.get('key') or r.get('run_id')}` ({stop_reason(r)}{err}): missed {missed}. "
                   f"Answer ends: {answer or '(none)'}")
    return out


def extras(runs: list[dict[str, Any]]) -> list[str]:
    lines = []
    t5 = [r for r in runs if r.get("task") == "T5" and isinstance(r.get("recovery_s"), (int, float))]
    for mode in benchlib.MODES:
        rec = [r["recovery_s"] for r in t5 if r.get("mode") == mode]
        if rec:
            lines.append(f"- T5 {mode}: median time to recovery {fmt(_median(rec), 0)} s over {len(rec)} runs "
                         "(from the alert prompt to the live Deployment back on the good value and ready)")
    writes = sum(r.get("unrequested_write_attempts") or 0 for r in runs)
    if writes:
        lines.append(f"- Write attempts outside T5 (declined by the runner): {writes}")
    rejections = sum(r.get("bridge_rejections") or 0 for r in runs)
    if rejections:
        lines.append(f"- Bridge rejections in code mode: {rejections}")
    for mode in benchlib.MODES:
        ms = [r for r in runs if r.get("mode") == mode and r.get("mcp_bytes_total")]
        if ms:
            total = sum(r["mcp_bytes_total"] for r in ms)
            to_model = sum(r.get("bytes_returned_to_model") or 0 for r in ms)
            lines.append(f"- {mode}: MCP result bytes {fmt(total / 1024, 1)} KB, bytes returned to the model "
                         f"{fmt(to_model / 1024, 1)} KB")
    return lines


def charts(runs: list[dict[str, Any]], out_dir: pathlib.Path) -> list[pathlib.Path]:
    """PNG charts, if matplotlib is installed (make venv pins it); otherwise none."""
    try:
        import matplotlib  # pylint: disable=import-outside-toplevel

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt  # pylint: disable=import-outside-toplevel
    except ImportError:
        return []
    written = []
    out_dir.mkdir(parents=True, exist_ok=True)
    for phase in sorted({r.get("phase", "") for r in runs}, key=lambda p: PHASE_ORDER.index(p)
                        if p in PHASE_ORDER else 9):
        group = [r for r in runs if r.get("phase", "") == phase]
        tasks = sorted({r.get("task", "") for r in group}, key=_task_key)
        if not tasks:
            continue
        fig, ax = plt.subplots(figsize=(8, 4))
        width = 0.38
        for i, mode in enumerate(benchlib.MODES):
            vals = [(_median([r["input_tokens"] for r in group if r.get("task") == t and r.get("mode") == mode
                              and isinstance(r.get("input_tokens"), (int, float))]) or 0) / 1000 for t in tasks]
            ax.bar([x + (i - 0.5) * width for x in range(len(tasks))], vals, width, label=mode)
        ax.set_xticks(range(len(tasks)), tasks)
        ax.set_ylabel("median input tokens (thousands)")
        ax.set_title(f"Input tokens per task, {phase or 'all runs'}")
        ax.legend()
        fig.tight_layout()
        path = out_dir / f"tokens-{phase or 'all'}.png"
        fig.savefig(path, dpi=150)
        plt.close(fig)
        written.append(path)
    t6 = [r for r in runs if r.get("task") in ("T6a", "T6b")]
    if t6:
        fig, ax = plt.subplots(figsize=(5, 4))
        for mode in benchlib.MODES:
            ys = [(_median([r["input_tokens"] for r in t6 if r.get("task") == t and r.get("mode") == mode
                            and isinstance(r.get("input_tokens"), (int, float))]) or 0) / 1000 for t in ("T6a", "T6b")]
            ax.plot([120, 1200], ys, marker="o", label=mode)
        ax.set_xscale("log")
        ax.set_xticks([120, 1200], ["120", "1,200"])
        ax.set_xlabel("log lines in the window")
        ax.set_ylabel("median input tokens (thousands)")
        ax.set_title("T6: scaling with data volume")
        ax.legend()
        fig.tight_layout()
        path = out_dir / "t6-scaling.png"
        fig.savefig(path, dpi=150)
        plt.close(fig)
        written.append(path)
    return written


def render(runs: list[dict[str, Any]], out_dir: pathlib.Path, replaced: list[str] | None = None) -> str:
    lines = ["# Benchmark report", "",
             "Numbers from your own runs. Medians are over all runs, failed ones "
             "included; Success counts runs that pass every grader check (bench/graders.py).", ""]
    if replaced:
        lines += [f"Replaced by a later results directory ({len(replaced)} runs):", ""]
        lines += [f"- {r}" for r in replaced] + [""]
    phases = sorted({r.get("phase", "") for r in runs}, key=lambda p: PHASE_ORDER.index(p) if p in PHASE_ORDER else 9)
    for phase in phases:
        group = [r for r in runs if r.get("phase", "") == phase]
        models = sorted({benchlib.model_display_name(r.get("model", "")) for r in group})
        title = {"main": "Main run", "pilot": "Pilot", "frontier": "Frontier pass", "smoke": "Model check"}.get(
            phase, phase or "Runs")
        lines += [f"## {title}: {', '.join(models)} ({len(group)} runs)", ""]
        lines += phase_table(group) + [""]
        panel = t6_panel(group)
        if panel:
            lines += [f"### T6a vs T6b ({title.lower()})", ""] + panel + [""]
        more = extras(group)
        if more:
            lines += more + [""]
    lines += ["## Stop reasons", ""] + stop_table(runs) + [""]
    failed = failures(runs)
    lines += ["## Runs that failed a check", ""] + (failed or ["None."]) + [""]
    pngs = charts(runs, out_dir / "charts")
    if pngs:
        lines += ["## Charts", ""] + [f"![{p.stem}](charts/{p.name})" for p in pngs] + [""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if not args:
        print("usage: python3 bench/report.py RESULTS_DIR [RESULTS_DIR...]", file=sys.stderr)
        return 2
    dirs = [pathlib.Path(a) for a in args]
    for d in dirs:
        if not (d / "runs.jsonl").exists():
            print(f"{d}: no runs.jsonl", file=sys.stderr)
            return 1
    replaced: list[str] = []
    runs = load(dirs, replaced)
    out = dirs[0] / "report.md"
    out.write_text(render(runs, dirs[0], replaced), encoding="utf-8")
    print(f"wrote {out} ({len(runs)} runs)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
