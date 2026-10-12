#!/usr/bin/env python3
"""Data quality tests that run against the live BigQuery tables.

Each test is a query that returns the rows breaking a rule. No rows is a pass.

Usage:
    PYTHONPATH=. python3 tests/test_data_quality.py
"""
import sys
import unittest

from google.cloud import bigquery

from adk_agent.config import config

_CLIENT = None


def client():
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = bigquery.Client(project=config.project_id)
    return _CLIENT


def table(name):
    return f"`{config.project_id}.{config.bq_dataset}.{name}`"


def query(sql):
    return [dict(r) for r in client().query(sql, location=config.bq_location).result()]


class TestDataQuality(unittest.TestCase):
    def assertNoRows(self, sql, message):
        rows = query(sql)
        self.assertEqual(rows, [], f"{message}\nFirst offenders: {rows[:5]}")

    def test_01_tables_are_populated(self):
        for name in ("customers", "products", "orders", "order_items"):
            n = query(f"SELECT COUNT(*) AS n FROM {table(name)}")[0]["n"]
            self.assertGreater(n, 0, f"{name} is empty")

    def test_02_primary_keys_unique(self):
        for name, key in (("customers", "user_id"), ("products", "product_id"),
                          ("orders", "order_id"), ("order_items", "item_id")):
            self.assertNoRows(
                f"SELECT {key}, COUNT(*) AS n FROM {table(name)} GROUP BY {key} HAVING COUNT(*) > 1",
                f"Duplicate {key} values in {name}",
            )

    def test_03_customer_fields_valid(self):
        self.assertNoRows(
            f"""
            SELECT user_id, membership_tier, price_sensitivity, email
            FROM {table('customers')}
            WHERE membership_tier NOT IN ('Platinum','Gold','Silver','Bronze')
               OR price_sensitivity NOT IN ('Low','Medium','High')
               OR NOT REGEXP_CONTAINS(email, r'^[^@]+@[^@]+\\.[^@]+$')
               OR ARRAY_LENGTH(preferred_categories) = 0
            """,
            "Customers have an invalid tier, sensitivity, email or preference list",
        )

    def test_04_product_pricing_and_stock(self):
        self.assertNoRows(
            f"""
            SELECT product_id, retail_price, discounted_price, stock_count, rating
            FROM {table('products')}
            WHERE discounted_price <= 0 OR retail_price <= 0
               OR discounted_price > retail_price
               OR stock_count < 0
               OR rating NOT BETWEEN 1.0 AND 5.0
            """,
            "Products have an invalid price, stock count or rating",
        )

    def test_05_products_have_real_categories(self):
        self.assertNoRows(
            f"""
            SELECT DISTINCT primary_category FROM {table('products')}
            WHERE primary_category = name OR LENGTH(primary_category) > 60
            """,
            "A category looks like a product name",
        )

    def test_06_orders_reference_real_customers(self):
        self.assertNoRows(
            f"""
            SELECT o.order_id, o.user_id FROM {table('orders')} o
            LEFT JOIN {table('customers')} c USING (user_id)
            WHERE c.user_id IS NULL
            """,
            "Orders reference customers that don't exist",
        )

    def test_07_items_reference_real_orders_and_products(self):
        self.assertNoRows(
            f"""
            SELECT i.item_id, i.order_id, i.product_id FROM {table('order_items')} i
            LEFT JOIN {table('orders')} o USING (order_id)
            LEFT JOIN {table('products')} p USING (product_id)
            WHERE o.order_id IS NULL OR p.product_id IS NULL
            """,
            "Order items reference missing orders or products",
        )

    def test_08_every_order_has_items(self):
        self.assertNoRows(
            f"""
            SELECT o.order_id FROM {table('orders')} o
            LEFT JOIN {table('order_items')} i USING (order_id)
            WHERE i.item_id IS NULL
            """,
            "Orders exist with no line items",
        )

    def test_09_order_totals_match_line_items(self):
        self.assertNoRows(
            f"""
            SELECT o.order_id, o.total_amount, SUM(i.price_paid * i.quantity) AS calc
            FROM {table('orders')} o JOIN {table('order_items')} i USING (order_id)
            GROUP BY o.order_id, o.total_amount
            HAVING ABS(o.total_amount - calc) > 0.01
            """,
            "Order totals don't match their line items",
        )

    def test_10_purchases_match_stated_preferences(self):
        self.assertNoRows(
            f"""
            SELECT c.user_id, p.primary_category
            FROM {table('orders')} o
            JOIN {table('customers')} c USING (user_id)
            JOIN {table('order_items')} i USING (order_id)
            JOIN {table('products')} p USING (product_id)
            WHERE p.primary_category NOT IN UNNEST(c.preferred_categories)
            """,
            "Customers bought outside their preferred categories",
        )

    def test_11_catalog_has_usable_breadth(self):
        row = query(
            f"SELECT COUNT(DISTINCT primary_category) AS categories, "
            f"COUNT(DISTINCT brand) AS brands FROM {table('products')}"
        )[0]
        self.assertGreaterEqual(row["categories"], 5, "Too few categories")
        self.assertGreaterEqual(row["brands"], 10, "Too few brands")


if __name__ == "__main__":
    config.validate()
    print(f"dataset: {config.project_id}.{config.bq_dataset}\n")
    result = unittest.main(verbosity=2, exit=False).result
    sys.exit(0 if result.wasSuccessful() else 1)
