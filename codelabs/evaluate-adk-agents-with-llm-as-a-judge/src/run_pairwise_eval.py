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

from agent import CustomerServiceAgent
from metrics_config import pairwise_comparison_metric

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
    # Pairwise flip_enabled=True needs an even sampling_count (2 = 1 A/B + 1 B/A).
    sampling_count = int(os.environ.get("PAIRWISE_SAMPLING_COUNT", "2"))
    eval_qps = float(os.environ.get("PAIRWISE_EVAL_QPS", "0.2"))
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
            flip_enabled=True,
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
    eval_qps = float(os.environ.get("PAIRWISE_EVAL_QPS", "0.2"))

DATASET_PATH = os.path.join(PROJECT_ROOT, "data", "eval_dataset.json")

print("="*80)
print("⚔️  STARTING PAIRWISE A/B AGENT EVALUATION (v1 Baseline vs. v2 Challenger)")
print("="*80)

print(f"📂 [1/3] Loading Golden Evaluation Dataset from {DATASET_PATH}...")
eval_df = pd.read_json(DATASET_PATH)

print("🤖 [2/3] Generating Responses for Candidate A (v2 Challenger) and Candidate B (v1 Baseline)...")
agent_v1 = CustomerServiceAgent(model_version="v1")
agent_v2 = CustomerServiceAgent(model_version="v2")

responses_v1 = []
responses_v2 = []

for _, row in eval_df.iterrows():
    responses_v1.append(agent_v1.run(row["prompt"])["response"])
    responses_v2.append(agent_v2.run(row["prompt"])["response"])

# Candidate A = v2 Challenger (New Agent)
# Candidate B / baseline_model_response = v1 Baseline (Production Agent)
pairwise_df = pd.DataFrame({
    "prompt": eval_df["prompt"],
    "response": responses_v2,
    "baseline_model_response": responses_v1,
    "context": eval_df["context"],
    "eval_id": eval_df["eval_id"]
})

print(f"⚖️  [3/3] Running Vertex AI Pairwise Comparative EvalTask with LLM Judge ({judge_model} @ {eval_location})...")
eval_kwargs = {
    "dataset": pairwise_df,
    "metrics": [pairwise_comparison_metric],
}
if autorater_config is not None:
    eval_kwargs["autorater_config"] = autorater_config
# Vertex AI Experiments / MetadataStore is regional-only; run standalone on global.
if eval_location.lower() != "global":
    eval_kwargs["experiment"] = "agent-v1-vs-v2-pairwise-benchmark"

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

import textwrap

def _is_missing(val):
    if val is None:
        return True
    try:
        res = pd.isna(val)
        return bool(res) if getattr(res, "ndim", 0) == 0 else False
    except Exception:
        return False


print("\n" + "="*80)
print("🏆 PAIRWISE A/B TOURNAMENT SCORECARD (v2 Challenger vs. v1 Baseline)")
print("="*80)
summary_data = [
    [
        k,
        "N/A"
        if _is_missing(v)
        else (f"{v:.2%}" if "rate" in k and isinstance(v, (int, float)) else v),
    ]
    for k, v in eval_result.summary_metrics.items()
]
print(tabulate(summary_data, headers=["Pairwise Metric / Dimension", "Score / Rate"], tablefmt="fancy_grid"))

# Locate choice and explanation columns
choice_col = None
explanation_col = None
for col in eval_result.metrics_table.columns:
    col_lower = col.lower()
    if any(k in col_lower for k in ["choice", "winner", "preference"]):
        choice_col = col
    elif any(k in col_lower for k in ["explanation", "reason"]):
        explanation_col = col

# 1. Compact Overview Table
print("\n" + "="*80)
print("📋 HEAD-TO-HEAD MATCHUP OVERVIEW")
print("="*80)
overview_rows = []
for idx, (_, row) in enumerate(eval_result.metrics_table.iterrows(), 1):
    eval_id = row.get("eval_id", f"case_{idx}")
    raw_choice = str(row.get(choice_col, "N/A")).strip().upper() if choice_col else "N/A"
    if "CANDIDATE" in raw_choice or raw_choice == "A":
        verdict = "🏆 CANDIDATE (v2 Challenger)"
    elif "BASELINE" in raw_choice or raw_choice == "B":
        verdict = "🥈 BASELINE (v1 Baseline)"
    elif "SAME" in raw_choice or "TIE" in raw_choice:
        verdict = "🤝 TIE / EQUAL QUALITY"
    else:
        verdict = raw_choice
    overview_rows.append([idx, eval_id, verdict])

print(tabulate(overview_rows, headers=["#", "Test Case (eval_id)", "LLM Judge Verdict"], tablefmt="fancy_grid"))

# 2. Detailed Invocation Cards with Wrapped Judge Reasoning
print("\n" + "="*80)
print("🔍 HEAD-TO-HEAD DECISION BREAKDOWN & JUDGE REASONING")
print("="*80)

total_cases = len(eval_result.metrics_table)
for idx, (_, row) in enumerate(eval_result.metrics_table.iterrows(), 1):
    eval_id = row.get("eval_id", f"case_{idx}")
    prompt_text = row.get("prompt", "")
    raw_choice = str(row.get(choice_col, "N/A")).strip().upper() if choice_col else "N/A"
    
    if "CANDIDATE" in raw_choice or raw_choice == "A":
        badge = "🏆 CANDIDATE (v2 Challenger Win)"
    elif "BASELINE" in raw_choice or raw_choice == "B":
        badge = "🥈 BASELINE (v1 Baseline Win)"
    elif "SAME" in raw_choice or "TIE" in raw_choice:
        badge = "🤝 TIE / EQUAL QUALITY"
    else:
        badge = f"⚖️  {raw_choice}"
        
    explanation = str(row.get(explanation_col, "No explanation provided.")).strip() if explanation_col else "N/A"

    print(f"\n[{idx}/{total_cases}] 🏷️  Test Case: {eval_id}")
    print("─" * 80)
    print(f"  • Verdict:     {badge}")
    if prompt_text:
        wrapped_prompt = textwrap.fill(
            f'"{prompt_text}"',
            width=76,
            initial_indent="  • User Query:  ",
            subsequent_indent="                 "
        )
        print(wrapped_prompt)
    wrapped_exp = textwrap.fill(
        explanation,
        width=76,
        initial_indent="  • LLM Judge:   ",
        subsequent_indent="                 "
    )
    print(wrapped_exp)

print("\n" + "="*80)
