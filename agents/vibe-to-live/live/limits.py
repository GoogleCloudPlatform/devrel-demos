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

"""Hard runtime caps, repeat-tool circuit breaker, and per-user rate limiting (live/).

Mitigates OWASP Unbounded Consumption ("Denial of Wallet") in Pillar 3:
- max_steps per agent run
- 3-strike identical tool-call circuit breaker
- max_output_tokens and max_prompt_chars ceilings
- thread-safe, memory-bounded sliding-window per-user rate limit
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import json
import threading
import time
from typing import Any


MAX_AGENT_STEPS = 5
MAX_REPEAT_TOOL_CALLS = 3
MAX_OUTPUT_TOKENS = 512
MAX_QUERY_ROWS = 50
MAX_PROMPT_CHARS = 2000
MAX_REQUEST_BODY_BYTES = 16 * 1024


class BudgetExceededError(RuntimeError):
    """Raised when an agent exceeds step or repeat-tool circuit-breaker caps."""


class RateLimiter:
    """Thread-safe, memory-bounded sliding-window rate limiter."""

    def __init__(
        self,
        max_requests: int = 20,
        window_seconds: int = 60,
        max_tracked_keys: int = 2048,
    ) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.max_tracked_keys = max_tracked_keys
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, now: float | None = None) -> bool:
        ts = now if now is not None else time.monotonic()
        cutoff = ts - self.window_seconds
        with self._lock:
            bucket = self._hits.get(key)
            if bucket is not None:
                while bucket and bucket[0] <= cutoff:
                    bucket.popleft()
                if not bucket:
                    del self._hits[key]
                    bucket = None

            if bucket is None and len(self._hits) >= self.max_tracked_keys:
                self._evict_expired_locked(cutoff)
                if len(self._hits) >= self.max_tracked_keys:
                    return False

            if bucket is None:
                bucket = deque()
                self._hits[key] = bucket

            if len(bucket) >= self.max_requests:
                return False
            bucket.append(ts)
            return True

    def _evict_expired_locked(self, cutoff: float) -> None:
        stale_keys = []
        for k, q in self._hits.items():
            while q and q[0] <= cutoff:
                q.popleft()
            if not q:
                stale_keys.append(k)
        for k in stale_keys:
            del self._hits[k]

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


@dataclass
class AgentLoopGuard:
    """Enforces max_steps and 3-strike identical-tool-call circuit breaking."""

    max_steps: int = MAX_AGENT_STEPS
    max_repeats: int = MAX_REPEAT_TOOL_CALLS
    steps_used: int = 0
    _call_counts: dict[str, int] = field(default_factory=dict)

    def record_step(self, tool_name: str, tool_args: dict[str, Any]) -> None:
        self.steps_used += 1
        if self.steps_used > self.max_steps:
            raise BudgetExceededError(
                f"Agent step cap exceeded ({self.steps_used} > {self.max_steps})."
            )
        sig = f"{tool_name}:{json.dumps(tool_args, sort_keys=True, default=str)}"
        count = self._call_counts.get(sig, 0) + 1
        self._call_counts[sig] = count
        if count >= self.max_repeats:
            raise BudgetExceededError(
                f"Circuit breaker tripped: repeated identical call to {tool_name} ({count}x)."
            )
