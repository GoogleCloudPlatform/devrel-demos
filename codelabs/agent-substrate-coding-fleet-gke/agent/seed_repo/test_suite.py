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

"""Unit test suite executed inside the memory-capped MicroVM test-runner sidecar."""

import sys
import unittest

import billing
import discount
import tax


class BillingTests(unittest.TestCase):
  def test_below_threshold(self):
    self.assertEqual(billing.calculate_invoice_total(9999), 9999)

  def test_exact_threshold_inc_201(self):
    self.assertEqual(billing.calculate_invoice_total(10000), 9000)

  def test_above_threshold(self):
    self.assertEqual(billing.calculate_invoice_total(25000), 22500)


class TaxTests(unittest.TestCase):
  def test_zero(self):
    self.assertEqual(tax.calculate_sales_tax_cents(0, 875), 0)

  def test_round_half_up_inc_202(self):
    # 1000 * 875 / 10000 = 87.5 -> must round half up to 88 cents.
    self.assertEqual(tax.calculate_sales_tax_cents(1000, 875), 88)

  def test_round_down_below_half(self):
    # 100 * 825 / 10000 = 8.25 -> 8 cents.
    self.assertEqual(tax.calculate_sales_tax_cents(100, 825), 8)


class DiscountTests(unittest.TestCase):
  def test_partial_credit(self):
    self.assertEqual(discount.apply_promo_credit(5000, 1200), 3800)

  def test_credit_exceeds_subtotal_inc_203(self):
    self.assertEqual(discount.apply_promo_credit(2500, 4000), 0)

  def test_exact_credit(self):
    self.assertEqual(discount.apply_promo_credit(2500, 2500), 0)


SUITE_MAP = {
    "billing": [BillingTests],
    "tax": [TaxTests],
    "discount": [DiscountTests],
    "all": [BillingTests, TaxTests, DiscountTests],
}


def main() -> int:
  target = sys.argv[1] if len(sys.argv) > 1 else "all"
  if target not in SUITE_MAP:
    print(f"Unknown test suite: {target}", file=sys.stderr)
    return 2
  loader = unittest.TestLoader()
  suite = unittest.TestSuite()
  for cls in SUITE_MAP[target]:
    suite.addTests(loader.loadTestsFromTestCase(cls))
  result = unittest.TextTestRunner(verbosity=2).run(suite)
  return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
  sys.exit(main())
