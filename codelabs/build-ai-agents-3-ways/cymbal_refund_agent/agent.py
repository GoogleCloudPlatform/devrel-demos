"""Cymbal Shop Order & Refund Support Agent built with ADK and BigQuery MCP."""

from __future__ import annotations

import os
from typing import Any

from google.adk.agents import LlmAgent
from google.adk.apps import App
from google.adk.models import Gemini
from google.adk.tools.mcp_tool import McpToolset, StreamableHTTPConnectionParams
from google.genai import types

from .db import (
    fetch_order_with_customer,
    get_mcp_auth_headers,
    get_project_id,
    record_refund,
)

PROJECT_ID = get_project_id()
BQ_DATASET = os.getenv("BQ_DATASET", "cymbal_shop")
BIGQUERY_MCP_URL = "https://bigquery.googleapis.com/mcp"

SYSTEM_INSTRUCTION = f"""You are the Cymbal Shop Order & Refund Support Agent.

Your BigQuery project is `{PROJECT_ID}` and dataset is `{BQ_DATASET}`
with tables `orders`, `customers`, and `refunds`.

Follow these rules on every request:
1. Always query `{PROJECT_ID}.{BQ_DATASET}.orders` joined with `{PROJECT_ID}.{BQ_DATASET}.customers` on `customer_id` using the BigQuery MCP tool `execute_sql_readonly` first to check live order status, `order_total_usd`, `days_since_delivery`, and `lifetime_returns`. Never include raw customer `email` or `phone_number` in your reply.
2. Ineligible orders (not DELIVERED or `days_since_delivery` > 30): politely explain why a refund cannot be issued yet.
3. Auto-Approval (DELIVERED, `days_since_delivery` <= 30, `order_total_usd` strictly under $100 USD, AND `lifetime_returns` < 3): call `issue_refund` immediately and share the confirmation ID.
4. Standard Review ($100 to $199.99 USD and `lifetime_returns` < 3): confirm details and tell the customer the request is queued for support review (do not call `issue_refund`).
5. Manager Approval ($200 USD or more, OR `lifetime_returns` >= 3): do NOT call `issue_refund`. Summarize the order and state that Human Manager Approval is required.
6. Keep answers clear, friendly, and concise.
"""

# TODO 1: Connect to Google's managed BigQuery MCP server (read-only tools).
bq_mcp_tools = None


def issue_refund(order_id: str, amount_usd: float, reason: str) -> dict[str, Any]:
    """Issue a self-service refund for an eligible order under $100 and record it in BigQuery.

    Args:
        order_id: Order number to refund (for example, ORD-1002).
        amount_usd: Refund amount in USD (must not exceed the original order total).
        reason: Brief explanation of why the customer is requesting a refund.
    """
    # TODO 2: Validate policy limits and insert the refund row via record_refund().
    raise NotImplementedError("Complete TODO 2 from the codelab instructions.")


# TODO 3: Define `root_agent` (LlmAgent) and `app` (App).
root_agent = None
app = None
