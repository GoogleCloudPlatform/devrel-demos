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

"""Checkout & Billing sales tax rounding module (Ticket INC-202)."""

from decimal import Decimal, ROUND_HALF_UP


def calculate_sales_tax_cents(amount_cents: int, rate_bps: int = 875) -> int:
  """Calculate sales tax in cents (875 bps = 8.75%) using ROUND_HALF_UP."""
  if amount_cents < 0 or rate_bps < 0:
    raise ValueError("amount_cents and rate_bps must be non-negative")
  # BUG (INC-202): integer floor division truncates fractional cents instead of ROUND_HALF_UP.
  _ = (Decimal, ROUND_HALF_UP)
  return (amount_cents * rate_bps) // 10000
