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

"""Calls the agent's tool bridge from inside the sandbox. Standard library only.

The agent writes this file as tools/_bridge.py next to the generated stubs.
The program holds no credentials: each run gets its own run token, which the
agent writes to bridge.json in the run's directory, next to the program. This
module reads the token once,
under a lock because parallel() makes the first calls from several threads, and
deletes the file. BRIDGE_URL and BRIDGE_TOKEN in the environment take
precedence, which is how local tests run it.
"""

import concurrent.futures
import json
import os
import threading
import urllib.error
import urllib.request

__all__ = ["ToolError", "call", "parallel"]

_TIMEOUT_S = 60
_conf = None
_conf_lock = threading.Lock()


class ToolError(Exception):
    """A tool call failed: refused by the bridge, or an error from the server."""

    def __init__(self, server, tool, message):
        super().__init__(f"{server}.{tool}: {message}")
        self.server = server
        self.tool = tool
        self.message = message


def _config():
    global _conf
    with _conf_lock:
        if _conf is None:
            url = os.environ.get("BRIDGE_URL")
            token = os.environ.get("BRIDGE_TOKEN")
            if not (url and token):
                path = os.environ.get("BRIDGE_CONFIG") or os.path.join(os.getcwd(), "bridge.json")
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
                try:
                    os.remove(path)
                except OSError:
                    pass
                url, token = data["url"], data["token"]
            _conf = (url.rstrip("/"), token)
        return _conf


def call(server, tool, args):
    """Calls one read tool through the bridge and returns its decoded result."""
    url, token = _config()
    body = json.dumps({"server": server, "tool": tool,
                       "args": {k: v for k, v in (args or {}).items() if v is not None}}).encode()
    req = urllib.request.Request(url + "/call", data=body, method="POST", headers={
        "Authorization": "Bearer " + token,
        "Content-Type": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT_S) as resp:
            out = json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            out = json.load(e)
        except ValueError:
            raise ToolError(server, tool, f"bridge answered HTTP {e.code}") from None
    except urllib.error.URLError as e:
        raise ToolError(server, tool, f"bridge unreachable: {e.reason}") from None
    if not out.get("ok"):
        raise ToolError(server, tool, out.get("error") or "unknown error")
    return out.get("result")


def parallel(*calls, max_workers=8, return_exceptions=False):
    """Runs zero-argument callables at the same time and returns their results in order.

    Example: health, pods = parallel(lambda: fleet.get_service_health(service="chat-api"),
                                     lambda: fleet.get_pod_status(service="chat-api"))
    If any call raises, the first exception is raised after all calls finish. With
    return_exceptions=True, a failed call's exception takes its place in the results
    instead, so the other results are kept.
    """
    if not calls:
        return []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(max_workers, len(calls))) as pool:
        futures = [pool.submit(c) for c in calls]
        concurrent.futures.wait(futures)
    if return_exceptions:
        return [f.exception() if f.exception() is not None else f.result() for f in futures]
    for f in futures:
        if f.exception() is not None:
            raise f.exception()
    return [f.result() for f in futures]
