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

"""Hermetic test fixtures disabling outbound Cloud Trace calls during pytest."""

from __future__ import annotations

import pytest

from command_z import config


@pytest.fixture(autouse=True)
def _hermetic_offline_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure emit_span never attempts Cloud Trace network calls even when .env exists."""
    monkeypatch.setattr(config, "PROJECT_ID", "")
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "")
    monkeypatch.setenv("COMMAND_Z_PROJECT_ID", "")
