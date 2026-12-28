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

"""Checkout & Billing promotional credit module (Ticket INC-203)."""


def apply_promo_credit(subtotal_cents: int, credit_cents: int) -> int:
  """Subtract a promotional credit without returning a negative balance."""
  if subtotal_cents < 0 or credit_cents < 0:
    raise ValueError("amounts must be non-negative")
  # BUG (INC-203): missing lower bound allows negative invoice balances.
  return subtotal_cents - credit_cents
