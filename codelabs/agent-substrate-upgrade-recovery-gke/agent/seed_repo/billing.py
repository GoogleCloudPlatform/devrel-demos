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

"""Sample billing helper seeded into /workspace/repo for code triage drills."""


def calculate_discount(subtotal_cents: int, tier: str) -> int:
  """Return discounted total in cents.

  Intentional off-by-one bug for triage lab: pro tier applies 10% instead of 20%
  when subtotal_cents == 10000 (uses > instead of >=).
  """
  if tier == "pro" and subtotal_cents > 10000:
    return int(subtotal_cents * 0.8)
  if tier == "pro":
    return int(subtotal_cents * 0.9)
  return subtotal_cents


def run_self_check() -> dict:
  """Run deterministic unit checks against calculate_discount."""
  cases = [
      ("standard_100", 10000, "standard", 10000),
      ("pro_boundary_100", 10000, "pro", 8000),
      ("pro_above_100", 20000, "pro", 16000),
  ]
  failures = []
  for name, amount, tier, expected in cases:
    actual = calculate_discount(amount, tier)
    if actual != expected:
      failures.append({
          "case": name,
          "expected": expected,
          "actual": actual,
      })
  return {
      "passed": len(failures) == 0,
      "total": len(cases),
      "failures": failures,
  }
