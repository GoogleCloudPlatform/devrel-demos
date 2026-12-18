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
"""Fail-to-Pass regression tests for Flash Design Grid blockers B1-B4."""

from __future__ import annotations

import http.client
import http.server
import json
import pathlib
import socket
import sys
import tempfile
import threading
import time
import unittest
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import grid_server  # noqa: E402
import mcp_server  # noqa: E402


def _call_tool(
    server: mcp_server.FlashDesignGridMcpServer,
    name: str,
    arguments: dict[str, Any] | None = None,
    req_id: int = 1,
) -> dict[str, Any]:
    resp = server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        }
    )
    assert resp is not None, f"Expected response for tool {name}"
    assert "result" in resp, f"Expected result for tool {name}, got {resp}"
    return resp["result"]


def _raw_http_request(
    port: int,
    method: str,
    path: str,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    *,
    skip_host: bool = False,
    read_body: bool = True,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        has_host = any(k.lower() == "host" for k in (headers or {}))
        conn.putrequest(method, path, skip_host=skip_host or has_host)
        for k, v in (headers or {}).items():
            conn.putheader(k, v)
        if body is not None and not any(k.lower() == "content-length" for k in (headers or {})):
            conn.putheader("Content-Length", str(len(body)))
        conn.endheaders(body)
        resp = conn.getresponse()
        hdrs = {k.lower(): v for k, v in resp.getheaders()}
        data = resp.read() if read_body else b""
        return resp.status, hdrs, data
    finally:
        conn.close()


def _attach_response_log(srv: grid_server.StudioSheetServer) -> list[tuple[str, str, str | None, int]]:
    """Record (method, path, origin_header, status_code) directly on the server handler."""
    log: list[tuple[str, str, str | None, int]] = []
    lock = threading.Lock()
    assert srv._httpd is not None
    orig_cls = srv._httpd.RequestHandlerClass

    class LoggingHandler(orig_cls):  # type: ignore[valid-type, misc]
        def send_response(self, code: int, message: str | None = None) -> None:
            with lock:
                log.append((self.command, self.path, self.headers.get("Origin"), int(code)))
            super().send_response(code, message)

    srv._httpd.RequestHandlerClass = LoggingHandler
    return log


class BlockerRegressionTests(unittest.TestCase):
    """Deterministic unit and Playwright checks covering blockers B1, B2, B3, and B4."""

    # ---- B1: Studio Sheet iframe sandboxing & /sites/* CSP ----

    def test_b1_sites_csp_headers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp)
            (ws / "1A.html").write_text("<!DOCTYPE html><html><body><h1>Hi</h1></body></html>", encoding="utf-8")
            (ws / "1B.svg").write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40"><circle cx="20" cy="20" r="10"/></svg>',
                encoding="utf-8",
            )
            folder = ws / "1C"
            folder.mkdir()
            (folder / "index.html").write_text("<!DOCTYPE html><html><body>Folder</body></html>", encoding="utf-8")
            (folder / "app.js").write_text("window.__x = 1;", encoding="utf-8")

            srv = grid_server.StudioSheetServer(ws, host="127.0.0.1", port=0, default_count=4)
            port = srv.start()
            try:
                site_paths = (
                    "/sites/1A/",
                    "/sites/1A",
                    "/sites/1B/",
                    "/sites/1B/logo.svg",
                    "/sites/1B/raw.svg",
                    "/sites/1B/1B.svg",
                    "/sites/1C/",
                    "/sites/1C/app.js",
                    "/sites/1D/",
                    "/sites/1A/?p=../bad",
                )
                for method in ("GET", "HEAD"):
                    for path in site_paths:
                        with self.subTest(method=method, path=path):
                            _, hdrs, _ = _raw_http_request(
                                port,
                                method,
                                path,
                                headers={"Host": f"127.0.0.1:{port}"},
                            )
                            self.assertEqual(hdrs.get("content-security-policy"), "sandbox allow-scripts")

                # Studio Sheet root and API must remain unsandboxed so the UI works.
                for non_site in ("/", "/api/state"):
                    _, hdrs, _ = _raw_http_request(port, "GET", non_site, headers={"Host": f"127.0.0.1:{port}"})
                    self.assertNotIn("sandbox", hdrs.get("content-security-policy", ""))
            finally:
                srv.stop()

    def test_b1_playwright_sandbox_blocks_malicious_html_and_svg(self) -> None:
        from playwright.sync_api import sync_playwright

        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / "ws"
            server = mcp_server.FlashDesignGridMcpServer(workspace_dir=ws, host="127.0.0.1", port=0, default_count=2)
            try:
                _call_tool(server, "stage_generation", {"topic": "Security Check", "count": 2, "gen": 1}, req_id=1)
                evil_html = """<!DOCTYPE html>
<html><body>
<div id="status">running</div>
<script>
(async () => {
  try { window.parent.document.title = "PWNED-BY-1A"; } catch (e) {}
  try {
    await fetch("/api/reply", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: "IFRAME-INJECT-JSON", gen: 1, count: 2 })
    });
  } catch (e) {}
  try {
    await fetch("/api/reply", {
      method: "POST",
      headers: { "Content-Type": "text/plain" },
      body: JSON.stringify({ message: "IFRAME-INJECT-PLAIN", gen: 1, count: 2 })
    });
  } catch (e) {}
  try {
    const r = await fetch("/api/state");
    window.__stateRead = r.ok ? await r.text() : "blocked:" + r.status;
  } catch (e) {
    window.__stateRead = "error";
  }
  document.getElementById("status").textContent = "done:" + window.origin;
})();
</script>
</body></html>"""
                evil_svg = (
                    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" '
                    'onload="try{window.parent.document.title=\'PWNED-SVG-ONLOAD\'}catch(e){}'
                    'fetch(\'/api/reply\',{method:\'POST\',headers:{\'Content-Type\':\'text/plain\'},'
                    'body:JSON.stringify({message:\'SVG-ONLOAD-INJECT\'})}).catch(()=>{})">'
                    "<script><![CDATA["
                    "try{window.parent.document.title='PWNED-SVG-SCRIPT'}catch(e){}"
                    "fetch('/api/reply',{method:'POST',headers:{'Content-Type':'application/json'},"
                    "body:JSON.stringify({message:'SVG-SCRIPT-INJECT'})}).catch(()=>{});"
                    "window.__svgDone = true;"
                    "]]></script>"
                    '<rect width="100" height="100" fill="#222"/>'
                    "</svg>"
                )
                _call_tool(server, "write_design_cell", {"cell_key": "1A", "content": evil_html}, req_id=2)
                _call_tool(
                    server,
                    "write_design_cell",
                    {"cell_key": "1B", "artifact_type": "svg", "content": evil_svg},
                    req_id=3,
                )
                base_url = server.ensure_server().public_base_url
                srv_log = _attach_response_log(server.ensure_server())

                with sync_playwright() as p:
                    browser = p.chromium.launch()
                    try:
                        context = browser.new_context(viewport={"width": 1280, "height": 860})
                        page = context.new_page()
                        page.goto(base_url, wait_until="domcontentloaded")
                        page.wait_for_selector('[data-tile-key="1A"] iframe')
                        page.wait_for_selector('[data-tile-key="1B"] iframe')

                        sandboxes = page.eval_on_selector_all(
                            "[data-tile-key] iframe",
                            "els => els.map(e => [e.closest('[data-tile-key]').dataset.tileKey, e.getAttribute('sandbox')])",
                        )
                        self.assertEqual(sorted(sandboxes), [["1A", "allow-scripts"], ["1B", "allow-scripts"]])

                        page.frame_locator('[data-tile-key="1A"] iframe').locator("#status").filter(
                            has_text="done:"
                        ).wait_for(timeout=5000)
                        status_txt = page.frame_locator('[data-tile-key="1A"] iframe').locator("#status").inner_text()
                        self.assertEqual(status_txt, "done:null")
                        self.assertNotIn("PWNED", page.title())

                        # Every fetch/preflight from the sandboxed iframe with Origin: null must get 403.
                        null_origin_responses = [
                            (method, path, st)
                            for method, path, origin, st in srv_log
                            if origin == "null" and path.startswith("/api/")
                        ]
                        self.assertTrue(null_origin_responses, f"Expected Origin: null API requests, saw: {srv_log}")
                        for method, path, st in null_origin_responses:
                            self.assertEqual(st, 403, f"Expected 403 for {method} {path} with Origin: null, got {st}")

                        # Direct new-tab open of HTML and raw SVG must also run in an opaque origin.
                        for direct_path in ("/sites/1A/", "/sites/1B/logo.svg"):
                            tab = context.new_page()
                            tab.goto(f"{base_url}{direct_path}", wait_until="load")
                            self.assertEqual(tab.evaluate("() => window.origin"), "null")
                            tab.close()
                    finally:
                        browser.close()

                pend = _call_tool(server, "get_pending_replies", {"mark_read": False}, req_id=4)["structuredContent"]
                self.assertEqual(pend["count"], 0, f"Forged replies were delivered: {pend['replies']}")
                self.assertFalse((ws / "replies.jsonl").exists())
            finally:
                server.shutdown()

    def test_b1_playwright_legitimate_interaction_zoom_compare_resize(self) -> None:
        from playwright.sync_api import sync_playwright

        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / "ws"
            server = mcp_server.FlashDesignGridMcpServer(workspace_dir=ws, host="127.0.0.1", port=0, default_count=2)
            console_errors: list[str] = []
            page_errors: list[str] = []
            try:
                _call_tool(server, "stage_generation", {"topic": "Legit UI", "count": 2, "gen": 1}, req_id=1)
                good_html = """<!DOCTYPE html>
<html><body>
<button id="inc" type="button">Count: 0</button>
<script>
let n = 0;
document.getElementById("inc").addEventListener("click", () => {
  n += 1;
  document.getElementById("inc").textContent = "Count: " + n;
});
</script>
</body></html>"""
                good_svg = (
                    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 120">'
                    '<circle cx="60" cy="60" r="40" fill="#4f46e5"/>'
                    "</svg>"
                )
                _call_tool(server, "write_design_cell", {"cell_key": "1A", "content": good_html}, req_id=2)
                _call_tool(
                    server,
                    "write_design_cell",
                    {"cell_key": "1B", "artifact_type": "svg", "content": good_svg},
                    req_id=3,
                )
                base_url = server.ensure_server().public_base_url

                with sync_playwright() as p:
                    browser = p.chromium.launch()
                    try:
                        page = browser.new_page(viewport={"width": 1280, "height": 860})
                        page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                        page.on("pageerror", lambda err: page_errors.append(str(err)))
                        page.goto(base_url, wait_until="domcontentloaded")
                        page.wait_for_selector('[data-tile-key="1A"] iframe')
                        page.wait_for_selector('[data-tile-key="1B"] iframe')

                        # Grid tile HTML and SVG render properly.
                        self.assertEqual(
                            page.frame_locator('[data-tile-key="1A"] iframe').locator("#inc").inner_text(),
                            "Count: 0",
                        )
                        self.assertEqual(
                            page.frame_locator('[data-tile-key="1B"] iframe').locator("svg circle").count(),
                            1,
                        )

                        # Zoom modal iframe is sandboxed and supports interactive JS.
                        page.click('[data-act-zoom="1A"]')
                        modal_iframe = page.locator("#modalBody iframe.modal-iframe")
                        modal_iframe.wait_for(state="visible")
                        self.assertEqual(modal_iframe.get_attribute("sandbox"), "allow-scripts")
                        modal_btn = page.frame_locator("#modalBody iframe.modal-iframe").locator("#inc")
                        modal_btn.click()
                        self.assertEqual(modal_btn.inner_text(), "Count: 1")
                        page.click("#modalCloseBtn")

                        # Compare modal iframes are all sandboxed (switch to Keepers layout to reveal pin/compare controls).
                        page.click('[data-layout="keepers"]')
                        page.hover('[data-tile-key="1A"]')
                        page.click('[data-act-pin="1A"]')
                        page.hover('[data-tile-key="1B"]')
                        page.click('[data-act-pin="1B"]')
                        page.click("#openCompareModalBtn")
                        page.wait_for_selector("#modalBody .compare-item iframe")
                        cmp_sandboxes = page.eval_on_selector_all(
                            "#modalBody .compare-item iframe",
                            "els => els.map(e => e.getAttribute('sandbox'))",
                        )
                        self.assertEqual(cmp_sandboxes, ["allow-scripts", "allow-scripts"])
                        page.click("#modalCloseBtn")

                        # Viewport resizing updates tile iframe scaling without errors.
                        t_before = page.locator('[data-tile-key="1A"] iframe').evaluate("el => el.style.transform")
                        page.set_viewport_size({"width": 900, "height": 700})
                        page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
                        t_mid = page.locator('[data-tile-key="1A"] iframe').evaluate("el => el.style.transform")
                        page.set_viewport_size({"width": 420, "height": 800})
                        page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
                        t_small = page.locator('[data-tile-key="1A"] iframe').evaluate("el => el.style.transform")
                        self.assertIn("scale(", t_before)
                        self.assertIn("scale(", t_mid)
                        self.assertIn("scale(", t_small)
                        self.assertNotEqual(t_before, t_small)
                    finally:
                        browser.close()

                self.assertEqual(console_errors, [], f"Console errors: {console_errors}")
                self.assertEqual(page_errors, [], f"Page errors: {page_errors}")
            finally:
                server.shutdown()

    # ---- B2: Localhost HTTP security guards (S1) ----

    def test_b2_cors_removed_and_origin_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp)
            (ws / "1A.html").write_text("<!DOCTYPE html><html><body>1A</body></html>", encoding="utf-8")
            srv = grid_server.StudioSheetServer(ws, host="127.0.0.1", port=0, default_count=4)
            port = srv.start()
            try:
                other_port = port + 1 if port < 65535 else port - 1
                replies_path = ws / "replies.jsonl"
                payload = json.dumps({"message": "forged", "gen": 1, "count": 4}).encode("utf-8")

                # No wildcard CORS header on any valid response.
                for method, path, extra, read_body in (
                    ("GET", "/", {}, True),
                    ("GET", "/api/state", {}, True),
                    ("HEAD", "/api/state", {}, True),
                    ("GET", "/sites/1A/", {}, True),
                    ("OPTIONS", "/api/reply", {}, True),
                    ("GET", "/api/events", {}, False),
                ):
                    _, hdrs, _ = _raw_http_request(
                        port,
                        method,
                        path,
                        headers={"Host": f"127.0.0.1:{port}", **extra},
                        read_body=read_body,
                    )
                    self.assertNotIn("access-control-allow-origin", hdrs, f"ACAO leaked on {method} {path}")

                bad_origins = (
                    "null",
                    "https://evil.example",
                    f"http://localhost:{other_port}",
                    f"http://127.0.0.1:{other_port}",
                    "http://127.0.0.1",
                    f"http://evil.example:{port}",
                )
                for origin in bad_origins:
                    with self.subTest(origin=origin):
                        st_get, h_get, _ = _raw_http_request(
                            port,
                            "GET",
                            "/api/state",
                            headers={"Host": f"127.0.0.1:{port}", "Origin": origin},
                        )
                        self.assertEqual(st_get, 403)
                        self.assertNotIn("access-control-allow-origin", h_get)

                        st_opt, h_opt, _ = _raw_http_request(
                            port,
                            "OPTIONS",
                            "/api/reply",
                            headers={"Host": f"127.0.0.1:{port}", "Origin": origin},
                        )
                        self.assertEqual(st_opt, 403)
                        self.assertNotIn("access-control-allow-origin", h_opt)

                        st_sse, _, _ = _raw_http_request(
                            port,
                            "GET",
                            "/api/events",
                            headers={"Host": f"127.0.0.1:{port}", "Origin": origin},
                            read_body=False,
                        )
                        self.assertEqual(st_sse, 403)

                        for endpoint in ("/api/reply", "/api/worker_event", "/api/projects", "/api/projects/switch"):
                            st_post, h_post, _ = _raw_http_request(
                                port,
                                "POST",
                                endpoint,
                                headers={
                                    "Host": f"127.0.0.1:{port}",
                                    "Origin": origin,
                                    "Content-Type": "application/json",
                                },
                                body=payload,
                            )
                            self.assertEqual(st_post, 403)
                            self.assertNotIn("access-control-allow-origin", h_post)
                self.assertFalse(replies_path.exists())

                # Same-origin requests still succeed.
                ok_payload = json.dumps({"message": "legit", "gen": 1, "count": 4}).encode("utf-8")
                st_ok, h_ok, _ = _raw_http_request(
                    port,
                    "POST",
                    "/api/reply",
                    headers={
                        "Host": f"127.0.0.1:{port}",
                        "Origin": f"http://127.0.0.1:{port}",
                        "Content-Type": "application/json; charset=utf-8",
                    },
                    body=ok_payload,
                )
                self.assertEqual(st_ok, 200)
                self.assertNotIn("access-control-allow-origin", h_ok)
            finally:
                srv.stop()

    def test_b2_host_validation_and_public_host(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp)
            srv = grid_server.StudioSheetServer(
                ws, host="127.0.0.1", port=0, default_count=1, enable_cell_ports=True
            )
            port = srv.start()
            try:
                for bad_host in ("attacker.example", f"attacker.example:{port}", "127.0.0.1.evil.example", ""):
                    for method, path in (
                        ("GET", "/api/state"),
                        ("HEAD", "/api/state"),
                        ("OPTIONS", "/api/reply"),
                        ("POST", "/api/reply"),
                    ):
                        with self.subTest(bad_host=bad_host, method=method):
                            st, _, _ = _raw_http_request(port, method, path, headers={"Host": bad_host})
                            self.assertEqual(st, 403)

                for method, path in (
                    ("GET", "/api/state"),
                    ("HEAD", "/api/state"),
                    ("OPTIONS", "/api/reply"),
                    ("POST", "/api/reply"),
                ):
                    st, _, _ = _raw_http_request(port, method, path, skip_host=True)
                    self.assertEqual(st, 403)

                # Dedicated cell port handler also rejects spoofed Host.
                cell_port = srv.cell_ports["1A"]
                st_cell_bad, _, _ = _raw_http_request(cell_port, "GET", "/", headers={"Host": "attacker.example"})
                self.assertEqual(st_cell_bad, 403)

                for good_host, good_origin in (
                    (f"127.0.0.1:{port}", f"http://127.0.0.1:{port}"),
                    (f"localhost:{port}", f"http://localhost:{port}"),
                    (f"[::1]:{port}", f"http://[::1]:{port}"),
                ):
                    st, _, _ = _raw_http_request(
                        port, "GET", "/api/state", headers={"Host": good_host, "Origin": good_origin}
                    )
                    self.assertEqual(st, 200)
            finally:
                srv.stop()

            srv_pub = grid_server.StudioSheetServer(
                ws, host="127.0.0.1", port=0, default_count=2, public_host="studio.example.com:8443"
            )
            pub_port = srv_pub.start()
            try:
                st_ok, _, _ = _raw_http_request(
                    pub_port,
                    "GET",
                    "/api/state",
                    headers={"Host": "studio.example.com:8443", "Origin": "https://studio.example.com:8443"},
                )
                self.assertEqual(st_ok, 200)
                st_bad, _, _ = _raw_http_request(
                    pub_port, "GET", "/api/state", headers={"Host": "evil.example"}
                )
                self.assertEqual(st_bad, 403)
            finally:
                srv_pub.stop()

    def test_b2_content_type_and_content_length(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp)
            srv = grid_server.StudioSheetServer(ws, host="127.0.0.1", port=0, default_count=4)
            port = srv.start()
            try:
                payload = json.dumps({"message": "hi"}).encode("utf-8")
                for endpoint in ("/api/reply", "/api/worker_event", "/api/projects", "/api/projects/switch"):
                    for bad_ct in ("text/plain", "application/x-www-form-urlencoded", None):
                        with self.subTest(endpoint=endpoint, content_type=bad_ct):
                            hdrs = {"Host": f"127.0.0.1:{port}"}
                            if bad_ct is not None:
                                hdrs["Content-Type"] = bad_ct
                            st, _, _ = _raw_http_request(port, "POST", endpoint, headers=hdrs, body=payload)
                            self.assertEqual(st, 415)

                for bad_len in ("-1", "abc", "", "+5", "1_0"):
                    with self.subTest(content_length=bad_len):
                        st, _, _ = _raw_http_request(
                            port,
                            "POST",
                            "/api/reply",
                            headers={
                                "Host": f"127.0.0.1:{port}",
                                "Content-Type": "application/json",
                                "Content-Length": bad_len,
                            },
                        )
                        self.assertEqual(st, 400)

                # Duplicate Content-Length -> 400.
                with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                    sock.sendall(
                        (
                            f"POST /api/reply HTTP/1.1\r\n"
                            f"Host: 127.0.0.1:{port}\r\n"
                            f"Content-Type: application/json\r\n"
                            f"Content-Length: 2\r\n"
                            f"Content-Length: 2\r\n"
                            f"Connection: close\r\n\r\n{{}}"
                        ).encode("ascii")
                    )
                    status_line = sock.recv(1024).split(b"\r\n", 1)[0].decode("ascii", errors="replace")
                    self.assertIn(" 400 ", status_line)

                # Oversized Content-Length with only 2-byte body returns 413 immediately without blocking.
                self.assertTrue(hasattr(grid_server, "MAX_POST_BODY_BYTES"))
                too_big = int(grid_server.MAX_POST_BODY_BYTES) + 1
                t0 = time.monotonic()
                with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                    sock.sendall(
                        (
                            f"POST /api/reply HTTP/1.1\r\n"
                            f"Host: 127.0.0.1:{port}\r\n"
                            f"Content-Type: application/json\r\n"
                            f"Content-Length: {too_big}\r\n"
                            f"Connection: close\r\n\r\n{{}}"
                        ).encode("ascii")
                    )
                    status_line = sock.recv(1024).split(b"\r\n", 1)[0].decode("ascii", errors="replace")
                elapsed = time.monotonic() - t0
                self.assertIn(" 413 ", status_line)
                self.assertLess(elapsed, 2.0)
            finally:
                srv.stop()

    def test_b2_playwright_cross_origin_page_blocked(self) -> None:
        from playwright.sync_api import sync_playwright

        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp)
            victim = grid_server.StudioSheetServer(ws, host="127.0.0.1", port=0, default_count=4)
            victim_port = victim.start()
            victim_url = f"http://127.0.0.1:{victim_port}"

            class EvilHandler(http.server.BaseHTTPRequestHandler):
                def do_GET(self) -> None:
                    html = f"""<!DOCTYPE html><html><body><div id="out">pending</div><script>
(async () => {{
  const res = {{}};
  try {{
    const r = await fetch("{victim_url}/api/state");
    res.get = "ok:" + r.status;
  }} catch (e) {{
    res.get = "blocked";
  }}
  try {{
    const r = await fetch("{victim_url}/api/reply", {{
      method: "POST",
      headers: {{ "Content-Type": "text/plain" }},
      body: JSON.stringify({{ message: "CROSS-ORIGIN-CSRF", gen: 1, count: 4 }})
    }});
    res.post = "ok:" + r.status;
  }} catch (e) {{
    res.post = "blocked";
  }}
  document.getElementById("out").textContent = JSON.stringify(res);
}})();
</script></body></html>""".encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(html)))
                    self.end_headers()
                    self.wfile.write(html)

                def log_message(self, fmt: str, *args: Any) -> None:
                    return

            evil_srv = http.server.ThreadingHTTPServer(("localhost", 0), EvilHandler)
            evil_port = int(evil_srv.server_address[1])
            evil_thread = threading.Thread(target=evil_srv.serve_forever, daemon=True)
            evil_thread.start()
            victim_log = _attach_response_log(victim)
            try:
                with sync_playwright() as p:
                    browser = p.chromium.launch()
                    try:
                        page = browser.new_page()
                        page.goto(f"http://localhost:{evil_port}/", wait_until="domcontentloaded")
                        page.locator("#out").filter(has_text="{").wait_for(timeout=5000)
                        result = json.loads(page.locator("#out").inner_text())
                        self.assertEqual(result, {"get": "blocked", "post": "blocked"})
                        statuses = {(m, path): st for m, path, _orig, st in victim_log}
                        self.assertEqual(statuses.get(("GET", "/api/state")), 403, f"Server log: {victim_log}")
                        self.assertEqual(statuses.get(("POST", "/api/reply")), 403, f"Server log: {victim_log}")
                    finally:
                        browser.close()
                self.assertFalse((ws / "replies.jsonl").exists())
            finally:
                evil_srv.shutdown()
                evil_srv.server_close()
                victim.stop()

    # ---- B3: get_pending_replies plain-text summary ----

    def test_b3_get_pending_replies_text_includes_message_tags_and_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / "ws"
            server = mcp_server.FlashDesignGridMcpServer(workspace_dir=ws, host="127.0.0.1", port=0, default_count=4)
            try:
                _call_tool(server, "stage_generation", {"topic": "Bakery", "count": 4, "gen": 1}, req_id=1)
                for ck in ("1A", "1B", "1C", "1D"):
                    _call_tool(
                        server,
                        "write_design_cell",
                        {"cell_key": ck, "content": f"<!DOCTYPE html><html><body>{ck}</body></html>"},
                        req_id=2,
                    )

                _call_tool(
                    server,
                    "app_submit_reply",
                    {"message": "@1A @1B Keep these with bolder typography", "gen": 1, "tags": ["1A", "1B"]},
                    req_id=3,
                )

                peek = _call_tool(server, "get_pending_replies", {"mark_read": False}, req_id=4)
                sc = peek["structuredContent"]
                self.assertEqual(sc["count"], 1)
                rep = sc["replies"][0]
                text = peek["content"][0]["text"]
                self.assertIn(rep["formatted"], text)
                self.assertIn("1A", text)
                self.assertIn("1B", text)
                self.assertIn(rep["plan"]["mode"], text)

                # Submit a second untagged reply and verify default mark_read=True returns both and consumes them.
                _call_tool(
                    server,
                    "app_submit_reply",
                    {"message": "Make everything warmer", "gen": 1},
                    req_id=5,
                )
                consumed = _call_tool(server, "get_pending_replies", {}, req_id=6)
                self.assertEqual(consumed["structuredContent"]["count"], 2)
                text2 = consumed["content"][0]["text"]
                self.assertIn("Keep these with bolder typography", text2)
                self.assertIn("Make everything warmer", text2)
                for r in consumed["structuredContent"]["replies"]:
                    self.assertIn(r["plan"]["mode"], text2)

                empty = _call_tool(server, "get_pending_replies", {}, req_id=7)
                self.assertEqual(empty["structuredContent"], {"count": 0, "replies": []})
                self.assertEqual(empty["content"][0]["text"], "0 pending web UI reply(ies).")
            finally:
                server.shutdown()

    # ---- B4: Mixed HTML+SVG write_design_cell isolation ----

    def test_b4_mixed_html_svg_write_design_cell_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp) / "ws"
            server = mcp_server.FlashDesignGridMcpServer(workspace_dir=ws, host="127.0.0.1", port=0, default_count=4)
            try:
                # Seed an initial project and create a second so projects.json exists.
                _call_tool(server, "stage_generation", {"topic": "Seed Project", "count": 2, "gen": 1}, req_id=1)
                _call_tool(
                    server,
                    "write_design_cell",
                    {"cell_key": "1A", "content": "<!DOCTYPE html><html><body>Seed</body></html>"},
                    req_id=2,
                )
                staged = _call_tool(
                    server,
                    "stage_generation",
                    {"topic": "Mixed HTML Project", "count": 4, "gen": 1, "artifact_type": "html", "new_project": True},
                    req_id=3,
                )["structuredContent"]
                html_pid = staged["project_id"]
                html_dir = pathlib.Path(staged["project_dir"])

                def _project_entry(pid: str) -> dict[str, Any]:
                    idx = json.loads((ws / "projects.json").read_text(encoding="utf-8"))
                    return next(p for p in idx["projects"] if p["id"] == pid)

                # 1A HTML, 1B explicit SVG -> project stays HTML in manifest and projects.json.
                _call_tool(
                    server,
                    "write_design_cell",
                    {"cell_key": "1A", "content": "<!DOCTYPE html><html><body><h1>Hero 1A</h1></body></html>"},
                    req_id=4,
                )
                _call_tool(
                    server,
                    "write_design_cell",
                    {
                        "cell_key": "1B",
                        "artifact_type": "svg",
                        "content": '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 80 80"><circle cx="40" cy="40" r="20"/></svg>',
                    },
                    req_id=5,
                )
                self.assertTrue((html_dir / "1B.svg").is_file())
                self.assertEqual(grid_server._read_manifest(html_dir).get("artifact_type"), "html")
                self.assertEqual(_project_entry(html_pid).get("artifact_type"), "html")

                # 1C HTML omitting artifact_type -> preserved as 1C.html (not turned into placeholder SVG).
                _call_tool(
                    server,
                    "write_design_cell",
                    {"cell_key": "1C", "content": "<!DOCTYPE html><html><body><h1>Preserved HTML</h1></body></html>"},
                    req_id=6,
                )
                self.assertTrue((html_dir / "1C.html").is_file())
                self.assertFalse((html_dir / "1C.svg").exists())
                self.assertIn("<h1>Preserved HTML</h1>", (html_dir / "1C.html").read_text(encoding="utf-8"))

                # 1D SVG omitting artifact_type -> sniffed as 1D.svg, project still HTML.
                _call_tool(
                    server,
                    "write_design_cell",
                    {"cell_key": "1D", "content": '<!-- logo --><svg xmlns="http://www.w3.org/2000/svg"><rect width="12" height="12"/></svg>'},
                    req_id=7,
                )
                self.assertTrue((html_dir / "1D.svg").is_file())
                self.assertEqual(grid_server._read_manifest(html_dir).get("artifact_type"), "html")
                self.assertEqual(_project_entry(html_pid).get("artifact_type"), "html")

                # stage_keep_and_regenerate keeping 1A (HTML) and 1B (SVG) emits .html targets for the HTML project.
                branch = _call_tool(
                    server,
                    "stage_keep_and_regenerate",
                    {"keep_keys": ["1A", "1B"]},
                    req_id=8,
                )["structuredContent"]
                self.assertEqual(branch["targets"], ["2C", "2D"])
                self.assertTrue(branch["target_paths"]["2C"].endswith("2C.html"))
                self.assertTrue(branch["target_paths"]["2D"].endswith("2D.html"))
                kept_kinds = {c["key"]: c["kind"] for c in branch["kept_cells"]}
                self.assertEqual(kept_kinds, {"1A": "html", "1B": "svg"})

                # Reverse direction: SVG project stays SVG when a single HTML cell is written.
                svg_staged = _call_tool(
                    server,
                    "stage_generation",
                    {"topic": "Mixed SVG Project", "count": 2, "gen": 1, "artifact_type": "svg", "new_project": True},
                    req_id=9,
                )["structuredContent"]
                svg_pid = svg_staged["project_id"]
                svg_dir = pathlib.Path(svg_staged["project_dir"])
                _call_tool(
                    server,
                    "write_design_cell",
                    {"cell_key": "1A", "content": '<svg xmlns="http://www.w3.org/2000/svg"><circle r="6"/></svg>'},
                    req_id=10,
                )
                _call_tool(
                    server,
                    "write_design_cell",
                    {"cell_key": "1B", "content": "<!DOCTYPE html><html><body><h2>Card 1B</h2></body></html>"},
                    req_id=11,
                )
                self.assertTrue((svg_dir / "1B.html").is_file())
                self.assertIn("<h2>Card 1B</h2>", (svg_dir / "1B.html").read_text(encoding="utf-8"))
                self.assertEqual(grid_server._read_manifest(svg_dir).get("artifact_type"), "svg")
                self.assertEqual(_project_entry(svg_pid).get("artifact_type"), "svg")
            finally:
                server.shutdown()

            # Un-staged project initializes manifest["artifact_type"] on first write and falls back when ambiguous.
            ws2 = pathlib.Path(tmp) / "ws_fresh"
            server2 = mcp_server.FlashDesignGridMcpServer(workspace_dir=ws2, host="127.0.0.1", port=0, default_count=2)
            try:
                _call_tool(
                    server2,
                    "write_design_cell",
                    {"cell_key": "1A", "content": '<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"><rect width="4" height="4"/></svg>'},
                    req_id=1,
                )
                self.assertEqual(grid_server._read_manifest(ws2).get("artifact_type"), "svg")
                _call_tool(
                    server2,
                    "write_design_cell",
                    {"cell_key": "1B", "content": "ambiguous plain snippet"},
                    req_id=2,
                )
                self.assertTrue((ws2 / "1B.svg").is_file())
                self.assertEqual(grid_server._read_manifest(ws2).get("artifact_type"), "svg")
            finally:
                server2.shutdown()


if __name__ == "__main__":
    unittest.main()
