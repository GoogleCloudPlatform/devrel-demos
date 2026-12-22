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

"""Built-in and generic RecoveryConnectors with lazy cloud SDK imports."""

from __future__ import annotations

from typing import Any

__all__ = [
    "AuditOnlyConnector",
    "CloudTasksOutboxConnector",
    "CompensatingRestConnector",
    "GcsObjectConnector",
    "SpannerConnector",
]

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "AuditOnlyConnector": ("command_z.connectors.audit_only", "AuditOnlyConnector"),
    "CloudTasksOutboxConnector": ("command_z.connectors.cloud_tasks", "CloudTasksOutboxConnector"),
    "CompensatingRestConnector": ("command_z.connectors.rest_compensating", "CompensatingRestConnector"),
    "GcsObjectConnector": ("command_z.connectors.gcs", "GcsObjectConnector"),
    "SpannerConnector": ("command_z.connectors.spanner", "SpannerConnector"),
}


def __getattr__(name: str) -> Any:
    if name in _LAZY_EXPORTS:
        module_name, attr_name = _LAZY_EXPORTS[name]
        module = __import__(module_name, fromlist=[attr_name])
        return getattr(module, attr_name)
    raise AttributeError(f"module 'command_z.connectors' has no attribute {name!r}")
