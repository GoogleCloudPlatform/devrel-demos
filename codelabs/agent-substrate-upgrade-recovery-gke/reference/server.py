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

"""PID-1 entrypoint for triage-bot v2 implementing the Agent Substrate SIGTERM contract.

Per Agent Substrate eviction semantics, when a Worker Pod receives SIGTERM,
ateworker forwards SIGTERM to each actor container's PID 1 and provides a
30-minute shutdown window for the harness to call SuspendActor (--mode=sync).
If PID 1 exits on SIGTERM (uvicorn's default behavior), the actor cannot be
suspended and unsaved state is lost.
"""

import os
import signal
import uvicorn

from app import app, mark_eviction_pending


class SubstrateServer(uvicorn.Server):
  """Uvicorn server that catches SIGTERM without exiting PID 1."""

  def handle_exit(self, sig: int, frame) -> None:
    if sig == signal.SIGTERM:
      mark_eviction_pending()
      return
    super().handle_exit(sig, frame)


def main() -> None:
  port = int(os.environ.get("PORT", "80"))
  config = uvicorn.Config(app, host="0.0.0.0", port=port, log_level="info")
  server = SubstrateServer(config)
  server.run()


if __name__ == "__main__":
  main()
