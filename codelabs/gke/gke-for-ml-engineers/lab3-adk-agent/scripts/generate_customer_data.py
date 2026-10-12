#!/usr/bin/env python3
"""Generate the Codelab 3 customer dataset and load it into BigQuery.

Products are sampled from the real Flipkart catalog. Customers, orders and
order items are generated against that catalog, so that every reference is
valid and each customer's purchases match their preferred categories.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import random
import re
import sys

import pyarrow.csv as pv
from google.cloud import bigquery

# (tier, price sensitivity, loyalty points range, lifestyle tags)
ARCHETYPES = [
    ("Platinum", "Low", (4000, 8000), ("premium_buyer", "brand_loyal", "early_adopter")),
    ("Gold", "Medium", (2000, 4000), ("repeat_customer", "value_seeker", "researcher")),
    ("Gold", "Low", (2500, 4500), ("gift_buyer", "quality_focused", "seasonal_shopper")),
    ("Silver", "High", (500, 2000), ("budget_conscious", "deal_hunter", "student")),
    ("Bronze", "High", (0, 600), ("new_customer", "price_first", "occasional")),
]
FIRST_NAMES = ["Sarah", "Alex", "Elena", "Marcus", "Priya", "Diego", "Amara", "Kenji",
               "Fatima", "Liam", "Ingrid", "Rohan", "Chloe", "Mateo", "Nadia",
               "Tomas", "Yuki", "Hassan", "Freya", "Oscar", "Leila", "Arjun",
               "Sofia", "Noah", "Zara"]
LAST_NAMES = ["Chen", "Rivera", "Rostova", "Vance", "Patel", "Okafor", "Silva",
              "Tanaka", "Haddad", "Murphy", "Larsen", "Kapoor", "Dubois", "Rossi",
              "Novak", "Bergman", "Sato", "Karim", "Lindqvist", "Moreau",
              "Farouk", "Nair", "Costa", "Bauer", "Ahmadi"]
REVIEW_BY_RATING = {
    5: ["Exceeded expectations, would buy again.",
        "Excellent quality for the price. Fast delivery.",
        "Exactly as described. Very happy with this purchase."],
    4: ["Good product overall, minor niggles.",
        "Solid value. Packaging could be better.",
        "Works well, slightly different shade than pictured."],
    3: ["Acceptable but not outstanding.",
        "Does the job. Build quality is average.",
        "Fine for the price, would consider alternatives next time."],
    2: ["Disappointing. Did not match the description closely.",
        "Quality below what I expected at this price."],
    1: ["Poor quality, returned it.",
        "Arrived damaged and support was slow."],
}
STATUSES = ["Delivered", "Delivered", "Delivered", "Shipped", "Processing"]
CSV_COLUMNS = ["uniq_id", "product_name", "product_category_tree", "retail_price",
               "discounted_price", "description", "brand", "product_rating"]


def _slug(text, n=3):
    words = re.findall(r"[A-Za-z]+", text)
    return ("".join(w[0] for w in words[:n]) or "GEN").upper()[:n].ljust(3, "X")


def _parse_category(tree):
    """Return (primary, sub), or (None, None) if the tree has fewer than two levels."""
    if not tree:
        return None, None
    inner = tree.strip().lstrip("[").rstrip("]").strip().strip('"')
    parts = [p.strip() for p in inner.split(">>") if p.strip()]
    if len(parts) < 2:
        return None, None
    return parts[0], parts[1]


def _clean_desc(text, limit=600):
    return re.sub(r"\s+", " ", (text or "")).strip()[:limit]


def load_catalog(csv_path, n_products, rng, min_category_size=15):
    """Sample a category-balanced catalog from the Flipkart CSV."""
    table = pv.read_csv(
        csv_path,
        parse_options=pv.ParseOptions(newlines_in_values=True),
        convert_options=pv.ConvertOptions(
            include_columns=CSV_COLUMNS,
            column_types={c: "string" for c in CSV_COLUMNS},
        ),
    ).to_pylist()

    by_category = {}
    for row in table:
        name = (row.get("product_name") or "").strip()
        brand = (row.get("brand") or "").strip()
        desc = _clean_desc(row.get("description"))
        primary, sub = _parse_category(row.get("product_category_tree"))
        if not name or not brand or not primary or len(desc) < 40:
            continue
        try:
            retail = float(row.get("retail_price") or 0)
            disc = float(row.get("discounted_price") or 0)
        except ValueError:
            continue
        # Skip missing or inconsistent prices.
        if retail <= 0 or disc <= 0 or disc > retail:
            continue
        by_category.setdefault(primary, []).append({
            "uniq_id": row["uniq_id"], "name": name, "brand": brand,
            "primary_category": primary, "sub_category": sub,
            "retail_price": round(retail, 2), "discounted_price": round(disc, 2),
            "description": desc,
        })

    dropped = [c for c, v in by_category.items() if len(v) < min_category_size]
    by_category = {c: v for c, v in by_category.items() if len(v) >= min_category_size}
    if not by_category:
        raise SystemExit(f"No category has at least {min_category_size} products.")
    print(f"catalog: kept {len(by_category)} categories, "
          f"dropped {len(dropped)} with <{min_category_size} products")

    # Take one product from each category in turn, so no category dominates.
    categories = sorted(by_category, key=lambda c: -len(by_category[c]))
    for c in categories:
        rng.shuffle(by_category[c])
    picked, idx = [], 0
    while len(picked) < n_products:
        added = False
        for c in categories:
            if idx < len(by_category[c]):
                picked.append(by_category[c][idx])
                added = True
                if len(picked) >= n_products:
                    break
        if not added:
            break
        idx += 1

    products = []
    for i, p in enumerate(picked, start=1):
        tags = sorted({w.lower() for w in re.findall(r"[A-Za-z]{4,}", p["name"])})[:6]
        tags += [p["primary_category"].lower().replace(" ", "_"), p["brand"].lower()]
        products.append({
            "product_id": f"PROD-{i:05d}",
            "sku": f"SKU-{_slug(p['brand'])}-{_slug(p['sub_category'])}-{i:05d}",
            "name": p["name"],
            "primary_category": p["primary_category"],
            "sub_category": p["sub_category"],
            "retail_price": p["retail_price"],
            "discounted_price": p["discounted_price"],
            "stock_count": int(hashlib.md5(p["uniq_id"].encode()).hexdigest(), 16) % 150,
            "rating": round(rng.uniform(3.2, 5.0), 1),
            "brand": p["brand"],
            "tags": sorted(set(tags)),
            "description": p["description"],
        })
    return products


def generate_customers(products, n_customers, rng):
    categories = sorted({p["primary_category"] for p in products})
    brands_by_cat = {}
    for p in products:
        brands_by_cat.setdefault(p["primary_category"], set()).add(p["brand"])

    customers = []
    for i in range(n_customers):
        tier, sensitivity, points_range, tags = ARCHETYPES[i % len(ARCHETYPES)]
        first = FIRST_NAMES[i % len(FIRST_NAMES)]
        last = LAST_NAMES[(i * 7 + 3) % len(LAST_NAMES)]
        preferred = rng.sample(categories, rng.randint(1, min(3, len(categories))))
        pool = sorted({b for c in preferred for b in brands_by_cat.get(c, ())})
        favorites = rng.sample(pool, min(4, len(pool))) if pool else []
        created = dt.date(2023, 1, 1) + dt.timedelta(days=rng.randint(0, 900))
        customers.append({
            "user_id": f"user_{101 + i}",
            "name": f"{first} {last}",
            "email": f"{first.lower()}.{last.lower()}@example.com",
            "membership_tier": tier,
            "loyalty_points": rng.randint(*points_range),
            "price_sensitivity": sensitivity,
            "preferred_categories": preferred,
            "favorite_brands": favorites,
            "lifestyle_tags": list(tags),
            "account_created_at": created.isoformat(),
        })
    return customers


def generate_orders(customers, products, rng, max_orders=5):
    by_cat = {}
    for p in products:
        by_cat.setdefault(p["primary_category"], []).append(p)

    orders, items = [], []
    order_n = item_n = 0
    for cust in customers:
        candidates = [p for c in cust["preferred_categories"] for p in by_cat.get(c, [])]
        if not candidates:
            continue
        # Price-sensitive customers buy from the cheaper half.
        if cust["price_sensitivity"] == "High":
            candidates = sorted(candidates, key=lambda p: p["discounted_price"])
            candidates = candidates[: max(1, len(candidates) // 2)]
        for _ in range(rng.randint(1, max_orders)):
            order_n += 1
            order_id = f"ORD-{10000 + order_n}"
            order_date = dt.date(2026, 1, 1) + dt.timedelta(days=rng.randint(0, 250))
            chosen = rng.sample(candidates, min(rng.randint(1, 3), len(candidates)))
            total = 0.0
            for prod in chosen:
                item_n += 1
                qty = rng.randint(1, 2)
                price = prod["discounted_price"]
                total += price * qty
                stars = rng.choices([5, 4, 3, 2, 1], weights=[52, 27, 12, 6, 3])[0]
                items.append({
                    "item_id": f"ITEM-{item_n:06d}",
                    "order_id": order_id,
                    "product_id": prod["product_id"],
                    "quantity": qty,
                    "price_paid": round(price, 2),
                    "customer_rating": stars,
                    "customer_review": rng.choice(REVIEW_BY_RATING[stars]),
                })
            orders.append({
                "order_id": order_id,
                "user_id": cust["user_id"],
                "order_date": order_date.isoformat(),
                "total_amount": round(total, 2),
                "status": rng.choice(STATUSES),
            })
    return orders, items


SCHEMAS = {
    "customers": [
        bigquery.SchemaField("user_id", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("name", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("email", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("membership_tier", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("loyalty_points", "INT64", mode="REQUIRED"),
        bigquery.SchemaField("price_sensitivity", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("preferred_categories", "STRING", mode="REPEATED"),
        bigquery.SchemaField("favorite_brands", "STRING", mode="REPEATED"),
        bigquery.SchemaField("lifestyle_tags", "STRING", mode="REPEATED"),
        bigquery.SchemaField("account_created_at", "DATE", mode="REQUIRED"),
    ],
    "products": [
        bigquery.SchemaField("product_id", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("sku", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("name", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("primary_category", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("sub_category", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("retail_price", "FLOAT64", mode="REQUIRED"),
        bigquery.SchemaField("discounted_price", "FLOAT64", mode="REQUIRED"),
        bigquery.SchemaField("stock_count", "INT64", mode="REQUIRED"),
        bigquery.SchemaField("rating", "FLOAT64"),
        bigquery.SchemaField("brand", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("tags", "STRING", mode="REPEATED"),
        bigquery.SchemaField("description", "STRING", mode="REQUIRED"),
    ],
    "orders": [
        bigquery.SchemaField("order_id", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("user_id", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("order_date", "DATE", mode="REQUIRED"),
        bigquery.SchemaField("total_amount", "FLOAT64", mode="REQUIRED"),
        bigquery.SchemaField("status", "STRING", mode="REQUIRED"),
    ],
    "order_items": [
        bigquery.SchemaField("item_id", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("order_id", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("product_id", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("quantity", "INT64", mode="REQUIRED"),
        bigquery.SchemaField("price_paid", "FLOAT64", mode="REQUIRED"),
        bigquery.SchemaField("customer_rating", "INT64"),
        bigquery.SchemaField("customer_review", "STRING"),
    ],
}
CLUSTER_KEYS = {
    "customers": ["user_id"],
    "products": ["primary_category", "brand"],
    "orders": ["user_id"],
    "order_items": ["order_id", "product_id"],
}


def load_to_bigquery(project, dataset, location, tables):
    client = bigquery.Client(project=project)
    ds = bigquery.Dataset(f"{project}.{dataset}")
    ds.location = location
    client.create_dataset(ds, exists_ok=True)
    print(f"dataset ready: {project}.{dataset} ({location})")
    for name, rows in tables.items():
        job_config = bigquery.LoadJobConfig(
            schema=SCHEMAS[name],
            write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
            clustering_fields=CLUSTER_KEYS[name],
        )
        table_id = f"{project}.{dataset}.{name}"
        client.load_table_from_json(rows, table_id, job_config=job_config).result()
        print(f"  loaded {client.get_table(table_id).num_rows:>6,} rows -> {table_id}")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--csv", default="data/kaggle/flipkart_com-ecommerce_sample.csv")
    ap.add_argument("--project", default=os.environ.get("PROJECT_ID"))
    ap.add_argument("--dataset", default="flipkart_agent")
    ap.add_argument("--location", default="US")
    ap.add_argument("--products", type=int, default=300)
    ap.add_argument("--customers", type=int, default=25)
    ap.add_argument("--min-category-size", type=int, default=15)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out-dir", default="data/agent")
    ap.add_argument("--skip-bigquery", action="store_true", help="Write local JSON only")
    args = ap.parse_args()
    if not args.skip_bigquery and not args.project:
        sys.exit("--project is required (or set PROJECT_ID)")

    rng = random.Random(args.seed)
    products = load_catalog(args.csv, args.products, rng, args.min_category_size)
    customers = generate_customers(products, args.customers, rng)
    orders, items = generate_orders(customers, products, rng)
    tables = {"customers": customers, "products": products,
              "orders": orders, "order_items": items}

    os.makedirs(args.out_dir, exist_ok=True)
    for name, rows in tables.items():
        path = os.path.join(args.out_dir, f"{name}.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(rows, fh, indent=2, ensure_ascii=False)
        print(f"wrote {len(rows):>6,} rows -> {path}")

    if not args.skip_bigquery:
        load_to_bigquery(args.project, args.dataset, args.location, tables)


if __name__ == "__main__":
    main()
