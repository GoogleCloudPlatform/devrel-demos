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
"""Self-contained SEP-1865 MCP App HTML for Flash Design Grid.

Complies with strict default MCP App CSP (`default-src 'none'`): inline styles
and inline scripts only, zero external network requests, zero `<form>` elements,
zero `localStorage`, and safe DOM construction via `createElement`/`textContent`.
"""

from __future__ import annotations

MCP_APP_URI = "ui://flash-design-grid/studio.html"
MCP_APP_MIME_TYPE = "text/html;profile=mcp-app"


def render_mcp_app_html() -> str:
    """Return the self-contained SEP-1865 MCP App HTML document."""
    return """<!DOCTYPE html>
<!-- Copyright 2026 Google LLC. Licensed under the Apache License, Version 2.0. -->
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Flash Design Grid</title>
<style>
  :root {
    --fdg-bg: var(--color-background-primary, #0d1117);
    --fdg-surface: var(--color-background-secondary, #161b22);
    --fdg-surface-alt: var(--color-background-tertiary, #1c2129);
    --fdg-text: var(--color-text-primary, #e6edf3);
    --fdg-muted: var(--color-text-secondary, #8b949e);
    --fdg-border: var(--color-border-primary, #30363d);
    --fdg-blue: #58a6ff;
    --fdg-green: #3fb950;
    --fdg-amber: #d29922;
    --fdg-font-sans: var(--font-sans, -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, sans-serif);
    --fdg-font-mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    background: var(--fdg-bg);
    color: var(--fdg-text);
    font-family: var(--fdg-font-sans);
    font-size: 12.5px;
    line-height: 1.4;
    padding: 10px;
    -webkit-font-smoothing: antialiased;
  }
  .shell {
    display: flex;
    flex-direction: column;
    gap: 10px;
    max-width: 960px;
    margin: 0 auto;
  }
  .header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    flex-wrap: wrap;
    padding-bottom: 8px;
    border-bottom: 1px solid var(--fdg-border);
  }
  .brand {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    font-weight: 700;
    font-size: 13.5px;
  }
  .brand-dot {
    width: 9px;
    height: 9px;
    border-radius: 50%;
    background: var(--fdg-blue);
    box-shadow: 0 0 8px rgba(88, 166, 255, 0.55);
  }
  .topic-pill {
    font-size: 11px;
    color: var(--fdg-muted);
    background: var(--fdg-surface);
    border: 1px solid var(--fdg-border);
    border-radius: 999px;
    padding: 2px 9px;
    max-width: 280px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .header-actions {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    flex-wrap: wrap;
  }
  .btn {
    border: 1px solid var(--fdg-border);
    background: var(--fdg-surface);
    color: var(--fdg-text);
    font-family: inherit;
    font-size: 11.5px;
    font-weight: 600;
    padding: 5px 10px;
    border-radius: 7px;
    cursor: pointer;
    white-space: nowrap;
  }
  .btn:hover { border-color: var(--fdg-blue); color: var(--fdg-blue); }
  .btn-primary {
    background: #238636;
    border-color: #3fb950;
    color: #ffffff;
  }
  .btn-primary:hover { background: #2ea043; color: #ffffff; border-color: #56d364; }
  .subbar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    flex-wrap: wrap;
  }
  .gen-tabs {
    display: inline-flex;
    gap: 4px;
    flex-wrap: wrap;
  }
  .gen-btn {
    border: 1px solid var(--fdg-border);
    background: var(--fdg-surface);
    color: var(--fdg-muted);
    font-family: inherit;
    font-size: 11px;
    font-weight: 600;
    padding: 3px 9px;
    border-radius: 6px;
    cursor: pointer;
  }
  .gen-btn.active {
    background: rgba(88, 166, 255, 0.14);
    border-color: var(--fdg-blue);
    color: var(--fdg-blue);
  }
  .status-pill {
    font-family: var(--fdg-font-mono);
    font-size: 10.5px;
    color: var(--fdg-muted);
    background: var(--fdg-surface);
    border: 1px solid var(--fdg-border);
    border-radius: 999px;
    padding: 2px 9px;
  }
  .status-pill.working {
    color: #f2cc60;
    border-color: rgba(210, 153, 34, 0.55);
    background: rgba(210, 153, 34, 0.12);
  }
  .status-pill.done {
    color: #7ee787;
    border-color: rgba(63, 185, 80, 0.5);
    background: rgba(63, 185, 80, 0.12);
  }
  .grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
    gap: 8px;
  }
  .card {
    position: relative;
    background: var(--fdg-surface);
    border: 1px solid var(--fdg-border);
    border-radius: 8px;
    padding: 9px;
    min-height: 92px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    gap: 6px;
    cursor: pointer;
    overflow: hidden;
    transition: border-color 0.12s ease, box-shadow 0.12s ease;
  }
  .card:hover { border-color: rgba(63, 185, 80, 0.55); }
  .card.selected {
    border-color: var(--fdg-green);
    box-shadow: 0 0 0 2px rgba(63, 185, 80, 0.72);
  }
  .card.is-kept {
    border-color: var(--fdg-green);
    box-shadow: 0 0 0 2px rgba(63, 185, 80, 0.65);
  }
  .card.is-regenerating {
    border-color: var(--fdg-amber);
    box-shadow: 0 0 0 1px rgba(210, 153, 34, 0.55);
  }
  .card-top {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 4px;
  }
  .card-key {
    font-family: var(--fdg-font-mono);
    font-size: 11px;
    font-weight: 700;
    padding: 1px 6px;
    border-radius: 4px;
    background: var(--fdg-bg);
    border: 1px solid var(--fdg-border);
  }
  .card.selected .card-key,
  .card.is-kept .card-key {
    color: #7ee787;
    border-color: rgba(63, 185, 80, 0.6);
  }
  .card-badge {
    font-size: 10px;
    font-weight: 700;
    padding: 1px 7px;
    border-radius: 999px;
    background: #238636;
    border: 1px solid #3fb950;
    color: #ffffff;
  }
  .card-name {
    font-weight: 600;
    font-size: 12px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .card-meta {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
    font-size: 10.5px;
    color: var(--fdg-muted);
  }
  .swatch {
    width: 10px;
    height: 10px;
    border-radius: 50%;
    border: 1px solid rgba(255, 255, 255, 0.25);
    flex-shrink: 0;
  }
  @keyframes fdgSpin {
    to { transform: rotate(360deg); }
  }
  .card-regen-overlay {
    position: absolute;
    inset: 0;
    z-index: 4;
    background: rgba(13, 17, 23, 0.8);
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 6px;
    padding: 8px;
    text-align: center;
    pointer-events: none;
  }
  .card-spinner {
    width: 22px;
    height: 22px;
    border-radius: 50%;
    border: 2.5px solid rgba(210, 153, 34, 0.28);
    border-top-color: #f2cc60;
    animation: fdgSpin 0.8s linear infinite;
  }
  .card-regen-txt {
    font-family: var(--fdg-font-mono);
    font-size: 10px;
    font-weight: 600;
    color: #f2cc60;
  }
  .composer {
    display: flex;
    flex-direction: column;
    gap: 6px;
    padding: 9px;
    border-radius: 8px;
    background: var(--fdg-surface);
    border: 1px solid var(--fdg-border);
  }
  .composer-row {
    display: flex;
    align-items: center;
    gap: 6px;
  }
  .prompt-input {
    flex: 1;
    min-width: 0;
    background: var(--fdg-bg);
    color: var(--fdg-text);
    border: 1px solid var(--fdg-border);
    border-radius: 6px;
    padding: 7px 10px;
    font-family: inherit;
    font-size: 12px;
    outline: none;
  }
  .prompt-input:focus { border-color: var(--fdg-blue); }
  .hint-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    font-size: 11px;
    color: var(--fdg-muted);
    flex-wrap: wrap;
  }
  .notice {
    font-size: 11px;
    color: #79c0ff;
  }
  .notice.err { color: #ff7b72; }
  .empty-state {
    padding: 20px 12px;
    text-align: center;
    color: var(--fdg-muted);
    background: var(--fdg-surface);
    border: 1px dashed var(--fdg-border);
    border-radius: 8px;
  }
</style>
</head>
<body>
<div class="shell" id="appRoot">
  <div class="header">
    <div class="brand">
      <span class="brand-dot" aria-hidden="true"></span>
      <span>Flash Design Grid</span>
      <span class="topic-pill" id="topicPill">Studio Sheet</span>
    </div>
    <div class="header-actions">
      <button class="btn" id="refreshBtn" type="button">Refresh</button>
      <button class="btn" id="openFullBtn" type="button">Open Full Studio</button>
    </div>
  </div>
  <div class="subbar">
    <div class="gen-tabs" id="genTabs"></div>
    <span class="status-pill" id="statusPill">Ready</span>
  </div>
  <div class="grid" id="cardGrid"></div>
  <div class="composer">
    <div class="composer-row">
      <input
        class="prompt-input"
        id="promptInput"
        type="text"
        placeholder="Describe designs to generate, or click cards to keep and regenerate the rest..."
        aria-label="Design grid instruction"
      >
      <button class="btn" id="clearSelBtn" type="button" hidden>Clear</button>
      <button class="btn btn-primary" id="sendBtn" type="button">Send</button>
    </div>
    <div class="hint-row">
      <span id="hintText">Click cards to keep them and regenerate the rest, or type a direct edit like @1B make button emerald.</span>
      <span class="notice" id="noticeText"></span>
    </div>
  </div>
</div>
<script>
(function () {
  "use strict";

  const AUTO_SINGLE = "Keep this and give me more like it";
  const AUTO_MULTI = "Keep these and give me more like them";
  const KEEP_RE = /\\b(?:keep|keeps|keeping|kept|more\\s+like|like\\s+(?:it|them|this|these)|preserve|lock|retain|regenerate\\s+(?:the\\s+)?(?:rest|others)|replace\\s+(?:the\\s+)?(?:rest|others)|inspired\\s+by|similar\\s+to|favorites?|keepers?)\\b/i;

  let nextRpcId = 1;
  const pendingRpc = new Map();
  let hostCapabilities = {};
  let gridState = null;
  let activeGenIdx = 0;
  let selectedKeys = [];
  let userTyped = false;

  const topicPill = document.getElementById("topicPill");
  const genTabsEl = document.getElementById("genTabs");
  const statusPill = document.getElementById("statusPill");
  const cardGridEl = document.getElementById("cardGrid");
  const promptInput = document.getElementById("promptInput");
  const clearSelBtn = document.getElementById("clearSelBtn");
  const sendBtn = document.getElementById("sendBtn");
  const refreshBtn = document.getElementById("refreshBtn");
  const openFullBtn = document.getElementById("openFullBtn");
  const noticeText = document.getElementById("noticeText");

  function setNotice(text, isErr) {
    noticeText.textContent = text || "";
    noticeText.className = isErr ? "notice err" : "notice";
  }

  function postToHost(msg) {
    if (window.parent && window.parent !== window) {
      window.parent.postMessage(msg, "*");
    }
  }

  function rpcRequest(method, params) {
    const id = nextRpcId++;
    return new Promise((resolve, reject) => {
      pendingRpc.set(id, { resolve, reject });
      postToHost({ jsonrpc: "2.0", id, method, params: params || {} });
      setTimeout(() => {
        if (pendingRpc.has(id)) {
          pendingRpc.delete(id);
          reject(new Error("RPC timeout: " + method));
        }
      }, 15000);
    });
  }

  function rpcNotify(method, params) {
    postToHost({ jsonrpc: "2.0", method, params: params || {} });
  }

  function applyHostContext(ctx) {
    if (!ctx || typeof ctx !== "object") return;
    if (ctx.theme === "light" || ctx.theme === "dark") {
      document.documentElement.setAttribute("data-theme", ctx.theme);
    }
    const vars = ctx.styles && ctx.styles.variables;
    if (vars && typeof vars === "object") {
      Object.keys(vars).forEach((k) => {
        if (k.startsWith("--") && typeof vars[k] === "string") {
          document.documentElement.style.setProperty(k, vars[k]);
        }
      });
    }
  }

  function reportSize() {
    const h = Math.min(780, Math.max(260, document.documentElement.scrollHeight + 12));
    rpcNotify("ui/notifications/size-changed", { height: h });
  }

  function buildAutoPrompt(keys) {
    if (!keys.length) return "";
    const prefix = keys.map((k) => "@" + k).join(" ");
    return prefix + " " + (keys.length === 1 ? AUTO_SINGLE : AUTO_MULTI);
  }

  function syncModelContext() {
    if (!hostCapabilities || !hostCapabilities.updateModelContext) return;
    const content = selectedKeys.map((k) => ({
      type: "text",
      text: "Selected design cell: " + k,
      _meta: { "com.google.antigravity/ui": { label: "@" + k } }
    }));
    rpcRequest("ui/update-model-context", { content }).catch(() => {});
  }

  function extractKeysFromText(txt) {
    const out = [];
    const re = /(?:^|[\\s,([{\\-"'])(@?)([1-9][A-P])\\b/gi;
    let m;
    while ((m = re.exec(String(txt || ""))) !== null) {
      const k = m[2].toUpperCase();
      if (!out.includes(k)) out.push(k);
    }
    return out;
  }

  function currentGen() {
    const gens = (gridState && gridState.generations) || [];
    if (!gens.length) return null;
    if (activeGenIdx >= gens.length) activeGenIdx = gens.length - 1;
    return gens[activeGenIdx];
  }

  function render() {
    const gens = (gridState && gridState.generations) || [];
    const cur = currentGen();
    const workerRun = (gridState && gridState.worker_run) || {};
    const phase = String(workerRun.phase || "idle");
    const isActive = phase === "planning" || phase === "working" || phase === "waiting";
    const keptSet = new Set((workerRun.kept_keys && workerRun.kept_keys.length ? workerRun.kept_keys : (gridState && gridState.kept_keys)) || []);
    const activeWorkerMap = new Map();
    if (isActive && Array.isArray(workerRun.workers)) {
      workerRun.workers.forEach((w) => {
        const st = String(w.status || "").toUpperCase();
        if (w.key && st !== "DONE" && st !== "ERROR") {
          activeWorkerMap.set(w.key, w);
        }
      });
    }

    topicPill.textContent = (gridState && gridState.topic) || "Studio Sheet";
    openFullBtn.hidden = !(gridState && gridState.live_url);

    statusPill.textContent = (workerRun.orchestrator && workerRun.orchestrator.message) || "Studio Sheet Ready";
    statusPill.className = "status-pill" + (isActive ? " working" : (phase === "done" ? " done" : ""));

    genTabsEl.textContent = "";
    gens.forEach((g, idx) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "gen-btn" + (idx === activeGenIdx ? " active" : "");
      b.textContent = g.label + " (" + (g.ready_count || 0) + "/" + g.count + ")";
      b.addEventListener("click", () => {
        activeGenIdx = idx;
        render();
      });
      genTabsEl.appendChild(b);
    });

    cardGridEl.textContent = "";
    if (!cur || !cur.cells || !cur.cells.length) {
      const empty = document.createElement("div");
      empty.className = "empty-state";
      empty.textContent = "No variations yet. Describe a design prompt below to start.";
      cardGridEl.appendChild(empty);
    } else {
      cur.cells.forEach((cell) => {
        const key = cell.key;
        const isKept = keptSet.has(key);
        const isSelected = selectedKeys.includes(key);
        const activeW = !isKept ? activeWorkerMap.get(key) : null;
        const isRegen = Boolean(activeW);

        const card = document.createElement("div");
        card.className = "card" + (isSelected ? " selected" : "") + (isKept ? " is-kept" : "") + (isRegen ? " is-regenerating" : "");
        card.dataset.cardKey = key;
        card.dataset.kept = isKept ? "true" : "false";
        card.dataset.regenerating = isRegen ? "true" : "false";

        const top = document.createElement("div");
        top.className = "card-top";
        const keyEl = document.createElement("span");
        keyEl.className = "card-key";
        keyEl.textContent = key;
        top.appendChild(keyEl);

        if (isKept) {
          const badge = document.createElement("span");
          badge.className = "card-badge";
          badge.textContent = "Kept";
          top.appendChild(badge);
        } else if (isSelected) {
          const badge = document.createElement("span");
          badge.className = "card-badge";
          badge.textContent = "Tagged";
          top.appendChild(badge);
        }

        const nameEl = document.createElement("div");
        nameEl.className = "card-name";
        nameEl.textContent = cell.name || ("Variation " + key);

        const meta = document.createElement("div");
        meta.className = "card-meta";
        const linEl = document.createElement("span");
        linEl.textContent = cell.status === "ready" ? (cell.lineage || "Ready") : "Pending";
        meta.appendChild(linEl);

        const sw = document.createElement("span");
        sw.className = "swatch";
        sw.style.background = /^#[0-9a-f]{3,8}$/i.test(cell.accent || "") ? cell.accent : "#58a6ff";
        meta.appendChild(sw);

        card.appendChild(top);
        card.appendChild(nameEl);
        card.appendChild(meta);

        if (isRegen) {
          const ov = document.createElement("div");
          ov.className = "card-regen-overlay";
          const sp = document.createElement("div");
          sp.className = "card-spinner";
          const lbl = document.createElement("div");
          lbl.className = "card-regen-txt";
          lbl.textContent = (activeW && activeW.step) || "Regenerating...";
          ov.appendChild(sp);
          ov.appendChild(lbl);
          card.appendChild(ov);
        }

        card.addEventListener("click", () => {
          toggleSelect(key);
        });
        cardGridEl.appendChild(card);
      });
    }

    clearSelBtn.hidden = selectedKeys.length === 0;
    reportSize();
  }

  function toggleSelect(key) {
    if (selectedKeys.includes(key)) {
      selectedKeys = selectedKeys.filter((k) => k !== key);
    } else {
      selectedKeys = selectedKeys.concat([key]);
    }
    if (!userTyped || !promptInput.value.trim()) {
      promptInput.value = buildAutoPrompt(selectedKeys);
      userTyped = false;
    }
    syncModelContext();
    render();
  }

  function applyOptimistic(text) {
    if (!gridState) return;
    const cur = currentGen();
    const cells = (cur && cur.cells) || [];
    const tags = extractKeysFromText(text);
    const totalReady = Number(gridState.existing_ready_count || 0);
    let kept = [];
    let targets = [];
    if (totalReady === 0) {
      targets = cells.map((c) => c.key);
    } else if (tags.length > 0 && KEEP_RE.test(text)) {
      kept = tags.slice();
      const keptSet = new Set(kept);
      targets = cells.map((c) => c.key).filter((k) => !keptSet.has(k));
    } else if (tags.length > 0) {
      targets = tags.slice();
    } else {
      targets = cells.map((c) => c.key);
    }
    gridState.kept_keys = kept;
    gridState.worker_run = {
      phase: "working",
      kept_keys: kept,
      targets: targets,
      orchestrator: {
        status: "WORKING",
        message: kept.length ? ("Keeping " + kept.join(", ") + " · regenerating " + targets.length + " cards") : ("Regenerating " + targets.length + " cards")
      },
      workers: targets.map((k) => ({ key: k, status: "QUEUED", step: "Regenerating..." }))
    };
    render();
  }

  async function submitPrompt() {
    const raw = (promptInput.value || "").trim();
    if (!raw) return;
    const cur = currentGen();
    const genNum = cur ? cur.gen : 1;

    applyOptimistic(raw);
    promptInput.value = "";
    selectedKeys = [];
    userTyped = false;
    syncModelContext();
    setNotice("Staging spinners...", false);

    try {
      const stageRes = await rpcRequest("tools/call", {
        name: "app_submit_reply",
        arguments: {
          message: raw,
          gen: genNum,
          tags: extractKeysFromText(raw)
        }
      });
      if (stageRes && stageRes.structuredContent) {
        gridState = stageRes.structuredContent;
        render();
      }
    } catch (err) {
      setNotice("Could not stage reply: " + err.message, true);
    }

    if (hostCapabilities && hostCapabilities.message) {
      try {
        await rpcRequest("ui/message", {
          role: "user",
          content: [{ type: "text", text: raw }]
        });
        setNotice("Sent to chat", false);
      } catch (err) {
        setNotice("Queued locally. Send this prompt in chat: " + raw, true);
      }
    } else {
      setNotice("Queued locally. Reply in chat to run: " + raw, false);
    }
  }

  async function refreshState() {
    try {
      const res = await rpcRequest("tools/call", { name: "get_grid_state", arguments: {} });
      if (res && res.structuredContent) {
        gridState = res.structuredContent;
        render();
        setNotice("Refreshed", false);
      }
    } catch (err) {
      setNotice("Refresh failed: " + err.message, true);
    }
  }

  promptInput.addEventListener("input", () => {
    userTyped = Boolean(promptInput.value.trim());
    selectedKeys = extractKeysFromText(promptInput.value);
    render();
  });

  promptInput.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && !ev.shiftKey) {
      ev.preventDefault();
      submitPrompt();
    }
  });

  sendBtn.addEventListener("click", () => { submitPrompt(); });
  clearSelBtn.addEventListener("click", () => {
    selectedKeys = [];
    promptInput.value = "";
    userTyped = false;
    syncModelContext();
    render();
  });
  refreshBtn.addEventListener("click", () => { refreshState(); });
  openFullBtn.addEventListener("click", () => {
    const url = gridState && gridState.live_url;
    if (!url) return;
    if (hostCapabilities && hostCapabilities.openLinks) {
      rpcRequest("ui/open-link", { url }).catch(() => {});
    } else {
      setNotice("Open in browser: " + url, false);
    }
  });

  window.addEventListener("message", (event) => {
    if (event.source !== window.parent) return;
    const msg = event.data;
    if (!msg || typeof msg !== "object" || msg.jsonrpc !== "2.0") return;

    if (msg.id !== undefined && !msg.method) {
      const entry = pendingRpc.get(msg.id);
      if (entry) {
        pendingRpc.delete(msg.id);
        if (msg.error) entry.reject(new Error(msg.error.message || "RPC error"));
        else entry.resolve(msg.result);
      }
      return;
    }

    if (msg.method === "ping" && msg.id !== undefined) {
      postToHost({ jsonrpc: "2.0", id: msg.id, result: {} });
      return;
    }
    if (msg.method === "ui/resource-teardown" && msg.id !== undefined) {
      postToHost({ jsonrpc: "2.0", id: msg.id, result: {} });
      return;
    }
    if (msg.method === "ui/notifications/host-context-changed") {
      applyHostContext(msg.params);
      return;
    }
    if (msg.method === "ui/notifications/tool-result") {
      const sc = msg.params && msg.params.structuredContent;
      if (sc && typeof sc === "object") {
        gridState = sc;
        render();
      }
    }
  });

  rpcRequest("ui/initialize", {
    protocolVersion: "2025-03-26",
    appInfo: { name: "flash-design-grid", version: "1.0.0" },
    appCapabilities: {}
  }).then((res) => {
    if (res && typeof res === "object") {
      hostCapabilities = res.hostCapabilities || {};
      applyHostContext(res.hostContext || {});
    }
    rpcNotify("ui/notifications/initialized", {});
    render();
  }).catch(() => {
    render();
  });
})();
</script>
</body>
</html>
"""
