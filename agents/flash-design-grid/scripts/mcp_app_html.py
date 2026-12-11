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

Complies with strict default MCP App CSP (`default-src 'none'`,
`frame-src 'none'`, `connect-src 'none'`, `form-action 'none'`): inline styles
and inline scripts only, zero external network requests, zero `<form>` elements,
zero `localStorage`, and safe DOM construction via `createElement`/`textContent`.
Visual HTML5 and SVG card previews render inside child `<iframe
sandbox="allow-scripts" srcdoc="...">` frames fed by the app-only
`app_get_previews` MCP tool.
"""

from __future__ import annotations

MCP_APP_URI = "ui://flash-design-grid/studio.html"
MCP_APP_MIME_TYPE = "text/html;profile=mcp-app"


def render_mcp_app_html() -> str:
    """Return the self-contained SEP-1865 MCP App HTML document."""
    return r"""<!DOCTYPE html>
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
    --fdg-stage-bg: #080c12;
    --fdg-blue: #58a6ff;
    --fdg-green: #3fb950;
    --fdg-green-solid: #238636;
    --fdg-green-text: #7ee787;
    --fdg-amber: #d29922;
    --fdg-amber-text: #f2cc60;
    --fdg-err: #ff7b72;
    --fdg-overlay: rgba(13, 17, 23, 0.78);
    --fdg-font-sans: var(--font-sans, -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, sans-serif);
    --fdg-font-mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  }
  :root[data-theme="light"] {
    --fdg-bg: var(--color-background-primary, #f6f8fa);
    --fdg-surface: var(--color-background-secondary, #ffffff);
    --fdg-surface-alt: var(--color-background-tertiary, #eaeef2);
    --fdg-text: var(--color-text-primary, #1f2328);
    --fdg-muted: var(--color-text-secondary, #59636e);
    --fdg-border: var(--color-border-primary, #d0d7de);
    --fdg-stage-bg: #eef2f6;
    --fdg-green-text: #1a7f37;
    --fdg-amber-text: #9a6700;
    --fdg-err: #cf222e;
    --fdg-overlay: rgba(246, 248, 250, 0.84);
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  [hidden] { display: none !important; }
  html, body {
    width: 100%;
    max-width: 100%;
    overflow-x: hidden;
  }
  body {
    background: var(--fdg-bg);
    color: var(--fdg-text);
    font-family: var(--fdg-font-sans);
    font-size: 12.5px;
    line-height: 1.4;
    padding: 10px 10px 0 10px;
    -webkit-font-smoothing: antialiased;
  }
  .shell {
    display: flex;
    flex-direction: column;
    gap: 10px;
    width: 100%;
    max-width: 1440px;
    margin: 0 auto;
    min-height: calc(100vh - 10px);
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
    min-width: 0;
    max-width: 100%;
  }
  .brand-dot {
    width: 9px;
    height: 9px;
    border-radius: 50%;
    background: var(--fdg-blue);
    box-shadow: 0 0 8px rgba(88, 166, 255, 0.55);
    flex-shrink: 0;
  }
  .brand-title {
    white-space: nowrap;
  }
  .topic-pill {
    font-size: 11px;
    font-weight: 500;
    color: var(--fdg-muted);
    background: var(--fdg-surface);
    border: 1px solid var(--fdg-border);
    border-radius: 999px;
    padding: 2px 9px;
    max-width: 240px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .header-actions {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    flex-shrink: 0;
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
    line-height: 1.2;
    transition: border-color 0.12s ease, color 0.12s ease, background 0.12s ease;
  }
  .btn:hover:not(:disabled) { border-color: var(--fdg-blue); color: var(--fdg-blue); }
  .btn:disabled { opacity: 0.45; cursor: not-allowed; }
  .btn-primary {
    background: var(--fdg-green-solid);
    border-color: var(--fdg-green);
    color: #ffffff;
  }
  .btn-primary:hover:not(:disabled) {
    background: #2ea043;
    color: #ffffff;
    border-color: #56d364;
  }
  .btn-keep.active {
    background: var(--fdg-green-solid);
    border-color: var(--fdg-green);
    color: #ffffff;
  }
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
    min-width: 0;
  }
  .gen-btn {
    display: inline-flex;
    align-items: center;
    gap: 5px;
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
  .gen-kept-tag {
    font-size: 9.5px;
    font-weight: 600;
    padding: 0 5px;
    border-radius: 999px;
    background: rgba(139, 148, 158, 0.16);
    border: 1px solid rgba(139, 148, 158, 0.34);
    color: var(--fdg-muted);
    line-height: 1.45;
  }
  .status-pill {
    font-family: var(--fdg-font-mono);
    font-size: 10.5px;
    color: var(--fdg-muted);
    background: var(--fdg-surface);
    border: 1px solid var(--fdg-border);
    border-radius: 999px;
    padding: 2px 9px;
    max-width: 100%;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .status-pill.working {
    color: var(--fdg-amber-text);
    border-color: rgba(210, 153, 34, 0.55);
    background: rgba(210, 153, 34, 0.14);
  }
  .status-pill.done {
    color: var(--fdg-muted);
    border-color: rgba(139, 148, 158, 0.36);
    background: rgba(139, 148, 158, 0.12);
  }
  .grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 10px;
    flex: 1 0 auto;
    align-content: start;
    width: 100%;
  }
  .card {
    position: relative;
    background: var(--fdg-surface);
    border: 1px solid var(--fdg-border);
    border-radius: 9px;
    display: flex;
    flex-direction: column;
    overflow: hidden;
    cursor: pointer;
    min-width: 0;
    transition: border-color 0.12s ease, box-shadow 0.12s ease, transform 0.12s ease;
  }
  .card:hover {
    border-color: rgba(139, 148, 158, 0.55);
  }
  .card.is-kept {
    border-color: var(--fdg-border);
    box-shadow: none;
  }
  .card.is-regenerating {
    border-color: var(--fdg-amber);
    box-shadow: 0 0 0 2px rgba(210, 153, 34, 0.55);
  }
  .card.selected,
  .card.is-kept.selected {
    border: 2px solid var(--fdg-green);
    box-shadow: 0 0 0 3px rgba(63, 185, 80, 0.28);
  }
  .card-top {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
    padding: 6px 8px;
    border-bottom: 1px solid var(--fdg-border);
    background: var(--fdg-surface);
    min-width: 0;
  }
  .card-top-left {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    min-width: 0;
  }
  .card-key {
    font-family: var(--fdg-font-mono);
    font-size: 11px;
    font-weight: 700;
    padding: 1px 6px;
    border-radius: 4px;
    background: var(--fdg-bg);
    border: 1px solid var(--fdg-border);
    flex-shrink: 0;
  }
  .card.selected .card-key {
    background: var(--fdg-green-solid);
    color: #ffffff;
    border-color: var(--fdg-green);
  }
  .card-badge {
    font-size: 10px;
    font-weight: 700;
    padding: 1px 7px;
    border-radius: 999px;
    background: rgba(139, 148, 158, 0.18);
    border: 1px solid rgba(139, 148, 158, 0.34);
    color: var(--fdg-muted);
    white-space: nowrap;
  }
  .card-badge.is-kept {
    background: rgba(139, 148, 158, 0.18);
    border: 1px solid rgba(139, 148, 158, 0.34);
    color: var(--fdg-muted);
  }
  .card-badge.is-tagged {
    background: var(--fdg-green-solid);
    border: 1px solid var(--fdg-green);
    color: #ffffff;
  }
  .card-zoom-btn {
    border: 1px solid var(--fdg-border);
    background: var(--fdg-bg);
    color: var(--fdg-muted);
    font-family: inherit;
    font-size: 12px;
    line-height: 1;
    width: 22px;
    height: 22px;
    border-radius: 5px;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
  }
  .card-zoom-btn:hover {
    border-color: var(--fdg-blue);
    color: var(--fdg-blue);
  }
  .card-zoom-btn[hidden] { display: none; }
  .card-stage {
    position: relative;
    width: 100%;
    aspect-ratio: 16 / 10;
    background: var(--fdg-stage-bg);
    overflow: hidden;
  }
  .card-iframe {
    position: absolute;
    top: 0;
    left: 0;
    width: 1120px;
    height: 700px;
    border: 0;
    transform-origin: top left;
    pointer-events: none;
    background: var(--fdg-stage-bg);
    display: block;
    transition: opacity 0.12s ease;
  }
  .card-iframe.is-loading {
    opacity: 0;
  }
  .card-iframe.is-svg {
    width: 100%;
    height: 100%;
    transform: none !important;
  }
  .card-placeholder {
    position: absolute;
    inset: 0;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 6px;
    padding: 10px;
    text-align: center;
    color: var(--fdg-muted);
    font-size: 11px;
  }
  .card-placeholder[hidden] { display: none; }
  .card-placeholder.is-err { color: var(--fdg-err); }
  .mini-spinner {
    width: 18px;
    height: 18px;
    border-radius: 50%;
    border: 2px solid rgba(88, 166, 255, 0.25);
    border-top-color: var(--fdg-blue);
    animation: fdgSpin 0.8s linear infinite;
  }
  @keyframes fdgSpin {
    to { transform: rotate(360deg); }
  }
  .card-regen-overlay {
    position: absolute;
    inset: 0;
    z-index: 4;
    background: var(--fdg-overlay);
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 7px;
    padding: 8px;
    text-align: center;
    pointer-events: none;
  }
  .card-spinner {
    width: 24px;
    height: 24px;
    border-radius: 50%;
    border: 2.5px solid rgba(210, 153, 34, 0.28);
    border-top-color: var(--fdg-amber-text);
    animation: fdgSpin 0.8s linear infinite;
  }
  .card-regen-txt {
    font-family: var(--fdg-font-mono);
    font-size: 10.5px;
    font-weight: 600;
    color: var(--fdg-amber-text);
  }
  .card-foot {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
    padding: 6px 8px;
    border-top: 1px solid var(--fdg-border);
    background: var(--fdg-surface);
    min-width: 0;
  }
  .card-foot-text {
    display: flex;
    flex-direction: column;
    min-width: 0;
    flex: 1;
  }
  .card-name {
    font-weight: 600;
    font-size: 11.5px;
    line-height: 1.25;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .card-meta {
    font-size: 10px;
    color: var(--fdg-muted);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .swatch {
    width: 10px;
    height: 10px;
    border-radius: 50%;
    border: 1px solid rgba(255, 255, 255, 0.25);
    flex-shrink: 0;
  }
  .composer-wrap {
    position: sticky;
    bottom: 0;
    padding: 8px 0 10px 0;
    background: var(--fdg-bg);
    z-index: 6;
  }
  .composer {
    display: flex;
    flex-direction: column;
    gap: 6px;
    padding: 9px;
    border-radius: 9px;
    background: var(--fdg-surface);
    border: 1px solid var(--fdg-border);
  }
  .sel-chips {
    display: flex;
    align-items: center;
    gap: 5px;
    flex-wrap: wrap;
  }
  .sel-chips[hidden] { display: none; }
  .sel-chip {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    font-family: var(--fdg-font-mono);
    font-size: 10.5px;
    font-weight: 700;
    color: var(--fdg-green-text);
    background: rgba(63, 185, 80, 0.14);
    border: 1px solid rgba(63, 185, 80, 0.55);
    border-radius: 999px;
    padding: 1px 7px;
    cursor: pointer;
  }
  .sel-chip:hover {
    background: rgba(63, 185, 80, 0.24);
  }
  .composer-row {
    display: flex;
    align-items: center;
    gap: 6px;
    min-width: 0;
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
    font-size: 10.5px;
    color: var(--fdg-muted);
    flex-wrap: wrap;
  }
  .notice {
    font-size: 10.5px;
    color: #79c0ff;
    font-weight: 600;
  }
  .notice.err { color: var(--fdg-err); }
  .empty-state {
    grid-column: 1 / -1;
    padding: 28px 14px;
    text-align: center;
    color: var(--fdg-muted);
    background: var(--fdg-surface);
    border: 1px dashed var(--fdg-border);
    border-radius: 9px;
  }
  .lightbox {
    position: fixed;
    inset: 0;
    z-index: 40;
    background: rgba(4, 7, 12, 0.82);
    display: flex;
    flex-direction: column;
    padding: 12px;
  }
  .lightbox[hidden] { display: none; }
  .lb-panel {
    flex: 1;
    min-height: 0;
    width: 100%;
    max-width: 1360px;
    margin: 0 auto;
    display: flex;
    flex-direction: column;
    background: var(--fdg-surface);
    border: 1px solid var(--fdg-border);
    border-radius: 10px;
    overflow: hidden;
  }
  .lb-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 8px 10px;
    border-bottom: 1px solid var(--fdg-border);
    flex-wrap: wrap;
  }
  .lb-title-group {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    min-width: 0;
  }
  .lb-title {
    font-weight: 700;
    font-size: 12.5px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    max-width: 260px;
  }
  .lb-actions {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    flex-wrap: wrap;
  }
  .lb-stage {
    flex: 1;
    min-height: 0;
    background: #0d1117;
    position: relative;
  }
  .lb-iframe {
    width: 100%;
    height: 100%;
    border: 0;
    display: block;
    background: #0d1117;
    pointer-events: auto;
  }
</style>
</head>
<body>
<div class="shell" id="appRoot">
  <div class="header">
    <div class="brand">
      <span class="brand-dot" aria-hidden="true"></span>
      <span class="brand-title">Flash Design Grid</span>
      <span class="topic-pill" id="topicPill">Studio Sheet</span>
    </div>
    <div class="header-actions">
      <button class="btn" id="refreshBtn" type="button">Refresh</button>
    </div>
  </div>
  <div class="subbar">
    <div class="gen-tabs" id="genTabs"></div>
    <span class="status-pill" id="statusPill">Ready</span>
  </div>
  <div class="grid" id="cardGrid"></div>
  <div class="composer-wrap">
    <div class="composer">
      <div class="sel-chips" id="selChips" hidden></div>
      <div class="composer-row">
        <input
          class="prompt-input"
          id="promptInput"
          type="text"
          placeholder="Describe designs, or click cards to keep and regenerate the rest..."
          aria-label="Design grid instruction"
        >
        <button class="btn" id="clearSelBtn" type="button" hidden>Clear</button>
        <button class="btn btn-primary" id="sendBtn" type="button">Send</button>
      </div>
      <div class="hint-row">
        <span id="hintText">Click cards to tag them for your next prompt</span>
        <span class="notice" id="noticeText"></span>
      </div>
    </div>
  </div>
</div>

<div class="lightbox" id="lightboxModal" role="dialog" aria-modal="true" aria-labelledby="lbTitle" hidden>
  <div class="lb-panel" id="lbPanel">
    <div class="lb-header">
      <div class="lb-title-group">
        <span class="card-key" id="lbKey">1A</span>
        <span class="lb-title" id="lbTitle">Preview</span>
        <span class="card-badge" id="lbBadge" hidden>Kept</span>
      </div>
      <div class="lb-actions">
        <button class="btn btn-keep" id="lbKeepBtn" type="button">Keep</button>
        <button class="btn" id="lbPrevBtn" type="button">Prev</button>
        <button class="btn" id="lbNextBtn" type="button">Next</button>
        <button class="btn" id="lbCloseBtn" type="button">Close</button>
      </div>
    </div>
    <div class="lb-stage">
      <iframe
        id="lbIframe"
        class="lb-iframe"
        sandbox="allow-scripts"
        title="Full design preview"
      ></iframe>
    </div>
  </div>
</div>

<script>
(function () {
  "use strict";

  const PROTOCOL_VERSION = "2026-01-26";
  const VIRTUAL_SITE_W = 1120;
  const AUTO_SINGLE = "Keep this and give me more like it";
  const AUTO_MULTI = "Keep these and give me more like them";
  const POLL_ACTIVE_MS = 20;
  const POLL_LONG_WAIT_MS = 1200;
  const POLL_IDLE_MS = 2500;
  const KEEP_RE = /\b(?:keep|keeps|keeping|kept|more\s+like|like\s+(?:it|them|this|these)|preserve|preserving|lock|locking|retain|retaining|regenerate\s+(?:the\s+)?(?:rest|others|remaining)|replace\s+(?:the\s+)?(?:rest|others|remaining)|redo\s+(?:the\s+)?(?:rest|others|remaining)|inspired\s+by|similar\s+to|favorites?|favourites?|keepers?)\b/i;
  const NEXT_GEN_RE = /\b(?:new\s+generation|next\s+gen(?:eration)?|gen\s*([2-9]))\b/i;
  const ALL_LETTERS = "ABCDEFGHIJKLMNOP";
  const SPLIT_CLAUSE_RE = /\b(?:regenerate|replace|rewrite|restyle|redesign|recreate|revise|remake|refresh|update|redo|change|edit|modify)\b/i;
  const SPLIT_FOR_RE = /\bfor\b/i;

  let nextRpcId = 1;
  const pendingRpc = new Map();
  let hostCapabilities = {};
  let initialized = false;
  let tornDown = false;
  let gridState = null;
  let activeGenIdx = 0;
  let selectedKeys = [];
  let userTyped = false;
  let pollInFlight = false;
  let pollPending = false;
  let pollManualPending = false;
  let pollTimer = null;
  let pollFailedOnce = false;
  let stateEpoch = 0;
  let lastStateVersion = 0;
  let lastStateSig = "";
  let lastTabsSig = "";
  let lastReportedHeight = 0;
  let lightboxKey = null;

  // Map<cellKey, { token: string, html: string, kind: "html"|"svg" }>
  const previewCache = new Map();
  // Ordered slot entries matching cardGridEl children so unchanged kept cards stay in-place (zero iframe reload).
  let slotEntries = [];

  const topicPill = document.getElementById("topicPill");
  const genTabsEl = document.getElementById("genTabs");
  const statusPill = document.getElementById("statusPill");
  const cardGridEl = document.getElementById("cardGrid");
  const selChipsEl = document.getElementById("selChips");
  const promptInput = document.getElementById("promptInput");
  const clearSelBtn = document.getElementById("clearSelBtn");
  const sendBtn = document.getElementById("sendBtn");
  const refreshBtn = document.getElementById("refreshBtn");
  const noticeText = document.getElementById("noticeText");

  const lightboxModal = document.getElementById("lightboxModal");
  const lbKeyEl = document.getElementById("lbKey");
  const lbTitleEl = document.getElementById("lbTitle");
  const lbBadgeEl = document.getElementById("lbBadge");
  const lbKeepBtn = document.getElementById("lbKeepBtn");
  const lbPrevBtn = document.getElementById("lbPrevBtn");
  const lbNextBtn = document.getElementById("lbNextBtn");
  const lbCloseBtn = document.getElementById("lbCloseBtn");
  const lbIframe = document.getElementById("lbIframe");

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
      const timerId = setTimeout(() => {
        if (pendingRpc.has(id)) {
          pendingRpc.delete(id);
          reject(new Error("RPC timeout: " + method));
        }
      }, 15000);
      pendingRpc.set(id, { resolve, reject, timerId });
      postToHost({ jsonrpc: "2.0", id, method, params: params || {} });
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
    const appRoot = document.getElementById("appRoot");
    if (!appRoot) return;
    let contentH = 20;
    const children = appRoot.children;
    for (let i = 0; i < children.length; i++) {
      const el = children[i];
      if (!el.hidden) contentH += el.offsetHeight + 10;
    }
    const h = Math.min(920, Math.max(320, Math.ceil(contentH)));
    if (Math.abs(h - lastReportedHeight) >= 2) {
      lastReportedHeight = h;
      rpcNotify("ui/notifications/size-changed", { height: h });
    }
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
    const re = /(?:^|[\s,([{\-"'])(@?)([1-9][A-P])\b/gi;
    let m;
    while ((m = re.exec(String(txt || ""))) !== null) {
      const k = m[2].toUpperCase();
      if (!out.includes(k)) out.push(k);
    }
    return out;
  }

  function findTargetSplitMatch(txt) {
    return SPLIT_CLAUSE_RE.exec(txt) || SPLIT_FOR_RE.exec(txt);
  }

  function extractKeepKeysForSelection(txt) {
    const raw = String(txt || "");
    const all = extractKeysFromText(raw);
    if (!all.length || !KEEP_RE.test(raw)) return all;
    const split = findTargetSplitMatch(raw);
    if (split) {
      const before = extractKeysFromText(raw.slice(0, split.index));
      if (before.length) return before;
    }
    return all;
  }

  function currentGen() {
    const gens = (gridState && gridState.generations) || [];
    if (!gens.length) return null;
    if (activeGenIdx >= gens.length) activeGenIdx = gens.length - 1;
    if (activeGenIdx < 0) activeGenIdx = 0;
    return gens[activeGenIdx];
  }

  function isWorkerActive() {
    const workerRun = (gridState && gridState.worker_run) || {};
    const phase = String(workerRun.phase || "idle");
    return phase === "planning" || phase === "working" || phase === "waiting";
  }

  function computeColumns(width, count) {
    if (count <= 1) return 1;
    if (width < 340) return 1;
    if (width < 720) return 2;
    if (width < 1040) {
      if (count <= 4) return 2;
      return 3;
    }
    if (count === 2 || count === 4) return 2;
    if (count === 3 || count === 5 || count === 6 || count === 9) return 3;
    return 4;
  }

  function updateGridColumns() {
    const cur = currentGen();
    const count = cur && Array.isArray(cur.cells) ? cur.cells.length : 0;
    const w = cardGridEl.clientWidth || window.innerWidth || 520;
    const cols = count > 0 ? computeColumns(w, count) : 1;
    cardGridEl.style.gridTemplateColumns = "repeat(" + cols + ", minmax(0, 1fr))";
  }

  function scaleCardIframe(entry) {
    if (!entry || !entry.iframeEl || !entry.stageEl) return;
    const isSvg = entry.iframeEl.classList.contains("is-svg");
    if (isSvg) {
      if (entry.lastScaleKey === "svg") return;
      entry.iframeEl.style.width = "100%";
      entry.iframeEl.style.height = "100%";
      entry.iframeEl.style.transform = "";
      entry.lastScaleKey = "svg";
      return;
    }
    const w = entry.stageEl.clientWidth;
    const h = entry.stageEl.clientHeight;
    if (!w || !h) return;
    const scaleKey = w + "x" + h;
    if (entry.lastScaleKey === scaleKey) return;
    entry.lastScaleKey = scaleKey;
    const scale = w / VIRTUAL_SITE_W;
    entry.iframeEl.style.width = VIRTUAL_SITE_W + "px";
    entry.iframeEl.style.height = Math.max(420, Math.round(h / scale)) + "px";
    entry.iframeEl.style.transform = "scale(" + scale.toFixed(4) + ")";
  }

  function scaleAllIframes() {
    updateGridColumns();
    for (let i = 0; i < slotEntries.length; i++) {
      scaleCardIframe(slotEntries[i]);
    }
  }

  function createCardNode(key) {
    const card = document.createElement("div");
    card.className = "card";
    card.dataset.cardKey = key;

    const top = document.createElement("div");
    top.className = "card-top";
    const topLeft = document.createElement("div");
    topLeft.className = "card-top-left";
    const keyEl = document.createElement("span");
    keyEl.className = "card-key";
    keyEl.textContent = key;
    const badgeEl = document.createElement("span");
    badgeEl.className = "card-badge";
    badgeEl.hidden = true;
    topLeft.appendChild(keyEl);
    topLeft.appendChild(badgeEl);

    const zoomBtn = document.createElement("button");
    zoomBtn.type = "button";
    zoomBtn.className = "card-zoom-btn";
    zoomBtn.textContent = "\u2922";
    zoomBtn.title = "Zoom preview " + key;
    zoomBtn.setAttribute("aria-label", "Zoom preview " + key);
    zoomBtn.hidden = true;
    zoomBtn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      openLightbox(key);
    });

    top.appendChild(topLeft);
    top.appendChild(zoomBtn);

    const stageEl = document.createElement("div");
    stageEl.className = "card-stage";

    const placeholderEl = document.createElement("div");
    placeholderEl.className = "card-placeholder";
    stageEl.appendChild(placeholderEl);

    const foot = document.createElement("div");
    foot.className = "card-foot";
    const footText = document.createElement("div");
    footText.className = "card-foot-text";
    const nameEl = document.createElement("div");
    nameEl.className = "card-name";
    const metaEl = document.createElement("div");
    metaEl.className = "card-meta";
    footText.appendChild(nameEl);
    footText.appendChild(metaEl);

    const swatchEl = document.createElement("span");
    swatchEl.className = "swatch";
    foot.appendChild(footText);
    foot.appendChild(swatchEl);

    card.appendChild(top);
    card.appendChild(stageEl);
    card.appendChild(foot);

    card.addEventListener("click", () => {
      toggleSelect(key);
    });

    return {
      key,
      card,
      keyEl,
      badgeEl,
      zoomBtn,
      stageEl,
      iframeEl: null,
      placeholderEl,
      overlayEl: null,
      regenTxtEl: null,
      nameEl,
      metaEl,
      swatchEl,
      renderedToken: null,
      lastScaleKey: ""
    };
  }

  function genKeptSet(g, workerRun) {
    if (g && Array.isArray(g.kept_keys)) {
      return new Set(g.kept_keys.map((k) => String(k || "").toUpperCase()));
    }
    const cells = (g && Array.isArray(g.cells)) ? g.cells : [];
    const flagged = cells.filter((c) => Boolean(c.kept)).map((c) => String(c.key || "").toUpperCase());
    if (flagged.length) return new Set(flagged);
    const gens = (gridState && gridState.generations) || [];
    if (gens.length <= 1) {
      const legacy = (workerRun && workerRun.kept_keys && workerRun.kept_keys.length)
        ? workerRun.kept_keys
        : ((gridState && gridState.kept_keys) || []);
      return new Set(legacy.map((k) => String(k || "").toUpperCase()));
    }
    return new Set();
  }

  function renderGenTabs(gens) {
    const sig = gens.map((g, idx) => {
      const keptCnt = Number(g.kept_count || (Array.isArray(g.kept_keys) ? g.kept_keys.length : 0) || 0);
      return idx + ":" + g.gen + ":" + (g.ready_count || 0) + "/" + g.count + ":" + keptCnt + ":" + (idx === activeGenIdx ? "1" : "0");
    }).join("|");
    if (sig === lastTabsSig) return;
    lastTabsSig = sig;
    genTabsEl.textContent = "";
    gens.forEach((g, idx) => {
      const b = document.createElement("button");
      b.type = "button";
      b.dataset.genNum = String(g.gen);
      b.dataset.genIdx = String(idx);
      b.className = "gen-btn" + (idx === activeGenIdx ? " active" : "");
      const lbl = document.createElement("span");
      lbl.textContent = g.label + " (" + (g.ready_count || 0) + "/" + g.count + ")";
      b.appendChild(lbl);
      const keptCnt = Number(g.kept_count || (Array.isArray(g.kept_keys) ? g.kept_keys.length : 0) || 0);
      if (keptCnt > 0) {
        const tag = document.createElement("span");
        tag.className = "gen-kept-tag";
        tag.textContent = keptCnt + " kept";
        b.appendChild(tag);
      }
      b.addEventListener("click", () => {
        if (activeGenIdx === idx) return;
        activeGenIdx = idx;
        render();
        const target = currentGen();
        if (target && Array.isArray(target.cells) && target.cells.some((c) => c.status === "ready" && !previewCache.has(c.key))) {
          requestImmediatePoll();
        }
      });
      genTabsEl.appendChild(b);
    });
  }

  function renderSelectedChips() {
    selChipsEl.textContent = "";
    if (!selectedKeys.length) {
      selChipsEl.hidden = true;
      return;
    }
    selChipsEl.hidden = false;
    selectedKeys.forEach((k) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "sel-chip";
      chip.textContent = "@" + k + " \u00d7";
      chip.title = "Remove " + k + " from selection";
      chip.addEventListener("click", () => {
        toggleSelect(k);
      });
      selChipsEl.appendChild(chip);
    });
  }

  function render() {
    const gens = (gridState && gridState.generations) || [];
    const cur = currentGen();
    const workerRun = (gridState && gridState.worker_run) || {};
    const phase = String(workerRun.phase || "idle");
    const isActive = isWorkerActive();
    const keptSet = genKeptSet(cur, workerRun);
    const activeWorkerMap = new Map();
    if (isActive && Array.isArray(workerRun.workers)) {
      workerRun.workers.forEach((w) => {
        const st = String(w.status || "").toUpperCase();
        if (w.key && st !== "DONE" && st !== "ERROR") {
          activeWorkerMap.set(String(w.key).toUpperCase(), w);
        }
      });
    }

    topicPill.textContent = (gridState && gridState.topic) || "Studio Sheet";
    const keptCountCur = cur ? Number(cur.kept_count || keptSet.size || 0) : 0;
    const defaultStatus = (cur && keptCountCur > 0 && !isActive)
      ? (cur.label + " \u00b7 " + keptCountCur + " kept (" + (cur.ready_count || 0) + "/" + cur.count + ")")
      : ((workerRun.orchestrator && workerRun.orchestrator.message) || "Studio Sheet Ready");
    statusPill.textContent = isActive
      ? ((workerRun.orchestrator && workerRun.orchestrator.message) || "Generating...")
      : defaultStatus;
    statusPill.className = "status-pill" + (isActive ? " working" : (phase === "done" ? " done" : ""));

    renderGenTabs(gens);

    if (!cur || !cur.cells || !cur.cells.length) {
      slotEntries = [];
      cardGridEl.textContent = "";
      const empty = document.createElement("div");
      empty.className = "empty-state";
      empty.textContent = "No variations yet. Describe a design prompt below to start.";
      cardGridEl.appendChild(empty);
      updateGridColumns();
    } else {
      const emptyEl = cardGridEl.querySelector(".empty-state");
      if (emptyEl) emptyEl.remove();

      updateGridColumns();

      // Reconcile slot-by-slot so carried-over kept cards (e.g. 1A, 1B at slots A, B) stay
      // mounted IN PLACE across Gen 1 -> Gen 2 -> Gen 3 tab switches with zero iframe reload.
      while (slotEntries.length > cur.cells.length) {
        const removed = slotEntries.pop();
        if (removed && removed.card && removed.card.parentNode) {
          removed.card.remove();
        }
      }

      cur.cells.forEach((cell, idx) => {
        const key = String(cell.key || "").toUpperCase();
        const isKept = Boolean(cell.kept) || keptSet.has(key);
        const isSelected = selectedKeys.includes(key);
        const activeW = !isKept ? activeWorkerMap.get(key) : null;
        const isRegen = Boolean(activeW);
        const isReady = cell.status === "ready";
        const cached = previewCache.get(key) || null;

        let entry = slotEntries[idx];
        if (!entry) {
          entry = createCardNode(key);
          slotEntries[idx] = entry;
          cardGridEl.appendChild(entry.card);
        } else if (entry.key !== key) {
          const fresh = createCardNode(key);
          entry.card.replaceWith(fresh.card);
          slotEntries[idx] = fresh;
          entry = fresh;
        }

        const slotLetter = cell.slot_letter || cell.letter || ALL_LETTERS[idx] || "";
        const originGen = cell.origin_gen || Number(key[0] || cur.gen || 1);
        const carriedOver = Boolean(cell.carried_over || (originGen !== cur.gen));

        entry.card.className =
          "card" +
          (isSelected ? " selected" : "") +
          (isKept ? " is-kept" : "") +
          (isRegen ? " is-regenerating" : "");
        entry.card.dataset.kept = isKept ? "true" : "false";
        entry.card.dataset.regenerating = isRegen ? "true" : "false";
        entry.card.dataset.status = cell.status || "pending";
        entry.card.dataset.slotLetter = slotLetter;
        entry.card.dataset.originGen = String(originGen);
        entry.card.dataset.carriedOver = carriedOver ? "true" : "false";

        if (isRegen) {
          entry.badgeEl.className = "card-badge";
          entry.badgeEl.textContent = "";
          entry.badgeEl.hidden = true;
        } else if (isSelected) {
          entry.badgeEl.className = "card-badge is-tagged";
          entry.badgeEl.textContent = "Tagged";
          entry.badgeEl.hidden = false;
        } else if (isKept) {
          entry.badgeEl.className = "card-badge is-kept";
          entry.badgeEl.textContent = "Kept";
          entry.badgeEl.hidden = false;
        } else {
          entry.badgeEl.className = "card-badge";
          entry.badgeEl.textContent = "";
          entry.badgeEl.hidden = true;
        }

        entry.nameEl.textContent = cell.name || ("Variation " + key);
        const kindLabel = cell.kind === "svg" ? "SVG" : "HTML";
        const revNum = Number(cell.revision || 0);
        const revPart = revNum > 1 ? (" \u00b7 rev " + revNum) : "";
        let metaStr = "";
        if (isReady) {
          if (isKept && carriedOver) {
            metaStr = kindLabel + revPart + " \u00b7 Kept from Gen " + originGen;
          } else if (cell.lineage) {
            metaStr = kindLabel + revPart + " \u00b7 " + cell.lineage;
          } else {
            metaStr = kindLabel + revPart + " \u00b7 Ready";
          }
        } else if (cell.status === "error") {
          metaStr = cell.error || "Error";
        } else {
          metaStr = isRegen ? "Generating new slot " + key : "Pending";
        }
        entry.metaEl.textContent = metaStr;
        entry.swatchEl.style.background = /^#[0-9a-f]{3,8}$/i.test(cell.accent || "") ? cell.accent : "#58a6ff";

        if (isReady && cached && cached.html) {
          entry.zoomBtn.hidden = false;
          entry.placeholderEl.hidden = true;
          entry.placeholderEl.textContent = "";
          if (!entry.iframeEl) {
            const ifr = document.createElement("iframe");
            ifr.className = "card-iframe is-loading" + (cached.kind === "svg" ? " is-svg" : "");
            ifr.setAttribute("sandbox", "allow-scripts");
            ifr.setAttribute("tabindex", "-1");
            ifr.setAttribute("title", "Preview " + key);
            ifr.dataset.renderCount = "0";
            ifr.addEventListener("load", () => {
              ifr.classList.remove("is-loading");
            });
            entry.stageEl.insertBefore(ifr, entry.placeholderEl);
            entry.iframeEl = ifr;
            entry.lastScaleKey = "";
          } else {
            const wantSvg = cached.kind === "svg";
            if (entry.iframeEl.classList.contains("is-svg") !== wantSvg) {
              entry.iframeEl.classList.toggle("is-svg", wantSvg);
              entry.lastScaleKey = "";
            }
          }
          if (entry.renderedToken !== cached.token) {
            const prevCount = Number(entry.iframeEl.dataset.renderCount || "0");
            entry.iframeEl.dataset.renderCount = String(prevCount + 1);
            entry.iframeEl.srcdoc = cached.html;
            entry.renderedToken = cached.token;
            const targetIfr = entry.iframeEl;
            setTimeout(() => {
              if (targetIfr) targetIfr.classList.remove("is-loading");
            }, 220);
          }
          scaleCardIframe(entry);
        } else {
          entry.zoomBtn.hidden = true;
          if (entry.iframeEl) {
            entry.iframeEl.remove();
            entry.iframeEl = null;
            entry.renderedToken = null;
            entry.lastScaleKey = "";
          }
          entry.placeholderEl.hidden = false;
          entry.placeholderEl.textContent = "";
          if (cell.status === "error") {
            entry.placeholderEl.className = "card-placeholder is-err";
            entry.placeholderEl.textContent = cell.error || "Failed to generate";
          } else if (isReady) {
            entry.placeholderEl.className = "card-placeholder";
            const spin = document.createElement("div");
            spin.className = "mini-spinner";
            const lbl = document.createElement("span");
            lbl.textContent = "Loading preview...";
            entry.placeholderEl.appendChild(spin);
            entry.placeholderEl.appendChild(lbl);
          } else {
            entry.placeholderEl.className = "card-placeholder";
            entry.placeholderEl.textContent = isRegen ? "" : ("Slot " + key + " waiting");
          }
        }

        if (isRegen) {
          if (!entry.overlayEl) {
            const ov = document.createElement("div");
            ov.className = "card-regen-overlay";
            const sp = document.createElement("div");
            sp.className = "card-spinner";
            const lbl = document.createElement("div");
            lbl.className = "card-regen-txt";
            ov.appendChild(sp);
            ov.appendChild(lbl);
            entry.stageEl.appendChild(ov);
            entry.overlayEl = ov;
            entry.regenTxtEl = lbl;
          }
          entry.regenTxtEl.textContent = (activeW && activeW.step) || "Regenerating...";
        } else if (entry.overlayEl) {
          entry.overlayEl.remove();
          entry.overlayEl = null;
          entry.regenTxtEl = null;
        }
      });
    }

    renderSelectedChips();
    clearSelBtn.hidden = selectedKeys.length === 0;
    if (lightboxKey) updateLightboxChrome();
    requestAnimationFrame(() => {
      scaleAllIframes();
      reportSize();
    });
  }

  function readyCellsInCurrentGen() {
    const cur = currentGen();
    if (!cur || !Array.isArray(cur.cells)) return [];
    return cur.cells.filter((c) => c.status === "ready" && previewCache.has(c.key));
  }

  function updateLightboxChrome() {
    if (!lightboxKey) return;
    const ready = readyCellsInCurrentGen();
    const cell = ready.find((c) => c.key === lightboxKey);
    const cached = previewCache.get(lightboxKey);
    if (!cached) {
      closeLightbox();
      return;
    }
    const workerRun = (gridState && gridState.worker_run) || {};
    const cur = currentGen();
    const keptSet = genKeptSet(cur, workerRun);
    const isKept = Boolean(cell && cell.kept) || keptSet.has(lightboxKey);
    const isSel = selectedKeys.includes(lightboxKey);
    const isRegen = !isKept && Array.isArray(workerRun.workers) && workerRun.workers.some(
      (w) => String(w.key || "").toUpperCase() === lightboxKey && !["DONE", "ERROR"].includes(String(w.status || "").toUpperCase())
    );

    lbKeyEl.textContent = lightboxKey;
    lbTitleEl.textContent = (cell && cell.name) || ("Variation " + lightboxKey);
    if (isRegen) {
      lbBadgeEl.className = "card-badge";
      lbBadgeEl.textContent = "";
      lbBadgeEl.hidden = true;
    } else if (isSel) {
      lbBadgeEl.className = "card-badge is-tagged";
      lbBadgeEl.textContent = "Tagged";
      lbBadgeEl.hidden = false;
    } else if (isKept) {
      lbBadgeEl.className = "card-badge is-kept";
      lbBadgeEl.textContent = "Kept";
      lbBadgeEl.hidden = false;
    } else {
      lbBadgeEl.className = "card-badge";
      lbBadgeEl.textContent = "";
      lbBadgeEl.hidden = true;
    }
    lbKeepBtn.textContent = isSel ? "Tagged" : "Tag";
    lbKeepBtn.className = "btn btn-keep" + (isSel ? " active" : "");

    const disableNav = ready.length <= 1;
    lbPrevBtn.disabled = disableNav;
    lbNextBtn.disabled = disableNav;

    if (lbIframe.dataset.loadedKey !== lightboxKey || lbIframe.dataset.loadedToken !== cached.token) {
      lbIframe.srcdoc = cached.html;
      lbIframe.dataset.loadedKey = lightboxKey;
      lbIframe.dataset.loadedToken = cached.token;
    }
  }

  function openLightbox(key) {
    if (!previewCache.has(key)) return;
    lightboxKey = key;
    lightboxModal.hidden = false;
    updateLightboxChrome();
  }

  function closeLightbox() {
    lightboxKey = null;
    lightboxModal.hidden = true;
    lbIframe.removeAttribute("srcdoc");
    delete lbIframe.dataset.loadedKey;
    delete lbIframe.dataset.loadedToken;
  }

  function stepLightbox(delta) {
    if (!lightboxKey) return;
    const ready = readyCellsInCurrentGen();
    if (ready.length <= 1) return;
    const idx = ready.findIndex((c) => c.key === lightboxKey);
    const nextIdx = idx < 0 ? 0 : (idx + delta + ready.length) % ready.length;
    lightboxKey = ready[nextIdx].key;
    updateLightboxChrome();
  }

  function removeKeyFromPrompt(txt, key) {
    const k = String(key || "").toUpperCase();
    const esc = k.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const tokRe = new RegExp("(^|[\\s,([{\\-\"'])@?" + esc + "\\b", "gi");
    let next = String(txt || "").replace(tokRe, "$1");
    next = next
      .replace(/,\s*,+/g, ",")
      .replace(/\s{2,}/g, " ")
      .replace(/^[\s,]+|[\s,]+$/g, "");
    return next;
  }

  function toggleSelect(key) {
    const norm = String(key || "").toUpperCase();
    const wasSelected = selectedKeys.includes(norm);
    if (wasSelected) {
      selectedKeys = selectedKeys.filter((k) => k !== norm);
    } else {
      selectedKeys = selectedKeys.concat([norm]);
    }
    const curVal = promptInput.value.trim();
    if (!userTyped || !curVal) {
      promptInput.value = buildAutoPrompt(selectedKeys);
      userTyped = false;
    } else if (wasSelected) {
      const stripped = removeKeyFromPrompt(curVal, norm);
      if (!stripped || stripped === AUTO_SINGLE || stripped === AUTO_MULTI) {
        promptInput.value = buildAutoPrompt(selectedKeys);
        userTyped = false;
      } else {
        promptInput.value = stripped;
      }
    } else {
      const existing = extractKeysFromText(curVal);
      if (!existing.includes(norm)) {
        promptInput.value = "@" + norm + " " + curVal;
      }
    }
    syncModelContext();
    render();
  }

  function findCellAnywhere(key) {
    const gens = (gridState && gridState.generations) || [];
    const targetKey = String(key || "").toUpperCase();
    for (let i = gens.length - 1; i >= 0; i--) {
      const cells = (gens[i] && gens[i].cells) || [];
      for (let j = 0; j < cells.length; j++) {
        if (String(cells[j].key || "").toUpperCase() === targetKey) {
          return cells[j];
        }
      }
    }
    return null;
  }

  function genHasOwnReady(g) {
    if (!g) return false;
    if (typeof g.own_ready_count === "number") return g.own_ready_count > 0;
    const gNum = Number(g.gen || 1);
    const cells = Array.isArray(g.cells) ? g.cells : [];
    return cells.some((c) => c.status === "ready" && Number(String(c.key || "")[0] || 0) === gNum);
  }

  function buildNextGenSlots(nextGen, slotCount, keepKeys, sourceSlots, explicitTargetLetters) {
    const cleanKeep = [];
    (keepKeys || []).forEach((raw) => {
      const k = String(raw || "").trim().toUpperCase();
      if (/^[1-9][A-P]$/.test(k) && !cleanKeep.includes(k)) cleanKeep.push(k);
    });
    const n = Math.max(1, Math.min(16, Math.max(slotCount || 1, cleanKeep.length)));
    const placed = new Array(n).fill(null);
    const overflow = [];
    cleanKeep.forEach((kk) => {
      const idx = ALL_LETTERS.indexOf(kk[1]);
      if (idx >= 0 && idx < n && placed[idx] === null) {
        placed[idx] = kk;
      } else {
        overflow.push(kk);
      }
    });
    overflow.forEach((kk) => {
      for (let i = 0; i < n; i++) {
        if (placed[i] === null) {
          placed[i] = kk;
          break;
        }
      }
    });
    const expSet = (explicitTargetLetters && explicitTargetLetters.length)
      ? new Set(explicitTargetLetters.map((ch) => String(ch || "").toUpperCase()))
      : null;
    const keepSet = new Set(cleanKeep);
    const srcList = Array.isArray(sourceSlots) ? sourceSlots : [];
    const slots = [];
    const targets = [];
    for (let i = 0; i < n; i++) {
      if (placed[i] !== null) {
        slots.push(placed[i]);
        continue;
      }
      const letter = ALL_LETTERS[i];
      if (expSet && !expSet.has(letter)) {
        const prior = i < srcList.length ? String(srcList[i] || "").toUpperCase() : "";
        if (/^[1-9][A-P]$/.test(prior) && !slots.includes(prior) && !keepSet.has(prior)) {
          slots.push(prior);
          continue;
        }
      }
      const newKey = String(nextGen) + letter;
      slots.push(newKey);
      if (!keepSet.has(newKey)) targets.push(newKey);
    }
    return { slots, targets, keep: cleanKeep };
  }

  function applyOptimistic(text) {
    if (!gridState) return;
    const gens = Array.isArray(gridState.generations) ? gridState.generations : [];
    const cur = currentGen();
    const cells = (cur && cur.cells) || [];
    const tags = extractKeysFromText(text);
    const totalReady = Number(gridState.existing_ready_count || 0);
    const maxGen = gens.reduce((mx, g) => Math.max(mx, Number(g.gen || 1)), 1);
    const baseCount = Math.max(1, Math.min(16, (cur && (cur.count || cells.length)) || 4));
    const ngMatch = String(text || "").match(NEXT_GEN_RE);
    let explicitNextGen = null;
    if (ngMatch) {
      explicitNextGen = ngMatch[1]
        ? Math.max(1, Math.min(9, Number(ngMatch[1])))
        : Math.min(9, maxGen + 1);
    }

    let kept = [];
    let targets = [];
    let orchMsg = "";

    if (totalReady === 0) {
      targets = cells.map((c) => c.key);
      orchMsg = "Generating " + targets.length + " cards";
    } else if (tags.length > 0 && KEEP_RE.test(text)) {
      const split = findTargetSplitMatch(text);
      let explicitTargets = [];
      if (split) {
        const beforeTags = extractKeysFromText(text.slice(0, split.index));
        const afterTags = extractKeysFromText(text.slice(split.index + split[0].length));
        if (beforeTags.length > 0) {
          kept = beforeTags.slice();
          const keptTmp = new Set(kept);
          explicitTargets = afterTags.filter((k) => !keptTmp.has(k));
        } else {
          kept = tags.slice();
        }
      } else {
        kept = tags.slice();
      }
      const latestGenObj = gens.find((g) => Number(g.gen || 1) === maxGen) || null;
      const reusing = explicitNextGen === null && maxGen > 1 && latestGenObj && !genHasOwnReady(latestGenObj);
      const targetGen = explicitNextGen !== null ? explicitNextGen : (reusing ? maxGen : Math.min(9, maxGen + 1));
      const parentObj = reusing
        ? (gens.find((g) => Number(g.gen || 1) === Number(latestGenObj.parent_gen || Math.max(1, targetGen - 1))) || cur)
        : cur;
      const sourceSlots = (parentObj && Array.isArray(parentObj.slots) && parentObj.slots.length)
        ? parentObj.slots
        : ((parentObj && Array.isArray(parentObj.cells)) ? parentObj.cells.map((c) => c.key) : []);
      const expLetters = explicitTargets.length
        ? explicitTargets.map((k) => k[1]).filter(Boolean)
        : null;
      const built = buildNextGenSlots(targetGen, baseCount, kept, sourceSlots, expLetters);
      kept = built.keep;
      targets = built.targets;
      const keptSet = new Set(kept);
      const newCells = built.slots.map((sk, idx) => {
        const slotLetter = ALL_LETTERS[idx] || sk[1] || "A";
        const originGen = Number(sk[0] || targetGen);
        const isKeptSlot = keptSet.has(sk);
        const existingCell = findCellAnywhere(sk);
        if (existingCell && (isKeptSlot || originGen !== targetGen)) {
          return Object.assign({}, existingCell, {
            key: sk,
            gen: targetGen,
            origin_gen: originGen,
            letter: slotLetter,
            slot_letter: slotLetter,
            kept: isKeptSlot,
            carried_over: originGen !== targetGen,
            kept_from_gen: (isKeptSlot && originGen !== targetGen) ? originGen : null,
            lineage: isKeptSlot ? ("Kept from Gen " + originGen) : ("Carried from Gen " + originGen)
          });
        }
        return {
          key: sk,
          gen: targetGen,
          origin_gen: targetGen,
          letter: slotLetter,
          slot_letter: slotLetter,
          name: "Variation " + sk,
          accent: "#d29922",
          kind: (gridState && gridState.artifact_type) || "html",
          status: "pending",
          kept: false,
          carried_over: false,
          kept_from_gen: null,
          lineage: "inspired by " + kept.slice(0, 3).join(", "),
          revision: 0,
          mtime_ns: 0
        };
      });
      const readyInNew = newCells.filter((c) => c.status === "ready").length;
      const genRecord = {
        gen: targetGen,
        label: "Gen " + targetGen,
        summary: kept.length + " kept \u00b7 " + Math.max(0, built.slots.length - kept.length) + " new",
        count: built.slots.length,
        ready_count: readyInNew,
        own_ready_count: 0,
        kept_count: kept.length,
        kept_keys: kept.slice(),
        slots: built.slots.slice(),
        target_keys: targets.slice(),
        parent_gen: parentObj ? Number(parentObj.gen || 1) : Math.max(1, targetGen - 1),
        cells: newCells
      };
      const existingIdx = gens.findIndex((g) => Number(g.gen || 1) === targetGen);
      if (existingIdx >= 0) {
        gens[existingIdx] = genRecord;
        activeGenIdx = existingIdx;
      } else {
        gens.push(genRecord);
        gens.sort((a, b) => Number(a.gen || 1) - Number(b.gen || 1));
        activeGenIdx = gens.findIndex((g) => Number(g.gen || 1) === targetGen);
      }
      orchMsg = "Gen " + targetGen + " \u00b7 " + kept.length + " kept \u00b7 generating " + targets.length + " new " + (targets.length === 1 ? "card" : "cards");
    } else if (tags.length > 0) {
      targets = tags.slice();
      orchMsg = "Revising " + targets.join(", ");
    } else {
      targets = cells.map((c) => c.key);
      orchMsg = "Regenerating " + targets.length + " cards";
    }
    gridState.kept_keys = kept;
    gridState.worker_run = {
      phase: targets.length ? "working" : "done",
      kept_keys: kept,
      targets: targets,
      orchestrator: {
        status: targets.length ? "WORKING" : "DONE",
        message: orchMsg
      },
      workers: targets.map((k) => ({ key: k, status: "QUEUED", step: "Regenerating..." }))
    };
    render();
  }

  function buildKnownMtimes() {
    const out = {};
    previewCache.forEach((val, key) => {
      if (val && val.token) out[key] = String(val.token);
    });
    return out;
  }

  function clearPollTimer() {
    if (pollTimer !== null) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  }

  function hasServerTools() {
    return Boolean(hostCapabilities && hostCapabilities.serverTools && hostCapabilities.serverTools !== false);
  }

  function stateSignature(st) {
    if (!st || typeof st !== "object") return "";
    const wr = st.worker_run || {};
    const gens = (st.generations || []).map((g) => ({
      gen: g.gen,
      ready: g.ready_count,
      count: g.count,
      kept: g.kept_keys || [],
      slots: g.slots || [],
      cells: (g.cells || []).map((c) => c.key + ":" + c.status + ":" + (c.kept ? 1 : 0) + ":" + (c.mtime_ns || 0) + ":" + (c.revision || 0) + ":" + (c.name || ""))
    }));
    return JSON.stringify({
      topic: st.topic || "",
      kept: st.kept_keys || [],
      phase: wr.phase || "idle",
      wkept: wr.kept_keys || [],
      msg: (wr.orchestrator && wr.orchestrator.message) || "",
      workers: (wr.workers || []).map((w) => w.key + ":" + w.status + ":" + (w.step || "")),
      gens: gens
    });
  }

  function scheduleNextPoll(delayOverrideMs) {
    clearPollTimer();
    if (tornDown || !initialized) return;
    if (document.hidden) return;
    if (!hasServerTools()) return;
    const delay = typeof delayOverrideMs === "number"
      ? delayOverrideMs
      : (isWorkerActive() ? POLL_ACTIVE_MS : POLL_IDLE_MS);
    pollTimer = setTimeout(() => {
      pollTimer = null;
      const runManual = pollManualPending;
      pollManualPending = false;
      fetchPreviews(runManual);
    }, delay);
  }

  function requestImmediatePoll() {
    if (tornDown || !initialized || !hasServerTools()) return;
    if (pollInFlight) {
      pollPending = true;
      return;
    }
    clearPollTimer();
    fetchPreviews(false);
  }

  async function fetchPreviews(isManual) {
    if (tornDown) return;
    if (!hasServerTools()) {
      if (isManual) setNotice("Host does not expose MCP server tools", true);
      return;
    }
    if (pollInFlight) {
      pollPending = true;
      if (isManual) pollManualPending = true;
      return;
    }
    pollInFlight = true;
    clearPollTimer();
    const startEpoch = stateEpoch;
    let hasMore = false;
    try {
      const cur = currentGen();
      const args = { known_mtimes: buildKnownMtimes() };
      if (cur && cur.gen) args.gen = cur.gen;
      if (!isManual && isWorkerActive()) {
        args.wait_ms = POLL_LONG_WAIT_MS;
        if (lastStateVersion > 0) args.since_version = lastStateVersion;
      }
      const res = await rpcRequest("tools/call", {
        name: "app_get_previews",
        arguments: args
      });
      const sc = res && res.structuredContent;
      if (sc && typeof sc === "object") {
        if (typeof sc.state_version === "number" && sc.state_version > lastStateVersion) {
          lastStateVersion = sc.state_version;
        }
        let changed = false;
        if (sc.state && typeof sc.state === "object" && startEpoch === stateEpoch) {
          const nextSig = stateSignature(sc.state);
          if (nextSig !== lastStateSig) {
            const prevGenCount = (gridState && Array.isArray(gridState.generations)) ? gridState.generations.length : 0;
            const nextGenCount = Array.isArray(sc.state.generations) ? sc.state.generations.length : 0;
            gridState = sc.state;
            lastStateSig = nextSig;
            changed = true;
            if (prevGenCount === 0 && nextGenCount > 1) {
              activeGenIdx = nextGenCount - 1;
            } else if (prevGenCount > 0 && nextGenCount > prevGenCount) {
              activeGenIdx = nextGenCount - 1;
              const activeG = sc.state.generations[activeGenIdx];
              const missingCache = activeG && Array.isArray(activeG.cells) && activeG.cells.some(
                (c) => c.status === "ready" && !previewCache.has(String(c.key || "").toUpperCase())
              );
              if (missingCache) pollPending = true;
            }
          }
        }
        const removed = Array.isArray(sc.removed) ? sc.removed : [];
        removed.forEach((rk) => {
          if (previewCache.delete(String(rk).toUpperCase())) changed = true;
        });
        const previews = sc.previews && typeof sc.previews === "object" ? sc.previews : {};
        const tokens = sc.preview_mtimes && typeof sc.preview_mtimes === "object" ? sc.preview_mtimes : {};
        const kinds = sc.preview_kinds && typeof sc.preview_kinds === "object" ? sc.preview_kinds : {};
        Object.keys(previews).forEach((k) => {
          const ck = String(k).toUpperCase();
          const html = previews[k];
          if (typeof html === "string" && html.length > 0) {
            previewCache.set(ck, {
              token: String(tokens[k] || ""),
              kind: kinds[k] === "svg" ? "svg" : "html",
              html: html
            });
            changed = true;
          }
        });
        hasMore = Boolean(sc.has_more);
        pollFailedOnce = false;
        if (changed) render();
        if (isManual) setNotice("Refreshed", false);
      }
    } catch (err) {
      pollFailedOnce = true;
      if (isManual) {
        setNotice("Refresh failed: " + (err && err.message ? err.message : "error"), true);
      }
    } finally {
      pollInFlight = false;
      if (pollPending) {
        pollPending = false;
        scheduleNextPoll(60);
      } else if (hasMore) {
        scheduleNextPoll(40);
      } else if (pollFailedOnce) {
        scheduleNextPoll(Math.max(POLL_IDLE_MS * 2, 8000));
      } else {
        scheduleNextPoll();
      }
    }
  }

  async function submitPrompt() {
    const raw = (promptInput.value || "").trim();
    if (!raw) return;
    const cur = currentGen();
    const genNum = cur ? cur.gen : 1;

    const submitEpoch = ++stateEpoch;
    promptInput.value = "";
    selectedKeys = [];
    userTyped = false;
    syncModelContext();
    applyOptimistic(raw);
    lastStateSig = stateSignature(gridState);
    setNotice("Staging spinners...", false);

    if (hasServerTools()) {
      try {
        const stageRes = await rpcRequest("tools/call", {
          name: "app_submit_reply",
          arguments: {
            message: raw,
            gen: genNum,
            tags: extractKeysFromText(raw)
          }
        });
        if (stageRes && stageRes.structuredContent && submitEpoch === stateEpoch) {
          gridState = stageRes.structuredContent;
          const tGen = gridState.plan && Number(gridState.plan.target_gen || 0);
          if (tGen > 0 && Array.isArray(gridState.generations)) {
            const matchIdx = gridState.generations.findIndex((g) => Number(g.gen || 1) === tGen);
            if (matchIdx >= 0) activeGenIdx = matchIdx;
          }
          lastStateSig = stateSignature(gridState);
          render();
        }
      } catch (err) {
        setNotice("Could not stage reply: " + (err && err.message ? err.message : "error"), true);
      }
    }

    if (hostCapabilities && hostCapabilities.message) {
      try {
        const msgRes = await rpcRequest("ui/message", {
          role: "user",
          content: [{ type: "text", text: raw }]
        });
        if (msgRes && msgRes.isError) {
          setNotice("Could not send to active chat. Paste in chat: " + raw, true);
        } else {
          setNotice("Sent to chat", false);
        }
      } catch (_err) {
        setNotice("Queued locally. Send this prompt in chat: " + raw, true);
      }
    } else {
      setNotice("Queued locally. Reply in chat to run: " + raw, false);
    }
    scheduleNextPoll(POLL_ACTIVE_MS);
  }

  promptInput.addEventListener("input", () => {
    userTyped = Boolean(promptInput.value.trim());
    selectedKeys = extractKeepKeysForSelection(promptInput.value);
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
  refreshBtn.addEventListener("click", () => { fetchPreviews(true); });

  lbCloseBtn.addEventListener("click", () => { closeLightbox(); });
  lbPrevBtn.addEventListener("click", () => { stepLightbox(-1); });
  lbNextBtn.addEventListener("click", () => { stepLightbox(1); });
  lbKeepBtn.addEventListener("click", () => {
    if (lightboxKey) toggleSelect(lightboxKey);
  });
  lightboxModal.addEventListener("click", (ev) => {
    if (ev.target === lightboxModal) closeLightbox();
  });
  window.addEventListener("keydown", (ev) => {
    if (!lightboxKey) return;
    if (ev.key === "Escape") {
      ev.preventDefault();
      closeLightbox();
    } else if (ev.key === "ArrowLeft") {
      ev.preventDefault();
      stepLightbox(-1);
    } else if (ev.key === "ArrowRight") {
      ev.preventDefault();
      stepLightbox(1);
    }
  });

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      clearPollTimer();
    } else {
      requestImmediatePoll();
    }
  });

  if (typeof ResizeObserver === "function") {
    const ro = new ResizeObserver(() => {
      scaleAllIframes();
    });
    ro.observe(cardGridEl);
  } else {
    window.addEventListener("resize", scaleAllIframes);
  }

  window.addEventListener("message", (event) => {
    if (event.source !== window.parent) return;
    const msg = event.data;
    if (!msg || typeof msg !== "object" || msg.jsonrpc !== "2.0") return;

    if (msg.id !== undefined && !msg.method) {
      const entry = pendingRpc.get(msg.id);
      if (entry) {
        pendingRpc.delete(msg.id);
        if (entry.timerId) clearTimeout(entry.timerId);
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
      tornDown = true;
      clearPollTimer();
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
        const prevGenCount = (gridState && Array.isArray(gridState.generations)) ? gridState.generations.length : 0;
        const nextGenCount = Array.isArray(sc.generations) ? sc.generations.length : 0;
        stateEpoch++;
        gridState = sc;
        if (nextGenCount > prevGenCount && nextGenCount > 1) {
          activeGenIdx = nextGenCount - 1;
        }
        lastStateSig = stateSignature(sc);
        render();
        requestImmediatePoll();
      }
    }
  });

  rpcRequest("ui/initialize", {
    protocolVersion: PROTOCOL_VERSION,
    appInfo: { name: "flash-design-grid", version: "1.0.0" },
    appCapabilities: {}
  }).then((res) => {
    if (res && typeof res === "object") {
      hostCapabilities = res.hostCapabilities || {};
      applyHostContext(res.hostContext || {});
    }
    initialized = true;
    rpcNotify("ui/notifications/initialized", {});
    render();
    if (hasServerTools()) fetchPreviews(false);
  }).catch(() => {
    initialized = true;
    render();
  });
})();
</script>
</body>
</html>
"""
