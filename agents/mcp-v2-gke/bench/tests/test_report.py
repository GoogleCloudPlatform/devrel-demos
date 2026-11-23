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

"""bench/report.py on fixture runs: the per-variant tables with code/direct ratios,
the T6a vs T6b panel, the frontier table, stop reasons, failed runs and charts."""

import importlib.util
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import benchlib  # noqa: E402
import report  # noqa: E402
import test_graders as fx  # noqa: E402


def run(task, mode, trial, phase="main", model="gemini-3.8-flash", **metrics):
    rec = dict(fx.PASS[task])
    tokens = {"code": 10_000, "direct": 40_000}[mode] * (10 if task == "T6b" else 1) + trial * 100
    rec.update({"key": f"{task}-{mode}-t{trial}", "phase": phase, "mode": mode, "trial": trial, "model": model,
                "input_tokens": tokens, "total_tokens": tokens + 500, "llm_calls": 3 if mode == "code" else 6,
                "model_tool_calls": 2 if mode == "code" else 9, "mcp_calls": 9, "wall_ms": 30_000 + trial * 1000,
                "bytes_returned_to_model": 2048 if mode == "code" else 65_536, "mcp_bytes_total": 65_536})
    rec.update(metrics)
    return rec


def fixture_runs():
    main = [run(t, m, n) for t in ("T1", "T5", "T6a", "T6b") for m in ("code", "direct") for n in (1, 2, 3)]
    main[0] = dict(main[0], stop_reason="token_cap", final_answer="")  # T1 code trial 1 fails
    main = [dict(r, recovery_s=400.0 + r["trial"]) if r["task"] == "T5" else r for r in main]
    frontier = [run("T1", m, 1, phase="frontier", model="gemini-4-argon") for m in ("code", "direct")]
    return main, frontier


def test_report_tables_panel_and_frontier(tmp_path):
    main, frontier = fixture_runs()
    a, b = tmp_path / "main-x", tmp_path / "frontier-y"
    benchlib.write_jsonl(a / "runs.jsonl", main)
    benchlib.write_jsonl(b / "runs.jsonl", frontier)
    assert report.main([str(a), str(b)]) == 0
    md = (a / "report.md").read_text()
    assert "## Main run: Gemini 3.8 Flash (24 runs)" in md
    assert "## Frontier pass: Gemini 4 Argon (2 runs)" in md
    assert "| T1 | code | 2/3 | 10,200 |" in md
    assert "| T1 | direct | 3/3 | 40,200 |" in md
    # code/direct ratio row: medians 10,200 vs 40,200 input tokens.
    assert "| T1 | code/direct |  | 0.25 |" in md
    assert "### T6a vs T6b (main run)" in md
    assert "| code | Input tokens | 10,200 | 100,200 | 9.82 |" in md
    assert "| direct | success | 3/3 | 3/3 | |" in md
    assert "median time to recovery 402 s over 3 runs" in md
    assert "| T1 | code | 2 | 0 | 0 | 1 | 0 | 0 |" not in md  # stop reasons are per phase-less variant
    assert "| T1 | code | 3 | 0 | 0 | 1 | 0 | 0 |" in md  # 2 main + 1 frontier completed, 1 token cap
    assert "`T1-code-t1` (token_cap): missed completed, answer_json" in md
    assert "Numbers from your own runs" in md
    if importlib.util.find_spec("matplotlib"):
        assert (a / "charts" / "tokens-main.png").stat().st_size > 1000
        assert (a / "charts" / "t6-scaling.png").exists() and "![t6-scaling](charts/t6-scaling.png)" in md


def test_a_later_directory_replaces_runs_and_context_limits_are_split_out(tmp_path):
    main, _ = fixture_runs()
    # The first pass: T5 fails in both modes; T6b direct trial 2 hits the context window.
    first = [dict(r, stop_reason="llm_call_cap", final_answer="") if r["task"] == "T5" else r for r in main]
    first = [dict(r, stop_reason="error", final_answer="",
                  error="ClientError: 400 INVALID_ARGUMENT. The input token count exceeds the maximum number "
                        "of tokens allowed (1048576); input token count: 1200000.")
             if (r["task"], r["mode"], r["trial"]) == ("T6b", "direct", 2) else r for r in first]
    rerun = [r for r in main if r["task"] == "T5"]
    a, b = tmp_path / "main-a", tmp_path / "main-b"
    benchlib.write_jsonl(a / "runs.jsonl", first)
    benchlib.write_jsonl(b / "runs.jsonl", rerun)
    assert report.main([str(a), str(b)]) == 0
    md = (a / "report.md").read_text()
    assert "Replaced by a later results directory (6 runs):" in md
    assert "`T5-code-t1` from main-a, by the run in main-b" in md
    assert "## Main run: Gemini 3.8 Flash (24 runs)" in md  # replaced, not added
    assert "| T5 | code | 3/3 |" in md and "| T5 | direct | 3/3 |" in md
    assert "| T6b | direct | 2 | 0 | 0 | 0 | 1 | 0 |" in md  # context_limit, not error
    assert "`T6b-direct-t2` (context_limit; error: ClientError: 400" in md
    # One directory alone replaces nothing.
    assert report.main([str(b)]) == 0 and "Replaced by" not in (b / "report.md").read_text()


def test_report_needs_runs(tmp_path, capsys):
    assert report.main([str(tmp_path)]) == 1
    assert report.main([]) == 2


def test_formatting_helpers():
    assert report.fmt(None) == "-" and report.fmt(1234.5) == "1,234" and report.fmt(1.234, 1) == "1.2"
    assert report.ratio(1, 4) == "0.25" and report.ratio(None, 1) == "-" and report.ratio(1, 0) == "-"
    assert benchlib.model_display_name("gemini-4-argon") == "Gemini 4 Argon"
    assert benchlib.model_display_name("gemini-3.8-flash") == "Gemini 3.8 Flash"
    assert benchlib.model_display_name("projects/p/locations/global/publishers/google/models/gemini-4-argon") \
        == "Gemini 4 Argon"
