# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Self-contained SEP-1865 MCP App inline UI for Glowworm Newsroom.

Zero external runtime dependencies and zero external CDN requests so the app
passes Antigravity's strict default MCP App CSP (`default-src 'none'`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from .newsroom import load_hq_asset_base64


MCP_APP_URI = "ui://glowworm/newsroom.html"
MCP_APP_MIME_TYPE = "text/html;profile=mcp-app"


def render_newsroom_mcp_app_html(*, asset_path: Optional[Path] = None) -> str:
    """Render the self-contained SEP-1865 MCP App HTML document with 3-field intake form.

    Security notes:
    - Complies with default MCP App CSP (`default-src 'none'`): inline styles, inline script,
      and inline base64 data:image/png only — zero external script/style/font/fetch calls and
      zero native `<form>` elements (`form-action 'none'`).
    - Zero unsafe DOM sinks (`innerHTML`, `outerHTML`, `insertAdjacentHTML`, `document.write`,
      `eval`) and zero `localStorage`/`sessionStorage`/`cookie` usage.
    - Strictly validates `event.source === window.parent` and JSON-RPC 2.0 envelopes on all
      incoming `postMessage` traffic.
    """
    hq_b64 = load_hq_asset_base64(asset_path=asset_path)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Glowworm Newsroom</title>
  <style>
    :root {{
      --gw-bg: var(--color-background-primary, #ffffff);
      --gw-surface: var(--color-background-secondary, #f7f4ee);
      --gw-text: var(--color-text-primary, #1f1a17);
      --gw-muted: var(--color-text-secondary, #5f554c);
      --gw-border: var(--color-border-primary, #d7cdbf);
      --gw-accent: #d96c40;
      --gw-accent-dark: #b84a30;
      --gw-accent-hover: #c25830;
      --gw-success: var(--color-text-success, #1e5c4a);
      --gw-warn: var(--color-text-warning, #9a5204);
      --gw-error: var(--color-text-danger, #b83227);
      --gw-font-sans: var(--font-sans, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif);
      --gw-font-mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    }}
    :root[data-theme="dark"] {{
      --gw-bg: var(--color-background-primary, #171717);
      --gw-surface: var(--color-background-secondary, #232220);
      --gw-text: var(--color-text-primary, #f3efe9);
      --gw-muted: var(--color-text-secondary, #b2a79b);
      --gw-border: var(--color-border-primary, #3d3832);
      --gw-success: var(--color-text-success, #5ec49e);
      --gw-warn: var(--color-text-warning, #fbbf24);
      --gw-error: var(--color-text-danger, #f87171);
    }}
    @media (prefers-color-scheme: dark) {{
      :root:not([data-theme="light"]) {{
        --gw-bg: var(--color-background-primary, #171717);
        --gw-surface: var(--color-background-secondary, #232220);
        --gw-text: var(--color-text-primary, #f3efe9);
        --gw-muted: var(--color-text-secondary, #b2a79b);
        --gw-border: var(--color-border-primary, #3d3832);
        --gw-success: var(--color-text-success, #5ec49e);
        --gw-warn: var(--color-text-warning, #fbbf24);
        --gw-error: var(--color-text-danger, #f87171);
      }}
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      padding: 0;
      background: transparent;
      color: var(--gw-text);
      font-family: var(--gw-font-sans);
      font-size: 13px;
      line-height: 1.4;
      -webkit-font-smoothing: antialiased;
    }}
    .wrap {{
      max-width: 504px;
      margin: 0 auto;
      padding: 6px 2px 8px;
      display: flex;
      flex-direction: column;
      gap: 10px;
    }}
    .masthead {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      padding-bottom: 6px;
      border-bottom: 1px solid var(--gw-border);
      font-family: var(--gw-font-mono);
      font-size: 12px;
    }}
    .masthead-left {{
      display: flex;
      align-items: center;
      gap: 8px;
      min-width: 0;
    }}
    .brand-dot {{
      width: 10px;
      height: 10px;
      border-radius: 2px;
      background: #f5cb73;
      border: 1px solid var(--gw-accent-dark);
      flex-shrink: 0;
    }}
    .brand-title {{
      font-weight: 700;
      letter-spacing: 0.05em;
      text-transform: uppercase;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }}
    .mode-pill {{
      font-size: 11px;
      height: 22px;
      display: inline-flex;
      align-items: center;
      padding: 0 8px;
      border-radius: 999px;
      border: 1px solid rgba(194, 131, 60, 0.55);
      background: var(--gw-surface);
      color: var(--gw-muted);
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }}
    .masthead-right {{
      display: flex;
      align-items: center;
      gap: 6px;
      min-width: 0;
      flex-shrink: 0;
    }}
    .compact-toast {{
      font-size: 11px;
      color: var(--gw-muted);
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
      max-width: 155px;
    }}
    .compact-toast.ok {{ color: var(--gw-success); font-weight: 600; }}
    .compact-toast.err {{ color: var(--gw-error); font-weight: 600; }}
    .icon-pill-btn {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      width: 24px;
      height: 22px;
      padding: 0;
      border-radius: 999px;
      border: 1px solid rgba(194, 131, 60, 0.55);
      background: var(--gw-surface);
      color: var(--gw-muted);
      cursor: pointer;
      flex-shrink: 0;
      transition: border-color 120ms ease, color 120ms ease, background-color 120ms ease;
    }}
    .icon-pill-btn:hover:not(:disabled) {{
      border-color: var(--gw-accent);
      color: var(--gw-accent);
    }}
    .icon-pill-btn:disabled {{
      opacity: 0.5;
      cursor: wait;
    }}
    .hero {{
      position: relative;
      width: 100%;
      aspect-ratio: 16 / 9;
      border-radius: 6px;
      overflow: hidden;
      border: 2px solid #c2833c;
      background: #42a8e6;
    }}
    .hero.room-view {{
      aspect-ratio: 240 / 84;
    }}
    .hero img, .hero canvas {{
      display: block;
      width: 100%;
      height: 100%;
      image-rendering: pixelated;
      image-rendering: crisp-edges;
    }}
    .hero img {{ object-fit: contain; }}
    .hero canvas {{ object-fit: fill; }}
    .view-stack {{
      display: flex;
      flex-direction: column;
      gap: 10px;
    }}
    .score-grid {{
      display: grid;
      grid-template-columns: repeat(5, minmax(0, 1fr));
      gap: 6px;
    }}
    @media (max-width: 440px) {{
      .compact-toast {{ max-width: 105px; }}
      .score-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
      .score-grid > :last-child {{ grid-column: span 2; }}
    }}
    .score-card {{
      padding: 5px 7px;
      border-radius: 5px;
      border: 1px solid var(--gw-border);
      background: var(--gw-surface);
      display: flex;
      flex-direction: column;
      gap: 2px;
      min-width: 0;
    }}
    .score-card.gate {{ border-left: 3px solid #c2833c; }}
    .score-card.gate.tone-pass {{ border-left-color: var(--gw-success); }}
    .score-card.gate.tone-warn {{ border-left-color: var(--gw-warn); }}
    .score-card.gate.tone-fail {{ border-left-color: var(--gw-error); }}
    .score-label {{
      font-family: var(--gw-font-mono);
      font-size: 10px;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      color: var(--gw-muted);
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }}
    .score-val {{
      font-family: var(--gw-font-mono);
      font-size: 12px;
      font-weight: 700;
      font-variant-numeric: tabular-nums;
      color: var(--gw-text);
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }}
    .score-val.voice-val {{ color: var(--gw-accent); }}
    .score-val.tone-pass {{ color: var(--gw-success); }}
    .score-val.tone-warn {{ color: var(--gw-warn); }}
    .score-val.tone-fail {{ color: var(--gw-error); }}
    .hero-tag {{
      position: absolute;
      top: 6px;
      left: 8px;
      padding: 2px 7px;
      font-family: var(--gw-font-mono);
      font-size: 11px;
      font-weight: 700;
      letter-spacing: 0.05em;
      border: 1px solid var(--gw-accent-dark);
      background: rgba(252, 246, 227, 0.94);
      color: #59261b;
      pointer-events: none;
    }}
    .hero-stamp {{
      position: absolute;
      top: 6px;
      right: 8px;
      padding: 2px 7px;
      font-family: var(--gw-font-mono);
      font-size: 11px;
      font-weight: 700;
      letter-spacing: 0.05em;
      border: 1px solid #f5cb73;
      background: rgba(30, 92, 74, 0.95);
      color: #fff7d1;
      pointer-events: none;
    }}
    .field {{
      display: flex;
      flex-direction: column;
      gap: 4px;
    }}
    .field-head {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
    }}
    .field-label {{
      font-size: 12px;
      font-weight: 600;
      color: var(--gw-text);
      margin: 0;
    }}
    .btn-subtle {{
      font-size: 12px;
      padding: 2px 8px;
      border-radius: 4px;
      border: 1px solid var(--gw-border);
      background: var(--gw-surface);
      color: var(--gw-text);
      cursor: pointer;
    }}
    .btn-subtle:hover {{ border-color: var(--gw-accent); }}
    .drop-zone {{
      border: 1px dashed var(--gw-border);
      border-radius: 6px;
      background: var(--gw-surface);
      padding: 8px;
      display: flex;
      flex-direction: column;
      gap: 5px;
      transition: border-color 120ms ease, background-color 120ms ease;
    }}
    .drop-zone.drag-over {{
      border-color: var(--gw-accent);
      background: rgba(217, 108, 64, 0.12);
    }}
    .text-input {{
      width: 100%;
      padding: 6px 8px;
      font-size: 12px;
      font-family: var(--gw-font-sans);
      border-radius: 4px;
      border: 1px solid var(--gw-border);
      background: var(--gw-bg);
      color: var(--gw-text);
    }}
    .text-input::placeholder {{ color: var(--gw-muted); opacity: 0.85; }}
    .hint {{
      margin: 0;
      font-size: 12px;
      color: var(--gw-muted);
    }}
    .file-pill {{
      display: none;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      padding: 5px 8px;
      border-radius: 4px;
      background: var(--gw-bg);
      border: 1px solid rgba(194, 131, 60, 0.65);
      font-size: 12px;
    }}
    .file-pill.visible {{ display: flex; }}
    .file-pill-info {{
      display: flex;
      align-items: center;
      gap: 6px;
      min-width: 0;
    }}
    .file-badge {{
      font-family: var(--gw-font-mono);
      font-weight: 700;
      color: var(--gw-accent);
      flex-shrink: 0;
    }}
    .file-name {{
      font-weight: 600;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }}
    .file-size {{
      color: var(--gw-muted);
      flex-shrink: 0;
    }}
    .toggles-row {{
      display: grid;
      grid-template-columns: 7fr 5fr;
      gap: 10px;
    }}
    @media (max-width: 440px) {{
      .toggles-row {{ grid-template-columns: 1fr; }}
    }}
    fieldset {{
      border: 0;
      padding: 0;
      margin: 0;
      display: flex;
      flex-direction: column;
      gap: 4px;
    }}
    legend {{
      padding: 0;
      margin-bottom: 2px;
      font-size: 12px;
      font-weight: 600;
      color: var(--gw-text);
    }}
    .seg-grid-3 {{
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      gap: 4px;
    }}
    .seg-grid-2 {{
      display: grid;
      grid-template-columns: repeat(2, 1fr);
      gap: 4px;
    }}
    .seg-btn {{
      padding: 6px 6px;
      font-size: 12px;
      font-family: var(--gw-font-sans);
      border-radius: 5px;
      border: 1px solid var(--gw-border);
      background: var(--gw-surface);
      color: var(--gw-text);
      cursor: pointer;
      transition: border-color 120ms ease, background-color 120ms ease;
    }}
    .seg-btn:hover {{ border-color: var(--gw-accent); }}
    .seg-btn[aria-checked="true"] {{
      background: var(--gw-accent);
      border-color: var(--gw-accent-dark);
      color: #fffaf0;
      font-weight: 700;
    }}
    .submit-bar {{
      display: flex;
      align-items: center;
      justify-content: flex-end;
      gap: 10px;
      padding-top: 8px;
      border-top: 1px solid var(--gw-border);
    }}
    .status-text {{
      margin-right: auto;
      font-size: 12px;
      color: var(--gw-muted);
      min-width: 0;
    }}
    .status-text.err {{ color: var(--gw-error); font-weight: 600; }}
    .btn-primary {{
      padding: 7px 12px;
      border-radius: 5px;
      border: 1px solid var(--gw-accent-dark);
      background: var(--gw-accent);
      color: #fffaf0;
      font-family: var(--gw-font-mono);
      font-size: 12px;
      font-weight: 700;
      cursor: pointer;
      white-space: nowrap;
      flex-shrink: 0;
    }}
    .btn-primary:hover:not(:disabled) {{ background: var(--gw-accent-hover); }}
    .btn-primary:disabled {{ opacity: 0.5; cursor: not-allowed; }}
    .hidden {{ display: none !important; }}
    button:focus-visible, input:focus-visible {{
      outline: 2px solid var(--gw-accent);
      outline-offset: 1px;
    }}
  </style>
</head>
<body>
  <div id="appRoot" class="wrap">
    <div class="masthead">
      <div class="masthead-left">
        <span class="brand-dot" aria-hidden="true"></span>
        <span class="brand-title">GLOWWORM NEWSROOM</span>
      </div>
      <div class="masthead-right">
        <span id="compactToast" class="compact-toast hidden" role="status" aria-live="polite"></span>
        <button id="compactBtn" type="button" class="icon-pill-btn"
          title="Compact older projects (keeps current project untouched)"
          aria-label="Compact older projects">
          <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.35" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M13 2L7.5 7.5"></path>
            <path d="M5.8 6.4L9.6 10.2"></path>
            <path d="M6.5 7.1L2.2 10.7L5.3 13.8L8.9 9.5"></path>
            <path d="M4.2 12.1L5.8 10.5"></path>
          </svg>
        </button>
        <span id="statusPill" class="mode-pill">Workshop</span>
      </div>
    </div>

    <div id="heroFrame" class="hero">
      <img id="hqImg" alt="Glowworm Newsroom Headquarters sunlit pixel art exterior"
        src="data:image/png;base64,{hq_b64}" />
      <canvas id="sceneCanvas" width="240" height="84" class="hidden" aria-hidden="true"></canvas>
      <div id="roomTag" class="hero-tag">HQ // GLOWWORM NEWSROOM</div>
      <div id="statusStamp" class="hero-stamp">DOORS OPEN</div>
    </div>

    <div id="metricsBar" class="score-grid" aria-label="Newsroom publish grades and article status">
      <div id="trustCard" class="score-card gate" title="Stage 1 automated Trust grade (needs 87 / B+ or higher)">
        <div class="score-label">Trust (B+)</div>
        <div id="metricTrust" class="score-val">Ready</div>
      </div>
      <div id="writingCard" class="score-card gate" title="Stage 2 independent Writing grade (needs 87 / B+ or higher)">
        <div class="score-label">Writing (B+)</div>
        <div id="metricWriting" class="score-val">Standby</div>
      </div>
      <div id="voiceCard" class="score-card" title="Active writing voice rubric">
        <div class="score-label">Voice</div>
        <div id="metricVoice" class="score-val voice-val">Executive</div>
      </div>
      <div id="factsCard" class="score-card" title="Verified facts, quotes, and rules saved from your sources">
        <div class="score-label">Facts</div>
        <div id="metricFacts" class="score-val">0 saved</div>
      </div>
      <div id="reviewCard" class="score-card" title="Independent editorial review status">
        <div class="score-label">Review</div>
        <div id="metricReview" class="score-val">Not Started</div>
      </div>
    </div>

    <div id="intakeView" class="view-stack">
      <div id="intakeSection" class="field">
        <div class="field-head">
          <label for="docInput" class="field-label">1. Document to update</label>
          <button id="browseBtn" type="button" class="btn-subtle">Browse file</button>
        </div>

        <div id="dropZone" class="drop-zone">
          <input id="filePicker" type="file" accept=".md,.txt,.docx,.pdf,.html" class="hidden" />

          <div id="filePill" class="file-pill">
            <div class="file-pill-info">
              <span class="file-badge">FILE</span>
              <span id="fileNameLabel" class="file-name"></span>
              <span id="fileSizeLabel" class="file-size"></span>
            </div>
            <button id="clearFileBtn" type="button" class="btn-subtle" aria-label="Remove attached file">Remove</button>
          </div>

          <div id="urlRow" class="field">
            <input id="docInput" type="text" autocomplete="off" class="text-input"
              placeholder="Drag a file here, or paste a Google Doc URL or draft text..." />
            <p class="hint">Supports Google Docs URLs, drag-and-drop (.md, .txt, .docx, .pdf), or pasted text.</p>
          </div>
        </div>
      </div>

      <div class="toggles-row">
        <fieldset>
          <legend>2. Writing voice</legend>
          <div id="voiceGroup" role="radiogroup" aria-label="Writing voice" class="seg-grid-3">
            <button type="button" role="radio" aria-checked="true" data-voice="executive" class="seg-btn">Executive</button>
            <button type="button" role="radio" aria-checked="false" data-voice="technical" class="seg-btn">Technical</button>
            <button type="button" role="radio" aria-checked="false" data-voice="blend" class="seg-btn">50/50 Blend</button>
          </div>
        </fieldset>

        <fieldset>
          <legend>3. New Glowworm tab?</legend>
          <div id="tabGroup" role="radiogroup" aria-label="Create a new Glowworm tab" class="seg-grid-2">
            <button type="button" role="radio" aria-checked="true" data-tab="yes" class="seg-btn">Yes</button>
            <button type="button" role="radio" aria-checked="false" data-tab="no" class="seg-btn">No</button>
          </div>
        </fieldset>
      </div>

      <div id="errorMsg" class="status-text err hidden" role="alert"></div>
    </div>

    <div id="dashboardSection" class="submit-bar hidden">
      <button id="openDocBtn" type="button" class="btn-primary">Open Google Doc &rarr;</button>
    </div>
  </div>

  <script>
    (function () {{
      'use strict';

      const MAX_FILE_BYTES = 5 * 1024 * 1024;
      const ALLOWED_EXTS = ['.md', '.txt', '.docx', '.pdf', '.html'];
      const DEFAULT_OPEN_DOC_LABEL = 'Open Google Doc \\u2192';
      const VOICE_LABELS = {{
        executive: 'Executive',
        technical: 'Technical',
        blend: '50/50 Blend'
      }};
      const STATIONS = [
        {{ tag: 'HQ // GLOWWORM NEWSROOM', stamp: 'DOORS OPEN' }},
        {{ tag: '01 // WIRE DESK', stamp: 'INTAKE OPEN' }},
        {{ tag: '02 // DRAFTING DESK', stamp: 'DRAFTING' }},
        {{ tag: '03 // COPY DESK', stamp: 'B+ TRUST CHECK' }},
        {{ tag: '04 // BLIND CRITIC BOOTH', stamp: 'BLIND REVIEW' }},
        {{ tag: '05 // THE PRESS', stamp: 'READY TO PUBLISH' }}
      ];

      let selectedVoice = 'executive';
      let createGlowwormTab = 'yes';
      let attachedFile = null;
      let stagedFilePath = null;
      let fileStageSeq = 0;
      let userTouchedOptions = false;
      let initComplete = false;
      let pendingContextSync = false;
      let pendingFileToStage = false;
      let lastSyncedContextText = null;
      let contextSyncTimer = null;
      let openDocResetTimer = null;
      let compactToastTimer = null;
      let compactInFlight = false;

      let activeState = null;
      let currentStation = 0;
      let currentGdocUrl = null;
      let frame = 0;
      let animRafId = null;

      let hostCapabilities = {{}};
      let nextRpcId = 1;
      const pendingRpc = new Map();
      let lastReportedHeight = 0;

      const reducedMotionQuery = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)');
      let prefersReducedMotion = Boolean(reducedMotionQuery && reducedMotionQuery.matches);

      const appRoot = document.getElementById('appRoot');
      const compactBtn = document.getElementById('compactBtn');
      const compactToast = document.getElementById('compactToast');
      const heroFrame = document.getElementById('heroFrame');
      const hqImg = document.getElementById('hqImg');
      const sceneCanvas = document.getElementById('sceneCanvas');
      const sceneCtx = sceneCanvas ? sceneCanvas.getContext('2d') : null;
      if (sceneCtx) sceneCtx.imageSmoothingEnabled = false;
      const roomTag = document.getElementById('roomTag');
      const statusStamp = document.getElementById('statusStamp');
      const intakeView = document.getElementById('intakeView');
      const dashboardSection = document.getElementById('dashboardSection');
      const trustCard = document.getElementById('trustCard');
      const writingCard = document.getElementById('writingCard');
      const reviewCard = document.getElementById('reviewCard');
      const factsCard = document.getElementById('factsCard');
      const metricTrust = document.getElementById('metricTrust');
      const metricWriting = document.getElementById('metricWriting');
      const metricVoice = document.getElementById('metricVoice');
      const metricReview = document.getElementById('metricReview');
      const metricFacts = document.getElementById('metricFacts');
      const openDocBtn = document.getElementById('openDocBtn');
      const dropZone = document.getElementById('dropZone');
      const filePicker = document.getElementById('filePicker');
      const browseBtn = document.getElementById('browseBtn');
      const filePill = document.getElementById('filePill');
      const fileNameLabel = document.getElementById('fileNameLabel');
      const fileSizeLabel = document.getElementById('fileSizeLabel');
      const clearFileBtn = document.getElementById('clearFileBtn');
      const urlRow = document.getElementById('urlRow');
      const docInput = document.getElementById('docInput');
      const errorMsg = document.getElementById('errorMsg');
      const voiceBtns = Array.from(document.querySelectorAll('#voiceGroup [role="radio"]'));
      const tabBtns = Array.from(document.querySelectorAll('#tabGroup [role="radio"]'));

      function setError(text) {{
        errorMsg.textContent = text;
        errorMsg.classList.remove('hidden');
        reportSize();
      }}

      function clearError() {{
        if (!errorMsg.classList.contains('hidden')) {{
          errorMsg.textContent = '';
          errorMsg.classList.add('hidden');
          reportSize();
        }}
      }}

      function formatBytes(bytes) {{
        if (bytes < 1024) return bytes + ' B';
        if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
        return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
      }}

      function postToHost(payload) {{
        if (window.parent && window.parent !== window) {{
          window.parent.postMessage(payload, '*');
        }}
      }}

      function sendRpcRequest(method, params) {{
        const id = nextRpcId++;
        return new Promise(function (resolve, reject) {{
          const timer = setTimeout(function () {{
            pendingRpc.delete(id);
            reject(new Error('Host timed out on ' + method));
          }}, 15000);
          pendingRpc.set(id, {{
            resolve: function (val) {{ clearTimeout(timer); resolve(val); }},
            reject: function (err) {{ clearTimeout(timer); reject(err); }}
          }});
          postToHost({{ jsonrpc: '2.0', id: id, method: method, params: params || {{}} }});
        }});
      }}

      function sendNotification(method, params) {{
        postToHost({{ jsonrpc: '2.0', method: method, params: params || {{}} }});
      }}

      function applyHostContext(ctx) {{
        if (!ctx || typeof ctx !== 'object') return;
        if (ctx.theme === 'dark' || ctx.theme === 'light') {{
          document.documentElement.setAttribute('data-theme', ctx.theme);
          document.documentElement.style.colorScheme = ctx.theme;
        }}
        const vars = ctx.styles && ctx.styles.variables;
        if (vars && typeof vars === 'object') {{
          Object.keys(vars).forEach(function (key) {{
            if (typeof vars[key] === 'string' && /^--(?:color|font|radius|spacing)-[a-z0-9-]+$/i.test(key)) {{
              document.documentElement.style.setProperty(key, vars[key]);
            }}
          }});
        }}
      }}

      const W = 240;
      const H = 84;
      const C = {{
        sky: '#47b5eb',
        cloudHi: '#fff8d6',
        cloudSh: '#b8e0d2',
        skyline: '#89b3d1',
        wall: '#f5e6c8',
        brick: '#d4633b',
        brickHi: '#e6844e',
        brickSh: '#9c3a26',
        stone: '#f5cb73',
        stoneSh: '#cf9642',
        wood: '#9c5c2d',
        woodHi: '#bd763e',
        woodDark: '#613619',
        teal: '#1e5c4a',
        tealHi: '#2f7d64',
        leafHi: '#7cd64a',
        leaf: '#3da644',
        leafDark: '#1f6b3b',
        paper: '#fffdf2',
        paperDim: '#d9d0b8',
        red: '#d9483b',
        gold: '#ffd257',
        ink: '#2b1e16',
        glass: '#bfe8e8',
        glassHi: '#e8fafa'
      }};

      function px(x, y, w, h, color) {{
        if (!sceneCtx) return;
        sceneCtx.fillStyle = color;
        sceneCtx.fillRect(Math.round(x), Math.round(y), Math.round(w), Math.round(h));
      }}

      function drawGlowworm(x, y, pulse, visor) {{
        if (!sceneCtx) return;
        const tail = pulse > 0.5 ? '#fff280' : '#ffd257';
        const body = pulse > 0.5 ? '#8be858' : '#5cc447';
        sceneCtx.fillStyle = 'rgba(255, 210, 87, 0.28)';
        sceneCtx.fillRect(Math.round(x - 2), Math.round(y - 2), 17, 9);
        px(x, y + 3, 3, 3, tail);
        px(x + 3, y + 2, 3, 4, body);
        px(x + 6, y + 2, 3, 4, C.leaf);
        px(x + 9, y + 1, 4, 4, body);
        px(x + 10, y - 1, 1, 2, C.wood);
        px(x + 12, y - 1, 1, 2, C.wood);
        px(x + 11, y + 2, 1, 1, C.ink);
        if (visor) {{
          px(x + 9, y, 5, 2, '#1f6b3b');
          px(x + 10, y + 1, 4, 1, '#7cd64a');
        }}
      }}

      function drawSunlitInteriorShell() {{
        px(0, 0, W, 56, C.wall);
        px(0, 0, 26, 56, C.brick);
        for (let by = 4; by < 56; by += 6) {{
          px(0, by, 26, 1, C.brickSh);
          px((by % 12 === 4) ? 8 : 16, by - 5, 1, 5, C.brickSh);
          px(2, by - 4, 5, 2, C.brickHi);
        }}
        px(26, 52, W - 26, 4, C.stoneSh);
        px(0, 56, W, 28, C.woodDark);
        for (let fy = 60; fy < 84; fy += 6) {{
          px(0, fy, W, 1, '#4d2a12');
        }}
        px(34, 8, 34, 34, C.teal);
        px(36, 10, 30, 30, C.sky);
        const drift = prefersReducedMotion ? 4 : (Math.floor(frame / 28) % 12);
        px(36 + drift, 22, 14, 8, C.cloudHi);
        px(42 + drift, 18, 12, 10, C.cloudHi);
        px(36 + drift, 28, 18, 6, C.cloudSh);
        px(36, 32, 8, 8, C.skyline);
        px(50, 30, 10, 10, C.skyline);
        px(36, 36, 30, 4, C.leaf);
        px(38, 35, 10, 3, C.leafHi);
        px(50, 10, 2, 30, C.teal);
        px(36, 24, 30, 2, C.teal);
        px(32, 41, 38, 3, C.stone);
        px(10, 44, 10, 12, C.brickSh);
        px(8, 36, 14, 9, C.leafDark);
        px(10, 33, 10, 7, C.leaf);
        px(12, 32, 6, 4, C.leafHi);
      }}

      function drawDeskBase() {{
        px(42, 52, 174, 5, C.woodHi);
        px(42, 57, 174, 21, C.wood);
        px(48, 60, 40, 14, C.woodDark);
        px(170, 60, 40, 14, C.woodDark);
        px(64, 66, 8, 2, C.stone);
        px(186, 66, 8, 2, C.stone);
        px(108, 63, 42, 7, C.woodDark);
        px(110, 65, 38, 3, C.stone);
      }}

      function drawRoom1Wire() {{
        px(80, 8, 92, 34, C.wood);
        px(82, 10, 88, 30, '#c78c4e');
        const notes = [
          [86, 13, 18, 11, C.paper],
          [108, 12, 20, 12, '#fff4b8'],
          [132, 14, 16, 10, C.paper],
          [151, 13, 15, 12, '#d4f4f7'],
          [94, 26, 22, 11, '#fff4b8'],
          [122, 26, 24, 11, C.paper]
        ];
        const cutsCount = (activeState && typeof activeState.cuts_count === 'number') ? activeState.cuts_count : 3;
        const showCount = Math.min(notes.length, Math.max(1, cutsCount || 3));
        for (let i = 0; i < showCount; i++) {{
          const n = notes[i];
          px(n[0], n[1], n[2], n[3], n[4]);
          px(n[0] + Math.floor(n[2] / 2), n[1] + 1, 2, 2, C.red);
          px(n[0] + 2, n[1] + 5, n[2] - 5, 1, C.ink);
          px(n[0] + 2, n[1] + 8, n[2] - 7, 1, C.paperDim);
        }}
        drawDeskBase();
        px(154, 36, 44, 16, C.teal);
        px(156, 38, 40, 10, C.tealHi);
        const feed = (!prefersReducedMotion && (frame % 16) < 8) ? 0 : 1;
        px(162, 26 - feed, 28, 12 + feed, C.paper);
        for (let y = 28 - feed; y < 36; y += 3) {{
          px(165, y, 18 + ((y + frame) % 5), 1, C.ink);
        }}
        px(190, 42, 3, 2, (frame % 20 < 10) ? C.gold : C.woodDark);
        px(56, 45, 28, 7, C.woodDark);
        px(59, 41, 22, 4, C.paper);
        drawGlowworm(104, 45, (Math.sin(frame * 0.14) + 1) / 2, false);
      }}

      function drawRoom2Draft() {{
        px(84, 16, 86, 4, C.wood);
        const spines = [C.teal, C.brick, C.stoneSh, C.leafDark, C.tealHi, C.brickSh, C.stoneSh];
        spines.forEach(function (col, i) {{
          px(88 + i * 11, 6, 8, 10, col);
          px(90 + i * 11, 8, 4, 1, C.paper);
        }});
        px(186, 10, 20, 20, C.wood);
        px(188, 12, 16, 16, C.paper);
        px(195, 15, 2, 6, C.ink);
        px(196, 19, 5, 2, C.red);
        drawDeskBase();
        px(98, 25, 58, 27, '#d9d0b8');
        px(102, 28, 50, 19, '#17382e');
        [28, 38, 22, 40, 18].forEach(function (len, idx) {{
          const activeLen = (idx === 4 && !prefersReducedMotion) ? ((frame * 2) % 34) : len;
          px(105, 31 + idx * 3, Math.min(44, activeLen), 1, idx === 0 ? C.gold : '#8ef5b0');
        }});
        px(100, 50, 54, 4, '#ede5cf');
        px(62, 42, 11, 10, C.brick);
        px(73, 44, 3, 5, C.brick);
        px(64, 43, 7, 2, C.woodDark);
        const steamShift = prefersReducedMotion ? 0 : (Math.floor(frame / 10) % 3);
        px(65, 37 - steamShift, 1, 3, C.cloudHi);
        px(69, 36 - ((steamShift + 1) % 3), 1, 3, C.cloudHi);
        drawGlowworm(168, 45, (Math.sin(frame * 0.16) + 1) / 2, false);
      }}

      function drawRoom3CopyDesk() {{
        px(84, 8, 116, 32, C.wood);
        px(86, 10, 112, 28, C.teal);
        px(92, 14, 100, 2, C.stone);
        const trustOk = !activeState || activeState.trust_passed !== false;
        const cutsOk = !activeState || ((activeState.contested_cuts_count || 0) === 0 && (activeState.stale_cuts_count || 0) === 0);
        [trustOk, trustOk, trustOk, cutsOk].forEach(function (ok, idx) {{
          const ry = 20 + idx * 4;
          px(92, ry, 42, 2, C.paper);
          px(142, ry, 28, 2, C.paperDim);
          px(178, ry - 1, 12, 3, ok ? C.leafHi : C.red);
        }});
        drawDeskBase();
        px(74, 38, 34, 14, C.paper);
        for (let y = 41; y < 50; y += 3) {{
          px(77, y, 24, 1, C.ink);
        }}
        const sweepX = prefersReducedMotion ? 84 : (76 + Math.floor((frame * 0.6) % 24));
        px(sweepX, 39, 8, 8, C.gold);
        px(sweepX + 2, 41, 4, 4, C.glassHi);
        px(164, 30, 16, 4, C.leafDark);
        px(166, 28, 12, 2, C.leaf);
        px(171, 34, 2, 16, C.stone);
        px(166, 49, 12, 3, C.stoneSh);
        drawGlowworm(124, 45, (Math.sin(frame * 0.15) + 1) / 2, true);
      }}

      function drawRoom4Critic() {{
        px(86, 6, 118, 46, C.wood);
        px(89, 9, 112, 40, C.glass);
        for (let gx = 96; gx < 196; gx += 18) {{
          px(gx, 9, 4, 40, C.glassHi);
        }}
        px(138, 20, 14, 12, '#6c9c9c');
        px(132, 32, 26, 17, '#588282');
        px(141, 25, 3, 2, C.gold);
        px(147, 25, 3, 2, C.gold);
        drawDeskBase();
        px(116, 48, 42, 4, C.stone);
        px(118, 49, 38, 2, C.ink);
        px(124, 44, 26, 6, C.paper);
        px(134, 45, 6, 4, C.red);
        drawGlowworm(72, 45, (Math.sin(frame * 0.12) + 1) / 2, false);
      }}

      function drawRoom5Press() {{
        px(88, 10, 116, 42, C.teal);
        px(90, 12, 112, 38, C.tealHi);
        px(94, 16, 104, 14, C.woodDark);
        const spin = prefersReducedMotion ? 0 : (frame % 12);
        px(100, 18, 24, 10, C.stone);
        px(100 + spin, 18, 3, 10, C.stoneSh);
        px(136, 18, 24, 10, C.stone);
        px(136 + spin, 18, 3, 10, C.stoneSh);
        px(174, 18, 18, 10, C.brick);
        px(102, 33, 46, 14, C.paper);
        px(106, 36, 36, 2, C.ink);
        px(106, 40, 28, 1, C.paperDim);
        px(106, 43, 32, 1, C.paperDim);
        drawDeskBase();
        px(144, 36, 24, 13, C.leaf);
        px(146, 38, 20, 9, C.teal);
        px(149, 41, 14, 3, C.gold);
        const hop = (!prefersReducedMotion && (frame % 18) < 9) ? 0 : -2;
        drawGlowworm(62, 44 + hop, 1, true);
      }}

      function drawScene() {{
        if (currentStation === 0 || !sceneCtx) return;
        drawSunlitInteriorShell();
        if (currentStation === 1) drawRoom1Wire();
        else if (currentStation === 2) drawRoom2Draft();
        else if (currentStation === 3) drawRoom3CopyDesk();
        else if (currentStation === 4) drawRoom4Critic();
        else drawRoom5Press();
      }}

      function stopCanvasAnim() {{
        if (animRafId !== null) {{
          cancelAnimationFrame(animRafId);
          animRafId = null;
        }}
      }}

      function tickScene() {{
        if (currentStation === 0 || prefersReducedMotion) {{
          animRafId = null;
          return;
        }}
        frame++;
        drawScene();
        animRafId = requestAnimationFrame(tickScene);
      }}

      function syncCanvasAnim() {{
        stopCanvasAnim();
        if (currentStation === 0) return;
        drawScene();
        if (!prefersReducedMotion) {{
          animRafId = requestAnimationFrame(tickScene);
        }}
      }}

      function setCardTone(cardEl, valEl, tone, isGate) {{
        cardEl.className = 'score-card' + (isGate ? ' gate' : '') + (tone ? (' tone-' + tone) : '');
        valEl.className = 'score-val' + (tone ? (' tone-' + tone) : '');
      }}

      function stampForStation(stationIdx, sc) {{
        const base = STATIONS[stationIdx] || STATIONS[0];
        if (!sc) return base.stamp;
        if (stationIdx === 5) {{
          return sc.publish_ready === true ? 'READY TO PUBLISH' : 'PRESS CHECK';
        }}
        if (stationIdx === 4) {{
          if (sc.escalate_to_human === true) return 'NEEDS REVIEW';
          if (typeof sc.critic_round === 'number' && sc.critic_round > 0) return 'ROUND ' + sc.critic_round;
        }}
        if (stationIdx === 0 && sc.publish_ready === true) {{
          return 'READY TO PUBLISH';
        }}
        return base.stamp;
      }}

      function selectStation(stationIdx) {{
        const idx = Math.max(0, Math.min(5, Number(stationIdx) || 0));
        currentStation = idx;
        const meta = STATIONS[idx] || STATIONS[0];
        roomTag.textContent = meta.tag;
        statusStamp.textContent = stampForStation(idx, activeState);

        if (idx === 0) {{
          heroFrame.classList.remove('room-view');
          hqImg.classList.remove('hidden');
          sceneCanvas.classList.add('hidden');
          stopCanvasAnim();
        }} else {{
          heroFrame.classList.add('room-view');
          hqImg.classList.add('hidden');
          sceneCanvas.classList.remove('hidden');
          syncCanvasAnim();
        }}
        reportSize();
      }}

      function showIntakeMode() {{
        const wasDashboard = activeState !== null || intakeView.classList.contains('hidden');
        if (openDocResetTimer) {{
          clearTimeout(openDocResetTimer);
          openDocResetTimer = null;
        }}
        intakeView.classList.remove('hidden');
        dashboardSection.classList.add('hidden');
        activeState = null;
        currentGdocUrl = null;
        if (wasDashboard) {{
          if (contextSyncTimer) {{
            clearTimeout(contextSyncTimer);
            contextSyncTimer = null;
          }}
          userTouchedOptions = false;
          pendingContextSync = false;
          pendingFileToStage = false;
          fileStageSeq++;
          attachedFile = null;
          stagedFilePath = null;
          docInput.value = '';
          filePicker.value = '';
          filePill.classList.remove('visible');
          urlRow.classList.remove('hidden');
          clearError();
          syncModelContext();
        }}
        metricTrust.textContent = 'Ready';
        setCardTone(trustCard, metricTrust, '', true);
        metricWriting.textContent = 'Standby';
        setCardTone(writingCard, metricWriting, '', true);
        writingCard.setAttribute('title', 'Stage 2 independent Writing grade (needs 87 / B+ or higher)');
        metricVoice.textContent = VOICE_LABELS[selectedVoice] || 'Executive';
        metricFacts.textContent = '0 saved';
        setCardTone(factsCard, metricFacts, '', false);
        factsCard.setAttribute('title', 'Verified facts, quotes, and rules saved from your sources');
        metricReview.textContent = 'Not Started';
        setCardTone(reviewCard, metricReview, '', false);
        selectStation(0);
      }}

      function renderDashboard(sc) {{
        if (contextSyncTimer) {{
          clearTimeout(contextSyncTimer);
          contextSyncTimer = null;
        }}
        pendingContextSync = false;
        pendingFileToStage = false;
        fileStageSeq++;
        intakeView.classList.add('hidden');

        const voiceLabel = sc.voice_display || VOICE_LABELS[sc.voice] || 'Executive';
        metricVoice.textContent = voiceLabel;

        const trustText = sc.trust_display || 'Ready';
        metricTrust.textContent = trustText;
        const trustTone = sc.trust_passed === true ? 'pass' : (sc.trust_passed === false ? 'fail' : '');
        setCardTone(trustCard, metricTrust, trustTone, true);

        const writingText = sc.writing_display || 'Standby';
        metricWriting.textContent = writingText;
        const writingTone = writingText === 'Stale' ? 'warn' : (
          sc.writing_passed === true ? 'pass' : (sc.writing_passed === false ? 'fail' : '')
        );
        setCardTone(writingCard, metricWriting, writingTone, true);

        if (Number.isInteger(sc.tech_chair_score) && Number.isInteger(sc.writing_chair_score)) {{
          writingCard.setAttribute('title', 'Tech ' + sc.tech_chair_score + '/40 \\u00b7 Writing ' + sc.writing_chair_score + '/60');
        }} else {{
          writingCard.setAttribute('title', 'Stage 2 independent Writing grade (needs 87 / B+ or higher)');
        }}

        const reviewText = sc.critic_display || 'Not Started';
        metricReview.textContent = reviewText;
        let reviewTone = '';
        if (reviewText === 'Approved') reviewTone = 'pass';
        else if (reviewText === 'Needs You' || reviewText === 'Fix Trust') reviewTone = 'fail';
        else if (reviewText.indexOf('Round ') === 0 || reviewText === 'Re-check') reviewTone = 'warn';
        setCardTone(reviewCard, metricReview, reviewTone, false);

        const conflicts = (sc.contested_cuts_count || 0) + (sc.stale_cuts_count || 0);
        const factsText = sc.facts_display || ((sc.cuts_count || 0) + ' saved');
        metricFacts.textContent = factsText;
        setCardTone(factsCard, metricFacts, conflicts > 0 ? 'warn' : '', false);

        const pacingBits = [];
        if (Number.isFinite(sc.burstiness_cv)) pacingBits.push('CV ' + sc.burstiness_cv.toFixed(2));
        if (Number.isInteger(sc.word_count) && sc.word_count > 0) pacingBits.push(sc.word_count.toLocaleString() + 'w');
        if (pacingBits.length > 0) {{
          factsCard.setAttribute('title', factsText + ' \\u00b7 ' + pacingBits.join(' \\u00b7 '));
        }} else {{
          factsCard.setAttribute('title', 'Verified facts, quotes, and rules saved from your sources');
        }}

        if (openDocResetTimer) {{
          clearTimeout(openDocResetTimer);
          openDocResetTimer = null;
        }}
        if (typeof sc.gdoc_url === 'string' && /^https:\\/\\/[^\\s\\x00-\\x1f\\x7f]+$/.test(sc.gdoc_url)) {{
          currentGdocUrl = sc.gdoc_url;
          openDocBtn.textContent = DEFAULT_OPEN_DOC_LABEL;
          dashboardSection.classList.remove('hidden');
        }} else {{
          currentGdocUrl = null;
          dashboardSection.classList.add('hidden');
        }}

        const targetStation = typeof sc.station === 'number' ? sc.station : 0;
        selectStation(targetStation);
      }}

      function applyToolState(sc, isFullResult) {{
        if (!sc || typeof sc !== 'object') return;
        if (typeof sc.voice === 'string' && VOICE_LABELS[sc.voice]) {{
          setVoice(sc.voice);
        }}
        if (!isFullResult) return;

        const hasDashboardState = Boolean(
          (typeof sc.article_id === 'string' && sc.article_id) ||
          (typeof sc.station === 'number' && sc.station > 0)
        );
        if (hasDashboardState) {{
          activeState = sc;
          renderDashboard(sc);
        }} else {{
          showIntakeMode();
        }}
      }}

      let autoResizeStarted = false;
      let lastReportedWidth = 0;
      function reportSize() {{
        if (!autoResizeStarted) return;
        const rect = appRoot.getBoundingClientRect();
        const width = Math.ceil(rect.width);
        const height = Math.ceil(rect.height);
        if (height > 0 && (height !== lastReportedHeight || width !== lastReportedWidth)) {{
          lastReportedHeight = height;
          lastReportedWidth = width;
          sendNotification('ui/notifications/size-changed', {{ width: width, height: height }});
        }}
      }}

      window.addEventListener('message', function (event) {{
        if (event.source !== window.parent) return;
        const msg = event.data;
        if (!msg || typeof msg !== 'object' || msg.jsonrpc !== '2.0') return;

        // Response to an outgoing request
        if (Object.prototype.hasOwnProperty.call(msg, 'id') && !msg.method) {{
          const entry = pendingRpc.get(msg.id);
          if (!entry) return;
          pendingRpc.delete(msg.id);
          if (msg.error) {{
            entry.reject(new Error(msg.error.message || 'Host RPC error'));
          }} else {{
            entry.resolve(msg.result);
          }}
          return;
        }}

        // Incoming host request
        if ((msg.method === 'ping' || msg.method === 'ui/resource-teardown') && Object.prototype.hasOwnProperty.call(msg, 'id')) {{
          if (msg.method === 'ui/resource-teardown') {{
            stopCanvasAnim();
            if (contextSyncTimer) {{ clearTimeout(contextSyncTimer); contextSyncTimer = null; }}
            if (openDocResetTimer) {{ clearTimeout(openDocResetTimer); openDocResetTimer = null; }}
            if (compactToastTimer) {{ clearTimeout(compactToastTimer); compactToastTimer = null; }}
          }}
          postToHost({{ jsonrpc: '2.0', id: msg.id, result: {{}} }});
          return;
        }}

        // Incoming host notifications
        if (msg.method === 'ui/notifications/host-context-changed') {{
          applyHostContext(msg.params);
        }} else if (msg.method === 'ui/notifications/tool-result') {{
          if (msg.params && msg.params.structuredContent) {{
            applyToolState(msg.params.structuredContent, true);
          }}
        }} else if (msg.method === 'ui/notifications/tool-input') {{
          if (msg.params && msg.params.arguments) {{
            applyToolState(msg.params.arguments, false);
          }}
        }}
      }});

      function setVoice(value, fromUser) {{
        selectedVoice = value;
        voiceBtns.forEach(function (btn) {{
          btn.setAttribute('aria-checked', String(btn.dataset.voice === value));
        }});
        metricVoice.textContent = VOICE_LABELS[value] || 'Executive';
        if (fromUser) {{
          userTouchedOptions = true;
          syncModelContext();
        }}
      }}

      function setTabChoice(value, fromUser) {{
        createGlowwormTab = value;
        tabBtns.forEach(function (btn) {{
          btn.setAttribute('aria-checked', String(btn.dataset.tab === value));
        }});
        if (fromUser) {{
          userTouchedOptions = true;
          syncModelContext();
        }}
      }}

      function buildIntakeContextText() {{
        const rawText = docInput.value.trim();
        let docSummary = rawText;
        if (attachedFile) {{
          docSummary = stagedFilePath ? ('Local file: ' + stagedFilePath) : ('Attached file: ' + attachedFile.name);
        }}
        if (!docSummary && !userTouchedOptions) {{
          return null;
        }}
        const tabLabel = createGlowwormTab === 'yes'
          ? 'Yes (create <Source Tab> (glowworm))'
          : 'No (chat/Markdown only)';
        const lines = ['Glowworm Newsroom intake:'];
        if (docSummary) {{
          lines.push('- Document: ' + docSummary);
        }}
        lines.push('- Voice: ' + (VOICE_LABELS[selectedVoice] || 'Executive'));
        lines.push('- Create new Glowworm tab: ' + tabLabel);
        return lines.join('\\n');
      }}

      function syncModelContext() {{
        if (contextSyncTimer) {{
          clearTimeout(contextSyncTimer);
          contextSyncTimer = null;
        }}
        if (!initComplete) {{
          pendingContextSync = true;
          return;
        }}
        pendingContextSync = false;
        if (!hostCapabilities || !hostCapabilities.updateModelContext) {{
          return;
        }}
        const text = buildIntakeContextText();
        if (text === lastSyncedContextText) {{
          return;
        }}
        const prevSynced = lastSyncedContextText;
        lastSyncedContextText = text;
        const content = text
          ? [{{ type: 'text', text: text, _meta: {{ 'com.google.antigravity/ui': {{ label: 'Newsroom intake' }} }} }}]
          : [];
        sendRpcRequest('ui/update-model-context', {{ content: content }}).then(function (res) {{
          if (res && res.isError) {{
            if (lastSyncedContextText === text) lastSyncedContextText = prevSynced;
            setError('Could not attach intake form to chat.');
          }}
        }}).catch(function () {{
          if (lastSyncedContextText === text) lastSyncedContextText = prevSynced;
        }});
      }}

      function scheduleContextSync() {{
        if (contextSyncTimer) {{
          clearTimeout(contextSyncTimer);
        }}
        contextSyncTimer = setTimeout(function () {{
          contextSyncTimer = null;
          syncModelContext();
        }}, 220);
      }}

      async function stageAttachedFile(seq) {{
        if (!attachedFile || seq !== fileStageSeq) return;
        if (!initComplete) {{
          pendingFileToStage = true;
          return;
        }}
        pendingFileToStage = false;
        if (!hostCapabilities || !hostCapabilities.serverTools) {{
          syncModelContext();
          return;
        }}
        fileSizeLabel.textContent = '(staging...)';
        try {{
          const b64 = await fileToBase64(attachedFile);
          if (seq !== fileStageSeq || !attachedFile) return;
          const toolRes = await sendRpcRequest('tools/call', {{
            name: 'stage_intake_file',
            arguments: {{ filename: attachedFile.name, content_base64: b64 }}
          }});
          if (seq !== fileStageSeq || !attachedFile) return;
          if (toolRes && toolRes.isError) {{
            const errText = (toolRes.content && toolRes.content[0] && toolRes.content[0].text) || 'Failed to stage file.';
            throw new Error(errText);
          }}
          let stagedPath = toolRes && toolRes.structuredContent && toolRes.structuredContent.path;
          if (!stagedPath && toolRes && toolRes.content && toolRes.content[0] && typeof toolRes.content[0].text === 'string') {{
            try {{
              const parsed = JSON.parse(toolRes.content[0].text);
              if (parsed && typeof parsed.path === 'string') stagedPath = parsed.path;
            }} catch (_) {{}}
          }}
          stagedFilePath = stagedPath || null;
          fileSizeLabel.textContent = '(' + formatBytes(attachedFile.size) + ')';
          clearError();
          syncModelContext();
        }} catch (err) {{
          if (seq !== fileStageSeq || !attachedFile) return;
          stagedFilePath = null;
          fileSizeLabel.textContent = '(' + formatBytes(attachedFile.size) + ')';
          setError(err && err.message ? err.message : 'Failed to stage file.');
          syncModelContext();
        }}
      }}

      function attachFile(file) {{
        if (!file) return;
        const lower = (file.name || '').toLowerCase();
        const extOk = ALLOWED_EXTS.some(function (ext) {{ return lower.endsWith(ext); }});
        if (!extOk) {{
          setError('Unsupported file type. Use .md, .txt, .docx, .pdf, or .html.');
          return;
        }}
        if (file.size > MAX_FILE_BYTES) {{
          setError('File exceeds 5 MB limit (' + formatBytes(file.size) + ').');
          return;
        }}
        fileStageSeq++;
        const seq = fileStageSeq;
        attachedFile = file;
        stagedFilePath = null;
        fileNameLabel.textContent = file.name;
        fileSizeLabel.textContent = '(' + formatBytes(file.size) + ')';
        filePill.classList.add('visible');
        urlRow.classList.add('hidden');
        clearError();
        reportSize();
        stageAttachedFile(seq);
      }}

      function clearFile(skipSync) {{
        fileStageSeq++;
        attachedFile = null;
        stagedFilePath = null;
        pendingFileToStage = false;
        filePicker.value = '';
        filePill.classList.remove('visible');
        urlRow.classList.remove('hidden');
        clearError();
        reportSize();
        if (skipSync !== true) syncModelContext();
      }}

      function fileToBase64(file) {{
        return new Promise(function (resolve, reject) {{
          const reader = new FileReader();
          reader.onload = function () {{
            const bytes = new Uint8Array(reader.result);
            const chunks = [];
            const chunkSize = 0x8000;
            for (let i = 0; i < bytes.length; i += chunkSize) {{
              chunks.push(String.fromCharCode.apply(null, bytes.subarray(i, i + chunkSize)));
            }}
            resolve(btoa(chunks.join('')));
          }};
          reader.onerror = function () {{ reject(new Error('Could not read file bytes.')); }};
          reader.readAsArrayBuffer(file);
        }});
      }}

      function showCompactToast(text, tone) {{
        if (compactToastTimer) {{
          clearTimeout(compactToastTimer);
          compactToastTimer = null;
        }}
        compactToast.textContent = text;
        compactToast.className = 'compact-toast' + (tone ? (' ' + tone) : '');
        compactToastTimer = setTimeout(function () {{
          compactToastTimer = null;
          compactToast.textContent = '';
          compactToast.className = 'compact-toast hidden';
        }}, 4000);
      }}

      compactBtn.addEventListener('click', async function () {{
        if (compactInFlight) return;
        if (!initComplete || !hostCapabilities || !hostCapabilities.serverTools) {{
          showCompactToast('Unavailable', 'err');
          return;
        }}
        compactInFlight = true;
        compactBtn.disabled = true;
        try {{
          const args = {{}};
          if (activeState && typeof activeState.article_id === 'string' && activeState.article_id) {{
            args.exclude_article_id = activeState.article_id;
          }}
          const toolRes = await sendRpcRequest('tools/call', {{
            name: 'compact_memory',
            arguments: args
          }});
          if (toolRes && toolRes.isError) {{
            showCompactToast('Clean failed', 'err');
            return;
          }}
          let sc = toolRes && toolRes.structuredContent;
          if (!sc && toolRes && toolRes.content && toolRes.content[0] && typeof toolRes.content[0].text === 'string') {{
            try {{ sc = JSON.parse(toolRes.content[0].text); }} catch (_) {{}}
          }}
          const count = sc && typeof sc.compacted_projects === 'number' ? sc.compacted_projects : 0;
          const saved = sc && typeof sc.bytes_saved === 'number' ? sc.bytes_saved : 0;
          if (count > 0) {{
            showCompactToast('Cleaned ' + count + ' \\u00b7 -' + formatBytes(saved), 'ok');
          }} else {{
            showCompactToast('Already tidy', '');
          }}
        }} catch (_) {{
          showCompactToast('Clean failed', 'err');
        }} finally {{
          compactInFlight = false;
          compactBtn.disabled = false;
        }}
      }});

      voiceBtns.forEach(function (btn) {{
        btn.addEventListener('click', function () {{ setVoice(btn.dataset.voice, true); }});
      }});
      tabBtns.forEach(function (btn) {{
        btn.addEventListener('click', function () {{ setTabChoice(btn.dataset.tab, true); }});
      }});
      openDocBtn.addEventListener('click', function () {{
        if (!currentGdocUrl) return;
        function flashOpenDoc(label) {{
          if (openDocResetTimer) clearTimeout(openDocResetTimer);
          openDocBtn.textContent = label;
          openDocResetTimer = setTimeout(function () {{
            openDocResetTimer = null;
            openDocBtn.textContent = DEFAULT_OPEN_DOC_LABEL;
          }}, 2000);
        }}
        if (hostCapabilities && hostCapabilities.openLinks) {{
          sendRpcRequest('ui/open-link', {{ url: currentGdocUrl }}).then(function (res) {{
            if (res && res.isError) throw new Error('Host declined to open link.');
          }}).catch(function () {{
            if (navigator.clipboard && navigator.clipboard.writeText) {{
              navigator.clipboard.writeText(currentGdocUrl).then(function () {{ flashOpenDoc('Link copied \\u2713'); }}).catch(function () {{}});
            }}
          }});
        }} else if (navigator.clipboard && navigator.clipboard.writeText) {{
          navigator.clipboard.writeText(currentGdocUrl).then(function () {{ flashOpenDoc('Link copied \\u2713'); }}).catch(function () {{}});
        }}
      }});
      if (reducedMotionQuery && typeof reducedMotionQuery.addEventListener === 'function') {{
        reducedMotionQuery.addEventListener('change', function (ev) {{
          prefersReducedMotion = Boolean(ev.matches);
          syncCanvasAnim();
        }});
      }}
      browseBtn.addEventListener('click', function () {{ filePicker.click(); }});
      filePicker.addEventListener('change', function () {{
        if (filePicker.files && filePicker.files[0]) attachFile(filePicker.files[0]);
      }});
      clearFileBtn.addEventListener('click', function () {{ clearFile(false); }});
      docInput.addEventListener('input', function () {{
        clearError();
        scheduleContextSync();
      }});
      docInput.addEventListener('change', syncModelContext);
      docInput.addEventListener('blur', syncModelContext);
      docInput.addEventListener('keydown', function (e) {{
        if (e.key === 'Enter') {{
          e.preventDefault();
          syncModelContext();
        }}
      }});

      ['dragenter', 'dragover'].forEach(function (evtName) {{
        dropZone.addEventListener(evtName, function (e) {{
          e.preventDefault();
          e.stopPropagation();
          dropZone.classList.add('drag-over');
        }});
      }});
      ['dragleave', 'drop'].forEach(function (evtName) {{
        dropZone.addEventListener(evtName, function (e) {{
          e.preventDefault();
          e.stopPropagation();
          dropZone.classList.remove('drag-over');
        }});
      }});
      dropZone.addEventListener('drop', function (e) {{
        const dt = e.dataTransfer;
        if (dt && dt.files && dt.files.length > 0) {{
          attachFile(dt.files[0]);
        }} else if (dt) {{
          const droppedText = dt.getData('text/uri-list') || dt.getData('text/plain');
          if (droppedText && droppedText.trim()) {{
            clearFile(true);
            docInput.value = droppedText.trim();
            clearError();
            syncModelContext();
          }}
        }}
      }});

      function startAutoResize() {{
        autoResizeStarted = true;
        lastReportedHeight = 0;
        lastReportedWidth = 0;
        reportSize();
        if (typeof ResizeObserver === 'function') {{
          new ResizeObserver(reportSize).observe(appRoot);
        }}
      }}

      // Complete SEP-1865 handshake after handlers are registered (start ResizeObserver only after initialized)
      sendRpcRequest('ui/initialize', {{
        protocolVersion: '2026-01-26',
        appInfo: {{ name: 'Glowworm Newsroom', version: '2.0.0' }},
        appCapabilities: {{}}
      }}).then(function (initResult) {{
        if (initResult && typeof initResult === 'object') {{
          hostCapabilities = initResult.hostCapabilities || {{}};
          applyHostContext(initResult.hostContext);
        }}
        initComplete = true;
        sendNotification('ui/notifications/initialized', {{}});
        startAutoResize();
        if (pendingFileToStage && attachedFile && !stagedFilePath) {{
          stageAttachedFile(fileStageSeq);
        }} else if (pendingContextSync) {{
          syncModelContext();
        }}
      }}).catch(function () {{
        initComplete = true;
        startAutoResize();
      }});
    }})();
  </script>
</body>
</html>
"""
