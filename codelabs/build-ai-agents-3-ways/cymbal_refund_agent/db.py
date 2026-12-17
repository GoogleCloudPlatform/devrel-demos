"""BigQuery and MCP auth helpers for Cymbal Shop orders, customers, and refunds."""

from __future__ import annotations

import datetime
import os
from pathlib import Path
import uuid
from typing import Any

from dotenv import load_dotenv
import google.auth
from google.auth.transport.requests import Request
from google.cloud import bigquery

load_dotenv(Path(__file__).resolve().parent / ".env", override=False)

_CLIENT: bigquery.Client | None = None
_CREDENTIALS: Any = None
_DEFAULT_PROJECT: str | None = None


def _get_credentials() -> Any:
    """Returns cached Application Default Credentials scoped for Google Cloud APIs."""
    global _CREDENTIALS, _DEFAULT_PROJECT
    if _CREDENTIALS is None:
        _CREDENTIALS, _DEFAULT_PROJECT = google.auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
    return _CREDENTIALS


def get_project_id() -> str:
    """Returns the active Google Cloud project ID from env or ADC."""
    project_id = os.getenv("GOOGLE_CLOUD_PROJECT") or os.getenv("PROJECT_ID")
    if project_id:
        return project_id
    try:
        _get_credentials()
    except Exception:
        return ""
    return _DEFAULT_PROJECT or ""


def get_mcp_auth_headers(_context: Any = None) -> dict[str, str]:
    """Returns refreshed OAuth headers for Google-managed remote MCP servers."""
    creds = _get_credentials()
    if not creds.valid:
        creds.refresh(Request())
    headers = {"Authorization": f"Bearer {creds.token}"}
    project_id = get_project_id()
    if project_id:
        headers["x-goog-user-project"] = project_id
    return headers


def _get_client() -> bigquery.Client:
    """Returns a cached BigQuery client for the active Google Cloud project."""
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = bigquery.Client(project=get_project_id() or None)
    return _CLIENT


def _dataset_ref(client: bigquery.Client) -> str:
    dataset = os.getenv("BQ_DATASET", "cymbal_shop")
    return f"{client.project}.{dataset}"


def fetch_order_with_customer(order_id: str) -> dict[str, Any] | None:
    """Queries BigQuery for an order joined with its customer's return history."""
    client = _get_client()
    ds = _dataset_ref(client)
    query = f"""
        SELECT
            o.order_id,
            o.product_name,
            o.category,
            CAST(o.order_total_usd AS FLOAT64) AS order_total_usd,
            o.region,
            o.order_status,
            CAST(o.days_since_delivery AS INT64) AS days_since_delivery,
            c.full_name AS customer_name,
            c.loyalty_tier,
            CAST(c.lifetime_returns AS INT64) AS lifetime_returns
        FROM `{ds}.orders` AS o
        JOIN `{ds}.customers` AS c
          ON o.customer_id = c.customer_id
        WHERE UPPER(o.order_id) = @order_id
        LIMIT 1
    """
    job_config = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("order_id", "STRING", order_id.strip().upper())
        ]
    )
    rows = list(client.query(query, job_config=job_config).result())
    if not rows:
        return None
    return dict(rows[0].items())


def record_refund(order_id: str, amount_usd: float, reason: str) -> dict[str, Any]:
    """Inserts an approved refund record into the BigQuery refunds table."""
    client = _get_client()
    ds = _dataset_ref(client)
    refund_id = f"REF-{uuid.uuid4().hex[:8].upper()}"
    created_at = datetime.datetime.now(datetime.timezone.utc)

    query = f"""
        INSERT INTO `{ds}.refunds`
            (refund_id, order_id, amount_usd, reason, status, created_at)
        VALUES
            (@refund_id, @order_id, @amount_usd, @reason, @status, @created_at)
    """
    job_config = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("refund_id", "STRING", refund_id),
            bigquery.ScalarQueryParameter("order_id", "STRING", order_id.strip().upper()),
            bigquery.ScalarQueryParameter("amount_usd", "FLOAT64", float(amount_usd)),
            bigquery.ScalarQueryParameter("reason", "STRING", reason),
            bigquery.ScalarQueryParameter("status", "STRING", "REFUND_ISSUED"),
            bigquery.ScalarQueryParameter("created_at", "TIMESTAMP", created_at),
        ]
    )
    client.query(query, job_config=job_config).result()

    return {
        "status": "REFUND_ISSUED",
        "refund_id": refund_id,
        "order_id": order_id.strip().upper(),
        "amount_usd": float(amount_usd),
        "reason": reason,
        "created_at": created_at.isoformat(),
    }
