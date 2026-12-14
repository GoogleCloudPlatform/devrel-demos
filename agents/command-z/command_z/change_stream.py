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

"""Direct Python reader for Google Cloud Spanner Change Streams (no Dataflow required).

Uses Spanner's native `execute_streaming_sql` RPC directly over `READ_<stream_name>`
with full child-partition BFS traversal and PartialResultSet chunk reassembly.
"""

from __future__ import annotations

import collections
import datetime
import json
import re
from typing import Any

from google.api_core import exceptions as gcp_exceptions
from google.cloud import spanner_v1
from google.cloud.spanner_v1 import param_types
from google.protobuf.json_format import MessageToDict

from command_z import config
from command_z.spanner_store import get_database, utc_now

__all__ = ["read_change_stream_records"]

_EARLIEST_TS_RE = re.compile(r"earliest read timestamp:\s*([0-9T:\-\.\s\+Z]+)")


def _parse_json_maybe(val: Any) -> Any:
    if isinstance(val, str):
        try:
            return json.loads(val)
        except Exception:
            return val
    return val


def _merge_chunk_val(prev: Any, nxt: Any) -> Any:
    """Merge a split Spanner PartialResultSet chunked_value cleanly."""
    if isinstance(prev, str) and isinstance(nxt, str):
        return prev + nxt
    if isinstance(prev, list) and isinstance(nxt, list):
        if not prev:
            return nxt
        if not nxt:
            return prev
        merged = list(prev[:-1])
        merged.append(_merge_chunk_val(prev[-1], nxt[0]))
        merged.extend(nxt[1:])
        return merged
    return nxt


def _stream_partition_rows(
    db,
    session_name: str,
    sql: str,
    start_time: datetime.datetime,
    end_time: datetime.datetime,
    partition_token: str | None,
) -> list[Any]:
    """Execute one Change Stream partition query and reassemble chunked rows."""
    params: dict[str, Any] = {
        "start_time": start_time.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "end_time": end_time.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "partition_token": partition_token,
    }
    ptypes = {
        "start_time": param_types.TIMESTAMP,
        "end_time": param_types.TIMESTAMP,
        "partition_token": param_types.STRING,
    }
    req = spanner_v1.ExecuteSqlRequest(
        session=session_name,
        sql=sql,
        params=params,
        param_types=ptypes,
        transaction=spanner_v1.TransactionSelector(
            single_use=spanner_v1.TransactionOptions(
                read_only=spanner_v1.TransactionOptions.ReadOnly(strong=True)
            )
        ),
    )

    values: list[Any] = []
    pending_chunk = False
    for chunk in db.spanner_api.execute_streaming_sql(request=req):
        d = MessageToDict(chunk._pb)
        chunk_vals = d.get("values") or []
        if pending_chunk and values and chunk_vals:
            values[-1] = _merge_chunk_val(values[-1], chunk_vals[0])
            values.extend(chunk_vals[1:])
        else:
            values.extend(chunk_vals)
        pending_chunk = bool(d.get("chunkedValue"))
    return values


def read_change_stream_records(
    start_time: datetime.datetime,
    end_time: datetime.datetime | None = None,
    stream_name: str = config.CHANGE_STREAM_NAME,
) -> list[dict[str, Any]]:
    """Query Spanner Change Stream TVF directly via BFS over child partitions."""
    if end_time is None:
        end_time = utc_now()

    db = get_database()
    sql = f"""
        SELECT ChangeRecord
        FROM READ_{stream_name}(
            start_timestamp => @start_time,
            end_timestamp => @end_time,
            partition_token => @partition_token,
            heartbeat_milliseconds => 2000
        )
    """

    session = db.session()
    session.create()
    records: list[dict[str, Any]] = []
    try:
        queue: collections.deque[tuple[str | None, datetime.datetime]] = collections.deque(
            [(None, start_time)]
        )
        seen_tokens: set[str | None] = {None}

        while queue:
            token, p_start = queue.popleft()
            if p_start >= end_time:
                continue
            try:
                rows = _stream_partition_rows(db, session.name, sql, p_start, end_time, token)
            except gcp_exceptions.OutOfRange as exc:
                m = _EARLIEST_TS_RE.search(str(exc))
                if m and token is None:
                    raw_ts = m.group(1).strip().rstrip(".").replace(" ", "T")
                    if raw_ts.endswith("+00"):
                        raw_ts += ":00"
                    clamped = datetime.datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
                    clamped += datetime.timedelta(milliseconds=1)
                    if clamped < end_time:
                        rows = _stream_partition_rows(db, session.name, sql, clamped, end_time, token)
                    else:
                        continue
                else:
                    raise

            for change_record_array in rows:
                if not isinstance(change_record_array, list):
                    continue
                for entry in change_record_array:
                    if not isinstance(entry, list) or len(entry) < 3:
                        continue
                    data_change_records = entry[0] or []
                    child_partitions_records = entry[2] or []

                    for cp in child_partitions_records:
                        cp_start = datetime.datetime.fromisoformat(cp[0].replace("Z", "+00:00"))
                        for child in cp[2] or []:
                            ctok = child[0]
                            if ctok and ctok not in seen_tokens:
                                seen_tokens.add(ctok)
                                queue.append((ctok, cp_start))

                    for dcr in data_change_records:
                        col_types = []
                        for ct in dcr[5] or []:
                            ctype_obj = _parse_json_maybe(ct[1])
                            code = ctype_obj.get("code") if isinstance(ctype_obj, dict) else str(ctype_obj)
                            col_types.append(
                                {
                                    "name": ct[0],
                                    "code": code,
                                    "is_primary_key": bool(ct[2]),
                                    "ordinal_position": int(ct[3] or 0),
                                }
                            )

                        parsed_mods = [
                            {
                                "keys": _parse_json_maybe(mod[0]) or {},
                                "new_values": _parse_json_maybe(mod[1]) or {},
                                "old_values": _parse_json_maybe(mod[2]) or {},
                            }
                            for mod in (dcr[6] or [])
                        ]

                        records.append(
                            {
                                "commit_timestamp": str(dcr[0]),
                                "record_sequence": str(dcr[1] or ""),
                                "server_transaction_id": str(dcr[2] or ""),
                                "table_name": str(dcr[4] or ""),
                                "column_types": col_types,
                                "mods": parsed_mods,
                                "mod_type": str(dcr[7] or ""),
                                "value_capture_type": str(dcr[8] or ""),
                                "transaction_tag": str(dcr[11] or ""),
                                "is_system_transaction": bool(dcr[12]),
                            }
                        )
    finally:
        try:
            session.delete()
        except Exception:
            pass

    records.sort(key=lambda r: (r["commit_timestamp"], r["server_transaction_id"], r["record_sequence"]))
    return records
