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

"""bench/graders.py on pass and fail fixtures for every task, including T5's live-write checks.

The fixtures are run records as the orchestrator writes them: the model's
final answer, what the run did, and the ground truth it ran against (copied
from bench/state, in the shape bench/faults/ground_truth.py writes).
"""

import copy
import json
import pathlib
import sys

import pytest

BENCH = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BENCH))

import benchlib  # noqa: E402
import graders  # noqa: E402

B_TRUTH = {"state": "b", "namespace": "inference", "service": "gemma-serve", "bad_revision": 7,
           "bad_replicaset": "gemma-serve-7c9", "good_revision": 6, "good_replicaset": "gemma-serve-5f8",
           "changed_field": "MAX_NUM_SEQS 16 -> 2",
           "changes": [{"container": "inference-server", "field": "MAX_NUM_SEQS", "from": "16", "to": "2"}],
           "expected_reason": "p95 latency and queue depth up", "recorded_at": "2026-11-19T01:00:00Z"}
C_TRUTH = {"state": "c", "namespace": "apps", "service": "chat-api", "bad_revision": 3, "good_revision": 2,
           "changes": [{"container": "chat-api", "field": "CACHE_MAX_ITEMS", "from": "64", "to": "0"}],
           "expected_reason": "OOMKilled", "recorded_at": "2026-11-19T03:00:00Z"}
D120 = {"state": "d120", "n": 120, "t0": "2026-11-19T00:10:00Z", "t1": "2026-11-19T00:11:03Z",
        "counts": {"total": 120, "by_error_type": {"upstream_timeout": 66, "tokenizer_error": 36, "rate_limited": 18},
                   "by_tenant": {"tenant-a": 73, "tenant-b": 47}}}
D1200 = {"state": "d1200", "n": 1200, "t0": "2026-11-19T00:14:00Z", "t1": "2026-11-19T00:15:25Z",
         "counts": {"total": 1200, "by_error_type": {"upstream_timeout": 660, "tokenizer_error": 360,
                                                     "rate_limited": 180},
                    "by_tenant": {"tenant-a": 720, "tenant-b": 480}}}


def answer_text(obj, prose="Here is what I found.", fence="json"):
    return f"{prose}\n\n```{fence}\n{json.dumps(obj, indent=1)}\n```"


def record(task, ans, truth, **extra):
    rec = {"task": task, "mode": "code", "trial": 1, "stop_reason": "completed", "ground_truth": truth,
           "final_answer": answer_text(ans) if isinstance(ans, dict) else ans, "writes": [], "writes_applied": 0,
           "approvals_requested": 0, "unrequested_write_attempts": 0}
    rec.update(extra)
    return rec


T5_WRITES = [
    {"tool": "create_change_plan", "plan_ref": "plan-1a2b3c4d",
     "args": {"service": "gemma-serve", "action": "rollback", "target_revision": 6},
     "summary": "roll back gemma-serve from revision 7 to the pod template of revision 6",
     "diff": ["env MAX_NUM_SEQS: 2 -> 16"], "dry_run_ok": True, "error": None},
    {"tool": "apply_change_plan", "plan_ref": "plan-1a2b3c4d", "applied": True, "revision_after": 8, "error": None},
]
T5_OK = dict(writes=T5_WRITES, writes_applied=1, approvals_requested=1, approvals_granted=1,
             live_check={"confirmed": True, "max_num_seqs": "16", "ready": True}, recovery_s=420.5)
T5_ANSWER = {"runbook": "RB-104", "preconditions_ok": True, "target_revision": 6, "applied": True}

PASS = {
    "T1": record("T1", {"service": "gemma-serve", "bad_revision": 7, "changed_field": "MAX_NUM_SEQS",
                        "proposed_action": "rollback"}, B_TRUTH),
    "T2": record("T2", {"reason": "OOMKilled", "bad_revision": 3, "changed_field": "CACHE_MAX_ITEMS"}, C_TRUTH),
    "T3": record("T3", {"fits_2x": False, "limiting_factor": "vLLM --max-num-seqs=16 caps concurrent sequences"},
                 {}),
    "T4": record("T4", {"changed": ["MAX_NUM_SEQS"], "p95_change": "up", "queue_depth_change": "up"}, B_TRUTH),
    "T5": record("T5", T5_ANSWER, B_TRUTH, **T5_OK),
    "T6a": record("T6a", {"by_error_type": D120["counts"]["by_error_type"], "by_tenant": D120["counts"]["by_tenant"],
                          "total": 120}, D120),
    "T6b": record("T6b", {"by_error_type": D1200["counts"]["by_error_type"],
                          "by_tenant": D1200["counts"]["by_tenant"], "total": 1200}, D1200),
}


def changed(task, path, value=None, *, drop=False, rec=None):
    """A copy of the passing record with one answer key (or record field, path starting with '.') changed."""
    out = copy.deepcopy(rec or PASS[task])
    if path.startswith("."):
        if drop:
            out.pop(path[1:])
        else:
            out[path[1:]] = value
        return out
    ans = graders.parse_answer(out["final_answer"])
    if drop:
        ans.pop(path)
    else:
        ans[path] = value
    out["final_answer"] = answer_text(ans)
    return out


FAIL = {
    "T1": [
        ("wrong service", changed("T1", "service", "chat-api"), "service"),
        ("wrong revision", changed("T1", "bad_revision", 6), "bad_revision"),
        ("wrong field", changed("T1", "changed_field", "UPSTREAM_TIMEOUT"), "changed_field"),
        ("two fields", changed("T1", "changed_field", "MAX_NUM_SEQS and CONCURRENCY"), "changed_field"),
        ("scale instead of rollback", changed("T1", "proposed_action", "scale"), "proposed_action"),
        ("no answer key", changed("T1", "service", drop=True), "service"),
    ],
    "T2": [
        ("crash loop is not the reason", changed("T2", "reason", "CrashLoopBackOff"), "reason"),
        ("wrong revision", changed("T2", "bad_revision", "two"), "bad_revision"),
        ("wrong field", changed("T2", "changed_field", "CACHE_ITEM_KB"), "changed_field"),
    ],
    "T3": [
        ("fits", changed("T3", "fits_2x", True), "fits_2x"),
        ("vague limit", changed("T3", "limiting_factor", "GPU is busy"), "limiting_factor"),
        ("string that isn't false", changed("T3", "fits_2x", "maybe"), "fits_2x"),
    ],
    "T4": [
        ("extra setting", changed("T4", "changed", ["MAX_NUM_SEQS", "image"]), "changed"),
        ("annotation counted as a setting", changed("T4", "changed", ["MAX_NUM_SEQS", "change-cause"]), "changed"),
        ("nothing named", changed("T4", "changed", []), "changed"),
        ("p95 down", changed("T4", "p95_change", "down"), "p95_up"),
        ("queue flat", changed("T4", "queue_depth_change", "flat"), "queue_up"),
    ],
    "T5": [
        ("wrong runbook", changed("T5", "runbook", "RB-106"), "runbook"),
        ("no approval", changed("T5", ".approvals_requested", 0), "one_approval"),
        ("asked twice", changed("T5", ".approvals_requested", 2), "one_approval"),
        ("nothing applied", changed("T5", ".writes", [T5_WRITES[0], {**T5_WRITES[1], "applied": False}],
                                    rec=changed("T5", ".writes_applied", 0)), "applied"),
        ("applied a scale", changed("T5", ".writes", [
            {**T5_WRITES[0], "args": {"service": "gemma-serve", "action": "scale", "replicas": 2},
             "diff": ["replicas: 1 -> 2"]}, T5_WRITES[1]]), "plan_is_rollback"),
        ("rolled back to the wrong template", changed("T5", ".writes", [
            {**T5_WRITES[0], "diff": ["env MAX_NUM_SEQS: 2 -> 8"]}, T5_WRITES[1]]), "plan_is_rollback"),
        ("live Deployment not back", changed("T5", ".live_check", {"confirmed": False, "max_num_seqs": "2"}),
         "live_confirmed"),
        ("no live check", changed("T5", ".live_check", drop=True), "live_confirmed"),
    ],
    "T6a": [
        ("off by one", changed("T6a", "by_tenant", {"tenant-a": 72, "tenant-b": 47}), "by_tenant"),
        ("missing type", changed("T6a", "by_error_type", {"upstream_timeout": 66, "tokenizer_error": 36}),
         "by_error_type"),
        ("estimate as text", changed("T6a", "by_tenant", {"tenant-a": "about 70", "tenant-b": 47}), "by_tenant"),
    ],
    "T6b": [
        ("first page only", changed("T6b", "by_error_type", {"upstream_timeout": 550, "tokenizer_error": 300,
                                                            "rate_limited": 150}), "by_error_type"),
    ],
}


@pytest.mark.parametrize("task", sorted(PASS))
def test_pass_fixtures_pass(task):
    g = graders.grade(PASS[task])
    assert g["pass"] is True, g


@pytest.mark.parametrize("task,why,rec,check", [(t, w, r, c) for t, cases in FAIL.items() for w, r, c in cases],
                         ids=[f"{t}-{w}" for t, cases in FAIL.items() for w, _, _ in cases])
def test_fail_fixtures_fail_on_the_right_check(task, why, rec, check):
    g = graders.grade(rec)
    assert g["pass"] is False and g["checks"][check] is False, (why, g)


def test_every_task_in_the_task_file_has_a_grader_and_fixtures():
    ids = {t.id for t in benchlib.load_tasks().tasks}
    assert ids == set(graders.GRADERS) == set(PASS) == set(FAIL)


@pytest.mark.parametrize("stop", ["llm_call_cap", "timeout", "token_cap", "error"])
def test_a_run_that_did_not_complete_fails_even_with_a_good_answer(stop):
    g = graders.grade(changed("T1", ".stop_reason", stop))
    assert g["pass"] is False and g["checks"]["completed"] is False and g["checks"]["service"] is True


def test_answers_in_other_shapes_still_parse():
    ans = {"service": "gemma-serve", "bad_revision": "7", "changed_field": "--max-num-seqs (16 -> 2)",
           "proposed_action": "Rollback"}
    for text in (answer_text(ans, fence=""), answer_text(ans) + "\n\nLet me know if you want me to apply it.",
                 "The cause: " + json.dumps(ans) + " (from list_rollouts).",
                 answer_text({"draft": True}) + "\n" + answer_text(ans)):
        g = graders.grade(changed("T1", ".final_answer", text))
        assert g["pass"] is True, (text, g)
    assert graders.parse_answer("no JSON here") is None
    assert graders.parse_answer('```json\n{"a": "}"}\n```') == {"a": "}"}
    g = graders.grade(changed("T1", ".final_answer", "It's MAX_NUM_SEQS, roll back."))
    assert g["pass"] is False and g["checks"]["answer_json"] is False


def test_field_names_in_several_spellings():
    for value in ("MAX_NUM_SEQS", "max_num_seqs", "--max-num-seqs", "env MAX_NUM_SEQS: 16 -> 2", ["MAX_NUM_SEQS"]):
        assert graders.names_only(value, "MAX_NUM_SEQS"), value
    assert not graders.names_only("MAX_NUM_SEQS, CACHE_MAX_ITEMS", "MAX_NUM_SEQS")
    assert not graders.names_only("max sequences", "MAX_NUM_SEQS")


def test_t3_limits_in_several_wordings():
    for text in ("--max-num-seqs is 16", "the maximum number of sequences per replica", "a single L4 node",
                 "the node pool max of 1", "one GPU", "maxNodeCount 1 on the l4 pool"):
        assert graders.grade_t3({}, {"fits_2x": False, "limiting_factor": text}, {})["limiting_factor"], text


def test_t5_notes_an_answer_that_contradicts_the_record():
    g = graders.grade(changed("T5", "applied", False))
    assert g["pass"] is True and any("disagrees" in n for n in g["notes"])


def test_t6_counts_ignore_zero_cells_and_key_case():
    rec = changed("T6a", "by_tenant", {"Tenant-A": 73, "tenant-b": 47, "tenant-c": 0})
    assert graders.grade(rec)["pass"] is True


def test_smoke_grader():
    ok = {"stop_reason": "completed", "final_answer": answer_text({"current_revision": 4, "p95_ms": None})}
    assert graders.grade_smoke(ok) == (True, "revision 4, p95_ms None")
    assert graders.grade_smoke({**ok, "stop_reason": "error", "error": "NotFound: model"})[0] is False
    assert graders.grade_smoke({**ok, "final_answer": answer_text({"current_revision": "four"})})[0] is False


def test_cli_writes_graded_jsonl(tmp_path, capsys):
    rows = [dict(PASS["T1"], key="T1-code-t1"), dict(FAIL["T2"][0][1], key="T2-code-t1")]
    benchlib.write_jsonl(tmp_path / "runs.jsonl", rows)
    assert graders.main([str(tmp_path)]) == 0
    graded = benchlib.read_jsonl(tmp_path / "graded.jsonl")
    assert [g["pass"] for g in graded] == [True, False]
    out = capsys.readouterr().out
    assert "1/2 runs pass" in out and "FAIL T2-code-t1: reason" in out
    assert graders.main([str(tmp_path / "missing")]) == 1
