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

"""The agent server: adk web and the tool bridge in one process.

adk web serves both modes as two apps (sre_code and sre_direct) on
127.0.0.1:8000, which `make web` reaches through a port-forward and the
terminal REPL (`make chat`) reaches from inside the pod. The tool bridge
listens on :9000 for programs in the sandbox. One process holds both, so a
run token always reaches the process that minted it, and the bridge's MCP
calls share the agent's connections and event loop. The same loopback port
also serves the checks (checks.py) and the benchmark runs (bench.py).

Usage: python -m sre_agent.serve
"""

from __future__ import annotations

import contextlib
import logging
import os
import pathlib

import uvicorn
from google.adk.cli.fast_api import get_fast_api_app

from . import agent
from . import bench
from . import checks

APPS_DIR = pathlib.Path(__file__).resolve().parent.parent / "apps"

logger = logging.getLogger(__name__)


def build_app(host: str, port: int):
    rt = agent.runtime()

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        await rt.start()
        try:
            yield
        finally:
            await rt.aclose()

    app = get_fast_api_app(
        agents_dir=str(APPS_DIR),
        web=True,
        # Sessions live in memory: the demo needs no database, and the root
        # file system stays read-only.
        session_service_uri="memory://",
        artifact_service_uri="memory://",
        memory_service_uri="memory://",
        use_local_storage=False,
        host=host,
        bind_host=host,
        port=port,
        lifespan=lifespan,
    )

    async def run_check(name: str) -> dict:
        """smoke, s3 or s4 (see checks.py); reachable only on this loopback port."""
        return await checks.run_check(rt, name)

    app.add_api_route("/checks/{name}", run_check, methods=["POST"])
    # Benchmark runs (bench.py), on the same loopback port: one task, one mode, one fresh session.
    bench.install(app, rt)
    return app


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper(),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    host = os.environ.get("WEB_HOST", "127.0.0.1")
    port = int(os.environ.get("WEB_PORT", "8000"))
    uvicorn.run(build_app(host, port), host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
