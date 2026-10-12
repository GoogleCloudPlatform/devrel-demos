"""BigQuery-backed tools for the recommendation agent."""
from __future__ import annotations

import functools
from typing import Optional

from google.cloud import bigquery

from adk_agent.config import config


@functools.lru_cache(maxsize=1)
def _client() -> bigquery.Client:
    return bigquery.Client(project=config.project_id)


def _table(name: str) -> str:
    return f"`{config.project_id}.{config.bq_dataset}.{name}`"


def _run(sql: str, params: list) -> list[dict]:
    job = _client().query(
        sql,
        job_config=bigquery.QueryJobConfig(query_parameters=params),
        location=config.bq_location,
    )
    return [dict(row) for row in job.result()]


@functools.lru_cache(maxsize=1)
def list_categories() -> tuple:
    """All product categories, read once and cached."""
    rows = _run(f"SELECT DISTINCT primary_category AS c FROM {_table('products')} ORDER BY c", [])
    return tuple(r["c"] for r in rows)


def get_customer_profile(user_id: str) -> dict:
    """Retrieves a customer's account tier, loyalty points, price sensitivity,
    preferred categories and favourite brands.

    Args:
        user_id: Unique customer identifier, for example 'user_101'.

    Returns:
        A dict with the customer's profile, or an error status if not found.
    """
    rows = _run(
        f"""
        SELECT user_id, name, membership_tier, loyalty_points, price_sensitivity,
               preferred_categories, favorite_brands, lifestyle_tags,
               CAST(account_created_at AS STRING) AS account_created_at
        FROM {_table('customers')}
        WHERE user_id = @user_id
        """,
        [bigquery.ScalarQueryParameter("user_id", "STRING", user_id)],
    )
    if not rows:
        return {"status": "error", "message": f"User '{user_id}' not found."}
    return {"status": "success", "profile": rows[0]}


def get_purchase_history(user_id: str, limit: int = 5) -> dict:
    """Fetches a customer's recent orders with line items, ratings and reviews.

    Args:
        user_id: Unique customer identifier, for example 'user_101'.
        limit: Maximum number of line items to return. Defaults to 5.

    Returns:
        A dict containing the customer's most recent purchases, newest first.
    """
    rows = _run(
        f"""
        SELECT o.order_id, CAST(o.order_date AS STRING) AS order_date, o.status,
               p.product_id, p.name AS product_name, p.primary_category,
               p.sub_category, p.brand,
               i.quantity, i.price_paid, i.customer_rating, i.customer_review
        FROM {_table('orders')} o
        JOIN {_table('order_items')} i USING (order_id)
        JOIN {_table('products')} p USING (product_id)
        WHERE o.user_id = @user_id
        ORDER BY o.order_date DESC
        LIMIT @limit
        """,
        [
            bigquery.ScalarQueryParameter("user_id", "STRING", user_id),
            bigquery.ScalarQueryParameter("limit", "INT64", max(1, min(limit, 50))),
        ],
    )
    return {"status": "success", "user_id": user_id, "count": len(rows), "recent_purchases": rows}


def search_product_catalog(
    category: Optional[str] = None,
    keyword: Optional[str] = None,
    max_price: Optional[float] = None,
    limit: int = 5,
) -> dict:
    """Searches in-stock inventory by category, keyword and price ceiling.

    Args:
        category: Exact primary category, for example 'Clothing' or 'Computers'.
        keyword: Free-text term matched against product name, tags and description.
        max_price: Only return products at or below this discounted price.
        limit: Maximum number of products to return. Defaults to 5.

    Returns:
        A dict with the matching products, highest rated first.
    """
    columns = ("product_id, sku, name, primary_category, sub_category, brand, "
               "retail_price, discounted_price, stock_count, rating")
    limit_param = bigquery.ScalarQueryParameter("limit", "INT64", max(1, min(limit, 25)))
    where = ["stock_count > 0"]
    params: list = [limit_param]
    if category:
        where.append("LOWER(primary_category) = LOWER(@category)")
        params.append(bigquery.ScalarQueryParameter("category", "STRING", category))
    if keyword:
        where.append("(LOWER(name) LIKE @kw OR LOWER(description) LIKE @kw"
                     " OR EXISTS (SELECT 1 FROM UNNEST(tags) t WHERE LOWER(t) LIKE @kw))")
        params.append(bigquery.ScalarQueryParameter("kw", "STRING", f"%{keyword.lower()}%"))
    if max_price is not None:
        where.append("discounted_price <= @max_price")
        params.append(bigquery.ScalarQueryParameter("max_price", "FLOAT64", float(max_price)))

    rows = _run(
        f"SELECT {columns} FROM {_table('products')} WHERE {' AND '.join(where)} "
        f"ORDER BY rating DESC, discounted_price ASC LIMIT @limit",
        params,
    )

    # If the keyword matched nothing, fall back to the category on its own.
    relaxed = False
    if not rows and keyword and category:
        relaxed = True
        rows = _run(
            f"SELECT {columns} FROM {_table('products')} "
            f"WHERE stock_count > 0 AND LOWER(primary_category) = LOWER(@category) "
            f"ORDER BY rating DESC, discounted_price ASC LIMIT @limit",
            [bigquery.ScalarQueryParameter("category", "STRING", category), limit_param],
        )
    return {
        "status": "success",
        "count": len(rows),
        "relaxed_to_category_only": relaxed,
        "filters": {"category": category, "keyword": keyword, "max_price": max_price},
        "products": rows,
    }


TOOLS = [get_customer_profile, get_purchase_history, search_product_catalog]
