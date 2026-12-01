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

"""Tests for bench/faults/ground_truth.py, on kubectl JSON fixtures.

fixtures/logs_log_burst_120.txt is real output of the loadgen binary:
  go run ./cmd/loadgen --burst-logs=120 --burst-id=log-burst-120-20261116-180000 \
    --burst-rate=0 --summary-file=summary.json
and the summary line it wrote is the termination message in
fixtures/pods_log_burst_120.json. Regenerate both if the burst format changes.
"""
import copy
import io
import json
import pathlib
import subprocess
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
SCRIPT = HERE.parent / "faults" / "ground_truth.py"
sys.path.insert(0, str(SCRIPT.parent))

import ground_truth as gt  # noqa: E402

COUNTS_120 = {
    "total": 120,
    "by_error_type": {"upstream_timeout": 66, "tokenizer_error": 36, "rate_limited": 18},
    "by_tenant": {"tenant-a": 73, "tenant-b": 47},
    "by_type_and_tenant": {
        "upstream_timeout": {"tenant-a": 40, "tenant-b": 26},
        "tokenizer_error": {"tenant-a": 22, "tenant-b": 14},
        "rate_limited": {"tenant-a": 11, "tenant-b": 7},
    },
}


def load(name):
    return json.loads((FIXTURES / name).read_text())


def logs_120():
    return (FIXTURES / "logs_log_burst_120.txt").read_text()


# ---- rollout


def test_rollout_model_server_state_b():
    truth = gt.rollout_truth(load("rs_gemma_serve.json"), "b", "inference", "gemma-serve",
                             expect_field="MAX_NUM_SEQS", expected_reason="p95 latency and queue depth up",
                             recorded_at="T")
    assert truth["bad_revision"] == 2
    assert truth["good_revision"] == 1
    assert truth["bad_change_cause"] == "tune batching for lower latency"
    assert truth["changed_field"] == "MAX_NUM_SEQS 16 -> 2"
    assert truth["changes"] == [{"container": "inference-server", "field": "MAX_NUM_SEQS", "from": "16", "to": "2"}]


def test_rollout_newest_revision_is_bad():
    truth = gt.rollout_truth(load("rs_chat_api.json"), "c", "apps", "chat-api",
                             expect_field="CACHE_MAX_ITEMS", expected_reason="OOMKilled", recorded_at="T")
    assert truth == {
        "state": "c",
        "namespace": "apps",
        "service": "chat-api",
        "bad_revision": 2,
        "bad_replicaset": "chat-api-7d9c5b8f6d",
        "bad_change_cause": "raise cache size for hit rate",
        "good_revision": 1,
        "good_replicaset": "chat-api-5f6b7c9d84",
        "changed_field": "CACHE_MAX_ITEMS 64 -> 0",
        "changes": [{"container": "chat-api", "field": "CACHE_MAX_ITEMS", "from": "64", "to": "0"}],
        "expected_reason": "OOMKilled",
        "recorded_at": "T",
    }


def test_rollout_after_reset_and_second_injection():
    # A rollback gives the good ReplicaSet a new revision (3), and injecting the
    # fault again brings the bad ReplicaSet back as revision 4.
    truth = gt.rollout_truth(load("rs_chat_api_reinjected.json"), "c", "apps", "chat-api",
                             expect_field="CACHE_MAX_ITEMS")
    assert (truth["bad_revision"], truth["good_revision"]) == (4, 3)
    assert truth["changed_field"] == "CACHE_MAX_ITEMS 64 -> 0"
    assert "expected_reason" not in truth


def test_rollout_needs_two_revisions():
    rs = load("rs_chat_api.json")
    rs["items"] = rs["items"][:1]
    with pytest.raises(gt.GroundTruthError, match="1 revision"):
        gt.rollout_truth(rs, "c", "apps", "chat-api")


def test_rollout_fails_when_the_expected_field_did_not_change():
    with pytest.raises(gt.GroundTruthError, match="expected MAX_NUM_SEQS to change"):
        gt.rollout_truth(load("rs_chat_api.json"), "c", "apps", "chat-api", expect_field="MAX_NUM_SEQS")


def test_rollout_reports_other_changes_but_names_the_expected_one(capsys):
    rs = load("rs_chat_api.json")
    bad = rs["items"][0]["spec"]["template"]["spec"]["containers"][0]
    bad["image"] = bad["image"].replace(":abc1234", ":def5678")
    del bad["env"][2]  # CACHE_ITEM_KB
    truth = gt.rollout_truth(rs, "c", "apps", "chat-api", expect_field="CACHE_MAX_ITEMS")
    assert truth["changed_field"] == "CACHE_MAX_ITEMS 64 -> 0"
    assert {gt.describe(c) for c in truth["changes"]} == {
        "image us-central1-docker.pkg.dev/example-project/mcp-v2/fleet:abc1234 -> "
        "us-central1-docker.pkg.dev/example-project/mcp-v2/fleet:def5678",
        "CACHE_ITEM_KB 256 -> <unset>",
        "CACHE_MAX_ITEMS 64 -> 0",
    }
    assert "also changes" in capsys.readouterr().err


def test_rollout_identical_templates_fail():
    rs = load("rs_chat_api.json")
    rs["items"][0]["spec"] = copy.deepcopy(rs["items"][1]["spec"])
    with pytest.raises(gt.GroundTruthError, match="same images and env"):
        gt.rollout_truth(rs, "c", "apps", "chat-api")


# ---- burst


def test_burst_counts_window_and_summary():
    truth = gt.burst_truth(logs_120(), load("job_log_burst_120.json"), load("pods_log_burst_120.json"), 120,
                           recorded_at="T")
    assert truth == {
        "state": "d120",
        "namespace": "apps",
        "job": "log-burst-120-20261116-180000",
        "burst_id": "log-burst-120-20261116-180000",
        "n": 120,
        "t0": "2026-11-16T17:59:33Z",
        "t1": "2026-11-16T18:00:42Z",
        "job_start": "2026-11-16T18:00:03Z",
        "job_end": "2026-11-16T18:00:12Z",
        "counts": COUNTS_120,
        "summary_source": "termination-message",
        "recorded_at": "T",
    }


def test_burst_summary_from_a_log_line():
    # Without --summary-file, the summary is the last line of the logs.
    pods = load("pods_log_burst_120.json")
    message = pods["items"][0]["status"]["containerStatuses"][0]["state"]["terminated"].pop("message")
    truth = gt.burst_truth(logs_120() + message, load("job_log_burst_120.json"), pods, 120)
    assert truth["summary_source"] == "log-line"
    assert truth["counts"] == COUNTS_120


def test_burst_without_any_summary_warns(capsys):
    pods = load("pods_log_burst_120.json")
    pods["items"][0]["status"]["containerStatuses"][0]["state"]["terminated"].pop("message")
    truth = gt.burst_truth(logs_120(), load("job_log_burst_120.json"), pods, 120)
    assert truth["summary_source"] == "none"
    assert truth["counts"] == COUNTS_120
    assert "no summary" in capsys.readouterr().err


def test_burst_summary_that_disagrees_fails():
    pods = load("pods_log_burst_120.json")
    term = pods["items"][0]["status"]["containerStatuses"][0]["state"]["terminated"]
    summary = json.loads(term["message"])
    summary["summary"]["by_tenant"]["tenant-a"] += 1
    term["message"] = json.dumps(summary)
    with pytest.raises(gt.GroundTruthError, match="summary says"):
        gt.burst_truth(logs_120(), load("job_log_burst_120.json"), pods, 120)


def test_burst_summary_with_zero_cells_still_matches():
    pods = load("pods_log_burst_120.json")
    term = pods["items"][0]["status"]["containerStatuses"][0]["state"]["terminated"]
    summary = json.loads(term["message"])
    summary["summary"]["by_error_type"]["quota_exceeded"] = 0
    term["message"] = json.dumps(summary)
    assert gt.burst_truth(logs_120(), load("job_log_burst_120.json"), pods, 120)["counts"] == COUNTS_120


@pytest.mark.parametrize("edit, match", [
    (lambda lines: lines[:-1], "found 119 lines"),
    (lambda lines: lines + lines[:1], "found 121 lines"),
    (lambda lines: [], "burst ids none"),
])
def test_burst_with_missing_or_extra_lines_fails(edit, match):
    lines = logs_120().splitlines(keepends=True)
    with pytest.raises(gt.GroundTruthError, match=match):
        gt.burst_truth("".join(edit(lines)), load("job_log_burst_120.json"), load("pods_log_burst_120.json"), 120)


def test_burst_ignores_other_log_lines():
    noisy = "panic: not really\n" + '{"severity":"INFO","component":"loadgen","message":"hi"}\n' + logs_120()
    truth = gt.burst_truth(noisy, load("job_log_burst_120.json"), load("pods_log_burst_120.json"), 120)
    assert truth["counts"] == COUNTS_120


def test_burst_job_must_be_complete():
    job = load("job_log_burst_120.json")
    del job["status"]["completionTime"]
    with pytest.raises(gt.GroundTruthError, match="has not completed"):
        gt.burst_truth(logs_120(), job, load("pods_log_burst_120.json"), 120)


# ---- jobs, fields and the command line


def test_finished_jobs():
    assert gt.finished_jobs(load("jobs_log_burst.json")) == [
        "log-burst-120-20261116-180000",
        "log-burst-1200-20261116-181500",
    ]


def test_get_field():
    assert gt.get_field({"good_revision": 3}, "good_revision") == "3"
    assert gt.get_field({"burst_id": "b"}, "burst_id") == "b"
    with pytest.raises(gt.GroundTruthError):
        gt.get_field({}, "good_revision")


def test_cli_rollout_reads_stdin():
    out = subprocess.run(
        [sys.executable, str(SCRIPT), "rollout", "--state", "c", "--namespace", "apps", "--service", "chat-api",
         "--expect-field", "CACHE_MAX_ITEMS", "--expected-reason", "OOMKilled"],
        input=(FIXTURES / "rs_chat_api.json").read_text(), capture_output=True, text=True, check=True,
    )
    truth = json.loads(out.stdout)
    assert truth["changed_field"] == "CACHE_MAX_ITEMS 64 -> 0"
    assert truth["good_revision"] == 1


def test_cli_burst():
    out = io.StringIO()
    rc = gt.main(["burst", "--n", "120", "--job", str(FIXTURES / "job_log_burst_120.json"),
                  "--pods", str(FIXTURES / "pods_log_burst_120.json")],
                 stdin=io.StringIO(logs_120()), stdout=out)
    assert rc == 0
    assert json.loads(out.getvalue())["counts"] == COUNTS_120


def test_first_change():
    state = {"changes": [{"container": "inference-server", "field": "MAX_NUM_SEQS", "from": "16", "to": "2"}]}
    assert gt.first_change(state) == "inference-server\tMAX_NUM_SEQS\t16\t2"
    unset = {"changes": [{"container": "chat-api", "field": "CACHE_MAX_ITEMS", "from": None, "to": "0"}]}
    assert gt.first_change(unset) == "chat-api\tCACHE_MAX_ITEMS\t<unset>\t0"
    with pytest.raises(gt.GroundTruthError):
        gt.first_change({"changes": []})
    out = io.StringIO()
    assert gt.main(["change"], stdin=io.StringIO(json.dumps(state)), stdout=out) == 0
    assert out.getvalue() == "inference-server\tMAX_NUM_SEQS\t16\t2\n"


def test_cli_errors_exit_1(capsys):
    assert gt.main(["get", "good_revision"], stdin=io.StringIO("not json"), stdout=io.StringIO()) == 1
    assert "not JSON" in capsys.readouterr().err
    assert gt.main(["burst", "--n", "1200", "--job", str(FIXTURES / "job_log_burst_120.json"),
                    "--pods", str(FIXTURES / "pods_log_burst_120.json")],
                   stdin=io.StringIO(logs_120()), stdout=io.StringIO()) == 1
