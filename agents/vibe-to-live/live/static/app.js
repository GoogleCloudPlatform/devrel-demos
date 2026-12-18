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

// HARDENED (live/): ZERO hardcoded API keys or secrets in client-side JS,
// and ZERO innerHTML sinks (all dynamic content rendered via safe DOM textContent).

let authToken = null;

const badgeCard = document.getElementById("badgeCard");
const badgeTier = document.getElementById("badgeTier");
const attendeeName = document.getElementById("attendeeName");
const attendeeCompany = document.getElementById("attendeeCompany");
const ticketId = document.getElementById("ticketId");
const ticketPrice = document.getElementById("ticketPrice");
const approvalBanner = document.getElementById("approvalBanner");
const workshopList = document.getElementById("workshopList");
const chatMessages = document.getElementById("chatMessages");
const chatForm = document.getElementById("chatForm");
const chatInput = document.getElementById("chatInput");
const resetBtn = document.getElementById("resetBtn");

const WELCOME_TEXT =
  "Welcome back, Alex! Your session is authenticated. Ask about your badge, workshops, or submit a VIP upgrade request.";

async function ensureSession() {
  if (authToken) return authToken;
  const resp = await fetch("/api/auth/demo-token", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ role: "attendee" }),
  });
  if (!resp.ok) {
    throw new Error(`Authentication failed (HTTP ${resp.status})`);
  }
  const data = await resp.json();
  authToken = data.token;
  return authToken;
}

function renderAttendee(data) {
  if (!data || data.error) return;
  attendeeName.textContent = data.display_name;
  attendeeCompany.textContent = data.company;
  ticketId.textContent = data.ticket_id;
  ticketPrice.textContent = `$${Number(data.ticket_price_usd).toFixed(0)}`;

  const isVip = String(data.ticket_tier).toUpperCase() === "VIP";
  badgeCard.classList.toggle("is-vip", isVip);
  badgeTier.className = `badge-tier ${isVip ? "tier-vip" : "tier-general"}`;
  badgeTier.textContent = isVip ? "VIP (APPROVED)" : "GENERAL ADMISSION";

  if (data.latest_approval) {
    approvalBanner.classList.remove("hidden");
    approvalBanner.textContent = `VIP Request ${data.latest_approval.id}: ${data.latest_approval.status} ($${data.latest_approval.quoted_price_usd})`;
  } else {
    approvalBanner.classList.add("hidden");
  }

  workshopList.replaceChildren();
  const workshops = data.workshops || [];
  if (workshops.length === 0) {
    const emptyLi = document.createElement("li");
    emptyLi.textContent = "No workshops registered";
    workshopList.appendChild(emptyLi);
    return;
  }
  for (const w of workshops) {
    const li = document.createElement("li");
    const strong = document.createElement("strong");
    strong.textContent = `${w.id}: ${w.title}`;
    li.appendChild(strong);
    li.appendChild(document.createElement("br"));
    li.appendChild(document.createTextNode(`${w.room} - ${w.time_slot}`));
    workshopList.appendChild(li);
  }
}

function appendMessage(role, text, meta = {}) {
  const wrap = document.createElement("div");
  wrap.className = `msg msg-${role}`;

  const bubble = document.createElement("div");
  bubble.className = "msg-bubble";
  bubble.textContent = text;
  wrap.appendChild(bubble);

  if (meta.blocked_by_guardrail) {
    const g = document.createElement("div");
    g.className = "guard-chip";
    g.textContent = `Guardrail blocked: ${(meta.guardrail_rules || []).join(", ")}`;
    wrap.appendChild(g);
  }

  if (meta.trace_id) {
    const t = document.createElement("a");
    t.href = "/traces.html";
    t.className = "trace-link-chip";
    t.textContent = `View OTel trace: ${String(meta.trace_id).slice(0, 12)}`;
    wrap.appendChild(t);
  }

  chatMessages.appendChild(wrap);
  chatMessages.scrollTop = chatMessages.scrollHeight;
}

async function loadMe() {
  try {
    const token = await ensureSession();
    const resp = await fetch("/api/me", {
      headers: { Authorization: `Bearer ${token}` },
    });
    const data = await resp.json();
    renderAttendee(data);
  } catch (err) {
    appendMessage("bot", `Session error: ${err.message}`);
  }
}

chatForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const msg = chatInput.value.trim();
  if (!msg) return;
  chatInput.value = "";
  appendMessage("user", msg);

  try {
    const token = await ensureSession();
    const resp = await fetch("/api/chat", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${token}`,
      },
      body: JSON.stringify({ message: msg }),
    });
    const data = await resp.json();
    appendMessage("bot", data.reply || data.error || "Unexpected response.", data);
    if (data.attendee) {
      renderAttendee(data.attendee);
    }
  } catch (err) {
    appendMessage("bot", `Request failed: ${err.message}`);
  }
});

resetBtn.addEventListener("click", async () => {
  try {
    const token = await ensureSession();
    await fetch("/api/reset", {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
    });
    await loadMe();
    chatMessages.replaceChildren();
    appendMessage("bot", WELCOME_TEXT);
  } catch (err) {
    appendMessage("bot", `Reset failed: ${err.message}`);
  }
});

for (const btn of document.querySelectorAll(".btn-preset")) {
  btn.addEventListener("click", () => {
    chatInput.value = btn.dataset.prompt;
    chatInput.focus();
  });
}

loadMe();
