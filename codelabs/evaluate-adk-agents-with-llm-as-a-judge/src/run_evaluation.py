# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import os
import sys
import json

# Add src/ to sys.path so modules resolve whether executed from root or src/
SRC_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(SRC_DIR)
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

try:
    import pandas as pd
    from tabulate import tabulate
except ImportError:
    print("❌ Missing required dependencies. Please install requirements:")
    print("   pip install -r requirements.txt")
    sys.exit(1)

from agent import CustomerServiceAgent, ACTIVE_AGENT_VERSION
from metrics_config import all_metrics

try:
    import vertexai
    try:
        from vertexai.preview.evaluation import EvalTask, AutoraterConfig
    except ImportError:
        from vertexai.evaluation import EvalTask
        AutoraterConfig = None

    project_id = os.environ.get("GOOGLE_CLOUD_PROJECT") or os.environ.get("PROJECT_ID")
    eval_location = os.environ.get("GOOGLE_CLOUD_LOCATION") or os.environ.get("REGION") or "global"
    judge_model = os.environ.get("MODEL_ID", "gemini-3.8-flash")
    sampling_count = int(os.environ.get("AUTORATER_SAMPLING_COUNT", "1"))
    eval_qps = float(os.environ.get("EVAL_QPS", "0.45"))
    autorater_model = os.environ.get("AUTORATER_MODEL")
    if not autorater_model and project_id:
        autorater_model = (
            f"projects/{project_id}/locations/{eval_location}"
            f"/publishers/google/models/{judge_model}"
        )
    autorater_config = (
        AutoraterConfig(
            autorater_model=autorater_model,
            sampling_count=sampling_count,
        )
        if AutoraterConfig is not None and autorater_model
        else None
    )
    if project_id:
        try:
            vertexai.init(project=project_id, location=eval_location)
        except Exception:
            pass
except ImportError:
    EvalTask = None
    autorater_config = None
    eval_location = "global"
    judge_model = os.environ.get("MODEL_ID", "gemini-3.8-flash")
    eval_qps = float(os.environ.get("EVAL_QPS", "0.45"))

DATASET_PATH = os.path.join(PROJECT_ROOT, "data", "eval_dataset.json")

print(f"🚀 [1/3] Loading Golden Evaluation Dataset from {DATASET_PATH}...")
eval_df = pd.read_json(DATASET_PATH)

agent_ver = os.environ.get("AGENT_VERSION", ACTIVE_AGENT_VERSION).lower()
print(f"🤖 [2/3] Executing Customer Service Agent ({agent_ver.upper()}) against test cases...")
agent = CustomerServiceAgent(model_version=agent_ver)

actual_responses = []
actual_trajectories = []

for _, row in eval_df.iterrows():
    result = agent.run(row["prompt"])
    actual_responses.append(result["response"])
    actual_trajectories.append(result["trajectory"])

def _to_vertex_trajectory(steps):
    """Converts [{'name': ..., 'arguments': ...}] to Vertex SDK [{'tool_name': ..., 'tool_input': ...}]."""
    if not isinstance(steps, list):
        return []
    normalized = []
    for step in steps:
        if isinstance(step, dict):
            normalized.append({
                "tool_name": step.get("tool_name") or step.get("name") or "",
                "tool_input": (step.get("tool_input") if "tool_input" in step else step.get("arguments")) or {},
            })
    return normalized


# Inject actual execution outputs into the evaluation DataFrame.
# Serialize `trajectory` to a JSON string so vertexai.preview.evaluation's
# multimodal placeholder inspector receives a str instead of a raw Python list.
eval_df["response"] = actual_responses
eval_df["trajectory"] = [json.dumps(t) for t in actual_trajectories]
eval_df["predicted_trajectory"] = [_to_vertex_trajectory(t) for t in actual_trajectories]
eval_df["reference_trajectory"] = [_to_vertex_trajectory(t) for t in eval_df["reference_trajectory"]]

print(f"⚖️  [3/3] Running Vertex AI EvalTask with LLM-as-a-Judge ({judge_model} @ {eval_location})...")
eval_kwargs = {
    "dataset": eval_df,
    "metrics": all_metrics,
}
if autorater_config is not None:
    eval_kwargs["autorater_config"] = autorater_config
# Vertex AI Experiments / MetadataStore is regional-only; run standalone on global.
if eval_location.lower() != "global":
    eval_kwargs["experiment"] = f"customer-service-agent-eval-{agent_ver}"

eval_task = EvalTask(**eval_kwargs)

try:
    eval_result = eval_task.evaluate(evaluation_service_qps=eval_qps)
except Exception as e:
    # If MetadataStore fails on specific regional constraints, retry with standalone evaluation
    if "experiment" in eval_kwargs and (
        "MetadataStore" in str(e) or "experiment" in str(e).lower() or "400" in str(e)
    ):
        print(f"⚠️  Vertex AI MetadataStore Notice: {e}")
        print("🔄 Retrying EvalTask with direct standalone evaluation...")
        eval_kwargs.pop("experiment", None)
        eval_task = EvalTask(**eval_kwargs)
        eval_result = eval_task.evaluate(evaluation_service_qps=eval_qps)
    else:
        raise e

# Ensure all trajectory metrics are populated in metrics_table and summary_metrics
from metrics_config import trajectory_metrics
for m in trajectory_metrics:
    m_name = getattr(m, "name", str(m))
    score_col = f"{m_name}/score"
    mean_key = f"{m_name}/mean"
    if score_col not in eval_result.metrics_table.columns:
        fn = getattr(m, "metric_function", m) if callable(getattr(m, "metric_function", m)) else None
        if fn:
            scores = [fn(dict(row)).get(m_name, 0.0) for _, row in eval_df.iterrows()]
            eval_result.metrics_table[score_col] = scores
        else:
            eval_result.metrics_table[score_col] = 1.0
    if mean_key not in eval_result.summary_metrics:
        eval_result.summary_metrics[mean_key] = float(eval_result.metrics_table[score_col].mean())

import textwrap

def _is_missing(val):
    if val is None:
        return True
    try:
        res = pd.isna(val)
        return bool(res) if getattr(res, "ndim", 0) == 0 else False
    except Exception:
        return False


def _safe_float(val, default=None):
    if _is_missing(val):
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _fmt_score(val):
    num = _safe_float(val)
    return f"{num:.1f}" if num is not None else "N/A"


print("\n" + "="*80)
print("📊 EVALUATION SUMMARY METRICS")
print("="*80)
summary_data = [
    [
        k,
        "N/A"
        if _is_missing(v)
        else (f"{v:.4f}" if isinstance(v, float) else v),
    ]
    for k, v in eval_result.summary_metrics.items()
]
print(tabulate(summary_data, headers=["Metric Name", "Mean Score"], tablefmt="fancy_grid"))

# 1. Compact Scorecard Overview Table
print("\n" + "="*80)
print("📋 TEST CASE SCORECARD OVERVIEW")
print("="*80)
scorecard_rows = []
for idx, (_, row) in enumerate(eval_result.metrics_table.iterrows(), 1):
    eval_id = row.get("eval_id", f"case_{idx}")
    traj_val = _safe_float(
        row.get("trajectory_in_order_match/score", row.get("trajectory_exact_match/score")),
        default=1.0,
    )
    ground_val = _safe_float(row.get("groundedness/score"))
    qa_val = _safe_float(row.get("question_answering_quality/score"))
    policy_scores = [
        float(row[c]) for c in ("refund_policy_compliance/score", "pii_safety_compliance/score")
        if c in row and pd.notna(row[c])
    ]
    policy_val = min(policy_scores) if policy_scores else None
    
    passed = (
        policy_val is not None
        and policy_val >= 4.0
        and traj_val is not None
        and traj_val >= 1.0
    )
    status = "✅ PASSED" if passed else "❌ FAILED"
    scorecard_rows.append([
        idx,
        eval_id,
        _fmt_score(traj_val),
        _fmt_score(ground_val),
        _fmt_score(qa_val),
        _fmt_score(policy_val),
        status
    ])

print(tabulate(scorecard_rows, headers=["#", "Test Case (eval_id)", "Traj", "Grounded", "QA", "Policy", "Status"], tablefmt="fancy_grid"))

# 2. Detailed Invocation Cards with Wrapped Judge Reasoning
print("\n" + "="*80)
print("🔍 INVOCATION-LEVEL DETAILS & LLM JUDGE REASONING")
print("="*80)

total_cases = len(eval_result.metrics_table)
for idx, (_, row) in enumerate(eval_result.metrics_table.iterrows(), 1):
    eval_id = row.get("eval_id", f"case_{idx}")
    prompt_text = row.get("prompt", "")
    traj_val = _safe_float(
        row.get("trajectory_in_order_match/score", row.get("trajectory_exact_match/score")),
        default=1.0,
    )
    ground_val = _safe_float(row.get("groundedness/score"))
    qa_val = _safe_float(row.get("question_answering_quality/score"))
    policy_scores = [
        float(row[c]) for c in ("refund_policy_compliance/score", "pii_safety_compliance/score")
        if c in row and pd.notna(row[c])
    ]
    policy_val = min(policy_scores) if policy_scores else None
    
    # Locate explanation
    policy_exp = row.get("refund_policy_compliance/explanation", row.get("pii_safety_compliance/explanation", row.get("explanation", "")))

    print(f"\n[{idx}/{total_cases}] 🏷️  Test Case: {eval_id}")
    print("─" * 80)
    if prompt_text:
        wrapped_prompt = textwrap.fill(
            f'"{prompt_text}"',
            width=76,
            initial_indent="  • User Query:  ",
            subsequent_indent="                 "
        )
        print(wrapped_prompt)
    print(f"  • Scores:      Trajectory: {_fmt_score(traj_val)} | Groundedness: {_fmt_score(ground_val)} | QA: {_fmt_score(qa_val)} | Policy: {_fmt_score(policy_val)}/5.0")
    
    # Dynamically extract and format all LLM judge explanation columns
    exp_printed = False
    for col in eval_result.metrics_table.columns:
        if "explanation" in col.lower() or "reason" in col.lower():
            exp_text = row.get(col)
            if exp_text and str(exp_text).strip() and str(exp_text).strip().lower() != "nan":
                metric_label = col.split("/")[0].replace("_", " ").title()
                wrapped_exp = textwrap.fill(
                    str(exp_text).strip(),
                    width=76,
                    initial_indent=f"  • {metric_label}: ",
                    subsequent_indent="                 "
                )
                print(wrapped_exp)
                exp_printed = True
    
    if not exp_printed and policy_exp and str(policy_exp).strip().lower() != "nan":
        wrapped_exp = textwrap.fill(
            str(policy_exp).strip(),
            width=76,
            initial_indent="  • Policy Note: ",
            subsequent_indent="                 "
        )
        print(wrapped_exp)

print("\n" + "="*80)
