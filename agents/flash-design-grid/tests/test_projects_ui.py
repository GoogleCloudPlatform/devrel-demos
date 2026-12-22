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
"""Playwright E2E tests for Flash Design Grid multi-project switcher and state sync."""

from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import threading
import unittest
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import grid_server  # noqa: E402
import mcp_server  # noqa: E402


EXACT_HOST_CSP = (
    "default-src 'none'; "
    "script-src 'unsafe-inline' 'wasm-unsafe-eval'; "
    "worker-src blob:; "
    "style-src 'unsafe-inline'; "
    "img-src data: blob:; "
    "font-src data:; "
    "media-src data: blob:; "
    "connect-src 'none'; "
    "frame-src 'none'; "
    "base-uri 'none'; "
    "object-src 'none'; "
    "form-action 'none'"
)

LOCALSTORAGE_POISON_SCRIPT = (
    "<script>"
    "Object.defineProperty(window, 'localStorage', {"
    "  configurable: true,"
    "  get() { throw new Error('FORBIDDEN_LOCALSTORAGE_ACCESS'); }"
    "});"
    "</script>"
)

LEGACY_TOPIC = "Vancouver Coffee Shop Websites"
LOGO_TOPIC = "Simple coffee shop logo"

LOGO_SPECS: list[tuple[str, str, str, str]] = [
    (
        "1A",
        "Ember Bean",
        "#c86d3b",
        (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 240">'
            '<rect width="240" height="240" rx="28" fill="#f6f1e9"/>'
            '<circle cx="120" cy="102" r="56" fill="#231915"/>'
            '<ellipse cx="120" cy="102" rx="26" ry="36" transform="rotate(-18 120 102)" fill="#c86d3b"/>'
            '<path d="M111 72 C122 92, 118 112, 129 132" fill="none" stroke="#231915" stroke-width="5.5" stroke-linecap="round"/>'
            '<text x="120" y="196" text-anchor="middle" fill="#231915" font-family="sans-serif" font-size="18" font-weight="700" letter-spacing="4">EMBER</text>'
            "</svg>"
        ),
    ),
    (
        "1B",
        "Minimal Pour-Over",
        "#e0a458",
        (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 240">'
            '<rect width="240" height="240" rx="28" fill="#131720"/>'
            '<path d="M98 56 C98 44, 110 44, 110 34 M130 56 C130 44, 142 44, 142 34" fill="none" stroke="#e0a458" stroke-width="4" stroke-linecap="round"/>'
            '<path d="M74 74 H166 L142 126 L160 168 H80 L98 126 Z" fill="none" stroke="#f0f4f8" stroke-width="5" stroke-linejoin="round"/>'
            '<line x1="94" y1="126" x2="146" y2="126" stroke="#e0a458" stroke-width="4" stroke-linecap="round"/>'
            '<text x="120" y="202" text-anchor="middle" fill="#e0a458" font-family="sans-serif" font-size="14" font-weight="600" letter-spacing="3.5">DRIP LAB</text>'
            "</svg>"
        ),
    ),
    (
        "1C",
        "Roaster Crest",
        "#4d9e77",
        (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 240">'
            '<rect width="240" height="240" rx="28" fill="#122019"/>'
            '<circle cx="120" cy="108" r="64" fill="none" stroke="#e9e2d0" stroke-width="3.5"/>'
            '<circle cx="120" cy="108" r="54" fill="none" stroke="#4d9e77" stroke-width="2" stroke-dasharray="6 5"/>'
            '<path d="M92 94 H148 V116 C148 134, 136 144, 120 144 C104 144, 92 134, 92 116 Z" fill="#e9e2d0"/>'
            '<path d="M148 99 H158 C165 99, 165 117, 158 117 H148" fill="none" stroke="#e9e2d0" stroke-width="4.5" stroke-linecap="round"/>'
            '<text x="120" y="202" text-anchor="middle" fill="#e9e2d0" font-family="sans-serif" font-size="14" font-weight="700" letter-spacing="3">CEDAR ROAST</text>'
            "</svg>"
        ),
    ),
    (
        "1D",
        "Nordic Stamp",
        "#d95d39",
        (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 240">'
            "<title>Nordic Stamp</title>"
            '<rect width="240" height="240" rx="28" fill="#faf8f5"/>'
            '<rect x="34" y="34" width="172" height="172" rx="16" fill="none" stroke="#18181b" stroke-width="4"/>'
            '<circle cx="152" cy="74" r="14" fill="#d95d39"/>'
            '<path d="M74 100 H148 V136 C148 152, 134 162, 111 162 C88 162, 74 152, 74 136 Z" fill="#18181b"/>'
            '<path d="M148 108 H160 C168 108, 168 128, 160 128 H148" fill="none" stroke="#18181b" stroke-width="5"/>'
            '<line x1="68" y1="176" x2="172" y2="176" stroke="#18181b" stroke-width="4" stroke-linecap="round"/>'
            "</svg>"
        ),
    ),
]


def _render_website_card_html(cell_key: str, title: str, bg: str, accent: str) -> str:
    return (
        "<!DOCTYPE html><html lang='en'><head><meta charset='UTF-8'>"
        f"<title>{title}</title><style>"
        f"body{{margin:0;min-height:100vh;background:{bg};color:#f3efe9;font-family:sans-serif;padding:42px;display:flex;flex-direction:column;justify-content:space-between;}}"
        f".nav{{display:flex;justify-content:space-between;font-size:16px;font-weight:700;opacity:0.86;}}"
        f".tag{{padding:5px 12px;border-radius:999px;border:1px solid {accent};color:{accent};font-size:13px;}}"
        f"h1{{font-size:48px;line-height:1.1;margin:20px 0 12px;}}"
        f"p{{font-size:18px;opacity:0.8;max-width:680px;}}"
        f".cta{{display:inline-block;margin-top:24px;padding:12px 22px;border-radius:10px;background:{accent};color:#10141b;font-weight:700;}}"
        "</style></head><body>"
        f"<div class='nav'><span>{title}</span><span class='tag'>{cell_key} Website</span></div>"
        f"<main><h1>{title}</h1><p>Vancouver specialty espresso bar website concept {cell_key}.</p>"
        f"<span class='cta'>Visit Cafe</span></main>"
        "</body></html>"
    )


def _seed_legacy_vancouver_workspace(watch_dir: pathlib.Path) -> None:
    """Seed a flat 16-card Gen 1..3 Vancouver coffee shop website project."""
    watch_dir.mkdir(parents=True, exist_ok=True)
    letters = list(grid_server.ALL_LETTERS[:16])
    g1_slots = [f"1{ch}" for ch in letters]
    g2_kept = g1_slots[:4]
    g2_new = [f"2{ch}" for ch in letters[4:]]
    g2_slots = g2_kept + g2_new
    g3_kept = g1_slots[:4] + g2_new[:2]
    g3_new = [f"3{ch}" for ch in letters[6:]]
    g3_slots = g3_kept + g3_new

    palettes = [
        ("#14110f", "#d98236"),
        ("#0f1720", "#58a6ff"),
        ("#111b15", "#3fb950"),
        ("#1c1317", "#f778ba"),
    ]
    briefs: dict[str, dict[str, str]] = {}
    all_keys = g1_slots + g2_new + g3_new
    for idx, ck in enumerate(all_keys):
        bg, accent = palettes[idx % len(palettes)]
        title = f"Vancouver Cafe {ck}"
        briefs[ck] = {"id": ck, "name": title, "accent": accent}
        (watch_dir / f"{ck}.html").write_text(
            _render_website_card_html(ck, title, bg, accent),
            encoding="utf-8",
        )

    manifest = {
        "topic": LEGACY_TOPIC,
        "count": 16,
        "artifact_type": "html",
        "status": "ready",
        "briefs": briefs,
        "generations": {
            "1": {"gen": 1, "parent_gen": None, "slots": g1_slots, "kept_keys": []},
            "2": {"gen": 2, "parent_gen": 1, "slots": g2_slots, "kept_keys": g2_kept},
            "3": {"gen": 3, "parent_gen": 2, "slots": g3_slots, "kept_keys": g3_kept},
        },
    }
    (watch_dir / "grid_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")


class McpAppProjectsStrictCspPlaywrightTests(unittest.TestCase):
    """Strict-CSP MCP App E2E tests for multi-project switching and stale-race prevention."""

    def test_new_logo_project_isolation_switcher_keyboard_and_theme_widths(self) -> None:
        from playwright.sync_api import sync_playwright

        with tempfile.TemporaryDirectory() as tmp:
            watch_dir = pathlib.Path(tmp) / "workspace"
            _seed_legacy_vancouver_workspace(watch_dir)

            server = mcp_server.FlashDesignGridMcpServer(
                workspace_dir=watch_dir,
                host="127.0.0.1",
                port=0,
                default_count=16,
            )
            try:
                def call_tool(name: str, arguments: dict[str, Any], rid: int = 1) -> dict[str, Any]:
                    resp = server.handle_request(
                        {
                            "jsonrpc": "2.0",
                            "id": rid,
                            "method": "tools/call",
                            "params": {"name": name, "arguments": arguments},
                        }
                    )
                    assert resp is not None
                    return resp["result"]

                open_res = call_tool("open_design_grid", {}, rid=1)
                read_resp = server.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "resources/read",
                        "params": {"uri": mcp_server.MCP_APP_URI},
                    }
                )
                assert read_resp is not None
                raw_app_html = read_resp["result"]["contents"][0]["text"]
                app_doc = (
                    "<!DOCTYPE html><html><head>"
                    f'<meta http-equiv="Content-Security-Policy" content="{EXACT_HOST_CSP}">'
                    + LOCALSTORAGE_POISON_SCRIPT
                    + raw_app_html
                )

                host_events: dict[str, Any] = {
                    "csp_violations": [],
                    "reported_heights": [],
                    "tool_calls": [],
                }
                lock = threading.Lock()

                def bridge_call_tool(name: str, arguments_json: str) -> str:
                    args = json.loads(arguments_json) if arguments_json else {}
                    with lock:
                        host_events["tool_calls"].append({"name": name, "arguments": args})
                    res = call_tool(name, args, rid=100)
                    return json.dumps(res)

                def bridge_record(kind: str, payload_json: str) -> str:
                    data = json.loads(payload_json) if payload_json else {}
                    with lock:
                        if kind == "initialize":
                            return json.dumps(
                                {
                                    "protocolVersion": "2026-01-26",
                                    "hostInfo": {"name": "strict-csp-harness", "version": "1.0.0"},
                                    "hostCapabilities": {
                                        "message": {"text": {}},
                                        "serverTools": {},
                                        "updateModelContext": {"text": {}},
                                    },
                                    "hostContext": {"theme": "dark"},
                                }
                            )
                        if kind == "size":
                            host_events["reported_heights"].append(data.get("height"))
                            return "{}"
                        if kind == "csp_violation":
                            host_events["csp_violations"].append(data)
                            return "{}"
                    return "{}"

                host_html = """<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><style>
html, body { margin: 0; padding: 0; width: 100%; height: 100%; overflow: hidden; background: #0d1117; }
iframe#mcpAppFrame { width: 100%; height: 100%; border: 0; display: block; }
</style></head><body>
<iframe id="mcpAppFrame" sandbox="allow-scripts"></iframe>
<script>
const frame = document.getElementById("mcpAppFrame");
const initialToolResult = __INITIAL_TOOL_RESULT__;
window.addEventListener("securitypolicyviolation", (e) => {
  window.__bridgeRecord("csp_violation", JSON.stringify({ directive: e.violatedDirective, uri: e.blockedURI }));
});
window.addEventListener("message", async (ev) => {
  if (ev.source !== frame.contentWindow) return;
  const msg = ev.data;
  if (!msg || msg.jsonrpc !== "2.0") return;
  if (msg.method === "ui/initialize") {
    const resStr = await window.__bridgeRecord("initialize", JSON.stringify(msg.params || {}));
    frame.contentWindow.postMessage({ jsonrpc: "2.0", id: msg.id, result: JSON.parse(resStr) }, "*");
    return;
  }
  if (msg.method === "ui/notifications/initialized") {
    frame.contentWindow.postMessage({ jsonrpc: "2.0", method: "ui/notifications/tool-result", params: initialToolResult }, "*");
    return;
  }
  if (msg.method === "ui/notifications/size-changed") {
    await window.__bridgeRecord("size", JSON.stringify(msg.params || {}));
    return;
  }
  if (msg.method === "tools/call") {
    const p = msg.params || {};
    const resStr = await window.__bridgeCallTool(p.name || "", JSON.stringify(p.arguments || {}));
    frame.contentWindow.postMessage({ jsonrpc: "2.0", id: msg.id, result: JSON.parse(resStr) }, "*");
    return;
  }
  if (msg.id !== undefined) {
    frame.contentWindow.postMessage({ jsonrpc: "2.0", id: msg.id, result: {} }, "*");
  }
});
window.__mountApp = function(docHtml) { frame.srcdoc = docHtml; };
window.__pushToolResult = function(resultObj) {
  frame.contentWindow.postMessage({ jsonrpc: "2.0", method: "ui/notifications/tool-result", params: resultObj }, "*");
};
window.__setTheme = function(theme) {
  frame.contentWindow.postMessage({
    jsonrpc: "2.0",
    method: "ui/notifications/host-context-changed",
    params: { theme: theme }
  }, "*");
};
</script></body></html>""".replace("__INITIAL_TOOL_RESULT__", json.dumps(open_res))

                console_errors: list[str] = []
                page_errors: list[str] = []

                with sync_playwright() as p:
                    browser = p.chromium.launch()
                    ctx = browser.new_context(viewport={"width": 390, "height": 860}, device_scale_factor=2)
                    page = ctx.new_page()
                    page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                    page.on("pageerror", lambda err: page_errors.append(str(err)))
                    page.expose_function("__bridgeCallTool", bridge_call_tool)
                    page.expose_function("__bridgeRecord", bridge_record)
                    page.set_content(host_html)
                    page.evaluate("doc => window.__mountApp(doc)", app_doc)

                    app_frame = page.frame_locator("#mcpAppFrame")
                    child_frames = [f for f in page.frames if f != page.main_frame]
                    app_child = next(f for f in child_frames if f.parent_frame == page.main_frame)

                    # 1. Verify legacy Gen 1..3 Vancouver website project loads on Gen 3
                    app_frame.locator('.gen-btn.active[data-gen-num="3"]').wait_for(state="visible", timeout=8000)
                    app_frame.locator('.card[data-card-key="1A"] iframe.card-iframe').wait_for(state="visible", timeout=8000)
                    self.assertEqual(app_frame.locator("#topicPillText").inner_text(), LEGACY_TOPIC)
                    self.assertTrue(app_frame.locator("#topicPillCaret").is_visible())
                    self.assertEqual(app_frame.locator(".gen-btn").count(), 3)
                    self.assertEqual(app_frame.locator("#cardGrid .card").count(), 16)
                    self.assertIn(
                        "Vancouver Cafe 1A",
                        app_frame.frame_locator('.card[data-card-key="1A"] iframe.card-iframe').locator("h1").inner_text(timeout=4000),
                    )

                    # 2. Simulate new chat calling open_design_grid + stage_generation(svg, count=4)
                    stale_open_res = call_tool("open_design_grid", {"topic": LOGO_TOPIC, "count": 4}, rid=10)
                    stage_res = call_tool(
                        "stage_generation",
                        {"topic": LOGO_TOPIC, "count": 4, "gen": 1, "artifact_type": "svg"},
                        rid=11,
                    )
                    self.assertFalse(stage_res.get("isError", False))
                    logo_pid = stage_res["structuredContent"]["project_id"]

                    target_paths = stage_res["structuredContent"]["target_paths"]
                    for ck, label, accent, svg_doc in LOGO_SPECS:
                        if ck == "1D":
                            direct_svg_path = pathlib.Path(target_paths["1D"])
                            self.assertTrue(direct_svg_path.name.endswith(".svg"))
                            direct_svg_path.write_text(svg_doc, encoding="utf-8")
                            continue
                        w_res = call_tool(
                            "write_design_cell",
                            {
                                "cell_key": ck,
                                "project_id": logo_pid,
                                "artifact_type": "svg",
                                "name": label,
                                "accent": accent,
                                "content": svg_doc,
                            },
                            rid=20,
                        )
                        self.assertFalse(w_res.get("isError", False))

                    # Trigger refresh & push the stale open_design_grid tool-result AFTER Project 2 is active
                    app_frame.locator("#refreshBtn").click()
                    app_frame.locator("#topicPillText").filter(has_text=LOGO_TOPIC).wait_for(state="visible", timeout=8000)
                    app_frame.locator('.card[data-card-key="1D"] iframe.card-iframe.is-svg').wait_for(state="visible", timeout=8000)

                    # Delivering stale open_design_grid result must be ignored by monotonic state_version guard
                    page.evaluate("res => window.__pushToolResult(res)", stale_open_res)
                    page.wait_for_timeout(150)

                    # Assert ONLY Gen 1 (4/4) is shown with 4 clean SVG logo cards and ZERO website tabs
                    self.assertEqual(app_frame.locator("#topicPillText").inner_text(), LOGO_TOPIC)
                    self.assertTrue(app_frame.locator("#topicPillCaret").is_visible())
                    self.assertEqual(app_frame.locator(".gen-btn").count(), 1)
                    self.assertIn("Gen 1 (4/4)", app_frame.locator(".gen-btn.active").inner_text())
                    self.assertEqual(app_frame.locator("#cardGrid .card").count(), 4)
                    self.assertEqual(app_frame.locator("#cardGrid iframe.card-iframe.is-svg").count(), 4)
                    for ck, _label, _accent, _svg in LOGO_SPECS:
                        svg_count = app_frame.frame_locator(f'.card[data-card-key="{ck}"] iframe.card-iframe').locator("svg").count()
                        self.assertEqual(svg_count, 1, f"Expected SVG logo in card {ck}")
                    self.assertEqual(
                        app_frame.locator('.card[data-card-key="1D"] .card-name').inner_text().strip(),
                        "Nordic Stamp",
                    )

                    # 3. Click #topicPill to open #projectPopover: check portal, order, meta, overflow, zero height jump
                    heights_before_open = list(host_events["reported_heights"])
                    app_frame.locator("#topicPill").click()
                    app_frame.locator("#projectPopover").wait_for(state="visible", timeout=3000)
                    page.wait_for_timeout(120)

                    self.assertEqual(
                        app_child.evaluate("() => document.getElementById('projectPopover').parentElement === document.body"),
                        True,
                        "#projectPopover must be portaled directly under <body>",
                    )
                    self.assertEqual(
                        host_events["reported_heights"],
                        heights_before_open,
                        "Opening #projectPopover must not jump reportSize()",
                    )

                    rows = app_frame.locator("#projectPopList .proj-row")
                    self.assertEqual(rows.count(), 2)
                    self.assertEqual(rows.nth(0).get_attribute("aria-selected"), "true")
                    self.assertIn(LOGO_TOPIC, rows.nth(0).inner_text())
                    self.assertIn("1 gen · 4/4 SVG", rows.nth(0).inner_text())
                    self.assertEqual(rows.nth(1).get_attribute("aria-selected"), "false")
                    self.assertIn(LEGACY_TOPIC, rows.nth(1).inner_text())
                    self.assertIn("3 gens · 16 cards", rows.nth(1).inner_text())

                    overflow_open = app_child.evaluate(
                        "() => document.documentElement.scrollWidth > document.documentElement.clientWidth"
                    )
                    self.assertFalse(overflow_open, "Horizontal overflow when #projectPopover is open")

                    # Verify keyboard navigation: ArrowDown -> legacy row -> #newProjectBtn -> wrap -> Home/End/Escape
                    legacy_pid = rows.nth(1).get_attribute("data-project-id")
                    page.keyboard.press("ArrowDown")
                    self.assertEqual(
                        app_child.evaluate("() => document.activeElement && document.activeElement.dataset.projectId"),
                        legacy_pid,
                    )
                    page.keyboard.press("ArrowDown")
                    self.assertEqual(app_child.evaluate("() => document.activeElement && document.activeElement.id"), "newProjectBtn")
                    page.keyboard.press("ArrowDown")
                    self.assertEqual(
                        app_child.evaluate("() => document.activeElement && document.activeElement.dataset.projectId"),
                        logo_pid,
                    )
                    page.keyboard.press("End")
                    self.assertEqual(app_child.evaluate("() => document.activeElement && document.activeElement.id"), "newProjectBtn")
                    page.keyboard.press("Home")
                    self.assertEqual(
                        app_child.evaluate("() => document.activeElement && document.activeElement.dataset.projectId"),
                        logo_pid,
                    )
                    page.keyboard.press("Escape")
                    self.assertTrue(app_frame.locator("#projectPopover").is_hidden())
                    self.assertEqual(app_child.evaluate("() => document.activeElement && document.activeElement.id"), "topicPill")

                    # Verify outside click closes popover
                    app_frame.locator("#topicPill").click()
                    app_frame.locator("#projectPopover").wait_for(state="visible", timeout=3000)
                    app_frame.locator("#hintText").click()
                    self.assertTrue(app_frame.locator("#projectPopover").is_hidden())

                    # 4. Click legacy Project 1 in popover -> 1-RTT switch back to Gen 1..3 websites with zero logo bleed
                    app_frame.locator("#topicPill").click()
                    app_frame.locator("#projectPopover").wait_for(state="visible", timeout=3000)
                    switch_calls_before = sum(1 for c in host_events["tool_calls"] if c["name"] == "app_switch_project")
                    rows.nth(1).click()
                    app_frame.locator("#topicPillText").filter(has_text=LEGACY_TOPIC).wait_for(state="visible", timeout=6000)
                    app_frame.locator('.gen-btn.active[data-gen-num="3"]').wait_for(state="visible", timeout=6000)
                    app_frame.locator('.card[data-card-key="1A"] iframe.card-iframe:not(.is-svg)').wait_for(state="visible", timeout=6000)

                    switch_calls_after = sum(1 for c in host_events["tool_calls"] if c["name"] == "app_switch_project")
                    self.assertEqual(switch_calls_after, switch_calls_before + 1)
                    self.assertEqual(app_frame.locator(".gen-btn").count(), 3)
                    self.assertEqual(app_frame.locator("#cardGrid .card").count(), 16)
                    self.assertEqual(app_frame.locator("#cardGrid iframe.card-iframe.is-svg").count(), 0)
                    self.assertIn(
                        "Vancouver Cafe 1A",
                        app_frame.frame_locator('.card[data-card-key="1A"] iframe.card-iframe').locator("h1").inner_text(timeout=4000),
                    )

                    # 5. Click + New project -> blank project opens, focuses composer, and second click deduplicates
                    app_frame.locator("#topicPill").click()
                    app_frame.locator("#newProjectBtn").click()
                    app_frame.locator("#topicPillText").filter(has_text="New Project").wait_for(state="visible", timeout=6000)
                    status_text = app_frame.locator("#statusPill").inner_text().strip()
                    self.assertEqual(status_text, "Empty · ready to start")
                    self.assertNotIn("16 variations ready", status_text)
                    self.assertEqual(
                        app_frame.locator("#hintText").inner_text().strip(),
                        "Describe a design above to start",
                    )
                    self.assertNotIn("Generating variation", app_frame.locator("#cardGrid").inner_text())
                    self.assertEqual(app_frame.locator("#cardGrid iframe.card-iframe").count(), 0)
                    self.assertEqual(app_frame.locator(".gen-btn").count(), 1)
                    self.assertIn("Gen 1 (0/", app_frame.locator(".gen-btn.active").inner_text())
                    self.assertEqual(app_child.evaluate("() => document.activeElement && document.activeElement.id"), "promptInput")
                    self.assertTrue(app_frame.locator("#topicPillCaret").is_visible())

                    switch_calls_before_dedup = sum(1 for c in host_events["tool_calls"] if c["name"] == "app_switch_project")
                    app_frame.locator("#topicPill").click()
                    app_frame.locator("#projectPopover").wait_for(state="visible", timeout=3000)
                    self.assertEqual(app_frame.locator("#projectPopList .proj-row").count(), 3)
                    self.assertIn("Empty · ready to start", app_frame.locator("#projectPopList .proj-row").nth(0).inner_text())
                    app_frame.locator("#newProjectBtn").click()
                    self.assertTrue(app_frame.locator("#projectPopover").is_hidden())
                    self.assertEqual(app_child.evaluate("() => document.activeElement && document.activeElement.id"), "promptInput")
                    switch_calls_after_dedup = sum(1 for c in host_events["tool_calls"] if c["name"] == "app_switch_project")
                    self.assertEqual(switch_calls_after_dedup, switch_calls_before_dedup, "Second + New project on empty draft must deduplicate")

                    # 6. Switch back to logo project and verify 360/390/480/1440 widths in dark & light themes
                    app_frame.locator("#topicPill").click()
                    app_frame.locator(f'#projectPopList .proj-row[data-project-id="{logo_pid}"]').click()
                    app_frame.locator("#topicPillText").filter(has_text=LOGO_TOPIC).wait_for(state="visible", timeout=6000)
                    app_frame.locator('.card[data-card-key="1A"] iframe.card-iframe.is-svg').wait_for(state="visible", timeout=6000)

                    # Read-only inactive-project get_grid_state tool-result must not switch projects or wipe tagged drafts
                    tagged_draft = "Refine 1A warmer terracotta"
                    app_frame.locator("#promptInput").fill(tagged_draft)
                    readonly_legacy_res = call_tool("get_grid_state", {"project_id": legacy_pid}, rid=30)
                    readonly_bumped = json.loads(json.dumps(readonly_legacy_res))
                    readonly_sc = readonly_bumped.get("structuredContent") or {}
                    readonly_sc["state_version"] = int(readonly_sc.get("state_version") or 0) + 50
                    self.assertEqual(readonly_sc.get("project_id"), legacy_pid)
                    page.evaluate("res => window.__pushToolResult(res)", readonly_bumped)
                    page.wait_for_timeout(150)
                    self.assertEqual(app_frame.locator("#topicPillText").inner_text(), LOGO_TOPIC)
                    self.assertEqual(app_frame.locator(".gen-btn").count(), 1)
                    self.assertEqual(app_frame.locator("#cardGrid iframe.card-iframe.is-svg").count(), 4)
                    self.assertEqual(app_frame.locator("#promptInput").input_value(), tagged_draft)
                    app_frame.locator("#promptInput").fill("")

                    for width in (360, 390, 480, 1440):
                        page.set_viewport_size({"width": width, "height": 860})
                        for theme in ("dark", "light"):
                            page.evaluate("t => window.__setTheme(t)", theme)
                            page.wait_for_timeout(90)
                            overflow_closed = app_child.evaluate(
                                "() => document.documentElement.scrollWidth > document.documentElement.clientWidth"
                            )
                            self.assertFalse(overflow_closed, f"Overflow closed at {width}px ({theme})")

                            app_frame.locator("#topicPill").click()
                            app_frame.locator("#projectPopover").wait_for(state="visible", timeout=3000)
                            page.wait_for_timeout(60)
                            bounds = app_child.evaluate(
                                """() => {
                                  const pop = document.getElementById('projectPopover');
                                  const r = pop.getBoundingClientRect();
                                  return {
                                    left: r.left,
                                    right: r.right,
                                    top: r.top,
                                    bottom: r.bottom,
                                    width: r.width,
                                    overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth
                                  };
                                }"""
                            )
                            self.assertFalse(bounds["overflow"], f"Overflow open at {width}px ({theme})")
                            self.assertGreaterEqual(bounds["left"], 0, f"Popover left clipped at {width}px ({theme})")
                            self.assertLessEqual(bounds["right"], width + 0.5, f"Popover right clipped at {width}px ({theme})")
                            self.assertLessEqual(bounds["bottom"], 860.5, f"Popover bottom clipped at {width}px ({theme})")
                            self.assertGreaterEqual(bounds["width"], 200, f"Popover too narrow at {width}px ({theme})")
                            page.keyboard.press("Escape")
                            self.assertTrue(app_frame.locator("#projectPopover").is_hidden())

                    for h in host_events["reported_heights"]:
                        self.assertLessEqual(h, 920)

                    ctx.close()
                    browser.close()
            finally:
                server.shutdown()

            self.assertEqual(host_events["csp_violations"], [], f"CSP violations: {host_events['csp_violations']}")
            self.assertEqual(console_errors, [], f"Console errors: {console_errors}")
            self.assertEqual(page_errors, [], f"Page errors: {page_errors}")


class WebProjectsSwitcherPlaywrightTests(unittest.TestCase):
    """Standalone Web UI Playwright E2E tests for #brandTopicLabel project switcher."""

    def test_standalone_web_project_switcher_new_project_and_responsive_fit(self) -> None:
        from playwright.sync_api import sync_playwright

        with tempfile.TemporaryDirectory() as tmp:
            watch_dir = pathlib.Path(tmp) / "workspace"
            _seed_legacy_vancouver_workspace(watch_dir)

            server = mcp_server.FlashDesignGridMcpServer(
                workspace_dir=watch_dir,
                host="127.0.0.1",
                port=0,
                default_count=16,
            )
            console_errors: list[str] = []
            page_errors: list[str] = []
            try:
                def call_tool(name: str, arguments: dict[str, Any], rid: int = 1) -> dict[str, Any]:
                    resp = server.handle_request(
                        {
                            "jsonrpc": "2.0",
                            "id": rid,
                            "method": "tools/call",
                            "params": {"name": name, "arguments": arguments},
                        }
                    )
                    assert resp is not None
                    return resp["result"]

                stage_res = call_tool(
                    "stage_generation",
                    {"topic": LOGO_TOPIC, "count": 4, "gen": 1, "artifact_type": "svg"},
                    rid=1,
                )
                logo_pid = stage_res["structuredContent"]["project_id"]
                for ck, label, accent, svg_doc in LOGO_SPECS:
                    call_tool(
                        "write_design_cell",
                        {
                            "cell_key": ck,
                            "project_id": logo_pid,
                            "artifact_type": "svg",
                            "name": label,
                            "accent": accent,
                            "content": svg_doc,
                        },
                        rid=2,
                    )

                open_res = call_tool("open_design_grid", {}, rid=3)
                live_url = open_res["structuredContent"]["live_url"]

                with sync_playwright() as p:
                    browser = p.chromium.launch()
                    ctx = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=2)
                    page = ctx.new_page()
                    page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                    page.on("pageerror", lambda err: page_errors.append(str(err)))
                    page.goto(live_url, wait_until="networkidle")

                    page.wait_for_selector('#brandTopicText', timeout=5000)
                    page.locator("#brandTopicText").filter(has_text=LOGO_TOPIC).wait_for(state="visible", timeout=5000)
                    page.locator('#designGrid iframe.cell-iframe.svg-frame').first.wait_for(state="visible", timeout=5000)

                    self.assertTrue(page.locator("#brandTopicCaret").is_visible())
                    self.assertEqual(page.locator('#designGrid iframe.cell-iframe.svg-frame').count(), 4)

                    # Desktop 1440px fit: zero horizontal overflow and timing-cluster stays on first header line
                    desk_fit = page.evaluate(
                        """() => {
                          const brand = document.querySelector('.brand-cluster').getBoundingClientRect();
                          const timing = document.querySelector('.timing-cluster').getBoundingClientRect();
                          return {
                            overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
                            sameRow: Math.abs(brand.top - timing.top) < 16
                          };
                        }"""
                    )
                    self.assertFalse(desk_fit["overflow"], "Desktop 1440px horizontal overflow")
                    self.assertTrue(desk_fit["sameRow"], "Topbar timing-cluster wrapped onto second line at 1440px")

                    # Clicking #agentStatusBar toggles the worker drawer both open and closed
                    status_bar = page.locator("#agentStatusBar")
                    self.assertEqual(status_bar.get_attribute("aria-expanded"), "false")
                    status_bar.click()
                    self.assertEqual(status_bar.get_attribute("aria-expanded"), "true")
                    self.assertTrue(page.locator("#agentWorkerDrawer").evaluate("el => el.classList.contains('open')"))
                    status_bar.click()
                    self.assertEqual(status_bar.get_attribute("aria-expanded"), "false")
                    self.assertFalse(page.locator("#agentWorkerDrawer").evaluate("el => el.classList.contains('open')"))

                    # Open switcher popover (portaled under <body>) and switch to legacy Gen 1..3 website project
                    page.click("#brandTopicLabel")
                    page.locator("#projectPopover").wait_for(state="visible", timeout=3000)
                    self.assertTrue(
                        page.evaluate("() => document.getElementById('projectPopover').parentElement === document.body")
                    )
                    rows = page.locator("#projectPopList .proj-row")
                    self.assertEqual(rows.count(), 2)
                    self.assertIn(LOGO_TOPIC, rows.nth(0).inner_text())
                    self.assertIn("1 gen · 4/4 SVG", rows.nth(0).inner_text())
                    self.assertIn(LEGACY_TOPIC, rows.nth(1).inner_text())
                    self.assertIn("3 gens · 16 cards", rows.nth(1).inner_text())

                    legacy_pid = rows.nth(1).get_attribute("data-project-id")
                    self.assertTrue(legacy_pid)
                    rows.nth(1).click()
                    page.locator("#brandTopicText").filter(has_text=LEGACY_TOPIC).wait_for(state="visible", timeout=6000)
                    page.locator('#topGenTabs .gen-tab.active[data-gen-num="3"]').wait_for(state="visible", timeout=6000)
                    self.assertEqual(page.locator('#topGenTabs .gen-tab').count(), 3)
                    self.assertEqual(page.locator('#designGrid iframe.cell-iframe:not(.svg-frame)').count(), 16)
                    self.assertEqual(page.locator('#designGrid iframe.cell-iframe.svg-frame').count(), 0)

                    # Click + New project -> blank project opens, composer focused, second click deduplicates
                    page.click("#brandTopicLabel")
                    page.locator("#newProjectBtn").click()
                    page.locator("#brandTopicText").filter(has_text="New Project").wait_for(state="visible", timeout=6000)
                    web_status = page.locator("#agentStatusBar").inner_text()
                    self.assertIn("Empty · ready to start", web_status)
                    self.assertNotIn("16 variations ready", web_status)
                    web_grid_text = page.locator("#designGrid").inner_text()
                    self.assertNotIn("Generating variation", web_grid_text)
                    self.assertNotIn("Flash worker #", web_grid_text)
                    self.assertEqual(page.locator('#designGrid iframe.cell-iframe').count(), 0)
                    self.assertEqual(page.evaluate("() => document.activeElement && document.activeElement.id"), "bottomPromptInput")

                    page.click("#brandTopicLabel")
                    page.locator("#projectPopover").wait_for(state="visible", timeout=3000)
                    self.assertEqual(page.locator("#projectPopList .proj-row").count(), 3)
                    self.assertIn("Empty · ready to start", page.locator("#projectPopList .proj-row").nth(0).inner_text())
                    page.locator("#newProjectBtn").click()
                    self.assertTrue(page.locator("#projectPopover").is_hidden())
                    self.assertEqual(page.evaluate("() => document.activeElement && document.activeElement.id"), "bottomPromptInput")

                    # Switch back to logo project and verify mobile 390px fit (popover closed & open)
                    page.click("#brandTopicLabel")
                    page.locator(f'#projectPopList .proj-row[data-project-id="{logo_pid}"]').click()
                    page.locator("#brandTopicText").filter(has_text=LOGO_TOPIC).wait_for(state="visible", timeout=6000)
                    page.locator('#designGrid iframe.cell-iframe.svg-frame').first.wait_for(state="visible", timeout=6000)

                    page.set_viewport_size({"width": 390, "height": 844})
                    page.wait_for_timeout(120)
                    self.assertFalse(
                        page.evaluate("() => document.documentElement.scrollWidth > document.documentElement.clientWidth"),
                        "Mobile 390px horizontal overflow (popover closed)",
                    )
                    page.click("#brandTopicLabel")
                    page.locator("#projectPopover").wait_for(state="visible", timeout=3000)
                    mob_bounds = page.evaluate(
                        """() => {
                          const r = document.getElementById('projectPopover').getBoundingClientRect();
                          return {
                            left: r.left,
                            right: r.right,
                            bottom: r.bottom,
                            overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth
                          };
                        }"""
                    )
                    self.assertFalse(mob_bounds["overflow"], "Mobile 390px horizontal overflow (popover open)")
                    self.assertGreaterEqual(mob_bounds["left"], 0)
                    self.assertLessEqual(mob_bounds["right"], 390.5)
                    self.assertLessEqual(mob_bounds["bottom"], 844.5)
                    page.keyboard.press("Escape")
                    self.assertTrue(page.locator("#projectPopover").is_hidden())

                    # POST /api/reply includes active project_id matching the selected project
                    page.set_viewport_size({"width": 1440, "height": 900})
                    captured_replies: list[dict[str, Any]] = []

                    def _capture_reply(route: Any) -> None:
                        captured_replies.append(route.request.post_data_json)
                        route.fulfill(
                            status=200,
                            content_type="application/json",
                            body=json.dumps({"ok": True}),
                        )

                    page.route("**/api/reply", _capture_reply)
                    page.fill("#bottomPromptInput", "Try warmer terracotta ink")
                    page.click("#sendReplyBtn")
                    page.wait_for_function("() => Boolean(window.__lastReplyResponse && window.__lastReplyResponse.ok)")
                    page.unroute("**/api/reply", _capture_reply)
                    self.assertEqual(len(captured_replies), 1)
                    self.assertEqual(captured_replies[0].get("project_id"), logo_pid)

                    # Cross-project SSE workers frame must be ignored without overwriting status or workerState.seq
                    grid_srv = server.ensure_server()
                    cur_seq = int(grid_srv.current_worker_status(broadcast=False).get("seq") or 0)
                    status_text_el = page.locator("#agentStatusText")
                    status_before = status_text_el.inner_text().strip()
                    grid_srv._broadcast_workers(
                        {
                            "project_id": legacy_pid,
                            "seq": cur_seq + 500,
                            "phase": "planning",
                            "orchestrator": {
                                "status": "WORKING",
                                "message": "Inactive project worker bleed",
                                "started_ms": 1,
                            },
                            "workers": [],
                        }
                    )
                    page.wait_for_timeout(150)
                    self.assertNotIn("Inactive project worker bleed", status_text_el.inner_text())
                    self.assertEqual(status_text_el.inner_text().strip(), status_before)
                    grid_srv._broadcast_workers(
                        {
                            "project_id": logo_pid,
                            "seq": cur_seq + 10,
                            "phase": "planning",
                            "orchestrator": {
                                "status": "WORKING",
                                "message": "Active project worker synced",
                                "started_ms": 1,
                            },
                            "workers": [],
                        }
                    )
                    status_bar.filter(has_text="Active project worker synced").wait_for(state="visible", timeout=4000)

                    ctx.close()
                    browser.close()
            finally:
                server.shutdown()

            self.assertEqual(console_errors, [], f"Console errors: {console_errors}")
            self.assertEqual(page_errors, [], f"Page errors: {page_errors}")


if __name__ == "__main__":
    unittest.main()
