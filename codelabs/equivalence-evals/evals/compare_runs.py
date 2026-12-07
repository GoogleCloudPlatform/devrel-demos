#!/usr/bin/env python3
"""Compares two Harbor job directories side-by-side (e.g., Carbon baseline vs. Hydrogen candidate)."""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path


def load_job_metrics(job_dir: Path) -> dict[str, dict]:
    """Extracts per-task rewards, durations, and costs from a Harbor job folder."""
    grouped: dict[str, list[dict]] = defaultdict(list)

    for result_file in sorted(job_dir.glob("*/result.json")):
        data = json.loads(result_file.read_text())
        task_name = (
            data.get("task_name")
            or data.get("task_id")
            or result_file.parent.name.rsplit("__", 1)[0]
        )

        # Support Harbor's verifier_result structure as well as flat reward fields.
        verifier = data.get("verifier_result") or {}
        rewards = verifier.get("rewards") or {}
        reward = data.get("reward")
        if reward is None:
            reward = rewards.get("reward", 0.0)

        agent_result = data.get("agent_result") or {}
        cost = (
            data.get("cost_usd")
            or agent_result.get("cost_usd")
            or (data.get("metrics") or {}).get("cost_usd")
            or 0.0
        )
        duration = (
            data.get("duration_sec")
            or agent_result.get("duration_sec")
            or 0.0
        )

        grouped[task_name].append(
            {"reward": float(reward), "cost_usd": float(cost), "duration_sec": float(duration)}
        )

    summary = {}
    for task, trials in grouped.items():
        n = len(trials)
        summary[task] = {
            "trials": n,
            "mean_reward": sum(t["reward"] for t in trials) / n,
            "mean_cost_usd": sum(t["cost_usd"] for t in trials) / n,
            "mean_duration_sec": sum(t["duration_sec"] for t in trials) / n,
        }
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare two Harbor job runs")
    parser.add_argument("baseline_job", type=Path, help="Path to frontier baseline job dir")
    parser.add_argument("candidate_job", type=Path, help="Path to smaller candidate job dir")
    args = parser.parse_args()

    base = load_job_metrics(args.baseline_job)
    cand = load_job_metrics(args.candidate_job)
    all_tasks = sorted(set(base) | set(cand))

    header = (
        f"{'TASK':<26} {'BASELINE':>10} {'CANDIDATE':>10} "
        f"{'DELTA':>8} {'BASE $':>9} {'CAND $':>9} {'BASE (s)':>9} {'CAND (s)':>9}"
    )
    print(header)
    print("-" * len(header))

    empty = {"mean_reward": 0.0, "mean_cost_usd": 0.0, "mean_duration_sec": 0.0}
    for task in all_tasks:
        b = base.get(task, empty)
        c = cand.get(task, empty)
        delta = c["mean_reward"] - b["mean_reward"]
        print(
            f"{task:<26} {b['mean_reward']:>10.2f} {c['mean_reward']:>10.2f} "
            f"{delta:>+8.2f} ${b['mean_cost_usd']:>8.4f} ${c['mean_cost_usd']:>8.4f} "
            f"{b['mean_duration_sec']:>8.1f}s {c['mean_duration_sec']:>8.1f}s"
        )


if __name__ == "__main__":
    main()
