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

"""Local launcher for the optional Billing Demo Control Console (defaults to 127.0.0.1:8800)."""

from __future__ import annotations

import argparse
from pathlib import Path
import socket
import sys

# Ensure repo root is importable when invoked directly via `python3 examples/billing_demo/server.py`.
_REPO_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import uvicorn

from command_z import config
from examples.billing_demo.remediator_service.app import app


def run_server(host: str | None = None, port: int | None = None) -> None:
    bind_host = (host or config.BIND_HOST or "127.0.0.1").strip()
    bind_port = int(port or config.PORT)

    if bind_host == "::":
        sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        sock.bind(("::", bind_port))
        sock.listen(128)
        uv_config = uvicorn.Config(app, log_level="info")
        uvicorn.Server(uv_config).run(sockets=[sock])
    else:
        uvicorn.run(app, host=bind_host, port=bind_port, log_level="info")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run the local Command-Z Billing Demo Console.")
    parser.add_argument(
        "--host",
        default=config.BIND_HOST,
        help="Bind host (default: 127.0.0.1; pass '::' only behind an authenticated dev proxy).",
    )
    parser.add_argument("--port", type=int, default=config.PORT, help="Bind port (default: 8800).")
    cli_args = parser.parse_args()
    run_server(host=cli_args.host, port=cli_args.port)
