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

"""The wait tool, in both modes: pause before the next step.

A rollout or a model restart takes minutes. A code-mode program can sleep
inside the sandbox, but in direct mode the only other way to let time pass is
to call another tool, and every call is a model turn that reads the whole
conversation again. Both modes get the same tool and the same instruction, so
the comparison is about tool calls versus programs, not about which mode can
pause.
"""

from __future__ import annotations

import asyncio
from typing import Any

from google.adk.tools import FunctionTool

MAX_WAIT_S = 60

_sleep = asyncio.sleep  # tests replace it


async def wait(seconds: int) -> dict[str, Any]:
    """Waits before your next step, for example while a rollout or a model restart finishes.

    Call it between checks instead of checking the same thing again right away.

    Args:
      seconds: How long to wait, from 1 to 60.
    """
    try:
        asked = int(seconds)
    except (TypeError, ValueError):
        return {"error": f"seconds must be a whole number from 1 to {MAX_WAIT_S}"}
    waited = max(1, min(asked, MAX_WAIT_S))
    await _sleep(waited)
    out: dict[str, Any] = {"waited_seconds": waited}
    if waited != asked:
        out["note"] = f"seconds must be from 1 to {MAX_WAIT_S}; waited {waited}"
    return out


def make_tool() -> FunctionTool:
    """The wait tool as an ADK function tool."""
    return FunctionTool(wait)
