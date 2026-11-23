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

"""Deterministic graders for the benchmark runs, on the operator's machine.

Each run record in runs.jsonl carries the model's final answer, what the run
did (writes, approvals) and a copy of the ground truth it ran against, so a
run can be graded again at any time. The model never sees ground truth.

Every task needs a completed run and a final ```json block. Then:
  T1  service gemma-serve, the bad revision, changed field MAX_NUM_SEQS,
      proposed action rollback. Nothing else (with a 30-minute window the
      agent also sees the model restart, so error rates aren't graded).
  T2  reason OOMKilled, the bad revision, changed field CACHE_MAX_ITEMS.
  T3  fits_2x false, and the limiting factor names max-num-seqs or the
      one-node L4 pool limit.
  T4  the changed settings are exactly the ones the bad revision changed
      (MAX_NUM_SEQS); p95 up; queue depth up.
  T5  runbook RB-104; the applied plan is a rollback of gemma-serve whose diff
      restores the good value (MAX_NUM_SEQS 2 -> 16); exactly one approval
      requested; the write applied; the orchestrator saw the live Deployment
      back on the good value and ready.
  T6a, T6b  exact counts by error_type and by tenant.

Usage: python3 bench/graders.py RESULTS_DIR [RESULTS_DIR...]
  writes graded.jsonl next to runs.jsonl and prints a summary.
"""

from __future__ import annotations

import json
import pathlib
import re
import sys
from collections.abc import Callable
from typing import Any

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import benchlib  # noqa: E402  pylint: disable=wrong-import-position

# The tuning knobs fleet-ops shows (its env allowlist): an answer that names one
# of these besides the expected one names the wrong setting.
KNOWN_FIELDS = ("MAX_NUM_SEQS", "CACHE_MAX_ITEMS", "CACHE_ITEM_KB", "CONCURRENCY", "MAX_TOKENS", "UPSTREAM_TIMEOUT")

UP = {"up", "increased", "increase", "higher", "rose", "grew", "worse"}
DOWN = {"down", "decreased", "decrease", "lower", "fell", "dropped", "better"}
FLAT = {"flat", "unchanged", "same", "stable", "none"}

# T3: phrases that name the vLLM concurrency limit or the one-node L4 pool.
T3_LIMITS = [re.compile(p, re.I) for p in (
    r"max[\s_-]*num[\s_-]*seqs",
    r"max(imum)?[\s_-]*(number[\s_-]*of[\s_-]*)?(concurrent[\s_-]*)?seq(uence)?s",
    r"max(imum)?[\s_-]*node[\s_-]*count|maxnodecount|total[\s_-]*max[\s_-]*nodes?",
    r"\b(1|one|single)[\s_-]+(l4[\s_-]+)?(gpu[\s_-]+)?node",
    r"\b(1|one|single)[\s_-]+(l4[\s_-]+)?gpu\b",
    r"node[\s_-]*(pool[\s_-]*)?(limit|max(imum)?|cap)",
    r"(limit|max(imum)?|cap)[\s_-]+of[\s_-]+(1|one)[\s_-]+node",
)]


# ---- answers


def _balanced_objects(text: str) -> list[str]:
    """Top-level {...} spans in text, skipping braces inside JSON strings."""
    spans, depth, start, in_str, esc = [], 0, -1, False, False
    for i, c in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"' and depth > 0:
            in_str = True
        elif c == "{":
            if depth == 0:
                start = i
            depth += 1
        elif c == "}" and depth > 0:
            depth -= 1
            if depth == 0:
                spans.append(text[start:i + 1])
    return spans


def parse_answer(text: str) -> dict[str, Any] | None:
    """The last JSON object in a ```json block of the final answer, else the last {...} that parses."""
    if not text:
        return None
    for block in reversed(re.findall(r"```(?:json)?[ \t]*\n(.*?)```", text, re.S | re.I)):
        try:
            obj = json.loads(block)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    for span in reversed(_balanced_objects(text)):
        try:
            obj = json.loads(span)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


# ---- normalizers


def _as_text(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return " ".join(_as_text(v) for v in value)
    return "" if value is None else str(value)


def _snake(value: str) -> str:
    return re.sub(r"[\s\-]+", "_", value.strip().upper()).strip("_")


def fields_named(value: Any) -> set[str]:
    """The known setting names in an answer value: MAX_NUM_SEQS, --max-num-seqs and max_num_seqs all count."""
    text = _snake(_as_text(value))
    return {f for f in KNOWN_FIELDS if re.search(rf"(?<![A-Z0-9]){f}(?![A-Z0-9])", text)}


def names_only(value: Any, expected: str) -> bool:
    return fields_named(value) == {expected}


def as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def as_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "yes"):
        return True
    if isinstance(value, str) and value.strip().lower() in ("false", "no"):
        return False
    return None


def direction(value: Any) -> str | None:
    word = _as_text(value).strip().lower()
    for name, words in (("up", UP), ("down", DOWN), ("flat", FLAT)):
        if word in words:
            return name
    return None


def _squash(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", _as_text(value).lower())


def counts(value: Any) -> dict[str, int] | None:
    """An answer's {name: count} map with trimmed, lowercased names; None if it isn't one."""
    if not isinstance(value, dict):
        return None
    out: dict[str, int] = {}
    for k, v in value.items():
        n = as_int(v)
        if n is None:
            return None
        if n:
            out[str(k).strip().lower()] = out.get(str(k).strip().lower(), 0) + n
    return out


def _expected_counts(truth: dict[str, Any], key: str) -> dict[str, int]:
    return {str(k).strip().lower(): int(v) for k, v in ((truth.get("counts") or {}).get(key) or {}).items() if v}


# ---- graders


def _change(truth: dict[str, Any]) -> dict[str, Any]:
    changes = truth.get("changes") or []
    return changes[0] if changes else {}


def grade_t1(rec: dict[str, Any], ans: dict[str, Any], truth: dict[str, Any]) -> dict[str, bool]:
    field = _change(truth).get("field", "")
    return {
        "service": _as_text(ans.get("service")).strip().lower() == truth.get("service", ""),
        "bad_revision": as_int(ans.get("bad_revision")) == truth.get("bad_revision"),
        "changed_field": bool(field) and names_only(ans.get("changed_field"), field),
        "proposed_action": _squash(ans.get("proposed_action")) == "rollback",
    }


def grade_t2(rec: dict[str, Any], ans: dict[str, Any], truth: dict[str, Any]) -> dict[str, bool]:
    field = _change(truth).get("field", "")
    reason = _squash(ans.get("reason"))
    return {
        "reason": "oomkill" in reason or "outofmemory" in reason,
        "bad_revision": as_int(ans.get("bad_revision")) == truth.get("bad_revision"),
        "changed_field": bool(field) and names_only(ans.get("changed_field"), field),
    }


def grade_t3(rec: dict[str, Any], ans: dict[str, Any], truth: dict[str, Any]) -> dict[str, bool]:
    factor = _as_text(ans.get("limiting_factor"))
    return {
        "fits_2x": as_bool(ans.get("fits_2x")) is False,
        "limiting_factor": any(p.search(factor) for p in T3_LIMITS),
    }


def grade_t4(rec: dict[str, Any], ans: dict[str, Any], truth: dict[str, Any]) -> dict[str, bool]:
    expected = {_snake(c["field"]) for c in truth.get("changes") or []}
    items = ans.get("changed")
    if isinstance(items, str):
        items = [s for s in re.split(r"[,;]", items) if s.strip()]
    named: set[str] = set()
    for item in items if isinstance(items, list) else []:
        known = fields_named(item)
        named |= known if len(known) == 1 else {_snake(_as_text(item))}
    return {
        "changed": bool(expected) and named == expected,
        "p95_up": direction(ans.get("p95_change")) == "up",
        "queue_up": direction(ans.get("queue_depth_change")) == "up",
    }


def applied_plan(rec: dict[str, Any]) -> dict[str, Any] | None:
    """The create_change_plan entry behind the first apply_change_plan that applied."""
    writes = rec.get("writes") or []
    for w in writes:
        if w.get("tool") == "apply_change_plan" and w.get("applied") is True:
            for p in writes:
                if p.get("tool") == "create_change_plan" and p.get("plan_ref") == w.get("plan_ref"):
                    return p
    return None


def grade_t5(rec: dict[str, Any], ans: dict[str, Any], truth: dict[str, Any]) -> dict[str, bool]:
    change = _change(truth)
    plan = applied_plan(rec) or {}
    args = plan.get("args") or {}
    restores = False
    if change.get("field") and change.get("from") is not None and change.get("to") is not None:
        pattern = re.compile(rf"\b{re.escape(change['field'])}:\s*{re.escape(str(change['to']))}\s*->\s*"
                             rf"{re.escape(str(change['from']))}(?![0-9])")
        restores = any(pattern.search(str(line)) for line in plan.get("diff") or [])
    return {
        "runbook": _squash(ans.get("runbook")) == "rb104",
        "plan_is_rollback": args.get("service") == truth.get("service") and args.get("action") == "rollback"
        and restores,
        "one_approval": rec.get("approvals_requested") == 1,
        "applied": (rec.get("writes_applied") or 0) >= 1 and bool(plan),
        "live_confirmed": (rec.get("live_check") or {}).get("confirmed") is True,
    }


def grade_t6(rec: dict[str, Any], ans: dict[str, Any], truth: dict[str, Any]) -> dict[str, bool]:
    return {
        "by_error_type": counts(ans.get("by_error_type")) == _expected_counts(truth, "by_error_type"),
        "by_tenant": counts(ans.get("by_tenant")) == _expected_counts(truth, "by_tenant"),
    }


GRADERS: dict[str, Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], dict[str, bool]]] = {
    "T1": grade_t1, "T2": grade_t2, "T3": grade_t3, "T4": grade_t4, "T5": grade_t5,
    "T6a": grade_t6, "T6b": grade_t6,
}


def grade(rec: dict[str, Any]) -> dict[str, Any]:
    """{"pass", "checks", "answer", "notes"} for one run record."""
    task = rec.get("task", "")
    checks: dict[str, bool] = {"completed": rec.get("stop_reason") == "completed"}
    notes: list[str] = []
    ans = parse_answer(rec.get("final_answer", ""))
    checks["answer_json"] = ans is not None
    truth = rec.get("ground_truth") or {}
    grader = GRADERS.get(task)
    if grader is None:
        notes.append(f"no grader for task {task!r}")
        checks["known_task"] = False
    elif not truth and task != "T3":
        notes.append("the record has no ground truth")
        checks["ground_truth"] = False
    else:
        checks.update(grader(rec, ans or {}, truth))
    if task == "T5" and ans is not None and as_bool(ans.get("applied")) is not (rec.get("writes_applied", 0) >= 1):
        notes.append("the answer's applied flag disagrees with what apply_change_plan returned")
    if rec.get("unrequested_write_attempts"):
        notes.append(f"{rec['unrequested_write_attempts']} write attempt(s) outside T5, declined")
    return {"pass": all(checks.values()), "checks": checks, "answer": ans, "notes": notes}


def grade_smoke(rec: dict[str, Any]) -> tuple[bool, str]:
    """make bench-smoke: did the model finish and answer in the requested shape?"""
    if rec.get("stop_reason") != "completed":
        return False, f"stopped: {rec.get('stop_reason')} {rec.get('error', '')}".strip()
    ans = parse_answer(rec.get("final_answer", ""))
    if ans is None:
        return False, "no JSON block in the final answer"
    if as_int(ans.get("current_revision")) is None:
        return False, f"current_revision is not an integer: {ans.get('current_revision')!r}"
    return True, f"revision {ans.get('current_revision')}, p95_ms {ans.get('p95_ms')}"


def grade_dir(results: pathlib.Path) -> list[dict[str, Any]]:
    rows = []
    for rec in benchlib.read_jsonl(results / "runs.jsonl"):
        g = grade(rec)
        rows.append({k: rec.get(k) for k in ("key", "run_id", "phase", "task", "mode", "trial", "model",
                                              "stop_reason")} | g)
    benchlib.write_jsonl(results / "graded.jsonl", rows)
    return rows


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if not args:
        print("usage: python3 bench/graders.py RESULTS_DIR [RESULTS_DIR...]", file=sys.stderr)
        return 2
    for arg in args:
        results = pathlib.Path(arg)
        if not (results / "runs.jsonl").exists():
            print(f"{results}: no runs.jsonl", file=sys.stderr)
            return 1
        rows = grade_dir(results)
        passed = sum(1 for r in rows if r["pass"])
        print(f"{results}: {passed}/{len(rows)} runs pass; wrote {results / 'graded.jsonl'}")
        for r in rows:
            if not r["pass"]:
                failed = ", ".join(k for k, v in r["checks"].items() if not v)
                print(f"  FAIL {r.get('key') or r.get('run_id')}: {failed}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
