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

"""Checkout & Billing invoice calculation module (Ticket INC-201)."""


def calculate_invoice_total(subtotal_cents: int, discount_pct: float = 0.10) -> int:
  """Apply the 10% tier discount for orders of $100.00 (10000 cents) or more."""
  if subtotal_cents < 0:
    raise ValueError("subtotal_cents must be non-negative")
  # BUG (INC-201): off-by-one threshold excludes orders at exactly 10000 cents.
  if subtotal_cents > 10000:
    return int(round(subtotal_cents * (1.0 - discount_pct)))
  return subtotal_cents
