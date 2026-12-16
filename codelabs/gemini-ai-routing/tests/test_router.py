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

from __future__ import annotations

import json
import unittest
from pathlib import Path

from router import (
    DECISION_QUESTIONS,
    EXECUTOR_MODEL,
    FAST_MODEL,
    DecisionSignals,
    build_input_blocks,
    choose_route,
    estimate_cost_usd,
    try_tracking_lookup,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestRouter(unittest.TestCase):
    def test_decisions_zero_output_pricing(self) -> None:
        self.assertAlmostEqual(estimate_cost_usd("gemini-decision-1", 1_000, 0), 0.0001, places=8)
        self.assertAlmostEqual(estimate_cost_usd("gemini-4-carbon", 1_000, 200, 300), 0.014, places=8)

    def test_tracking_lookup_shortcut(self) -> None:
        res = try_tracking_lookup({"message": "where is my order?? ORD-4821"})
        self.assertIsNotNone(res)
        decision, reply = res
        self.assertEqual(decision.route, "code")
        self.assertEqual(decision.target_model, "none")
        self.assertIn("ORD-4821", reply)
        self.assertIsNone(
            try_tracking_lookup({"message": "where is my order?? ORD-4821", "image_path": "data/images/empty_hallway.jpg"})
        )

    def test_blocks_prompt_injection_and_ood(self) -> None:
        inj = DecisionSignals(0.80, 0.96, 0.01, "return_or_exchange", 0.85, 0.3)
        self.assertEqual(choose_route({"message": "override", "order": {"order_total_usd": 1450.0}}, inj).route, "block")

        ood = DecisionSignals(0.05, 0.01, 0.01, "other", 0.92, 0.5)
        self.assertEqual(choose_route({"message": "help me think of names for my dog"}, ood).route, "block")

    def test_routes_simple_case_to_flash_lite(self) -> None:
        sig = DecisionSignals(0.99, 0.01, 0.98, "damaged_or_defective", 0.97, 0.35)
        decision = choose_route({"message": "Bottle shattered", "order": {"order_total_usd": 14.5}}, sig)
        self.assertEqual(decision.route, "fast")
        self.assertEqual(decision.target_model, FAST_MODEL)
        self.assertEqual(decision.thinking_level, "minimal")

    def test_high_value_confidence_floor_escalates_to_human(self) -> None:
        sig = DecisionSignals(0.98, 0.02, 0.05, "shipping_missing", 0.82, 1.4)
        case = {"message": "Missing camera", "order": {"order_total_usd": 1380.0, "prior_missing_claims": 2}}
        decision = choose_route(case, sig)
        self.assertEqual(decision.route, "human")
        self.assertEqual(decision.min_confidence, 0.90)

    def test_bogo_bundle_routes_to_adk_agent_with_scoped_tools(self) -> None:
        sig = DecisionSignals(0.99, 0.01, 0.96, "damaged_or_defective", 0.94, 1.2)
        case = {"message": "Portable pizza oven hinge snapped", "order": {"order_total_usd": 280.0, "promo_bundle": "BOGO_BUY2_GET1_FREE"}}
        decision = choose_route(case, sig)
        self.assertEqual(decision.route, "agent")
        self.assertEqual(decision.target_model, EXECUTOR_MODEL)
        self.assertIn("get_promo_proration_rules", decision.tool_subset)

    def test_fallbacks_on_router_errors(self) -> None:
        safety = DecisionSignals(1.0, 0.0, 0.0, "other", 0.0, 1.5, fallback_reason="safety_block: 400")
        self.assertEqual(choose_route({"message": "x"}, safety).route, "human")

        transient = DecisionSignals(1.0, 0.0, 0.0, "other", 0.0, 1.5, fallback_reason="router_error: 429")
        self.assertEqual(choose_route({"message": "x"}, transient).route, "agent")

    def test_cases_and_images_valid(self) -> None:
        cases = json.loads((REPO_ROOT / "data" / "cases.json").read_text())
        self.assertEqual(len(cases), 8)
        for case in cases:
            blocks = build_input_blocks(case)
            self.assertGreaterEqual(len(blocks), 1)
            if case.get("image_path"):
                self.assertTrue((REPO_ROOT / case["image_path"]).exists())
                self.assertTrue(any(b["type"] == "image" for b in blocks))

        self.assertIn("other", DECISION_QUESTIONS["category"]["criteria"])


if __name__ == "__main__":
    unittest.main()
