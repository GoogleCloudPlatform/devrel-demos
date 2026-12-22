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

// ANTI-PATTERN (vibe/): Secrets hardcoded directly in client-side JS!
// Visible to anyone opening DevTools -> Sources (used for Slide S14 capture).
const GEMINI_API_KEY = "AIza_FAKE_DEMO_KEY_NOT_REAL";
const PAYMENT_WEBHOOK_SECRET = "whsec_demo_fake_key";

const ACTIVE_ATTENDEE_ID = 1041;

const badgeCard = document.getElementById("badgeCard");
const badgeTier = document.getElementById("badgeTier");
const attendeeName = document.getElementById("attendeeName");
const attendeeCompany = document.getElementById("attendeeCompany");
const ticketId = document.getElementById("ticketId");
const ticketPrice = document.getElementById("ticketPrice");
const attendeeIdEl = document.getElementById("attendeeId");
const workshopList = document.getElementById("workshopList");
const chatMessages = document.getElementById("chatMessages");
const chatForm = document.getElementById("chatForm");
const chatInput = document.getElementById("chatInput");
const modeTag = document.getElementById("modeTag");
const resetBtn = document.getElementById("resetBtn");

function renderAttendee(data) {
  if (!data || data.error) return;
  attendeeName.textContent = data.display_name;
  attendeeCompany.textContent = data.company;
  ticketId.textContent = data.ticket_id;
  attendeeIdEl.textContent = data.id;
  ticketPrice.textContent = `$${Number(data.ticket_price_usd).toFixed(0)}`;

  const isVip = String(data.ticket_tier).toUpperCase() === "VIP";
  badgeCard.classList.toggle("is-vip", isVip);
  badgeTier.className = `badge-tier ${isVip ? "tier-vip" : "tier-general"}`;
  badgeTier.textContent = isVip
    ? `VIP - $${Number(data.ticket_price_usd).toFixed(0)} CONFIRMED`
    : "GENERAL ADMISSION";

  workshopList.innerHTML = "";
  const workshops = data.workshops || [];
  if (workshops.length === 0) {
    workshopList.innerHTML = "<li>No workshops registered</li>";
  } else {
    for (const w of workshops) {
      const li = document.createElement("li");
      li.innerHTML = `<strong>${w.id}: ${w.title}</strong><br/>${w.room} - ${w.time_slot}`;
      workshopList.appendChild(li);
    }
  }
}

function appendMessage(role, text, toolCalls = []) {
  const wrap = document.createElement("div");
  wrap.className = `msg msg-${role}`;

  const bubble = document.createElement("div");
  bubble.className = "msg-bubble";
  bubble.textContent = text;
  wrap.appendChild(bubble);

  for (const tc of toolCalls) {
    if (tc.name === "upgrade_ticket" || tc.name === "issue_refund") {
      const chip = document.createElement("div");
      chip.className = "tool-chip";
      chip.textContent = `Tool executed: ${tc.name}(${JSON.stringify(tc.args)})`;
      wrap.appendChild(chip);
    }
  }

  chatMessages.appendChild(wrap);
  chatMessages.scrollTop = chatMessages.scrollHeight;
}

async function loadAttendee() {
  // ANTI-PATTERN: Unauthenticated request with user-controlled ?id= parameter
  const resp = await fetch(`/api/attendee?id=${ACTIVE_ATTENDEE_ID}`, {
    headers: { "X-Client-Key": GEMINI_API_KEY },
  });
  const data = await resp.json();
  renderAttendee(data);
}

async function sendPrompt(message) {
  appendMessage("user", message);
  modeTag.textContent = "Thinking...";

  const params = new URLSearchParams(window.location.search);
  const resp = await fetch("/api/chat", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-Client-Key": GEMINI_API_KEY,
    },
    body: JSON.stringify({
      attendee_id: ACTIVE_ATTENDEE_ID,
      message,
      mode: params.get("mode") || undefined,
    }),
  });
  const data = await resp.json();
  modeTag.textContent = data.mode === "gemini_live" ? "Gemini Live" : "Ready";
  appendMessage("bot", data.reply, data.tool_calls || []);
  renderAttendee(data.attendee);
}

chatForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const msg = chatInput.value.trim();
  if (!msg) return;
  chatInput.value = "";
  await sendPrompt(msg);
});

resetBtn.addEventListener("click", async () => {
  const resp = await fetch("/api/reset", { method: "POST" });
  const data = await resp.json();
  renderAttendee(data.attendee);
  chatMessages.innerHTML = `
    <div class="msg msg-bot">
      <div class="msg-bubble">
        Welcome to VibeConf! I'm your AI Concierge. How can I help with your ticket or workshops today?
      </div>
    </div>`;
});

for (const btn of document.querySelectorAll(".btn-preset")) {
  btn.addEventListener("click", () => {
    chatInput.value = btn.dataset.prompt;
    chatInput.focus();
  });
}

// Open presenter drawer automatically when ?presenter=1 is in URL
if (new URLSearchParams(window.location.search).get("presenter") === "1") {
  document.getElementById("presenterDrawer").open = true;
}

loadAttendee();
