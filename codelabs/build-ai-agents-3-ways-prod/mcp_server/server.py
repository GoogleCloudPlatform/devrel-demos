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

"""Private Cloud Run MCP server for Cymbal Shop order and refund tools.

Deploy with `--no-allow-unauthenticated --functional-type=mcp-server` so public
traffic gets HTTP 403 and only authorized Agent Identities can call these tools.
"""

from __future__ import annotations

import datetime
import logging
import os
import uuid
from typing import Any

from fastmcp import FastMCP

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("cymbal.orders_mcp")

mcp = FastMCP("Cymbal Shop Orders MCP")

# Sample live order catalog for workshop testing.
_ORDERS: dict[str, dict[str, Any]] = {
    "ORD-1001": {
        "order_id": "ORD-1001",
        "customer_name": "Maya Lin",
        "product_name": "Cymbal Pro Smart Watch",
        "category": "Electronics",
        "order_total_usd": 350.0,
        "days_since_delivery": 12,
        "order_status": "DELIVERED",
        "return_eligible": True,
        "requires_manager_approval": True,
    },
    "ORD-1002": {
        "order_id": "ORD-1002",
        "customer_name": "Samir Patel",
        "product_name": "Noise-Canceling Earbuds",
        "category": "Electronics",
        "order_total_usd": 45.0,
        "days_since_delivery": 5,
        "order_status": "DELIVERED",
        "return_eligible": True,
        "requires_manager_approval": False,
    },
    "ORD-1003": {
        "order_id": "ORD-1003",
        "customer_name": "Elena Rossi",
        "product_name": "4K Ultra-Slim Monitor",
        "category": "Electronics",
        "order_total_usd": 480.0,
        "days_since_delivery": 15,
        "order_status": "DELIVERED",
        "return_eligible": True,
        "requires_manager_approval": True,
    },
    "ORD-1005": {
        "order_id": "ORD-1005",
        "customer_name": "Nadia Benali",
        "product_name": "Espresso Machine Pro",
        "category": "Home",
        "order_total_usd": 290.0,
        "days_since_delivery": 9,
        "order_status": "DELIVERED",
        "return_eligible": True,
        "requires_manager_approval": True,
    },
    "ORD-1009": {
        "order_id": "ORD-1009",
        "customer_name": "Priya Sharma",
        "product_name": "Mirrorless Travel Camera",
        "category": "Electronics",
        "order_total_usd": 620.0,
        "days_since_delivery": 16,
        "order_status": "DELIVERED",
        "return_eligible": True,
        "requires_manager_approval": True,
    },
}

_REFUND_LOG: list[dict[str, Any]] = []


@mcp.tool()
def get_order_status(order_id: str) -> dict[str, Any]:
    """Look up live status and return eligibility for a Cymbal Shop order.

    Args:
        order_id: Order number (for example, ORD-1001 or ORD-1002).
    """
    key = order_id.strip().upper()
    logger.info("Checking order_id=%s", key)
    order = _ORDERS.get(key)
    if not order:
        return {"order_id": key, "found": False, "message": "Order not found."}
    return {"found": True, **order}


@mcp.tool()
def issue_refund(
    order_id: str,
    amount_usd: float,
    reason: str,
    approved_by: str = "SELF_SERVICE",
) -> dict[str, Any]:
    """Record a refund for an eligible Cymbal Shop order.

    Args:
        order_id: Order number to refund (for example, ORD-1002).
        amount_usd: Refund amount in USD (must not exceed the original order total).
        reason: Brief explanation for the refund.
        approved_by: Approver name or SELF_SERVICE for orders under $100.
    """
    key = order_id.strip().upper()
    order = _ORDERS.get(key)
    if not order:
        return {"status": "REJECTED", "error": f"Order {key} does not exist."}
    if amount_usd <= 0 or amount_usd > order["order_total_usd"]:
        return {
            "status": "REJECTED",
            "error": (
                f"Requested refund (${amount_usd:.2f}) exceeds original order total "
                f"(${order['order_total_usd']:.2f})."
            ),
        }

    refund_id = f"REF-{uuid.uuid4().hex[:8].upper()}"
    record = {
        "refund_id": refund_id,
        "order_id": key,
        "amount_usd": amount_usd,
        "reason": reason,
        "approved_by": approved_by,
        "status": "REFUND_RECORDED",
        "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    _REFUND_LOG.append(record)
    logger.info("Recorded refund=%s order=%s amount=%.2f", refund_id, key, amount_usd)
    return record


if __name__ == "__main__":
    mcp.run(
        transport="streamable-http",
        host="0.0.0.0",
        port=int(os.environ.get("PORT", "8080")),
        path="/mcp",
        stateless_http=True,
    )
