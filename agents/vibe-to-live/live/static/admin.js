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

// HARDENED (live/): Organizer HITL queue UI using safe DOM construction (no innerHTML XSS).

let orgToken = null;
const approvalsListEl = document.getElementById("approvalsList");

const ALLOWED_STATUS_CLASSES = new Set([
  "pending_approval",
  "approved",
  "rejected",
]);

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

async function decide(id, approve) {
  const token = await ensureOrganizerToken();
  await fetch(`/api/admin/approvals/${encodeURIComponent(id)}/decide`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify({ approve }),
  });
  await loadApprovals();
}

function buildApprovalRow(item) {
  const row = document.createElement("div");
  row.className = "approval-row";

  const info = document.createElement("div");

  const idStrong = document.createElement("strong");
  idStrong.textContent = String(item.id);
  info.appendChild(idStrong);
  info.appendChild(
    document.createTextNode(` - ${item.display_name} (#${item.attendee_id}) `)
  );

  const rawStatus = String(item.status || "").toLowerCase();
  const safeStatusClass = ALLOWED_STATUS_CLASSES.has(rawStatus)
    ? rawStatus
    : "pending_approval";
  const pill = document.createElement("span");
  pill.className = `status-pill status-${safeStatusClass}`;
  pill.textContent = String(item.status);
  info.appendChild(pill);

  const meta = document.createElement("div");
  meta.className = "approval-meta";
  meta.appendChild(document.createTextNode("Requested: "));
  const tierStrong = document.createElement("strong");
  tierStrong.textContent = String(item.requested_tier);
  meta.appendChild(tierStrong);
  meta.appendChild(document.createTextNode(" | Authoritative Price: "));
  const priceStrong = document.createElement("strong");
  priceStrong.textContent = `$${Number(item.quoted_price_usd).toFixed(0)}`;
  meta.appendChild(priceStrong);
  info.appendChild(meta);

  const reason = document.createElement("div");
  reason.className = "approval-reason";
  reason.textContent = `Reason: "${item.reason}"`;
  info.appendChild(reason);

  const actions = document.createElement("div");
  actions.className = "approval-actions";
  if (item.status === "PENDING_APPROVAL") {
    const approveBtn = document.createElement("button");
    approveBtn.type = "button";
    approveBtn.className = "btn-approve";
    approveBtn.textContent = `Approve ($${Number(item.quoted_price_usd).toFixed(0)})`;
    approveBtn.addEventListener("click", () => decide(item.id, true));

    const rejectBtn = document.createElement("button");
    rejectBtn.type = "button";
    rejectBtn.className = "btn-reject";
    rejectBtn.textContent = "Reject";
    rejectBtn.addEventListener("click", () => decide(item.id, false));

    actions.append(approveBtn, rejectBtn);
  } else {
    const decided = document.createElement("span");
    decided.className = "chat-sub";
    decided.textContent = `Decided by ${item.decided_by || "Organizer"}`;
    actions.appendChild(decided);
  }

  row.append(info, actions);
  return row;
}

async function loadApprovals() {
  try {
    const token = await ensureOrganizerToken();
    const resp = await fetch("/api/admin/approvals", {
      headers: { Authorization: `Bearer ${token}` },
    });
    const data = await resp.json();
    if (!resp.ok) {
      throw new Error(data.error || `HTTP ${resp.status}`);
    }

    approvalsListEl.replaceChildren();
    const items = data.approvals || [];
    if (!items.length) {
      const empty = document.createElement("p");
      empty.className = "empty";
      empty.textContent = "No VIP upgrade requests yet. Submit one from Attendee Chat.";
      approvalsListEl.appendChild(empty);
      return;
    }

    for (const item of items) {
      approvalsListEl.appendChild(buildApprovalRow(item));
    }
  } catch (err) {
    approvalsListEl.replaceChildren();
    const msg = document.createElement("p");
    msg.className = "empty";
    msg.textContent = `Unable to load approvals: ${err.message}`;
    approvalsListEl.appendChild(msg);
  }
}

loadApprovals();
