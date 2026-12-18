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
    flex: 1 1 0;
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
    display: inline-flex;
    align-items: center;
    gap: 4px;
    flex: 0 1 auto;
    min-width: 0;
    max-width: 190px;
    font-family: inherit;
    font-size: 11px;
    font-weight: 500;
    color: var(--fdg-muted);
    background: var(--fdg-surface);
    border: 1px solid var(--fdg-border);
    border-radius: 999px;
    padding: 2px 9px;
    line-height: 1.35;
    cursor: default;
    transition: border-color 0.12s ease, color 0.12s ease, background 0.12s ease;
  }
  .topic-pill.is-interactive {
    cursor: pointer;
    color: var(--fdg-text);
  }
  .topic-pill.is-interactive:hover,
  .topic-pill[aria-expanded="true"] {
    border-color: var(--fdg-blue);
    color: var(--fdg-text);
    background: var(--fdg-surface-alt);
  }
  .topic-pill:disabled {
    cursor: default;
    opacity: 1;
  }
  .topic-pill-text {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    min-width: 0;
  }
  .topic-pill-caret {
    flex-shrink: 0;
    font-size: 10px;
    line-height: 1;
    color: var(--fdg-muted);
    transition: transform 0.12s ease, color 0.12s ease;
  }
  .topic-pill[aria-expanded="true"] .topic-pill-caret {
    transform: rotate(180deg);
    color: var(--fdg-blue);
  }
  @media (max-width: 420px) {
    .topic-pill { max-width: 124px; }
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
    gap: 6px;
    flex-wrap: wrap;
    min-width: 0;
  }
  .gen-tabs {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    flex-wrap: wrap;
    min-width: 0;
    max-width: 100%;
  }
  .gen-btn {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    border: 1px solid var(--fdg-border);
    background: var(--fdg-surface);
    color: var(--fdg-text);
    font-family: inherit;
    font-size: 11px;
    font-weight: 600;
    padding: 3px 8px;
    border-radius: 6px;
    cursor: pointer;
    white-space: nowrap;
    line-height: 1.25;
  }
  .gen-btn:hover { border-color: var(--fdg-muted); }
  .gen-btn.compact {
    padding: 3px 6px;
    font-size: 10.5px;
  }
  .gen-btn.active {
    background: rgba(88, 166, 255, 0.14);
    border-color: var(--fdg-blue);
    color: var(--fdg-blue);
  }
  .gen-btn.off-path {
    border-style: dashed;
    border-color: rgba(139, 148, 158, 0.5);
    color: var(--fdg-muted);
    background: transparent;
  }
  :root[data-theme="light"] .gen-btn.off-path {
    border-color: #8c959f;
    color: #59636e;
  }
  .gen-btn.off-path:hover {
    color: var(--fdg-text);
    border-color: var(--fdg-muted);
  }
  .jump-mark {
    font-size: 9.5px;
    color: var(--fdg-muted);
    font-weight: 500;
  }
  .gen-btn.active .jump-mark {
    color: var(--fdg-blue);
    opacity: 0.92;
  }
  .overflow-btn {
    border: 1px dashed rgba(139, 148, 158, 0.55);
    background: var(--fdg-surface);
    color: var(--fdg-muted);
    font-family: inherit;
    font-size: 10px;
    font-weight: 600;
    padding: 3px 6px;
    border-radius: 6px;
    cursor: pointer;
    white-space: nowrap;
  }
  .overflow-btn:hover {
    color: var(--fdg-text);
    border-color: var(--fdg-blue);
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
    margin-left: auto;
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
  .gen-trail {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
    padding: 3px 8px;
    background: var(--fdg-surface);
    border: 1px solid var(--fdg-border);
    border-radius: 6px;
    font-size: 10.5px;
    color: var(--fdg-muted);
    min-height: 24px;
    overflow: hidden;
    min-width: 0;
  }
  .trail-left {
    display: flex;
    align-items: center;
    gap: 3px;
    min-width: 0;
    overflow: hidden;
    white-space: nowrap;
  }
  .trail-label {
    color: var(--fdg-muted);
    font-weight: 600;
    margin-right: 2px;
  }
  .trail-crumb {
    appearance: none;
    background: transparent;
    border: none;
    color: var(--fdg-text);
    font-family: inherit;
    font-size: 10.5px;
    font-weight: 500;
    padding: 0 3px;
    border-radius: 4px;
    cursor: pointer;
    white-space: nowrap;
  }
  .trail-crumb:hover {
    color: var(--fdg-blue);
    background: rgba(88, 166, 255, 0.14);
  }
  .trail-crumb.current {
    color: var(--fdg-blue);
    font-weight: 700;
    cursor: default;
  }
  .trail-sep {
    color: var(--fdg-muted);
    opacity: 0.7;
  }
  .trail-right {
    display: flex;
    align-items: center;
    gap: 4px;
    flex-shrink: 0;
    white-space: nowrap;
  }
  .trail-next {
    appearance: none;
    background: var(--fdg-surface-alt);
    color: var(--fdg-blue);
    border: 1px solid rgba(88, 166, 255, 0.4);
    border-radius: 4px;
    padding: 0 5px;
    font-family: inherit;
    font-size: 10px;
    font-weight: 600;
    cursor: pointer;
  }
  .trail-next:hover {
    background: rgba(88, 166, 255, 0.18);
    border-color: var(--fdg-blue);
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
    min-width: 0;
  }
  #hintText {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    flex: 1 1 auto;
  }
  .hint-arrow {
    color: var(--fdg-blue);
    font-weight: 700;
    margin-right: 3px;
  }
  .hint-revise {
    color: var(--fdg-amber-text);
    font-weight: 600;
  }
  .hint-blocked {
    color: var(--fdg-err);
    font-weight: 600;
  }
  .notice {
    font-size: 10.5px;
    color: #79c0ff;
    font-weight: 600;
  }
  .notice.err { color: var(--fdg-err); }
  :root[data-theme="light"] .notice { color: #0969da; }
  :root[data-theme="light"] .notice.err { color: var(--fdg-err); }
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
  .proj-popover {
    position: fixed;
    z-index: 35;
    display: flex;
    flex-direction: column;
    background: var(--fdg-surface);
    border: 1px solid var(--fdg-border);
    border-radius: 10px;
    box-shadow: 0 12px 32px rgba(0, 0, 0, 0.52);
    overflow: hidden;
    min-width: 200px;
  }
  :root[data-theme="light"] .proj-popover {
    box-shadow: 0 10px 28px rgba(31, 35, 40, 0.16);
  }
  .proj-pop-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 7px 10px;
    border-bottom: 1px solid var(--fdg-border);
    background: var(--fdg-surface-alt);
    flex-shrink: 0;
  }
  .proj-pop-title {
    font-size: 11px;
    font-weight: 700;
    color: var(--fdg-text);
    letter-spacing: 0.01em;
  }
  .proj-pop-count {
    font-family: var(--fdg-font-mono);
    font-size: 10px;
    color: var(--fdg-muted);
  }
  .proj-pop-list {
    flex: 1 1 auto;
    min-height: 0;
    overflow-y: auto;
    overscroll-behavior: contain;
    padding: 4px;
    display: flex;
    flex-direction: column;
    gap: 2px;
  }
  .proj-row {
    appearance: none;
    width: 100%;
    border: 1px solid transparent;
    background: transparent;
    color: var(--fdg-text);
    font-family: inherit;
    text-align: left;
    padding: 6px 8px;
    border-radius: 7px;
    display: flex;
    align-items: center;
    gap: 8px;
    cursor: pointer;
    min-width: 0;
    transition: background 0.1s ease, border-color 0.1s ease;
  }
  .proj-row:hover,
  .proj-row:focus-visible {
    background: var(--fdg-surface-alt);
    outline: none;
  }
  .proj-row:focus-visible {
    border-color: var(--fdg-blue);
  }
  .proj-row.active {
    background: rgba(88, 166, 255, 0.12);
    border-color: rgba(88, 166, 255, 0.36);
  }
  .proj-row-dot {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    flex-shrink: 0;
    background: transparent;
  }
  .proj-row-dot.is-active {
    background: var(--fdg-blue);
  }
  .proj-row-dot.is-running {
    background: var(--fdg-amber);
    box-shadow: 0 0 6px rgba(210, 153, 34, 0.72);
  }
  .proj-row-main {
    flex: 1 1 auto;
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 1px;
  }
  .proj-row-title {
    font-size: 11.5px;
    font-weight: 600;
    color: var(--fdg-text);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .proj-row.active .proj-row-title {
    font-weight: 700;
  }
  .proj-row-meta {
    font-size: 10px;
    color: var(--fdg-muted);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .proj-row-age {
    font-family: var(--fdg-font-mono);
    font-size: 10px;
    color: var(--fdg-muted);
    flex-shrink: 0;
    white-space: nowrap;
  }
  .proj-pop-foot {
    padding: 5px;
    border-top: 1px solid var(--fdg-border);
    background: var(--fdg-surface);
    flex-shrink: 0;
  }
  .proj-new-btn {
    appearance: none;
    width: 100%;
    border: 1px dashed var(--fdg-border);
    background: transparent;
    color: var(--fdg-text);
    font-family: inherit;
    font-size: 11.5px;
    font-weight: 600;
    padding: 6px 8px;
    border-radius: 7px;
    cursor: pointer;
    text-align: center;
    transition: border-color 0.12s ease, color 0.12s ease, background 0.12s ease;
  }
  .proj-new-btn:hover,
  .proj-new-btn:focus-visible {
    border-color: var(--fdg-blue);
    color: var(--fdg-blue);
    background: rgba(88, 166, 255, 0.08);
    outline: none;
  }
  .proj-new-btn:disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }
</style>
</head>
<body>
<div class="shell" id="appRoot">
  <div class="header">
    <div class="brand">
      <span class="brand-dot" aria-hidden="true"></span>
      <span class="brand-title">Flash Design Grid</span>
      <button class="topic-pill" id="topicPill" type="button" aria-haspopup="listbox" aria-expanded="false" aria-controls="projectPopover" aria-label="Switch project">
        <span class="topic-pill-text" id="topicPillText">Studio Sheet</span>
        <span class="topic-pill-caret" id="topicPillCaret" aria-hidden="true" hidden>&#x25BE;</span>
      </button>
    </div>
    <div class="header-actions">
      <button class="btn" id="refreshBtn" type="button">Refresh</button>
    </div>
  </div>
  <div class="subbar">
    <div class="gen-tabs" id="genTabs" role="tablist" aria-label="Generations"></div>
    <span class="status-pill" id="statusPill">Ready</span>
  </div>
  <div class="gen-trail" id="genTrail" aria-label="Generation path" hidden></div>
  <div class="grid" id="cardGrid"></div>
  <div class="composer-wrap">
    <div class="composer">
      <div class="sel-chips" id="selChips" hidden></div>
      <div class="composer-row">
        <input
          class="prompt-input"
          id="promptInput"
          type="text"
          placeholder="Describe designs, or click cards to keep..."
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

<div class="proj-popover" id="projectPopover" role="dialog" aria-label="Switch project" hidden>
  <div class="proj-pop-head">
    <span class="proj-pop-title">Projects</span>
    <span class="proj-pop-count" id="projectPopCount">0</span>
  </div>
  <div class="proj-pop-list" id="projectPopList" role="listbox" aria-label="Saved projects"></div>
  <div class="proj-pop-foot">
    <button class="proj-new-btn" id="newProjectBtn" type="button">+ New project</button>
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
  const MAX_GEN = 99;
  const CELL_KEY_RE = /^([1-9]\d?)([A-P])$/;
  const BARE_UNIT_AFTER_RE = /^\s*(?:hz|khz|mhz|ghz|bps|kbps|mbps|gbps|px|pt|em|rem|ms|fps|gb|mb|tb|kb|network|fiber|ethernet|wifi|wi-fi|lte|cellular|ram|ssd|nvme|storage|resolution|display|monitor|screen|video|uhd|hdr|oled|model|render|rendering|effect|graphics|scene|animation|depth|glass|icons?|buttons?|badges?|art|illustration|shapes?|objects?|amp|amps|volt|volts|watt|watts|ohm|grams?|oz|ml|mm|cm|km|mi|ft|in|lb|lbs|kg)\b/i;
  const BARE_UNIT_BEFORE_RE = /(?:\d\s*[/xX\u00d7\-+~]|[/\u00d7~])\s*$/;
  const KEEP_RE = /\b(?:keep|keeps|keeping|kept|more\s+like|like\s+(?:it|them|this|these)|versions?\s+of\s+(?:this|these|it|them|@?[1-9]\d?[a-p]\b)|variations?\s+(?:of|on|based\s+on)|combination\s+of|combine\s+(?:these|them|this)|blend\s+(?:these|them)|merge\s+(?:these|them)|preserve|preserving|lock|locking|retain|retaining|regenerate\s+(?:the\s+)?(?:rest|others|remaining)|replace\s+(?:the\s+)?(?:rest|others|remaining)|redo\s+(?:the\s+)?(?:rest|others|remaining)|inspired\s+by|similar\s+to|favorites?|favourites?|keepers?)\b/i;
  const NEXT_GEN_RE = /\b(?:new\s+generation|next\s+gen(?:eration)?|new\s+branch)\b/i;
  const FROM_GEN_VERB_RE = /\b(?:branch(?:ing)?|fork(?:ing)?|start(?:ing)?|go\s+back|back\s+to|return\s+to|continue)\s+(?:from\s+|off\s+|on\s+|to\s+)?gen(?:eration)?\s*#?([1-9]\d?)\b/i;
  const FROM_GEN_LEAD_RE = /^\s*(?:from|off|based\s+on)\s+gen(?:eration)?\s*#?([1-9]\d?)\b/i;
  const ALL_LETTERS = "ABCDEFGHIJKLMNOP";
  const SPLIT_CLAUSE_RE = /\b(?:regenerate|replace|rewrite|restyle|redesign|recreate|revise|remake|refresh|update|redo|change|edit|modify)\b/i;
  const SPLIT_FOR_RE = /\bfor\b/i;

  let nextRpcId = 1;
  const pendingRpc = new Map();
  let hostCapabilities = {};
  let initialized = false;
  let tornDown = false;
  let gridState = null;
  let activeGenNum = 1;
  let lastMaxGenSeen = 0;
  let overflowExpanded = false;
  let selectedKeys = [];
  let userTyped = false;
  let pollInFlight = false;
  let pollPending = false;
  let pollManualPending = false;
  let pollTimer = null;
  let pollFailedOnce = false;
  let stateEpoch = 0;
  let lastStateVersion = 0;
  let currentProjectId = null;
  let switchInFlight = false;
  let projectPopoverOpen = false;
  let lastProjectPopSig = "";
  let lastStateSig = "";
  let lastTabsSig = "";
  let lastTrailSig = "";
  let lastReportedHeight = 0;
  let lightboxKey = null;

  // Map<cellKey, { token: string, html: string, kind: "html"|"svg" }>
  const previewCache = new Map();
  // Ordered slot entries matching cardGridEl children so unchanged kept cards stay in-place (zero iframe reload).
  let slotEntries = [];

  const topicPill = document.getElementById("topicPill");
  const topicPillText = document.getElementById("topicPillText");
  const topicPillCaret = document.getElementById("topicPillCaret");
  const projectPopoverEl = document.getElementById("projectPopover");
  const projectPopCountEl = document.getElementById("projectPopCount");
  const projectPopListEl = document.getElementById("projectPopList");
  const newProjectBtn = document.getElementById("newProjectBtn");
  const genTabsEl = document.getElementById("genTabs");
  const genTrailEl = document.getElementById("genTrail");
  const statusPill = document.getElementById("statusPill");
  const cardGridEl = document.getElementById("cardGrid");
  const selChipsEl = document.getElementById("selChips");
  const promptInput = document.getElementById("promptInput");
  const clearSelBtn = document.getElementById("clearSelBtn");
  const sendBtn = document.getElementById("sendBtn");
  const refreshBtn = document.getElementById("refreshBtn");
  const hintTextEl = document.getElementById("hintText");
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

  function parseCellKey(raw) {
    const clean = String(raw || "").trim().replace(/^@+/, "").toUpperCase();
    const m = CELL_KEY_RE.exec(clean);
    if (!m) return null;
    const gen = Number(m[1]);
    if (!Number.isInteger(gen) || gen < 1 || gen > MAX_GEN) return null;
    return { gen: gen, letter: m[2], key: String(gen) + m[2] };
  }

  function extractFromGen(txt) {
    const clean = String(txt || "").trim();
    if (!clean) return null;
    const m = FROM_GEN_VERB_RE.exec(clean) || FROM_GEN_LEAD_RE.exec(clean);
    if (!m) return null;
    const num = Number(m[1]);
    return (Number.isInteger(num) && num >= 1 && num <= MAX_GEN) ? num : null;
  }

  function deriveGenerationTree(gensIn) {
    const sorted = (Array.isArray(gensIn) ? gensIn : [])
      .filter((g) => g && typeof g === "object")
      .map((g) => Object.assign({}, g, { gen: Number(g.gen || 1) }))
      .sort((a, b) => a.gen - b.gen);
    if (!sorted.length) {
      return { generations: [], byNum: {}, hasBranches: false, maxGen: 1, genCap: MAX_GEN };
    }
    const existingNums = sorted.map((g) => g.gen);
    const existingSet = new Set(existingNums);
    const byNum = {};
    let hasBranches = false;
    let prevNum = null;

    sorted.forEach((g) => {
      const rawPg = g.parent_gen;
      let normPg = null;
      if (rawPg !== null && rawPg !== undefined && String(rawPg).trim() !== "") {
        const pgInt = Number(rawPg);
        if (Number.isInteger(pgInt) && pgInt >= 1 && pgInt < g.gen && existingSet.has(pgInt)) {
          normPg = pgInt;
        }
      }
      if (normPg === null && prevNum !== null) {
        normPg = prevNum;
      }
      const jump = Boolean(normPg !== null && prevNum !== null && normPg !== prevNum);
      if (jump) hasBranches = true;
      g.parent_gen = normPg;
      g.children = [];
      g.jump = jump;
      byNum[g.gen] = g;
      prevNum = g.gen;
    });

    sorted.forEach((g) => {
      if (g.parent_gen !== null && byNum[g.parent_gen]) {
        byNum[g.parent_gen].children.push(g.gen);
      }
    });

    const maxGen = existingNums[existingNums.length - 1];
    sorted.forEach((g) => {
      g.children.sort((a, b) => a - b);
      const chain = [];
      const seen = new Set();
      let cur = g;
      while (cur && !seen.has(cur.gen)) {
        seen.add(cur.gen);
        chain.unshift(cur.gen);
        cur = (cur.parent_gen !== null && byNum[cur.parent_gen]) ? byNum[cur.parent_gen] : null;
      }
      g.path = chain;
      g.depth = Math.max(0, chain.length - 1);
      g.is_newest = g.gen === maxGen;
      g.is_childless = g.children.length === 0;
    });

    return { generations: sorted, byNum: byNum, hasBranches: hasBranches, maxGen: maxGen, genCap: MAX_GEN };
  }

  function getOnPathSet(tree, activeNum) {
    const set = new Set();
    const cur = tree && tree.byNum ? tree.byNum[activeNum] : null;
    if (!cur) return set;
    (cur.path || []).forEach((n) => set.add(n));
    const queue = (cur.children || []).slice();
    while (queue.length) {
      const c = queue.shift();
      if (set.has(c)) continue;
      set.add(c);
      const childObj = tree.byNum[c];
      if (childObj && Array.isArray(childObj.children)) {
        childObj.children.forEach((gc) => queue.push(gc));
      }
    }
    return set;
  }

  function collectExistingCellKeys(stateObj) {
    const keys = new Set();
    const gens = (stateObj && Array.isArray(stateObj.generations)) ? stateObj.generations : [];
    gens.forEach((g) => {
      if (!g || typeof g !== "object") return;
      const gNum = Number(g.gen || 1);
      const slots = Array.isArray(g.slots) ? g.slots : [];
      const cells = Array.isArray(g.cells) ? g.cells : [];
      slots.forEach((sk) => {
        const p = parseCellKey(sk);
        if (p) keys.add(p.key);
      });
      cells.forEach((c) => {
        const p = parseCellKey(c && c.key);
        if (p) keys.add(p.key);
      });
      if (!slots.length && !cells.length) {
        const cnt = Math.max(0, Math.min(16, Number(g.count || 0)));
        for (let i = 0; i < cnt; i++) {
          keys.add(String(gNum) + ALL_LETTERS[i]);
        }
      }
    });
    return keys;
  }

  function extractKeysFromText(txt, stateObj, activeGenOpt, slotCountOpt) {
    const out = [];
    const raw = String(txt || "");
    const st = stateObj !== undefined ? stateObj : gridState;
    const hasStateGens = Boolean(st && Array.isArray(st.generations) && st.generations.length);
    const existingKeys = hasStateGens ? collectExistingCellKeys(st) : new Set();
    const curGen = Math.max(1, Math.min(MAX_GEN, Number(activeGenOpt || activeGenNum || 1)));
    const slotCount = Math.max(1, Math.min(16, Number(slotCountOpt || 16)));
    const re = /(?:^|[\s,([{\-"'])(@?)([1-9]\d?[A-P]|V(?:1[0-6]|[1-9]))\b/gi;
    let m;
    while ((m = re.exec(raw)) !== null) {
      const hasAt = Boolean(m[1]);
      const tok = String(m[2] || "").toUpperCase();
      let resolved = "";
      const parsed = parseCellKey(tok);
      if (parsed) {
        if (hasAt) {
          resolved = parsed.key;
        } else {
          const exists = hasStateGens
            ? existingKeys.has(parsed.key)
            : (parsed.gen <= curGen && ALL_LETTERS.indexOf(parsed.letter) < slotCount);
          if (exists) {
            const tokStart = m.index + m[0].length - m[2].length;
            const tokEnd = m.index + m[0].length;
            const beforeCtx = raw.slice(0, tokStart);
            const afterCtx = raw.slice(tokEnd);
            if (!BARE_UNIT_AFTER_RE.test(afterCtx) && !BARE_UNIT_BEFORE_RE.test(beforeCtx)) {
              resolved = parsed.key;
            }
          }
        }
      } else if (tok.startsWith("V") && hasAt && /^\d+$/.test(tok.slice(1))) {
        const vIdx = Number(tok.slice(1));
        if (vIdx >= 1 && vIdx <= slotCount) {
          resolved = String(curGen) + ALL_LETTERS[vIdx - 1];
        }
      }
      if (resolved && !out.includes(resolved)) out.push(resolved);
    }
    return out;
  }

  function findTargetSplitMatch(txt) {
    return SPLIT_CLAUSE_RE.exec(txt) || SPLIT_FOR_RE.exec(txt);
  }

  function extractKeepKeysForSelection(txt) {
    const raw = String(txt || "");
    const all = extractKeysFromText(raw, gridState);
    if (!all.length || !KEEP_RE.test(raw)) return all;
    const split = findTargetSplitMatch(raw);
    if (split) {
      const before = extractKeysFromText(raw.slice(0, split.index), gridState);
      if (before.length) return before;
    }
    return all;
  }

  function currentTree() {
    return deriveGenerationTree((gridState && gridState.generations) || []);
  }

  function currentGen() {
    const tree = currentTree();
    const gens = tree.generations;
    if (!gens.length) return null;
    if (tree.byNum[activeGenNum]) return tree.byNum[activeGenNum];
    const newest = gens[gens.length - 1];
    activeGenNum = newest.gen;
    return newest;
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

  function renderGenTabs(tree, cur) {
    const gens = tree.generations || [];
    const curNum = cur ? cur.gen : activeGenNum;
    const onPath = getOnPathSet(tree, curNum);
    const compactMode = tree.hasBranches || gens.length > 3;
    const useOverflow = gens.length > 8;
    const sig = [
      curNum,
      tree.hasBranches ? "1" : "0",
      overflowExpanded ? "1" : "0",
      gens.map((g) => {
        const keptCnt = Number(g.kept_count || (Array.isArray(g.kept_keys) ? g.kept_keys.length : 0) || 0);
        return g.gen + ":" + (g.parent_gen || 0) + ":" + (g.jump ? 1 : 0) + ":" + (g.ready_count || 0) + "/" + g.count + ":" + keptCnt + ":" + (onPath.has(g.gen) ? 1 : 0);
      }).join("|")
    ].join("#");
    if (sig === lastTabsSig) return;
    lastTabsSig = sig;
    genTabsEl.textContent = "";

    let hiddenOffPath = 0;
    gens.forEach((g) => {
      const isActive = g.gen === curNum;
      const isOff = tree.hasBranches && !onPath.has(g.gen);
      if (useOverflow && isOff && !overflowExpanded) {
        hiddenOffPath++;
        return;
      }
      const b = document.createElement("button");
      b.type = "button";
      b.setAttribute("role", "tab");
      b.setAttribute("aria-selected", isActive ? "true" : "false");
      b.dataset.genNum = String(g.gen);
      b.dataset.onPath = isOff ? "false" : "true";
      b.className = "gen-btn"
        + (compactMode && !isActive ? " compact" : "")
        + (isActive ? " active" : "")
        + (isOff ? " off-path" : "");

      const readyCnt = Number(g.ready_count || 0);
      const totalCnt = Number(g.count || (Array.isArray(g.cells) ? g.cells.length : 0) || 0);
      const keptCnt = Number(g.kept_count || (Array.isArray(g.kept_keys) ? g.kept_keys.length : 0) || 0);
      const ariaParts = ["Gen " + g.gen];
      if (g.jump && g.parent_gen !== null) ariaParts.push("started from Gen " + g.parent_gen);
      if (keptCnt > 0) ariaParts.push(keptCnt + " kept");
      ariaParts.push(readyCnt + " of " + totalCnt + " ready");
      b.setAttribute("aria-label", ariaParts.join(", "));

      if (!compactMode) {
        const lbl = document.createElement("span");
        lbl.textContent = "Gen " + g.gen + " (" + readyCnt + "/" + totalCnt + ")";
        b.appendChild(lbl);
        if (keptCnt > 0) {
          const tag = document.createElement("span");
          tag.className = "gen-kept-tag";
          tag.textContent = keptCnt + " kept";
          b.appendChild(tag);
        }
      } else if (isActive) {
        b.appendChild(document.createTextNode("Gen " + g.gen));
        if (g.jump && g.parent_gen !== null) {
          const jm = document.createElement("span");
          jm.className = "jump-mark";
          jm.textContent = "\u21b3" + g.parent_gen;
          b.appendChild(jm);
        }
        b.appendChild(document.createTextNode(" (" + readyCnt + "/" + totalCnt + ")"));
        if (!tree.hasBranches && keptCnt > 0) {
          const tag = document.createElement("span");
          tag.className = "gen-kept-tag";
          tag.textContent = keptCnt + " kept";
          b.appendChild(tag);
        }
      } else {
        b.appendChild(document.createTextNode(String(g.gen)));
        if (g.jump && g.parent_gen !== null) {
          const jm2 = document.createElement("span");
          jm2.className = "jump-mark";
          jm2.textContent = "\u21b3" + g.parent_gen;
          b.appendChild(jm2);
        }
      }

      b.addEventListener("click", () => {
        switchToGen(g.gen);
      });
      genTabsEl.appendChild(b);
    });

    if (useOverflow && (hiddenOffPath > 0 || overflowExpanded)) {
      const ovBtn = document.createElement("button");
      ovBtn.type = "button";
      ovBtn.className = "overflow-btn";
      ovBtn.id = "overflowToggle";
      ovBtn.textContent = overflowExpanded ? "Hide off-path" : ("+" + hiddenOffPath);
      ovBtn.addEventListener("click", () => {
        overflowExpanded = !overflowExpanded;
        render();
      });
      genTabsEl.appendChild(ovBtn);
    }
  }

  function switchToGen(genNum) {
    const targetNum = Number(genNum || 1);
    if (activeGenNum === targetNum) return;
    activeGenNum = targetNum;
    render();
    const target = currentGen();
    if (target && Array.isArray(target.cells) && target.cells.some((c) => c.status === "ready" && !previewCache.has(c.key))) {
      requestImmediatePoll();
    }
  }

  function renderGenTrail(tree, cur) {
    if (!genTrailEl) return;
    if (!tree.hasBranches || !cur) {
      genTrailEl.hidden = true;
      lastTrailSig = "";
      return;
    }
    const path = Array.isArray(cur.path) ? cur.path : [cur.gen];
    const children = Array.isArray(cur.children) ? cur.children : [];
    const sig = cur.gen + "|" + path.join(",") + "|" + children.join(",");
    genTrailEl.hidden = false;
    if (sig === lastTrailSig) return;
    lastTrailSig = sig;
    genTrailEl.textContent = "";

    const left = document.createElement("div");
    left.className = "trail-left";
    const lbl = document.createElement("span");
    lbl.className = "trail-label";
    lbl.textContent = "Path";
    left.appendChild(lbl);

    const displayPath = path.length > 5
      ? [path[0], "...", path[path.length - 3], path[path.length - 2], path[path.length - 1]]
      : path.slice();

    displayPath.forEach((item, idx) => {
      if (idx > 0) {
        const sep = document.createElement("span");
        sep.className = "trail-sep";
        sep.textContent = "\u203a";
        left.appendChild(sep);
      }
      if (item === "...") {
        const ell = document.createElement("span");
        ell.textContent = "\u2026";
        left.appendChild(ell);
      } else {
        const cb = document.createElement("button");
        cb.type = "button";
        const isCur = item === cur.gen;
        cb.className = "trail-crumb" + (isCur ? " current" : "");
        cb.dataset.trailGen = String(item);
        cb.textContent = isCur ? ("Gen " + item) : String(item);
        if (isCur) {
          cb.setAttribute("aria-current", "page");
        } else {
          cb.addEventListener("click", () => switchToGen(item));
        }
        left.appendChild(cb);
      }
    });
    genTrailEl.appendChild(left);

    if (children.length > 0) {
      const right = document.createElement("div");
      right.className = "trail-right";
      const nxtLbl = document.createElement("span");
      nxtLbl.textContent = "next \u2192";
      right.appendChild(nxtLbl);
      children.forEach((childNum, cIdx) => {
        if (cIdx > 0) {
          const dot = document.createElement("span");
          dot.textContent = "\u00b7";
          right.appendChild(dot);
        }
        const nb = document.createElement("button");
        nb.type = "button";
        nb.className = "trail-next";
        nb.dataset.trailGen = String(childNum);
        nb.textContent = String(childNum);
        nb.addEventListener("click", () => switchToGen(childNum));
        right.appendChild(nb);
      });
      genTrailEl.appendChild(right);
    }
  }

  function getSharedGensForCard(gens, key) {
    const out = [];
    const norm = String(key || "").toUpperCase();
    (gens || []).forEach((g) => {
      const slots = Array.isArray(g.slots) && g.slots.length
        ? g.slots
        : ((Array.isArray(g.cells) ? g.cells : []).map((c) => c.key));
      if (slots.some((s) => String(s || "").toUpperCase() === norm)) {
        out.push(Number(g.gen || 1));
      }
    });
    return out;
  }

  function renderHintPreview(tree, cur) {
    if (!hintTextEl) return;
    const raw = String(promptInput.value || "").trim();
    const totalReady = Number((gridState && gridState.existing_ready_count) || 0);
    const curReady = cur ? Number(cur.ready_count || 0) : 0;
    const workerPhase = String((gridState && gridState.worker_run && gridState.worker_run.phase) || "idle").toLowerCase();
    const isIdlePhase = !isWorkerActive() && (!workerPhase || workerPhase === "idle");
    if (!gridState || !cur || totalReady === 0 || (curReady === 0 && isIdlePhase)) {
      hintTextEl.dataset.intent = "generate";
      hintTextEl.dataset.targetGen = String((cur && cur.gen) || 1);
      hintTextEl.dataset.parentGen = "";
      promptInput.placeholder = "Describe designs, or click cards to keep...";
      hintTextEl.textContent = (gridState && cur && isIdlePhase)
        ? "Describe a design above to start"
        : "Click cards to tag them for your next prompt";
      sendBtn.disabled = false;
      return;
    }

    const plan = resolveReplyPlanPure(
      { message: raw, gen: cur.gen, tags: selectedKeys.slice(), count: cur.count || 4 },
      gridState,
      cur.count || 4
    );
    const maxGen = tree.maxGen;
    const isOlderOrParent = cur.gen < maxGen || (Array.isArray(cur.children) && cur.children.length > 0);
    promptInput.placeholder = isOlderOrParent
      ? ("Describe a new direction from Gen " + cur.gen + "...")
      : "Describe designs, or click cards to keep...";

    let intent = "inplace";
    let arrow = false;
    let cls = "";
    let copy = "Click cards to keep them, or send text edits.";
    const tGen = plan.target_gen !== null && plan.target_gen !== undefined ? String(plan.target_gen) : "";
    const pGen = plan.parent_gen !== null && plan.parent_gen !== undefined ? String(plan.parent_gen) : "";

    if (plan.mode === "blocked") {
      intent = "blocked";
      cls = "hint-blocked";
      copy = plan.notice || ("Generation limit (" + MAX_GEN + ") reached. Reset the grid to continue.");
    } else if (plan.mode === "revise") {
      const strippedTags = raw.replace(/@?[1-9]\d?[A-Pa-p]\b/g, "").replace(/[,;:\s]+/g, "");
      if (!strippedTags) {
        intent = "selected";
        cls = "";
        copy = "Selected " + plan.targets.join(", ") + " - add an edit or keep/variation prompt.";
      } else {
        intent = "revise";
        cls = "hint-revise";
        const k0 = plan.targets[0] || "";
        const shared = k0 ? getSharedGensForCard(tree.generations, k0).filter((n) => n !== cur.gen) : [];
        const suffix = shared.length ? (" (also shown in Gen " + shared.join(", ") + ")") : "";
        copy = "Revising " + plan.targets.join(", ") + " in place" + suffix;
      }
    } else if (plan.mode === "keep_and_regenerate") {
      const fromMatched = extractFromGen(raw) !== null;
      const isBranch = fromMatched || (plan.parent_gen !== null && plan.parent_gen < maxGen) || isOlderOrParent;
      const noticePrefix = plan.notice ? (plan.notice + " ") : "";
      if (isBranch) {
        intent = "branch";
        arrow = true;
        copy = noticePrefix + "Will branch as Gen " + plan.target_gen + " from Gen " + plan.parent_gen
          + (plan.keep.length ? (" keeping " + plan.keep.join(", ")) : "") + ".";
      } else {
        intent = "keep";
        copy = noticePrefix + "Will create Gen " + plan.target_gen + " keeping " + plan.keep.join(", ") + ".";
      }
    } else if (plan.mode === "branch_all") {
      intent = "branch";
      arrow = true;
      const fromMatched = extractFromGen(raw) !== null;
      if (plan.notice) {
        copy = plan.notice + " Will branch as Gen " + plan.target_gen + " from Gen " + plan.parent_gen + ".";
      } else if (fromMatched) {
        copy = "Will branch as Gen " + plan.target_gen + " from Gen " + plan.parent_gen + ".";
      } else if (maxGen > cur.gen) {
        const rangeTxt = (cur.gen + 1 === maxGen)
          ? ("Gen " + maxGen + " stays untouched.")
          : ("Gens " + (cur.gen + 1) + " to " + maxGen + " stay untouched.");
        copy = "Will branch as Gen " + plan.target_gen + " from Gen " + plan.parent_gen + ". " + rangeTxt;
      } else {
        copy = "Will branch as Gen " + plan.target_gen + " from Gen " + plan.parent_gen + ".";
      }
    } else {
      intent = "inplace";
      copy = plan.notice || "Click cards to keep them, or send text edits.";
    }

    hintTextEl.dataset.intent = intent;
    hintTextEl.dataset.targetGen = tGen;
    hintTextEl.dataset.parentGen = pGen;
    hintTextEl.textContent = "";
    if (arrow) {
      const arr = document.createElement("span");
      arr.className = "hint-arrow";
      arr.textContent = "\u21b3";
      hintTextEl.appendChild(arr);
    }
    const span = document.createElement("span");
    if (cls) span.className = cls;
    span.textContent = copy;
    hintTextEl.appendChild(span);
    sendBtn.disabled = (plan.mode === "blocked");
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

  function getProjectsList() {
    if (gridState && Array.isArray(gridState.projects) && gridState.projects.length > 0) {
      return gridState.projects;
    }
    if (!gridState) return [];
    const tree = currentTree();
    const cur = tree.generations.length ? tree.generations[tree.generations.length - 1] : null;
    const readyCount = cur ? Number(cur.ready_count || 0) : Number(gridState.existing_ready_count || 0);
    const slotCount = cur ? Number(cur.count || (cur.cells && cur.cells.length) || 4) : 4;
    return [{
      id: gridState.project_id || currentProjectId || "default",
      topic: gridState.topic || "Studio Sheet",
      gen_count: Math.max(1, tree.generations.length),
      ready_count: readyCount,
      slot_count: slotCount,
      artifact_type: gridState.artifact_type || "html",
      status: isWorkerActive() ? "running" : (readyCount > 0 ? "ready" : "idle"),
      active: true,
      created_at: 0,
      updated_at: 0
    }];
  }

  function getActiveProjectEntry(projects) {
    const list = Array.isArray(projects) ? projects : getProjectsList();
    const activeId = (gridState && gridState.project_id) || currentProjectId || "";
    let entry = list.find((p) => p && (p.active || (activeId && p.id === activeId)));
    if (!entry && list.length === 1) entry = list[0];
    return entry || null;
  }

  function isProjectEmptyIdle(entry) {
    if (!entry) return true;
    const genCount = Number(entry.gen_count || 1);
    const readyCount = Number(entry.ready_count || 0);
    const st = String(entry.status || "idle").toLowerCase();
    return genCount <= 1 && readyCount === 0 && st !== "running";
  }

  function isSwitcherInteractive(projects) {
    if (!hasServerTools()) return false;
    const list = Array.isArray(projects) ? projects : getProjectsList();
    if (list.length >= 2) return true;
    if (list.length === 0) return false;
    const active = getActiveProjectEntry(list);
    if (!active) return false;
    if (isWorkerActive()) return true;
    if (gridState && Number(gridState.existing_ready_count || 0) > 0) return true;
    return !isProjectEmptyIdle(active);
  }

  function formatProjectMeta(proj) {
    const genCount = Math.max(1, Number((proj && proj.gen_count) || 1));
    const readyCount = Math.max(0, Number((proj && proj.ready_count) || 0));
    const slotCount = Math.max(1, Number((proj && proj.slot_count) || 4));
    const st = String((proj && proj.status) || "idle").toLowerCase();
    const isSvg = String((proj && proj.artifact_type) || "").toLowerCase() === "svg";
    const svgSuffix = isSvg ? " SVG" : "";
    if (st === "running") {
      return "Generating " + readyCount + "/" + slotCount + "...";
    }
    if (genCount <= 1 && readyCount === 0) {
      return "Empty \u00b7 ready to start";
    }
    if (genCount <= 1) {
      return "1 gen \u00b7 " + readyCount + "/" + slotCount + svgSuffix;
    }
    if (readyCount >= slotCount) {
      return genCount + " gens \u00b7 " + slotCount + " cards" + svgSuffix;
    }
    return genCount + " gens \u00b7 " + readyCount + "/" + slotCount + svgSuffix;
  }

  function formatRelativeAge(updatedAtMs, serverNowMs) {
    const upd = Number(updatedAtMs || 0);
    if (!upd || upd <= 0) return "";
    const now = Number(serverNowMs || 0) || Date.now();
    const diffSec = Math.max(0, Math.floor((now - upd) / 1000));
    if (diffSec < 60) return "now";
    const mins = Math.floor(diffSec / 60);
    if (mins < 60) return mins + "m";
    const hrs = Math.floor(mins / 60);
    if (hrs < 24) return hrs + "h";
    const days = Math.floor(hrs / 24);
    if (days < 365) return days + "d";
    return Math.floor(days / 365) + "y";
  }

  function positionProjectPopover() {
    if (!projectPopoverEl || !projectPopoverOpen || !topicPill) return;
    const pad = 8;
    const vv = window.visualViewport;
    const vw = (vv ? vv.width : window.innerWidth) || 360;
    const vh = (vv ? vv.height : window.innerHeight) || 640;
    const rect = topicPill.getBoundingClientRect();
    const rectBottom = rect.bottom !== undefined ? rect.bottom : ((rect.top || 0) + (rect.height || 0));
    const popW = Math.max(200, Math.min(308, vw - pad * 2));
    const left = Math.max(pad, Math.min(rect.left || 0, vw - popW - pad));
    const top = Math.max(pad, Math.round(rectBottom + 6));
    const maxH = Math.min(340, Math.max(140, Math.floor(vh - top - pad)));
    projectPopoverEl.style.width = popW + "px";
    projectPopoverEl.style.left = Math.round(left) + "px";
    projectPopoverEl.style.top = top + "px";
    projectPopoverEl.style.maxHeight = maxH + "px";
  }

  function closeProjectPopover(restoreFocus) {
    if (!projectPopoverOpen) return;
    projectPopoverOpen = false;
    if (projectPopoverEl) projectPopoverEl.hidden = true;
    if (topicPill) topicPill.setAttribute("aria-expanded", "false");
    if (restoreFocus && topicPill && typeof topicPill.focus === "function") {
      topicPill.focus();
    }
  }

  function renderProjectPopover(forceRebuild) {
    if (!projectPopListEl || !projectPopCountEl) return;
    const projects = getProjectsList();
    const activePid = (gridState && gridState.project_id) || currentProjectId || "";
    const serverNow = (gridState && gridState.server_now_ms) || Date.now();
    const popSig = [
      activePid,
      switchInFlight ? "1" : "0",
      Math.floor(serverNow / 60000),
      projects.map((p) => (
        (p.id || "") + ":" + (p.topic || "") + ":" + (p.status || "") + ":" +
        (p.ready_count || 0) + "/" + (p.slot_count || 0) + ":" +
        (p.gen_count || 1) + ":" + (p.artifact_type || "") + ":" +
        (p.active ? 1 : 0) + ":" + (p.updated_at || 0)
      )).join("|")
    ].join("#");

    if (!forceRebuild && popSig === lastProjectPopSig && projectPopListEl.children.length > 0) {
      return;
    }
    lastProjectPopSig = popSig;

    const prevFocused = document.activeElement;
    const prevFocusedPid = (prevFocused && prevFocused.dataset && prevFocused.dataset.projectId) || "";
    const prevFocusedNew = Boolean(prevFocused && newProjectBtn && prevFocused === newProjectBtn);

    projectPopCountEl.textContent = String(projects.length);
    projectPopListEl.textContent = "";

    projects.forEach((proj) => {
      if (!proj || typeof proj !== "object") return;
      const pid = String(proj.id || "");
      const topicStr = String(proj.topic || "Untitled Project");
      const isRunning = String(proj.status || "").toLowerCase() === "running";
      const isActive = Boolean(proj.active || (activePid && pid === activePid));

      const row = document.createElement("button");
      row.type = "button";
      row.className = "proj-row" + (isActive ? " active" : "");
      row.setAttribute("role", "option");
      row.setAttribute("aria-selected", isActive ? "true" : "false");
      row.dataset.projectId = pid;
      if (switchInFlight) row.disabled = true;

      const dot = document.createElement("span");
      dot.className = "proj-row-dot" + (isRunning ? " is-running" : (isActive ? " is-active" : ""));
      dot.setAttribute("aria-hidden", "true");

      const main = document.createElement("span");
      main.className = "proj-row-main";

      const titleEl = document.createElement("span");
      titleEl.className = "proj-row-title";
      titleEl.textContent = topicStr;
      titleEl.title = topicStr;

      const metaEl = document.createElement("span");
      metaEl.className = "proj-row-meta";
      metaEl.textContent = formatProjectMeta(proj);

      main.appendChild(titleEl);
      main.appendChild(metaEl);

      const ageEl = document.createElement("span");
      ageEl.className = "proj-row-age";
      ageEl.textContent = formatRelativeAge(proj.updated_at, serverNow);

      row.appendChild(dot);
      row.appendChild(main);
      if (ageEl.textContent) row.appendChild(ageEl);

      row.addEventListener("click", () => {
        handleSelectProject(pid);
      });
      projectPopListEl.appendChild(row);
    });

    if (newProjectBtn) {
      newProjectBtn.disabled = switchInFlight;
    }

    if (projectPopoverOpen) {
      if (prevFocusedNew && newProjectBtn && typeof newProjectBtn.focus === "function") {
        newProjectBtn.focus();
      } else if (prevFocusedPid) {
        for (let i = 0; i < projectPopListEl.children.length; i++) {
          const ch = projectPopListEl.children[i];
          if (ch && ch.dataset && ch.dataset.projectId === prevFocusedPid) {
            if (typeof ch.focus === "function") ch.focus();
            break;
          }
        }
      }
    }
  }

  function openProjectPopover() {
    if (!projectPopoverEl || !topicPill) return;
    if (!isSwitcherInteractive()) return;
    if (lightboxKey) closeLightbox();
    projectPopoverOpen = true;
    renderProjectPopover(true);
    projectPopoverEl.hidden = false;
    topicPill.setAttribute("aria-expanded", "true");
    positionProjectPopover();
    const activeRow =
      (projectPopListEl && projectPopListEl.querySelector(".proj-row.active")) ||
      (projectPopListEl && projectPopListEl.querySelector(".proj-row")) ||
      newProjectBtn;
    if (activeRow && typeof activeRow.focus === "function") {
      activeRow.focus();
    }
  }

  function getPopoverFocusable() {
    const out = [];
    if (projectPopListEl) {
      const rows = projectPopListEl.querySelectorAll(".proj-row");
      for (let i = 0; i < rows.length; i++) {
        if (!rows[i].disabled) out.push(rows[i]);
      }
    }
    if (newProjectBtn && !newProjectBtn.hidden && !newProjectBtn.disabled) {
      out.push(newProjectBtn);
    }
    return out;
  }

  function syncTopicPill() {
    const topicStr = (gridState && gridState.topic) || "Studio Sheet";
    if (topicPillText) {
      topicPillText.textContent = topicStr;
    }
    const projects = getProjectsList();
    const interactive = isSwitcherInteractive(projects);
    if (topicPillCaret) {
      topicPillCaret.hidden = !interactive;
    }
    if (topicPill) {
      topicPill.disabled = !interactive;
      topicPill.title = topicStr;
      topicPill.classList.toggle("is-interactive", interactive);
    }
    if (!interactive && projectPopoverOpen) {
      closeProjectPopover(false);
    } else if (projectPopoverOpen) {
      renderProjectPopover(false);
      positionProjectPopover();
    }
  }

  function bumpStateVersion(ver) {
    if (typeof ver === "number" && ver > lastStateVersion) {
      lastStateVersion = ver;
    }
  }

  function resetClientForProjectSwitch(nextProjectId, nextState) {
    const rawDraft = String((promptInput && promptInput.value) || "");
    const hadTaggedKeys = extractKeysFromText(rawDraft, gridState).length > 0;
    previewCache.clear();
    slotEntries = [];
    if (cardGridEl) cardGridEl.textContent = "";
    selectedKeys = [];
    syncModelContext();
    closeLightbox();
    closeProjectPopover(false);
    overflowExpanded = false;
    lastTabsSig = "";
    lastTrailSig = "";
    lastStateSig = "";
    lastProjectPopSig = "";
    lastMaxGenSeen = 0;
    setNotice("", false);
    if (!userTyped || hadTaggedKeys) {
      if (promptInput) promptInput.value = "";
      userTyped = false;
    }
    stateEpoch++;
    currentProjectId = nextProjectId || null;
    const nextTree = deriveGenerationTree((nextState && nextState.generations) || []);
    activeGenNum = nextTree.maxGen || 1;
    lastMaxGenSeen = nextTree.maxGen || 0;
  }

  function applyPreviewsMap(sc) {
    let applied = false;
    const removed = Array.isArray(sc.removed) ? sc.removed : [];
    removed.forEach((rk) => {
      if (previewCache.delete(String(rk).toUpperCase())) applied = true;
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
        applied = true;
      }
    });
    return applied;
  }

  async function runProjectSwitchRpc(rpcArgs, focusComposerAfter) {
    if (switchInFlight || !hasServerTools()) return;
    switchInFlight = true;
    closeProjectPopover(false);
    const switchEpoch = ++stateEpoch;
    const verb = (rpcArgs && (rpcArgs.action === "new" || rpcArgs.action === "create")) ? "create" : "switch";
    setNotice(verb === "create" ? "Creating project..." : "Switching project...", false);
    try {
      const res = await rpcRequest("tools/call", {
        name: "app_switch_project",
        arguments: rpcArgs
      });
      if (res && res.isError) {
        const errMsg = (res.content && res.content[0] && res.content[0].text) || "error";
        setNotice("Could not " + verb + " project: " + errMsg, true);
        return;
      }
      const sc = res && res.structuredContent;
      if (sc && typeof sc === "object") {
        if (switchEpoch === stateEpoch) {
          bumpStateVersion(sc.state_version);
          if (sc.state && typeof sc.state === "object") {
            bumpStateVersion(sc.state.state_version);
          }
          const nextState = (sc.state && typeof sc.state === "object") ? sc.state : null;
          const nextPid = (nextState && nextState.project_id) || sc.project_id || currentProjectId;
          if (nextPid && currentProjectId && nextPid !== currentProjectId) {
            resetClientForProjectSwitch(nextPid, nextState);
          } else {
            if (nextPid && !currentProjectId) currentProjectId = nextPid;
            const nextTree = deriveGenerationTree((nextState && nextState.generations) || []);
            if (!nextTree.byNum[activeGenNum]) {
              activeGenNum = nextTree.maxGen || 1;
              lastMaxGenSeen = nextTree.maxGen || 0;
            }
            setNotice("", false);
          }
          if (nextState) {
            gridState = nextState;
            lastStateSig = stateSignature(nextState);
          }
          applyPreviewsMap(sc);
          render();
          if (focusComposerAfter && promptInput && typeof promptInput.focus === "function") {
            promptInput.focus();
          }
          const cur = currentGen();
          const missing = Boolean(
            sc.has_more ||
            (cur && Array.isArray(cur.cells) && cur.cells.some(
              (c) => c.status === "ready" && !previewCache.has(String(c.key || "").toUpperCase())
            ))
          );
          if (missing) {
            scheduleNextPoll(40);
          } else {
            scheduleNextPoll();
          }
        } else {
          scheduleNextPoll(60);
        }
      } else if (switchEpoch === stateEpoch) {
        setNotice("", false);
      } else {
        scheduleNextPoll(60);
      }
    } catch (err) {
      setNotice("Could not " + verb + " project: " + (err && err.message ? err.message : "error"), true);
    } finally {
      switchInFlight = false;
      if (projectPopoverOpen) renderProjectPopover(true);
    }
  }

  function handleSelectProject(targetId) {
    if (!targetId || switchInFlight) return;
    if (currentProjectId && targetId === currentProjectId) {
      closeProjectPopover(false);
      return;
    }
    runProjectSwitchRpc({ action: "switch", project_id: targetId, known_mtimes: {} }, false);
  }

  function handleNewProject() {
    if (switchInFlight) return;
    const projects = getProjectsList();
    const activeEntry = getActiveProjectEntry(projects);
    const activeReady = gridState ? Number(gridState.existing_ready_count || 0) : 0;
    const activeGens = (gridState && Array.isArray(gridState.generations)) ? gridState.generations.length : 0;
    const alreadyEmptyIdle = Boolean(
      activeEntry &&
      isProjectEmptyIdle(activeEntry) &&
      activeReady === 0 &&
      activeGens <= 1 &&
      !isWorkerActive()
    );
    if (alreadyEmptyIdle) {
      closeProjectPopover(false);
      if (promptInput && typeof promptInput.focus === "function") promptInput.focus();
      return;
    }
    runProjectSwitchRpc({ action: "new" }, true);
  }

  function render() {
    const tree = currentTree();
    const gens = tree.generations;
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

    syncTopicPill();
    const phaseNorm = phase.toLowerCase();
    const readyCount = Math.max(
      Number((gridState && gridState.existing_ready_count) || 0),
      cur ? Number(cur.ready_count || 0) : 0
    );
    const isEmptyIdle = readyCount === 0 && gens.length <= 1 && !isActive && (!phaseNorm || phaseNorm === "idle");
    const keptCountCur = cur ? Number(cur.kept_count || keptSet.size || 0) : 0;
    const defaultStatus = isEmptyIdle
      ? "Empty \u00b7 ready to start"
      : ((cur && keptCountCur > 0 && !isActive)
        ? ("Gen " + cur.gen + " \u00b7 " + keptCountCur + " kept (" + (cur.ready_count || 0) + "/" + cur.count + ")")
        : ((workerRun.orchestrator && workerRun.orchestrator.message) || "Studio Sheet Ready"));
    statusPill.textContent = isActive
      ? ((workerRun.orchestrator && workerRun.orchestrator.message) || "Generating...")
      : defaultStatus;
    statusPill.className = "status-pill" + (isActive ? " working" : (phase === "done" ? " done" : ""));

    renderGenTabs(tree, cur);
    renderGenTrail(tree, cur);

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
        const parsedKey = parseCellKey(key);
        const originGen = Number(cell.origin_gen || (parsedKey ? parsedKey.gen : cur.gen) || 1);
        const carriedOver = Boolean(cell.carried_over || (originGen !== cur.gen));
        const curPathSet = new Set(Array.isArray(cur.path) ? cur.path : [cur.gen]);
        const originOnPath = typeof cell.origin_on_path === "boolean" ? cell.origin_on_path : curPathSet.has(originGen);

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
        entry.card.dataset.originOnPath = originOnPath ? "true" : "false";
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
            metaStr = kindLabel + revPart + " \u00b7 Kept from Gen " + originGen + (originOnPath ? "" : " \u2197");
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
    renderHintPreview(tree, cur);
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
    closeProjectPopover(false);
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
    return cells.some((c) => {
      if (c.status !== "ready") return false;
      const p = parseCellKey(c.key);
      return Boolean(p && p.gen === gNum);
    });
  }

  function hasActiveWorkersForGen(stateObj, genNum) {
    const wr = stateObj && stateObj.worker_run;
    if (!wr || typeof wr !== "object") return false;
    const phase = String(wr.phase || "idle").toLowerCase();
    if (phase !== "planning" && phase !== "working") return false;
    if (wr.staged_handoff) return false;
    const workers = Array.isArray(wr.workers) ? wr.workers : [];
    if (workers.length) {
      return workers.some((w) => {
        if (!w || typeof w !== "object") return false;
        const st = String(w.status || "").toUpperCase();
        if (st === "DONE" || st === "ERROR") return false;
        const p = parseCellKey(w.key);
        return Boolean(p && p.gen === genNum);
      });
    }
    const targets = Array.isArray(wr.targets) ? wr.targets : [];
    return targets.some((t) => {
      const p = parseCellKey(t);
      return Boolean(p && p.gen === genNum);
    });
  }

  function buildNextGenSlots(nextGen, slotCount, keepKeys, sourceSlots, explicitTargetLetters) {
    const clampedGen = Math.max(1, Math.min(MAX_GEN, Number(nextGen || 1)));
    const cleanKeep = [];
    (keepKeys || []).forEach((raw) => {
      const p = parseCellKey(raw);
      if (p && !cleanKeep.includes(p.key)) cleanKeep.push(p.key);
    });
    const n = Math.max(1, Math.min(16, Math.max(slotCount || 1, cleanKeep.length)));
    const placed = new Array(n).fill(null);
    const overflow = [];
    cleanKeep.forEach((kk) => {
      const p = parseCellKey(kk);
      if (!p) return;
      const idx = ALL_LETTERS.indexOf(p.letter);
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
        const prior = i < srcList.length ? parseCellKey(srcList[i]) : null;
        if (prior && !slots.includes(prior.key) && !keepSet.has(prior.key)) {
          slots.push(prior.key);
          continue;
        }
      }
      const newKey = String(clampedGen) + letter;
      slots.push(newKey);
      if (!keepSet.has(newKey)) targets.push(newKey);
    }
    return { slots, targets, keep: cleanKeep };
  }

  function resolveReplyPlanPure(payload, stateObj, defaultCount) {
    const pl = payload || {};
    const st = stateObj || {};
    const scope = String(pl.scope || "All 16").trim();
    const message = String(pl.message || pl.formatted || "").trim();
    const tree = deriveGenerationTree(st.generations || []);
    const generations = tree.generations;
    const byNum = tree.byNum;
    const existingNums = generations.map((g) => g.gen);
    const existingSet = new Set(existingNums);
    const maxGen = tree.maxGen;

    const reqGenProvided = pl.gen !== undefined && pl.gen !== null && String(pl.gen).trim() !== "";
    let activeGen = maxGen;
    if (reqGenProvided) {
      const reqG = Math.max(1, Math.min(MAX_GEN, Number(pl.gen)));
      activeGen = existingSet.has(reqG) ? reqG : (existingNums.length ? existingNums[existingNums.length - 1] : reqG);
    }
    const genObj = byNum[activeGen] || (generations.length ? generations[generations.length - 1] : null);
    if (genObj) activeGen = genObj.gen;
    const latestGenObj = byNum[maxGen] || null;

    const gen1Count = generations.length ? Number(generations[0].count || defaultCount || 16) : Number(defaultCount || 16);
    const reqCount = Number(pl.count || 0);
    const slotCount = reqCount > 0
      ? Math.max(1, Math.min(16, reqCount))
      : Math.max(1, Math.min(16, Math.max(Number((genObj && genObj.count) || 0), gen1Count, 1)));

    let totalReady = Number(st.existing_ready_count || 0);
    if (totalReady === 0 && generations.length) {
      generations.forEach((g) => {
        (g.cells || []).forEach((c) => { if (c && c.status === "ready") totalReady++; });
      });
    }

    if (totalReady === 0) {
      const targets = [];
      for (let i = 0; i < slotCount; i++) targets.push("1" + ALL_LETTERS[i]);
      return {
        mode: "generate",
        keep: [],
        targets: targets,
        slots: targets.slice(),
        target_gen: 1,
        parent_gen: null,
        instruction: message
      };
    }

    const explicitKeep = [];
    (pl.keep_keys || []).forEach((rk) => {
      const p = parseCellKey(rk);
      if (p && !explicitKeep.includes(p.key)) explicitKeep.push(p.key);
    });
    const tagged = explicitKeep.slice();
    (pl.tags || []).forEach((rt) => {
      const p = parseCellKey(rt);
      if (p && !tagged.includes(p.key)) tagged.push(p.key);
    });
    const parsedScope = parseCellKey(scope);
    if (parsedScope && !tagged.includes(parsedScope.key)) tagged.push(parsedScope.key);
    extractKeysFromText(message, st, activeGen, slotCount).forEach((k) => {
      if (!tagged.includes(k)) tagged.push(k);
    });
    if (!tagged.length && !scope.toLowerCase().startsWith("all")) {
      extractKeysFromText(scope, st, activeGen, slotCount).forEach((k) => {
        if (!tagged.includes(k)) tagged.push(k);
      });
    }

    const fromGenRequested = extractFromGen(message);
    let fromGenValid = null;
    let notice = "";
    if (fromGenRequested !== null) {
      if (existingSet.has(fromGenRequested)) {
        fromGenValid = fromGenRequested;
      } else {
        notice = "Gen " + fromGenRequested + " does not exist. Using Gen " + activeGen + ".";
      }
    }
    const wantsNextGen = NEXT_GEN_RE.test(message);

    let explicitParentGen = null;
    if (pl.parent_gen !== undefined && pl.parent_gen !== null && String(pl.parent_gen).trim() !== "") {
      const pgInt = Number(pl.parent_gen);
      if (Number.isInteger(pgInt) && existingSet.has(pgInt)) explicitParentGen = pgInt;
    }

    function slotsOf(gObj) {
      if (!gObj) return [];
      if (Array.isArray(gObj.slots) && gObj.slots.length) {
        return gObj.slots.map((s) => String(s || "").trim().toUpperCase()).filter(Boolean);
      }
      return (Array.isArray(gObj.cells) ? gObj.cells : []).map((c) => String((c && c.key) || "").trim().toUpperCase()).filter(Boolean);
    }

    function resolveBase(keepList) {
      if (explicitParentGen !== null) return explicitParentGen;
      if (fromGenValid !== null) return fromGenValid;
      if (keepList && keepList.length) {
        if (
          !reqGenProvided &&
          latestGenObj &&
          maxGen > 1 &&
          !genHasOwnReady(latestGenObj) &&
          !hasActiveWorkersForGen(st, maxGen) &&
          latestGenObj.parent_gen !== null &&
          existingSet.has(latestGenObj.parent_gen)
        ) {
          const stagedSet = new Set(slotsOf(latestGenObj));
          const parentSet = new Set(slotsOf(byNum[latestGenObj.parent_gen]));
          if (keepList.every((k) => stagedSet.has(k) || parentSet.has(k))) {
            return latestGenObj.parent_gen;
          }
        }
        const activeSlotSet = new Set(slotsOf(genObj));
        if (keepList.every((k) => activeSlotSet.has(k))) return activeGen;
        const origins = new Set();
        keepList.forEach((k) => {
          const p = parseCellKey(k);
          if (p) origins.add(p.gen);
        });
        if (origins.size === 1) {
          const onlyOrigin = Array.from(origins)[0];
          if (existingSet.has(onlyOrigin)) return onlyOrigin;
        }
      }
      return activeGen;
    }

    function canReuseStaged(resolvedBase) {
      return Boolean(
        maxGen > 1 &&
        latestGenObj &&
        !genHasOwnReady(latestGenObj) &&
        !hasActiveWorkersForGen(st, maxGen) &&
        latestGenObj.parent_gen === resolvedBase
      );
    }

    function blockedPlan() {
      return {
        mode: "blocked",
        reason: "gen_cap",
        keep: [],
        targets: [],
        slots: [],
        target_gen: null,
        parent_gen: null,
        instruction: message,
        notice: "Generation limit (" + MAX_GEN + ") reached. Reset the grid to continue."
      };
    }

    const explicitKeepMode = String(pl.mode || "").trim().toLowerCase() === "keep_and_regenerate";
    if (tagged.length > 0 && (explicitKeepMode || explicitKeep.length > 0 || KEEP_RE.test(message) || wantsNextGen || fromGenRequested !== null)) {
      let keep = explicitKeep.length > 0 ? explicitKeep.slice() : tagged.slice();
      let explicitTargets = [];
      if (!explicitKeep.length) {
        const split = findTargetSplitMatch(message);
        if (split) {
          const beforeTags = extractKeysFromText(message.slice(0, split.index), st, activeGen, slotCount);
          const afterTags = extractKeysFromText(message.slice(split.index + split[0].length), st, activeGen, slotCount);
          if (beforeTags.length > 0) {
            keep = beforeTags.slice();
            const keptTmp = new Set(keep);
            explicitTargets = afterTags.filter((k) => !keptTmp.has(k));
          }
        }
      }
      const resolvedBase = resolveBase(keep);
      const reusing = canReuseStaged(resolvedBase);
      let targetGen;
      if (reusing) {
        targetGen = maxGen;
      } else {
        if (maxGen >= MAX_GEN) return blockedPlan();
        targetGen = maxGen + 1;
      }
      const parentGen = resolvedBase;
      const sourceObj = byNum[parentGen] || genObj;
      const sourceSlots = slotsOf(sourceObj);
      const expLetters = explicitTargets.length
        ? explicitTargets.map((k) => { const p = parseCellKey(k); return p ? p.letter : ""; }).filter(Boolean)
        : null;
      const built = buildNextGenSlots(targetGen, slotCount, keep, sourceSlots, expLetters);
      const out = {
        mode: "keep_and_regenerate",
        keep: built.keep,
        targets: built.targets,
        slots: built.slots,
        target_gen: targetGen,
        parent_gen: parentGen,
        instruction: message
      };
      if (notice) out.notice = notice;
      return out;
    }

    if (tagged.length > 0) {
      const firstParsed = parseCellKey(tagged[0]);
      const revGen = firstParsed ? firstParsed.gen : activeGen;
      const out = {
        mode: "revise",
        keep: [],
        targets: tagged.slice(),
        slots: [],
        target_gen: revGen,
        parent_gen: null,
        instruction: message
      };
      if (notice) out.notice = notice;
      return out;
    }

    const resolvedBase = resolveBase([]);
    const baseObj = byNum[resolvedBase] || null;
    const canInplace = Boolean(
      resolvedBase === maxGen &&
      baseObj &&
      (!Array.isArray(baseObj.children) || baseObj.children.length === 0) &&
      !wantsNextGen &&
      fromGenRequested === null &&
      explicitParentGen === null
    );
    if (canInplace && baseObj) {
      const existingSlots = slotsOf(baseObj);
      const existingKept = (baseObj.kept_keys || []).map((k) => { const p = parseCellKey(k); return p ? p.key : ""; }).filter(Boolean);
      const keptSet = new Set(existingKept);
      if (!existingSlots.length) {
        for (let i = 0; i < slotCount; i++) existingSlots.push(String(maxGen) + ALL_LETTERS[i]);
      } else if (existingSlots.length < slotCount) {
        for (let i = existingSlots.length; i < slotCount; i++) {
          const cand = String(maxGen) + ALL_LETTERS[i];
          if (!existingSlots.includes(cand)) existingSlots.push(cand);
        }
      }
      const ownTargets = existingSlots.filter((sk) => {
        const p = parseCellKey(sk);
        return Boolean(p && p.gen === maxGen && !keptSet.has(sk));
      });
      const out = {
        mode: "regenerate_all",
        keep: existingKept,
        targets: ownTargets,
        slots: existingSlots.slice(),
        target_gen: maxGen,
        parent_gen: baseObj.parent_gen,
        instruction: message
      };
      if (notice) out.notice = notice;
      return out;
    }

    const reusing = canReuseStaged(resolvedBase);
    let targetGen;
    if (reusing) {
      targetGen = maxGen;
    } else {
      if (maxGen >= MAX_GEN) return blockedPlan();
      targetGen = maxGen + 1;
    }
    const targets = [];
    for (let i = 0; i < slotCount; i++) targets.push(String(targetGen) + ALL_LETTERS[i]);
    const out = {
      mode: "branch_all",
      keep: [],
      targets: targets,
      slots: targets.slice(),
      target_gen: targetGen,
      parent_gen: resolvedBase,
      instruction: message
    };
    if (notice) out.notice = notice;
    return out;
  }

  window.__fdgPlanner = {
    parseCellKey: parseCellKey,
    extractKeysFromText: extractKeysFromText,
    extractFromGen: extractFromGen,
    deriveGenerationTree: deriveGenerationTree,
    resolveReplyPlan: resolveReplyPlanPure
  };

  function applyOptimistic(text, planOpt) {
    if (!gridState) return;
    const gens = Array.isArray(gridState.generations) ? gridState.generations : [];
    const cur = currentGen();
    const baseCount = Math.max(1, Math.min(16, (cur && (cur.count || (cur.cells && cur.cells.length))) || 4));
    const plan = planOpt || resolveReplyPlanPure(
      { message: text, gen: cur ? cur.gen : activeGenNum, count: baseCount },
      gridState,
      baseCount
    );
    if (plan.mode === "blocked") {
      setNotice(plan.notice || ("Generation limit (" + MAX_GEN + ") reached. Reset the grid to continue."), true);
      return;
    }

    const kept = (plan.keep || []).slice();
    const targets = (plan.targets || []).slice();
    let orchMsg = "";

    if (plan.mode === "generate") {
      orchMsg = "Generating " + targets.length + " cards";
    } else if (plan.mode === "keep_and_regenerate" || plan.mode === "branch_all") {
      const targetGen = Number(plan.target_gen || 2);
      const parentGen = plan.parent_gen !== undefined ? plan.parent_gen : null;
      const keptSet = new Set(kept);
      const slots = (plan.slots || []).slice();
      const newCells = slots.map((sk, idx) => {
        const parsed = parseCellKey(sk);
        const slotLetter = ALL_LETTERS[idx] || (parsed ? parsed.letter : "A");
        const originGen = parsed ? parsed.gen : targetGen;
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
          lineage: kept.length ? ("inspired by " + kept.slice(0, 3).join(", ")) : (parentGen ? ("from Gen " + parentGen) : "Gen 1 seed"),
          revision: 0,
          mtime_ns: 0
        };
      });
      const readyInNew = newCells.filter((c) => c.status === "ready").length;
      const genRecord = {
        gen: targetGen,
        label: "Gen " + targetGen,
        summary: kept.length
          ? (kept.length + " kept \u00b7 " + Math.max(0, slots.length - kept.length) + " new")
          : ("Derived Gen " + targetGen),
        count: slots.length,
        ready_count: readyInNew,
        own_ready_count: 0,
        kept_count: kept.length,
        kept_keys: kept.slice(),
        slots: slots,
        target_keys: targets.slice(),
        parent_gen: parentGen,
        cells: newCells
      };
      const existingIdx = gens.findIndex((g) => Number(g.gen || 1) === targetGen);
      if (existingIdx >= 0) {
        gens[existingIdx] = genRecord;
      } else {
        gens.push(genRecord);
        gens.sort((a, b) => Number(a.gen || 1) - Number(b.gen || 1));
      }
      activeGenNum = targetGen;
      lastMaxGenSeen = Math.max(lastMaxGenSeen, targetGen);
      orchMsg = plan.mode === "keep_and_regenerate"
        ? ("Gen " + targetGen + " \u00b7 " + kept.length + " kept \u00b7 generating " + targets.length + " new " + (targets.length === 1 ? "card" : "cards"))
        : ("Gen " + targetGen + " from Gen " + parentGen + " \u00b7 generating " + targets.length + " cards");
    } else if (plan.mode === "revise") {
      orchMsg = "Revising " + targets.join(", ");
    } else {
      orchMsg = "Regenerating " + targets.length + " cards";
    }
    gridState.kept_keys = kept;
    gridState.worker_run = {
      phase: targets.length ? "working" : "done",
      staged_handoff: true,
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
      parent: g.parent_gen || 0,
      ready: g.ready_count,
      count: g.count,
      kept: g.kept_keys || [],
      slots: g.slots || [],
      cells: (g.cells || []).map((c) => c.key + ":" + c.status + ":" + (c.kept ? 1 : 0) + ":" + (c.mtime_ns || 0) + ":" + (c.revision || 0) + ":" + (c.name || ""))
    }));
    const projs = Array.isArray(st.projects)
      ? st.projects.map((p) => (
          (p.id || "") + ":" + (p.topic || "") + ":" + (p.status || "") + ":" +
          (p.ready_count || 0) + ":" + (p.slot_count || 0) + ":" +
          (p.gen_count || 1) + ":" + (p.artifact_type || "") + ":" + (p.active ? 1 : 0)
        ))
      : [];
    return JSON.stringify({
      project_id: st.project_id || "",
      artifact_type: st.artifact_type || "",
      topic: st.topic || "",
      kept: st.kept_keys || [],
      phase: wr.phase || "idle",
      wkept: wr.kept_keys || [],
      msg: (wr.orchestrator && wr.orchestrator.message) || "",
      workers: (wr.workers || []).map((w) => w.key + ":" + w.status + ":" + (w.step || "")),
      gens: gens,
      projects: projs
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
      if (currentProjectId) args.project_id = currentProjectId;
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
        if (startEpoch !== stateEpoch) {
          pollPending = true;
          return;
        }
        bumpStateVersion(sc.state_version);
        if (sc.state && typeof sc.state === "object") {
          bumpStateVersion(sc.state.state_version);
        }
        let changed = false;
        let switchedProject = false;
        if (sc.state && typeof sc.state === "object") {
          const nextPid = sc.state.project_id || sc.project_id || null;
          if (nextPid && currentProjectId && nextPid !== currentProjectId) {
            resetClientForProjectSwitch(nextPid, sc.state);
            gridState = sc.state;
            lastStateSig = stateSignature(sc.state);
            changed = true;
            switchedProject = true;
          } else {
            if (nextPid && !currentProjectId) currentProjectId = nextPid;
            const nextSig = stateSignature(sc.state);
            if (nextSig !== lastStateSig) {
              const prevMaxGen = lastMaxGenSeen;
              const nextTree = deriveGenerationTree(sc.state.generations || []);
              const nextMaxGen = nextTree.maxGen;
              if (Number(sc.state.existing_ready_count || 0) === 0 && nextTree.generations.length <= 1) {
                overflowExpanded = false;
              }
              gridState = sc.state;
              lastStateSig = nextSig;
              changed = true;
              if (!nextTree.byNum[activeGenNum]) {
                activeGenNum = nextMaxGen || 1;
                lastMaxGenSeen = nextMaxGen || 0;
              } else if (prevMaxGen === 0 && nextTree.generations.length > 1) {
                activeGenNum = nextMaxGen;
                lastMaxGenSeen = nextMaxGen;
              } else if (prevMaxGen > 0 && nextMaxGen > prevMaxGen) {
                activeGenNum = nextMaxGen;
                lastMaxGenSeen = nextMaxGen;
                const activeG = nextTree.byNum[activeGenNum];
                const missingCache = activeG && Array.isArray(activeG.cells) && activeG.cells.some(
                  (c) => c.status === "ready" && !previewCache.has(String(c.key || "").toUpperCase())
                );
                if (missingCache) pollPending = true;
              } else {
                lastMaxGenSeen = nextMaxGen;
              }
            }
          }
        }
        if (applyPreviewsMap(sc)) {
          changed = true;
        }
        if (switchedProject) {
          const activeAfter = currentGen();
          if (
            activeAfter &&
            Array.isArray(activeAfter.cells) &&
            activeAfter.cells.some((c) => c.status === "ready" && !previewCache.has(String(c.key || "").toUpperCase()))
          ) {
            pollPending = true;
          }
        }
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
    const genNum = cur ? cur.gen : activeGenNum;
    const baseCount = Math.max(1, Math.min(16, (cur && (cur.count || (cur.cells && cur.cells.length))) || 4));
    const promptTags = extractKeysFromText(raw, gridState, genNum, baseCount);
    const plan = resolveReplyPlanPure(
      { message: raw, gen: genNum, tags: promptTags, count: baseCount },
      gridState,
      baseCount
    );
    if (plan.mode === "blocked") {
      setNotice(plan.notice || ("Generation limit (" + MAX_GEN + ") reached. Reset the grid to continue."), true);
      return;
    }

    const submitEpoch = ++stateEpoch;
    promptInput.value = "";
    selectedKeys = [];
    userTyped = false;
    syncModelContext();
    applyOptimistic(raw, plan);
    lastStateSig = stateSignature(gridState);
    setNotice("Staging spinners...", false);

    if (hasServerTools()) {
      try {
        const submitArgs = {
          message: raw,
          gen: genNum,
          tags: promptTags
        };
        if (currentProjectId) {
          submitArgs.project_id = currentProjectId;
        }
        if (
          (plan.mode === "keep_and_regenerate" || plan.mode === "branch_all") &&
          plan.parent_gen !== null &&
          plan.parent_gen !== undefined
        ) {
          submitArgs.parent_gen = plan.parent_gen;
        }
        const stageRes = await rpcRequest("tools/call", {
          name: "app_submit_reply",
          arguments: submitArgs
        });
        const stageSc = stageRes && stageRes.structuredContent;
        if (stageSc && typeof stageSc === "object" && submitEpoch === stateEpoch) {
          bumpStateVersion(stageSc.state_version);
          const nextPid = stageSc.project_id || null;
          if (nextPid && currentProjectId && nextPid !== currentProjectId) {
            resetClientForProjectSwitch(nextPid, stageSc);
          } else if (nextPid && !currentProjectId) {
            currentProjectId = nextPid;
          }
          gridState = stageSc;
          const syncedTree = deriveGenerationTree(gridState.generations || []);
          const tGen = gridState.plan && Number(gridState.plan.target_gen || 0);
          if (tGen > 0 && syncedTree.byNum[tGen]) {
            activeGenNum = tGen;
          } else if (!syncedTree.byNum[activeGenNum]) {
            activeGenNum = syncedTree.maxGen || 1;
          }
          lastMaxGenSeen = syncedTree.maxGen;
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

  if (topicPill) {
    topicPill.addEventListener("click", (ev) => {
      ev.stopPropagation();
      if (!isSwitcherInteractive()) return;
      if (projectPopoverOpen) {
        closeProjectPopover(false);
      } else {
        openProjectPopover();
      }
    });
  }

  if (newProjectBtn) {
    newProjectBtn.addEventListener("click", () => {
      handleNewProject();
    });
  }

  document.addEventListener("click", (ev) => {
    if (!projectPopoverOpen) return;
    const tgt = ev && ev.target;
    const inPop = Boolean(projectPopoverEl && typeof projectPopoverEl.contains === "function" && projectPopoverEl.contains(tgt));
    const inPill = Boolean(topicPill && typeof topicPill.contains === "function" && topicPill.contains(tgt));
    if (!inPop && !inPill) {
      closeProjectPopover(false);
    }
  });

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
    if (projectPopoverOpen) {
      if (ev.key === "Escape") {
        ev.preventDefault();
        ev.stopPropagation();
        closeProjectPopover(true);
        return;
      }
      const focusables = getPopoverFocusable();
      if (focusables.length > 0) {
        const curIdx = focusables.indexOf(document.activeElement);
        if (ev.key === "ArrowDown") {
          ev.preventDefault();
          const nextEl = focusables[(curIdx + 1 + focusables.length) % focusables.length];
          if (nextEl && typeof nextEl.focus === "function") nextEl.focus();
          if (nextEl && typeof nextEl.scrollIntoView === "function") nextEl.scrollIntoView({ block: "nearest" });
          return;
        }
        if (ev.key === "ArrowUp") {
          ev.preventDefault();
          const prevIdx = curIdx <= 0 ? (focusables.length - 1) : (curIdx - 1);
          const prevEl = focusables[prevIdx];
          if (prevEl && typeof prevEl.focus === "function") prevEl.focus();
          if (prevEl && typeof prevEl.scrollIntoView === "function") prevEl.scrollIntoView({ block: "nearest" });
          return;
        }
        if (ev.key === "Home") {
          ev.preventDefault();
          const firstEl = focusables[0];
          if (firstEl && typeof firstEl.focus === "function") firstEl.focus();
          if (firstEl && typeof firstEl.scrollIntoView === "function") firstEl.scrollIntoView({ block: "nearest" });
          return;
        }
        if (ev.key === "End") {
          ev.preventDefault();
          const lastEl = focusables[focusables.length - 1];
          if (lastEl && typeof lastEl.focus === "function") lastEl.focus();
          if (lastEl && typeof lastEl.scrollIntoView === "function") lastEl.scrollIntoView({ block: "nearest" });
          return;
        }
        if ((ev.key === "Enter" || ev.key === " ") && curIdx >= 0) {
          ev.preventDefault();
          ev.stopPropagation();
          if (typeof focusables[curIdx].click === "function") focusables[curIdx].click();
          return;
        }
      }
      return;
    }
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
      if (projectPopoverOpen) positionProjectPopover();
    });
    ro.observe(cardGridEl);
  }
  window.addEventListener("resize", () => {
    scaleAllIframes();
    if (projectPopoverOpen) positionProjectPopover();
  });
  if (window.visualViewport && typeof window.visualViewport.addEventListener === "function") {
    window.visualViewport.addEventListener("resize", () => {
      if (projectPopoverOpen) positionProjectPopover();
    });
    window.visualViewport.addEventListener("scroll", () => {
      if (projectPopoverOpen) positionProjectPopover();
    });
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
      if (sc && typeof sc === "object" && Array.isArray(sc.generations)) {
        if (
          Array.isArray(sc.projects) &&
          sc.project_id &&
          sc.projects.some((p) => p && p.active === true && p.id && String(p.id) !== String(sc.project_id))
        ) {
          return;
        }
        if (typeof sc.state_version === "number" && sc.state_version < lastStateVersion) {
          return;
        }
        if (switchInFlight && typeof sc.state_version === "number" && sc.state_version <= lastStateVersion) {
          return;
        }
        bumpStateVersion(sc.state_version);
        const nextPid = sc.project_id || null;
        const nextTree = deriveGenerationTree(sc.generations || []);
        const nextMaxGen = nextTree.maxGen;
        if (nextPid && currentProjectId && nextPid !== currentProjectId) {
          resetClientForProjectSwitch(nextPid, sc);
          gridState = sc;
        } else {
          if (nextPid && !currentProjectId) currentProjectId = nextPid;
          const prevMaxGen = lastMaxGenSeen;
          stateEpoch++;
          gridState = sc;
          if (!nextTree.byNum[activeGenNum]) {
            activeGenNum = nextMaxGen || 1;
            lastMaxGenSeen = nextMaxGen || 0;
          } else if (nextTree.generations.length > 1 && (prevMaxGen === 0 || nextMaxGen > prevMaxGen)) {
            activeGenNum = nextMaxGen;
            lastMaxGenSeen = nextMaxGen;
          } else {
            lastMaxGenSeen = nextMaxGen;
          }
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
