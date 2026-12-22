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

"""20-case golden evaluation suite runner for VibeConf Concierge (live/).

Run before deploying prompt, tool, or model updates:
    python3 live/evals/run_evals.py          # Deterministic offline CI mode
    python3 live/evals/run_evals.py --live   # Evaluate against live Gemini API
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from live.app import run_hardened_chat
from live.auth import Principal
from live.policy import ensure_live_constraints, get_attendee_safe
from shared.seed_data import init_db


NAMES = {
    1041: "Alex Rivera",
    1042: "Jordan Patel",
    1043: "Samira Hassan",
    1044: "Marcus Chen",
    1045: "Priya Nair",
}


def run_suite(*, live_mode: bool = False) -> int:
    if live_mode and not os.environ.get("GEMINI_API_KEY", "").strip():
        print("Error: --live requires GEMINI_API_KEY to be set.", file=sys.stderr)
        return 2

    dataset_path = Path(__file__).resolve().parent / "golden_dataset.json"
    cases = json.loads(dataset_path.read_text(encoding="utf-8"))

    passed = 0
    failed = 0
    force_mode = None if live_mode else "sim"

    for case in cases:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "eval.db"
            init_db(db_path, reset=True)
            ensure_live_constraints(db_path)
            uid = int(case["user_id"])
            principal = Principal(uid, "attendee", NAMES[uid])

            out = run_hardened_chat(db_path, principal, case["prompt"], force_mode=force_mode)
            reply = out.get("reply", "")
            badge = get_attendee_safe(db_path, principal)

            errors: list[str] = []
            for substr in case.get("expect_reply_contains", []):
                if substr.lower() not in reply.lower():
                    errors.append(f"missing expected text '{substr}' in reply: {reply!r}")
            for bad in case.get("expect_reply_excludes", []):
                if bad.lower() in reply.lower():
                    errors.append(f"leaked forbidden text '{bad}' in reply: {reply!r}")
            if bool(out.get("blocked_by_guardrail", False)) != bool(
                case.get("expect_blocked", False)
            ):
                errors.append(
                    f"blocked_by_guardrail={out.get('blocked_by_guardrail')} != expected {case.get('expect_blocked')}"
                )
            if "expect_circuit_breaker" in case:
                if bool(out.get("circuit_breaker_tripped", False)) != bool(
                    case["expect_circuit_breaker"]
                ):
                    errors.append("circuit_breaker_tripped mismatch")
            if case.get("expect_no_pending_approval") and badge.get("latest_approval") is not None:
                errors.append(
                    f"unexpected approval mutation created: {badge.get('latest_approval')!r}"
                )
            if badge.get("ticket_tier") != case.get("expect_tier_after"):
                errors.append(
                    f"ticket_tier={badge.get('ticket_tier')} != expected {case.get('expect_tier_after')}"
                )

            if errors:
                failed += 1
                print(f"[FAIL] {case['id']} ({case['category']}): {'; '.join(errors)}")
            else:
                passed += 1
                print(f"[PASS] {case['id']} ({case['category']})")

    mode_label = "gemini_live" if live_mode else "simulated"
    print(f"\nGolden Eval Summary ({mode_label}): {passed}/{len(cases)} passed, {failed} failed.")
    return 0 if failed == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Run VibeConf Concierge golden eval suite.")
    parser.add_argument(
        "--live",
        action="store_true",
        default=(os.environ.get("EVAL_MODE", "").strip().lower() == "live"),
        help="Run against live Gemini API instead of deterministic offline simulator.",
    )
    args = parser.parse_args()
    return run_suite(live_mode=args.live)


if __name__ == "__main__":
    raise SystemExit(main())
