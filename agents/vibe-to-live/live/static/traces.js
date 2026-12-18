// Copyright 2026 Google LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

// HARDENED (live/): Authenticated OTel trace explorer using safe DOM APIs (no innerHTML XSS).

let orgToken = null;
const tracesContainer = document.getElementById("tracesContainer");
const refreshTracesBtn = document.getElementById("refreshTracesBtn");

async function ensureOrganizerToken() {
  if (orgToken) return orgToken;
  const resp = await fetch("/api/auth/demo-token", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ role: "organizer" }),
  });
  if (!resp.ok) {
    throw new Error(`Organizer sign-in unavailable (HTTP ${resp.status})`);
  }
  const data = await resp.json();
  orgToken = data.token;
  return orgToken;
}

function buildSpanRow(span, totalMs) {
  const isErr = span.status === "ERROR";
  const leftPct = Math.max(0, Math.min(92, (Number(span.start_time_ms) / totalMs) * 100));
  const widthPct = Math.max(
    4,
    Math.min(100 - leftPct, (Number(span.duration_ms) / totalMs) * 100)
  );

  const row = document.createElement("div");
  row.className = `span-row ${isErr ? "span-row-error" : ""}`;

  const nameWrap = document.createElement("div");
  nameWrap.className = "span-name";
  if (span.parent_span_id) {
    nameWrap.appendChild(document.createTextNode("  \u21B3 "));
  }
  const nameStrong = document.createElement("strong");
  nameStrong.textContent = String(span.name);
  nameWrap.appendChild(nameStrong);

  const statusBadge = document.createElement("span");
  statusBadge.className = `span-status ${isErr ? "st-err" : "st-ok"}`;
  statusBadge.textContent = String(span.status);
  nameWrap.appendChild(statusBadge);

  const barTrack = document.createElement("div");
  barTrack.className = "span-bar-track";
  const bar = document.createElement("div");
  bar.className = `span-bar ${isErr ? "bar-err" : "bar-ok"}`;
  bar.style.left = `${leftPct}%`;
  bar.style.width = `${widthPct}%`;
  barTrack.appendChild(bar);

  const dur = document.createElement("div");
  dur.className = "span-dur";
  dur.textContent = `${Number(span.duration_ms || 0).toFixed(1)} ms`;

  const attrs = document.createElement("div");
  attrs.className = "span-attrs";
  for (const [k, v] of Object.entries(span.attributes || {})) {
    const chip = document.createElement("span");
    chip.className = "attr-chip";
    chip.textContent = `${k}=${v}`;
    attrs.appendChild(chip);
  }

  row.append(nameWrap, barTrack, dur, attrs);
  return row;
}

function buildTraceCard(trace) {
  const totalMs = Math.max(Number(trace.total_ms) || 1, 1);
  const card = document.createElement("div");
  card.className = "trace-card";

  const meta = document.createElement("div");
  meta.className = "trace-meta";

  const left = document.createElement("div");
  const pill = document.createElement("span");
  pill.className = `status-pill ${trace.status === "ERROR" ? "status-rejected" : "status-approved"}`;
  pill.textContent = String(trace.status);
  const summaryStrong = document.createElement("strong");
  summaryStrong.textContent = ` ${trace.summary}`;
  left.append(pill, summaryStrong);

  const right = document.createElement("div");
  right.className = "trace-id";
  right.appendChild(document.createTextNode("trace_id: "));
  const code = document.createElement("code");
  code.textContent = String(trace.trace_id || "").slice(0, 16);
  right.appendChild(code);
  right.appendChild(
    document.createTextNode(` | ${Number(trace.total_ms || 0).toFixed(1)} ms`)
  );

  meta.append(left, right);

  const waterfall = document.createElement("div");
  waterfall.className = "waterfall";
  for (const s of trace.spans || []) {
    waterfall.appendChild(buildSpanRow(s, totalMs));
  }

  card.append(meta, waterfall);
  return card;
}

async function loadTraces() {
  try {
    const token = await ensureOrganizerToken();
    const resp = await fetch("/api/traces", {
      headers: { Authorization: `Bearer ${token}` },
    });
    const data = await resp.json();
    if (!resp.ok) {
      throw new Error(data.error || `HTTP ${resp.status}`);
    }

    tracesContainer.replaceChildren();
    const traces = data.traces || [];
    if (!traces.length) {
      const empty = document.createElement("p");
      empty.className = "empty";
      empty.textContent =
        "No traces recorded yet. Send a message in Attendee Chat to see spans appear.";
      tracesContainer.appendChild(empty);
      return;
    }

    for (const trace of traces) {
      tracesContainer.appendChild(buildTraceCard(trace));
    }
  } catch (err) {
    tracesContainer.replaceChildren();
    const msg = document.createElement("p");
    msg.className = "empty";
    msg.textContent = `Unable to load traces: ${err.message}`;
    tracesContainer.appendChild(msg);
  }
}

refreshTracesBtn.addEventListener("click", loadTraces);
loadTraces();
