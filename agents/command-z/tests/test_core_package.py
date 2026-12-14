# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Offline unit tests for the schema-agnostic `command_z` core package.

Runs with zero cloud credentials, zero live GCP resources, and zero dependency on
`examples/billing_demo`.
"""

from __future__ import annotations

import base64
import datetime
import decimal
import json
import subprocess
import sys
from typing import Any

import pytest

from command_z.auth import IdentityError, IdentityVerifier
from command_z.connector import (
    ConnectorRegistry,
    ConnectorRewindOutcome,
    InMemoryIntentStore,
    QuarantinedRunError,
    RewindCapability,
    RewindContext,
    ToolCallContext,
    ToolSpec,
)
from command_z.connectors.audit_only import AuditOnlyConnector
from command_z.connectors.gcs import GcsObjectConnector
from command_z.connectors.rest_compensating import CompensatingRestConnector
from command_z.gateway import execute_gateway_tool
from command_z.orchestrator import orchestrate_connector_rewind
from command_z.report import build_remediation_report
from command_z.spanner_planner import (
    SpannerSchemaConfig,
    TableSpec,
    _norm_compare,
    parse_commit_timestamp,
    plan_unit_rewinds,
    verify_unit_matches_agent_after_state,
)
from command_z.telemetry import parse_traceparent

ORDERS_SCHEMA = SpannerSchemaConfig(
    unit_label="OrderUnit",
    root_table="Orders",
    tables=(
        TableSpec(
            name="Orders",
            pk_cols=("OrderId",),
            columns=("OrderId", "CustomerId", "Status", "TotalCents", "UpdatedAt"),
            unit_key_col="OrderId",
            insert_order=0,
            delete_order=1,
            parent_table=None,
            commit_timestamp_cols=("UpdatedAt",),
        ),
        TableSpec(
            name="OrderItems",
            pk_cols=("OrderId", "ItemId"),
            columns=("OrderId", "ItemId", "Sku", "Qty", "Status"),
            unit_key_col="OrderId",
            insert_order=1,
            delete_order=0,
            parent_table="Orders",
        ),
    ),
)


def _make_jwt(payload: dict[str, Any]) -> str:
    header_b64 = base64.urlsafe_b64encode(b'{"alg":"RS256","typ":"JWT"}').decode("ascii").rstrip("=")
    payload_b64 = (
        base64.urlsafe_b64encode(json.dumps(payload).encode("utf-8")).decode("ascii").rstrip("=")
    )
    return f"{header_b64}.{payload_b64}.fakesig"


def _failing_token_verifier(_token: str, _audience: str) -> dict[str, Any]:
    raise ValueError("Not a standard Google OIDC token")


def _change_record(
    *,
    table: str,
    mod_type: str,
    tag: str,
    ts: str,
    keys: dict[str, Any],
    old_values: dict[str, Any] | None = None,
    new_values: dict[str, Any] | None = None,
    tx_id: str = "tx-1",
    seq: str = "00000001",
    column_types: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    return {
        "table_name": table,
        "mod_type": mod_type,
        "transaction_tag": tag,
        "commit_timestamp": ts,
        "server_transaction_id": tx_id,
        "record_sequence": seq,
        "column_types": column_types or [],
        "mods": [
            {
                "keys": keys,
                "old_values": old_values or {},
                "new_values": new_values or {},
            }
        ],
    }


# ---------------------------------------------------------------------------
# 1. Zero eager cloud SDK imports in cloud-agnostic core modules
# ---------------------------------------------------------------------------


def test_core_contract_and_non_gcp_connectors_import_zero_google_cloud_sdks() -> None:
    code = (
        "import sys; "
        "import command_z; "
        "import command_z.connector; "
        "import command_z.connectors; "
        "from command_z.connectors.rest_compensating import CompensatingRestConnector; "
        "from command_z.connectors.audit_only import AuditOnlyConnector; "
        "from command_z.spanner_planner import plan_unit_rewinds; "
        "gcp_mods = [m for m in sys.modules if m.startswith('google.cloud.')]; "
        "assert not gcp_mods, f'Unexpected eager GCP SDK imports: {gcp_mods}'"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr


# ---------------------------------------------------------------------------
# 2. IdentityVerifier fail-closed guards
# ---------------------------------------------------------------------------


def test_identity_verifier_rejects_missing_auth_header_in_oidc_mode() -> None:
    verifier = IdentityVerifier(auth_mode="oidc", oidc_audience="https://gateway.example.run.app")
    with pytest.raises(IdentityError) as exc_info:
        verifier.verify({})
    assert exc_info.value.status_code == 401
    assert exc_info.value.reason_code == "MISSING_AUTH_TOKEN"


@pytest.mark.parametrize("auth_header", ["Basic dXNlcjpwYXNz", "Bearer", "Bearer   ", "Token xyz"])
def test_identity_verifier_rejects_invalid_bearer_header(auth_header: str) -> None:
    verifier = IdentityVerifier(auth_mode="oidc", oidc_audience="https://gateway.example.run.app")
    with pytest.raises(IdentityError) as exc_info:
        verifier.verify({"Authorization": auth_header})
    assert exc_info.value.status_code == 401
    assert exc_info.value.reason_code == "INVALID_AUTH_HEADER"


def test_identity_verifier_rejects_missing_oidc_audience() -> None:
    verifier = IdentityVerifier(auth_mode="oidc", oidc_audience="")
    with pytest.raises(IdentityError) as exc_info:
        verifier.verify({"Authorization": "Bearer header.payload.sig"})
    assert exc_info.value.status_code == 401
    assert exc_info.value.reason_code == "OIDC_NOT_CONFIGURED"


def test_identity_verifier_rejects_raw_spiffe_header_without_bearer_token() -> None:
    verifier = IdentityVerifier(
        auth_mode="oidc",
        oidc_audience="https://gateway.example.run.app",
        allowed_principals=["spiffe://proj.global.agents.goog/ns/default/sa/agent"],
        trust_cloud_run_iam=True,
    )
    with pytest.raises(IdentityError) as exc_info:
        verifier.verify({"X-Spiffe-Id": "spiffe://proj.global.agents.goog/ns/default/sa/agent"})
    assert exc_info.value.status_code == 401
    assert exc_info.value.reason_code == "MISSING_AUTH_TOKEN"


@pytest.mark.parametrize(
    ("claim_key", "claim_value", "allowed_principal"),
    [
        (
            "spiffe_id",
            "spiffe://proj.global.agents.goog/ns/default/sa/orders-agent",
            "principal://proj.global.agents.goog/ns/default/sa/orders-agent",
        ),
        (
            "sub",
            "principal://proj.global.agents.goog/ns/default/sa/orders-agent",
            "spiffe://proj.global.agents.goog/ns/default/sa/orders-agent",
        ),
    ],
)
def test_identity_verifier_accepts_spiffe_jwt_with_cloud_run_iam(
    claim_key: str,
    claim_value: str,
    allowed_principal: str,
) -> None:
    audience = "https://gateway.example.run.app"
    token = _make_jwt({"iss": "https://agents.global.proj.workload.id.goog", "aud": f"{audience}/", claim_key: claim_value})
    verifier = IdentityVerifier(
        auth_mode="oidc",
        oidc_audience=audience,
        allowed_principals=[allowed_principal],
        trust_cloud_run_iam=True,
        token_verifier=_failing_token_verifier,
    )
    identity = verifier.verify({"Authorization": f"Bearer {token}"})
    assert identity.principal == claim_value
    assert identity.claims["cloud_run_iam_verified"] is True


def test_identity_verifier_rejects_forged_issuer_and_audience_mismatch() -> None:
    audience = "https://gateway.example.run.app"
    forged = _make_jwt({"iss": "https://evil.example.com", "aud": audience, "spiffe_id": "spiffe://x/y"})
    wrong_aud = _make_jwt({"iss": "https://agents.global.proj.workload.id.goog", "aud": "https://other.run.app", "spiffe_id": "spiffe://x/y"})
    verifier = IdentityVerifier(
        auth_mode="oidc",
        oidc_audience=audience,
        trust_cloud_run_iam=True,
        token_verifier=_failing_token_verifier,
    )
    for tok in (forged, wrong_aud):
        with pytest.raises(IdentityError) as exc_info:
            verifier.verify({"Authorization": f"Bearer {tok}"})
        assert exc_info.value.reason_code == "INVALID_OIDC_TOKEN"


# ---------------------------------------------------------------------------
# 3. Schema-agnostic Spanner planner (non-billing Orders + OrderItems schema)
# ---------------------------------------------------------------------------


def test_parse_commit_timestamp_orders_fractional_nanoseconds_accurately() -> None:
    t_early = parse_commit_timestamp("2026-12-13T10:00:00.09Z")
    t_late = parse_commit_timestamp("2026-12-13T10:00:00.1Z")
    t_nano = parse_commit_timestamp("2026-12-13T10:00:00.100001999Z")
    assert t_early < t_late < t_nano


def test_schema_agnostic_planner_handles_orders_update_update_delete_out_of_order_timestamps() -> None:
    records = [
        _change_record(
            table="Orders",
            mod_type="DELETE",
            tag="run:ord1",
            ts="2026-12-13T10:00:00.2Z",
            tx_id="tx-3",
            keys={"OrderId": "ord_100"},
            old_values={"Status": "canceled", "TotalCents": 15000, "CustomerId": "cust_9"},
        ),
        _change_record(
            table="Orders",
            mod_type="UPDATE",
            tag="run:ord1",
            ts="2026-12-13T10:00:00.05Z",
            tx_id="tx-1",
            keys={"OrderId": "ord_100"},
            old_values={"Status": "open", "TotalCents": 15000},
            new_values={"Status": "pending_cancel"},
        ),
        _change_record(
            table="Orders",
            mod_type="UPDATE",
            tag="run:ord1",
            ts="2026-12-13T10:00:00.1Z",
            tx_id="tx-2",
            keys={"OrderId": "ord_100"},
            old_values={"Status": "pending_cancel"},
            new_values={"Status": "canceled"},
        ),
    ]
    unit_ops, conflicts, _live, _ct = plan_unit_rewinds(records, target_tag="run:ord1", schema=ORDERS_SCHEMA)
    assert conflicts == []
    op = unit_ops["ord_100"][0]
    assert op["op"] == "INSERT"
    assert op["agent_mod"] == "UPDATE+DELETE"
    assert op["old_values"] == {"Status": "open", "TotalCents": 15000, "CustomerId": "cust_9"}


@pytest.mark.parametrize("human_table", ["Orders", "OrderItems"])
def test_schema_agnostic_planner_holds_entire_order_unit_on_parent_or_child_conflict(human_table: str) -> None:
    human_keys = {"OrderId": "ord_200"} if human_table == "Orders" else {"OrderId": "ord_200", "ItemId": "itm_1"}
    records = [
        _change_record(
            table="Orders",
            mod_type="UPDATE",
            tag="run:ord2",
            ts="2026-12-13T10:01:00Z",
            tx_id="tx-a1",
            keys={"OrderId": "ord_200"},
            old_values={"Status": "open", "TotalCents": 9900},
            new_values={"Status": "canceled"},
        ),
        _change_record(
            table="OrderItems",
            mod_type="UPDATE",
            tag="run:ord2",
            ts="2026-12-13T10:01:00Z",
            tx_id="tx-a1",
            keys={"OrderId": "ord_200", "ItemId": "itm_1"},
            old_values={"Status": "open"},
            new_values={"Status": "canceled"},
        ),
        _change_record(
            table=human_table,
            mod_type="UPDATE",
            tag="human:fulfillment",
            ts="2026-12-13T10:01:20Z",
            tx_id="tx-h1",
            keys=human_keys,
            old_values={"Status": "canceled"},
            new_values={"Status": "shipped"},
        ),
    ]
    unit_ops, conflicts, live_activity, _ct = plan_unit_rewinds(records, target_tag="run:ord2", schema=ORDERS_SCHEMA)
    assert "ord_200" not in unit_ops
    assert len(conflicts) == 1
    assert conflicts[0]["table"] == "OrderUnit"
    assert conflicts[0]["unit_id"] == "ord_200"
    assert conflicts[0]["later_actor"] == "human:fulfillment"
    assert len(live_activity) == 1


def test_verify_unit_prevents_cascade_delete_when_human_added_child_order_item() -> None:
    ops = [
        {
            "op": "DELETE",
            "table": "Orders",
            "keys": {"OrderId": "ord_new"},
            "old_values": {},
            "expected_exists": True,
            "expected_cols": {"Status": "draft"},
            "agent_mod": "INSERT",
        }
    ]
    live_rows = {
        "Orders": {("ord_new",): {"OrderId": "ord_new", "Status": "draft"}},
        "OrderItems": {("ord_new", "itm_human"): {"OrderId": "ord_new", "ItemId": "itm_human", "Qty": 3}},
    }
    reason = verify_unit_matches_agent_after_state("ord_new", ops, live_rows, ORDERS_SCHEMA)
    assert reason is not None
    assert "OrderItems" in reason


class _FakeSpannerDatetime(datetime.datetime):
    """Mimics google.api_core.datetime_helpers.DatetimeWithNanoseconds without GCP imports."""

    def __new__(cls, *args: Any, nanosecond: int = 0, **kwargs: Any) -> "_FakeSpannerDatetime":
        microsecond = nanosecond // 1000 if nanosecond else (args[6] if len(args) > 6 else kwargs.get("microsecond", 0))
        if len(args) > 6:
            args = args[:6] + (microsecond,) + args[7:]
        else:
            kwargs["microsecond"] = microsecond
        obj = super().__new__(cls, *args, **kwargs)
        obj._nanosecond = nanosecond
        return obj

    @property
    def nanosecond(self) -> int:
        return self._nanosecond

    def astimezone(self, tz: datetime.tzinfo | None = None) -> "_FakeSpannerDatetime":
        # Mirrors google-api-core behavior where astimezone() drops .nanosecond to 0.
        converted = super().astimezone(tz)
        return _FakeSpannerDatetime(
            converted.year,
            converted.month,
            converted.day,
            converted.hour,
            converted.minute,
            converted.second,
            converted.microsecond,
            tzinfo=converted.tzinfo,
            nanosecond=0,
        )


@pytest.mark.parametrize(
    ("live_ts", "stream_ts"),
    [
        (datetime.datetime(2026, 12, 13, 10, 0, 0, tzinfo=datetime.timezone.utc), "2026-12-13T10:00:00Z"),
        (datetime.datetime(2026, 12, 13, 10, 0, 0, 500000, tzinfo=datetime.timezone.utc), "2026-12-13T10:00:00.5Z"),
        (
            datetime.datetime(2026, 12, 13, 5, 0, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=-5))),
            "2026-12-13T10:00:00Z",
        ),
        (datetime.datetime(2026, 12, 13, 10, 0, 0), "2026-12-13T10:00:00Z"),
        (
            _FakeSpannerDatetime(2026, 12, 13, 10, 0, 0, nanosecond=123456789, tzinfo=datetime.timezone.utc),
            "2026-12-13T10:00:00.123456789Z",
        ),
        (
            _FakeSpannerDatetime(
                2026,
                12,
                13,
                5,
                0,
                0,
                nanosecond=123456789,
                tzinfo=datetime.timezone(datetime.timedelta(hours=-5)),
            ),
            "2026-12-13T10:00:00.123456789Z",
        ),
        (
            _FakeSpannerDatetime(2026, 12, 13, 10, 0, 0, 123456, tzinfo=datetime.timezone.utc, nanosecond=0),
            "2026-12-13T10:00:00.123456Z",
        ),
        (
            _FakeSpannerDatetime(2026, 12, 13, 10, 0, 0, nanosecond=789, tzinfo=datetime.timezone.utc),
            "2026-12-13T10:00:00.000000789Z",
        ),
    ],
)
@pytest.mark.parametrize("pass_col_types", [False, True])
def test_verify_unit_matches_spanner_timestamp_formats(
    live_ts: datetime.datetime,
    stream_ts: str,
    pass_col_types: bool,
) -> None:
    schema = SpannerSchemaConfig(
        unit_label="OrderUnit",
        root_table="Orders",
        tables=(
            TableSpec(
                name="Orders",
                pk_cols=("OrderId",),
                columns=("OrderId", "Status", "ScheduledAt"),
                unit_key_col="OrderId",
            ),
        ),
    )
    ops = [
        {
            "op": "UPDATE",
            "table": "Orders",
            "keys": {"OrderId": "ord_ts"},
            "old_values": {"Status": "open"},
            "expected_exists": True,
            "expected_cols": {"Status": "scheduled", "ScheduledAt": stream_ts},
            "agent_mod": "UPDATE",
        }
    ]
    live_rows = {
        "Orders": {("ord_ts",): {"OrderId": "ord_ts", "Status": "scheduled", "ScheduledAt": live_ts}},
    }
    col_types = {"Orders": {"Status": "STRING", "ScheduledAt": "TIMESTAMP"}} if pass_col_types else None
    assert verify_unit_matches_agent_after_state("ord_ts", ops, live_rows, schema, col_types_by_table=col_types) is None


@pytest.mark.parametrize(
    ("live_ts", "stream_ts"),
    [
        (datetime.datetime(2026, 12, 13, 10, 0, 1, tzinfo=datetime.timezone.utc), "2026-12-13T10:00:00Z"),
        (
            datetime.datetime(2026, 12, 13, 10, 0, 0, 123457, tzinfo=datetime.timezone.utc),
            "2026-12-13T10:00:00.123456Z",
        ),
        (
            _FakeSpannerDatetime(2026, 12, 13, 10, 0, 0, nanosecond=123456790, tzinfo=datetime.timezone.utc),
            "2026-12-13T10:00:00.123456789Z",
        ),
    ],
)
def test_verify_unit_detects_real_timestamp_conflicts(live_ts: datetime.datetime, stream_ts: str) -> None:
    schema = SpannerSchemaConfig(
        unit_label="OrderUnit",
        root_table="Orders",
        tables=(
            TableSpec(
                name="Orders",
                pk_cols=("OrderId",),
                columns=("OrderId", "ScheduledAt"),
                unit_key_col="OrderId",
            ),
        ),
    )
    ops = [
        {
            "op": "UPDATE",
            "table": "Orders",
            "keys": {"OrderId": "ord_ts"},
            "old_values": {},
            "expected_exists": True,
            "expected_cols": {"ScheduledAt": stream_ts},
            "agent_mod": "UPDATE",
        }
    ]
    live_rows = {"Orders": {("ord_ts",): {"OrderId": "ord_ts", "ScheduledAt": live_ts}}}
    reason = verify_unit_matches_agent_after_state(
        "ord_ts",
        ops,
        live_rows,
        schema,
        col_types_by_table={"Orders": {"ScheduledAt": "TIMESTAMP"}},
    )
    assert reason is not None
    assert "ScheduledAt" in reason


@pytest.mark.parametrize(
    "lookalike",
    [
        "2026-12-13",
        "2026-12-13T10:00:00",
        "https://example.com/2026-12-13T10:00:00Z",
        '{"ts": "2026-12-13T10:00:00Z"}',
        " 2026-12-13T10:00:00Z ",
        "2026-02-30T10:00:00Z",
        "2026-12-13T10:00:00+25:00",
        "0001-01-01T00:00:00+05:00",
        "2026-12-13T10:00:00.1234567890Z",
        "00123",
        "²",
    ],
)
def test_norm_compare_precision_leaves_non_timestamp_lookalikes_untouched(lookalike: str) -> None:
    assert _norm_compare(lookalike) == lookalike


@pytest.mark.parametrize(
    ("col", "live_val", "stream_val"),
    [
        ("Note", "2026-12-13T05:00:00-05:00", "2026-12-13T10:00:00Z"),
        ("Code", "123", "00123"),
    ],
)
def test_verify_unit_detects_edits_on_explicit_string_columns(col: str, live_val: str, stream_val: str) -> None:
    schema = SpannerSchemaConfig(
        unit_label="OrderUnit",
        root_table="Orders",
        tables=(
            TableSpec(
                name="Orders",
                pk_cols=("OrderId",),
                columns=("OrderId", col),
                unit_key_col="OrderId",
            ),
        ),
    )
    ops = [
        {
            "op": "UPDATE",
            "table": "Orders",
            "keys": {"OrderId": "ord_str"},
            "old_values": {},
            "expected_exists": True,
            "expected_cols": {col: stream_val},
            "agent_mod": "UPDATE",
        }
    ]
    live_rows = {"Orders": {("ord_str",): {"OrderId": "ord_str", col: live_val}}}
    reason = verify_unit_matches_agent_after_state(
        "ord_str",
        ops,
        live_rows,
        schema,
        col_types_by_table={"Orders": {col: "STRING"}},
    )
    assert reason is not None
    assert col in reason


@pytest.mark.parametrize(
    ("col_type", "live_val", "stream_val", "expected_equal"),
    [
        ("BOOL", True, "true", True),
        ("BOOL", False, "false", True),
        ("BOOL", True, "false", False),
        ("INT64", 42, "42", True),
        ("INT64", True, 1, False),
        ("FLOAT64", 12.5, "12.5", True),
        ("FLOAT64", True, 1.0, False),
        ("FLOAT64", float("nan"), "NaN", True),
        ("NUMERIC", decimal.Decimal("12.50"), "12.5", True),
        ("BYTES", b"hello", "aGVsbG8=", True),
        ("JSON", {"b": 2, "a": 1}, '{"a":1,"b":2}', True),
        ("DATE", datetime.date(2026, 12, 13), "2026-12-13", True),
        (None, datetime.date(2026, 12, 13), "2026-12-13", True),
        (None, True, "1", False),
        (None, "00123", "123", False),
        (None, [1, "2"], ["1", 2], True),
        (None, (1, "2"), ["1", 2], True),
        (None, ["_nan"], float("nan"), False),
        (None, {"t": datetime.date(2026, 12, 13)}, {"t": datetime.date(2026, 12, 13)}, True),
        (None, {"t": datetime.date(2026, 12, 13)}, {"t": datetime.date(2026, 12, 14)}, False),
    ],
)
def test_norm_compare_typed_spanner_scalars(
    col_type: str | None,
    live_val: Any,
    stream_val: Any,
    expected_equal: bool,
) -> None:
    assert (_norm_compare(live_val, col_type) == _norm_compare(stream_val, col_type)) is expected_equal


# ---------------------------------------------------------------------------
# 4. Connectors (CompensatingRest, AuditOnly, GCS) + Gateway + Generic Report
# ---------------------------------------------------------------------------


def test_compensating_rest_and_audit_only_end_to_end_with_idempotency_and_conflicts() -> None:
    tickets: dict[str, dict[str, Any]] = {
        "tkt-100": {"status": "open", "priority": "high", "etag": "v1"},
        "tkt-200": {"status": "open", "priority": "normal", "etag": "v1"},
        "tkt-300": {"status": "open", "priority": "low", "etag": "v1"},
    }

    def _fetch(rid: str) -> dict[str, Any] | None:
        return dict(tickets[rid]) if rid in tickets else None

    def _mutate(rid: str, updates: dict[str, Any]) -> dict[str, Any]:
        cur = dict(tickets[rid])
        cur.update(updates)
        cur["etag"] = f"v{int(cur['etag'][1:]) + 1}"
        tickets[rid] = cur
        return dict(cur)

    def _compensate(rid: str, pre_state: dict[str, Any], _etag: str | None) -> dict[str, Any]:
        if rid == "tkt-300":
            raise RuntimeError("HTTP 409 ticket archived")
        restored = dict(pre_state)
        restored["etag"] = "v_restored"
        tickets[rid] = restored
        return dict(restored)

    rest_conn = CompensatingRestConnector(
        connector_id="ticketing_mcp",
        display_name="Ticketing MCP",
        tool_name="update_ticket",
        fetch_fn=_fetch,
        mutate_fn=_mutate,
        compensate_fn=_compensate,
    )
    payout_spec = ToolSpec(
        name="send_payout",
        description="Send an irreversible external payout.",
        parameters={"type": "OBJECT", "properties": {"resource_id": {"type": "STRING"}}, "required": ["resource_id"]},
        capability=RewindCapability.AUDIT_ONLY,
        reversibility="irreversible_external_saas",
        resource_layer="Payout API",
        unwind_mechanism="Surface receipt in Bucket 3.",
    )
    audit_conn = AuditOnlyConnector(
        connector_id="payout_api",
        display_name="Payout API",
        tool_spec=payout_spec,
        execute_fn=lambda args, _ctx: {
            "receipt_id": f"pay_{args['resource_id']}",
            "manual_remediation": f"Reconcile payout for {args['resource_id']} manually.",
        },
    )
    registry = ConnectorRegistry([rest_conn, audit_conn])
    store = InMemoryIntentStore()

    for tool_name, args in [
        ("update_ticket", {"resource_id": "tkt-100", "updates": {"status": "pending"}}),
        ("update_ticket", {"resource_id": "tkt-100", "updates": {"status": "closed"}}),
        ("update_ticket", {"resource_id": "tkt-200", "updates": {"status": "closed"}}),
        ("update_ticket", {"resource_id": "tkt-300", "updates": {"status": "closed"}}),
        ("send_payout", {"resource_id": "vendor_42"}),
    ]:
        out = execute_gateway_tool(
            run_id="run-core-1",
            tool_name=tool_name,
            args=args,
            registry=registry,
            intent_store=store,
            quarantine_checker=lambda _rid: False,
        )
        assert "error" not in out["result"]

    # Human edits tkt-200 after agent write -> ETag drifts -> Bucket 2 conflict
    tickets["tkt-200"]["priority"] = "urgent"
    tickets["tkt-200"]["etag"] = "v3"

    now = datetime.datetime.now(datetime.timezone.utc)
    dry_report = orchestrate_connector_rewind(
        registry=registry,
        intent_store=store,
        target_tag="run:run-core-1",
        window_start=now,
        run_id="run-core-1",
        dry_run=True,
    )
    assert dry_report["mode"] == "blast_radius_map"
    assert dry_report["impact"]["total_rewound_items"] == 2
    assert dry_report["impact"]["conflicts_held"] == 1
    assert dry_report["impact"]["irreversible_actions"] == 1
    assert tickets["tkt-100"]["status"] == "closed"

    applied = orchestrate_connector_rewind(
        registry=registry,
        intent_store=store,
        target_tag="run:run-core-1",
        window_start=now,
        run_id="run-core-1",
        dry_run=False,
    )
    assert tickets["tkt-100"]["status"] == "open"
    assert tickets["tkt-200"]["priority"] == "urgent"
    assert applied["impact"]["total_rewound_items"] == 1
    assert applied["impact"]["conflicts_held"] == 1
    assert applied["impact"]["irreversible_actions"] == 2
    assert "pay_vendor_42" in applied["markdown_report"]
    assert "tkt-300" in applied["markdown_report"]

    replayed = orchestrate_connector_rewind(
        registry=registry,
        intent_store=store,
        target_tag="run:run-core-1",
        window_start=now,
        run_id="run-core-1",
        dry_run=False,
    )
    assert replayed["impact"]["conflicts_held"] == 1
    assert replayed["buckets"]["rewound_cleanly"]["items"][0]["status"] == "already_compensated"


def test_compensating_rest_surfaces_pending_crash_and_holds_no_etag_human_edit() -> None:
    remote: dict[str, dict[str, Any]] = {"no-etag-1": {"status": "open", "owner": "alice"}}
    conn = CompensatingRestConnector(
        connector_id="no_etag_rest",
        display_name="No-ETag REST API",
        tool_name="update_record",
        fetch_fn=lambda rid: dict(remote[rid]) if rid in remote else None,
        mutate_fn=lambda rid, upd: (remote[rid].update(upd), dict(remote[rid]))[1],
        compensate_fn=lambda rid, pre, _e: (remote.__setitem__(rid, dict(pre)), dict(pre))[1],
    )
    store = InMemoryIntentStore()
    store.log_intent(
        run_id="run-edge",
        kind="compensating:no_etag_rest",
        target_name="rec-crashed",
        action="update_record",
        details={"pre_state": {"status": "open"}},
    )
    conn.execute_tool(
        "update_record",
        {"resource_id": "no-etag-1", "updates": {"status": "closed"}},
        ToolCallContext(run_id="run-edge", tx_tag="run:run-edge", intent_store=store),
    )
    remote["no-etag-1"]["owner"] = "bob"

    outcome = conn.apply_unwind(
        RewindContext(
            run_id="run-edge",
            target_tag="run:run-edge",
            rewind_tag="rewind:run-edge",
            window_start=datetime.datetime.now(datetime.timezone.utc),
            dry_run=False,
            intent_store=store,
        )
    )
    assert outcome.rewound_items == []
    assert len(outcome.conflicts) == 1
    assert remote["no-etag-1"]["owner"] == "bob"
    assert len(outcome.irreversible_items) == 1
    assert outcome.irreversible_items[0]["kind"] == "pending_outcome_unknown"


def test_gcs_connector_routes_restore_errors_to_irreversible_and_replays_idempotently() -> None:
    store = InMemoryIntentStore()
    iid_err = store.log_intent(
        run_id="run-gcs-err",
        kind="gcs",
        target_name="docs/expired.txt",
        action="delete",
        pre_generation=111,
    )
    store.confirm_intent(intent_id=iid_err, run_id="run-gcs-err", status="COMMITTED")
    iid_ok = store.log_intent(
        run_id="run-gcs-err",
        kind="gcs",
        target_name="docs/restored.txt",
        action="overwrite",
        pre_generation=222,
    )
    store.confirm_intent(intent_id=iid_ok, run_id="run-gcs-err", status="COMMITTED", new_generation=223)

    calls: list[str] = []

    def _fake_restore(**kw: Any) -> dict[str, Any]:
        calls.append(kw["object_name"])
        if kw["object_name"] == "docs/expired.txt":
            return {"object_name": "docs/expired.txt", "status": "error", "reason": "404 NotFound"}
        return {"object_name": kw["object_name"], "status": "rewound", "method": "object_versioning_copy"}

    conn = GcsObjectConnector(restore_fn=_fake_restore)
    ctx = RewindContext(
        run_id="run-gcs-err",
        target_tag="run:run-gcs-err",
        rewind_tag="rewind:run-gcs-err",
        window_start=datetime.datetime.now(datetime.timezone.utc),
        dry_run=False,
        intent_store=store,
    )
    out1 = conn.apply_unwind(ctx)
    assert len(out1.rewound_items) == 1
    assert len(out1.irreversible_items) == 1
    assert out1.irreversible_items[0]["kind"] == "gcs_restore_failed"

    calls.clear()
    out2 = conn.apply_unwind(ctx)
    assert "docs/restored.txt" not in calls  # idempotently skipped on replay
    assert any(item["method"] == "already_rewound_idempotent" for item in out2.rewound_items)


def test_connector_registry_rejects_duplicates_and_gateway_blocks_quarantined_run() -> None:
    calls: list[str] = []
    conn = CompensatingRestConnector(
        connector_id="mock_mcp",
        tool_name="patch_record",
        fetch_fn=lambda _rid: {"etag": "v1"},
        mutate_fn=lambda rid, _u: (calls.append(rid), {"etag": "v2"})[1],
        compensate_fn=lambda _rid, _p, _e: {},
    )
    registry = ConnectorRegistry([conn])
    with pytest.raises(ValueError, match="Duplicate connector_id"):
        registry.register(conn)

    colliding = CompensatingRestConnector(
        connector_id="other_mcp",
        tool_name="patch_record",
        fetch_fn=lambda _rid: None,
        mutate_fn=lambda _rid, _u: {},
        compensate_fn=lambda _rid, _p, _e: {},
    )
    with pytest.raises(ValueError, match="Duplicate tool name"):
        registry.register(colliding)

    store = InMemoryIntentStore()
    with pytest.raises(QuarantinedRunError):
        execute_gateway_tool(
            run_id="run-blocked",
            tool_name="patch_record",
            args={"resource_id": "rec-1", "updates": {"x": 1}},
            registry=registry,
            intent_store=store,
            quarantine_checker=lambda _rid: True,
        )
    assert calls == []

    unknown = execute_gateway_tool(
        run_id="run-ok",
        tool_name="missing_tool",
        args={},
        registry=registry,
        intent_store=store,
        quarantine_checker=lambda _rid: False,
    )
    assert unknown["connector_id"] == "unknown"


def test_parse_traceparent_valid_and_malformed() -> None:
    trace_id = "0AF7651916CD43DD8448EB211C80319C"
    span_id = "B7AD6B7169203331"
    ctx = parse_traceparent(f"  00-{trace_id}-{span_id}-01  ")
    assert ctx.trace_id == trace_id.lower()
    assert ctx.parent_span_id == span_id.lower()

    fresh = parse_traceparent("invalid-header")
    assert len(fresh.trace_id) == 32
    assert fresh.parent_span_id is None


def test_generic_report_builder_supports_custom_domain_enricher() -> None:
    outcome = ConnectorRewindOutcome(
        connector_id="spanner",
        display_name="Spanner (Orders)",
        capability=RewindCapability.CONFLICT_SAFE_UNWIND,
        rewound_items=[{"table": "Orders", "keys": {"OrderId": "ord_1"}, "rewind_applied": "INSERT"}],
    )

    def _enrich(rep: dict[str, Any], _outcomes: list[ConnectorRewindOutcome]) -> dict[str, Any]:
        rep["custom_impact_rows"] = [("Order GMV Restored", "$420.00")]
        rep["custom_sections"] = [("Fulfillment Notes", ["- Warehouse notified."])]
        return rep

    report = build_remediation_report(
        run_id="run-ord-1",
        target_tag="run:run-ord-1",
        rewind_tag="rewind:run-ord-1",
        dry_run=False,
        elapsed_ms=15,
        connector_outcomes=[outcome],
        domain_enricher=_enrich,
    )
    assert "| Order GMV Restored | $420.00 |" in report["markdown_report"]
    assert "## Fulfillment Notes" in report["markdown_report"]
    assert "MrrCents" not in report["markdown_report"]


def test_zero_outbound_log_references_in_core_and_examples() -> None:
    from pathlib import Path

    repo_root = Path(__file__).resolve().parent.parent
    for rel_dir in ("command_z", "examples"):
        for path in (repo_root / rel_dir).rglob("*"):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            if path.suffix in {".py", ".sql", ".js", ".html", ".md", ".sh", ".yaml", ".yml"}:
                text = path.read_text(encoding="utf-8")
                assert "OutboundLog" not in text, f"Stale OutboundLog reference in {path}"

