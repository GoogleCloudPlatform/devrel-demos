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

"""Checkout billing rules (post-INC-101 fix, expanded for 50-engineer org)."""


def calculate_discount_cents(subtotal_cents: int, tier: str) -> int:
  """Return discount in cents for a cart subtotal and customer tier."""
  if subtotal_cents < 0:
    raise ValueError("subtotal_cents cannot be negative")
  if tier == "pro" and subtotal_cents >= 10000:
    return int(subtotal_cents * 0.10)
  if tier == "enterprise" and subtotal_cents >= 5000:
    return int(subtotal_cents * 0.15)
  return 0


def run_self_check() -> dict:
  """Verify billing tier edge cases inside the sandbox."""
  cases = [
      (9999, "pro", 0),
      (10000, "pro", 1000),
      (15000, "pro", 1500),
      (5000, "enterprise", 750),
      (4999, "enterprise", 0),
      (10000, "free", 0),
  ]
  failures = []
  for subtotal, tier, expected in cases:
    actual = calculate_discount_cents(subtotal, tier)
    if actual != expected:
      failures.append({
          "subtotal_cents": subtotal,
          "tier": tier,
          "expected": expected,
          "actual": actual,
      })
  return {
      "passed": len(failures) == 0,
      "checked_cases": len(cases),
      "failures": failures,
  }
