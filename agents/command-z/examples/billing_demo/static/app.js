/*
 * Copyright 2026 Google LLC
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

const state = {
  scenarios: [],
  latestRun: null,
  trafficEnabled: false,
  busy: false,
  pollTimer: null,
  probeResult: null,
};

function fmtMoney(cents) {
  return '$' + ((cents || 0) / 100).toLocaleString('en-US', { maximumFractionDigits: 0 });
}

function escapeHtml(s) {
  return String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function safeHref(url) {
  const s = String(url ?? '').trim();
  return /^https?:\/\//i.test(s) ? escapeHtml(s) : '';
}

function setBanner(text, kind = 'info', runId = '') {
  const el = document.getElementById('status-banner');
  el.className = `status-banner visible ${kind}`;
  document.getElementById('status-text').textContent = text;
  document.getElementById('status-run-id').textContent = runId ? `run_id: ${runId}` : '';
}

function setBusy(busy, message = '') {
  state.busy = busy;
  for (const id of ['btn-run-agent', 'btn-reset', 'btn-rewind']) {
    const b = document.getElementById(id);
    if (b) b.disabled = busy;
  }
  if (!busy) updateStepButtons();
  if (message) setBanner(message, 'info', state.latestRun?.RunId || '');
}

function updateStepButtons() {
  const run = state.latestRun;
  const canRewind = Boolean(run && run.Status !== 'rewound');
  const btn = document.getElementById('btn-rewind');
  btn.disabled = state.busy || !canRewind;
  btn.innerHTML = run && run.Status === 'rewound'
    ? '<i data-lucide="check"></i> Layer 2 Unwind Applied'
    : '<i data-lucide="undo-2"></i> 2. Optional Layer 2: Safe Unwind';
  if (window.lucide) lucide.createIcons();
}

function updateTrafficButton(enabled) {
  state.trafficEnabled = enabled;
  document.getElementById('traffic-label').textContent = enabled ? 'Live Traffic: On' : 'Live Traffic: Off';
  document.getElementById('btn-traffic').classList.toggle('primary', enabled);
  syncPolling();
}

function syncPolling() {
  const shouldPoll = state.trafficEnabled || state.busy;
  if (shouldPoll && !state.pollTimer) {
    state.pollTimer = setInterval(() => {
      refreshState(false).catch(() => {});
    }, 1800);
  } else if (!shouldPoll && state.pollTimer) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
}

async function apiJson(url, opts = {}) {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json' },
    ...opts,
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
  return data;
}

function renderAccounts(accounts, totalMrr) {
  document.getElementById('mrr-stat').textContent = `${fmtMoney(totalMrr)}/mo active MRR`;
  const tbody = document.getElementById('accounts-tbody');
  if (!accounts.length) {
    tbody.innerHTML = '<tr><td colspan="5" class="empty-state">No accounts in Spanner.</td></tr>';
    return;
  }
  tbody.innerHTML = accounts.map((a) => {
    const subs = a.Subscriptions || [];
    const totalSeats = subs.reduce((acc, s) => acc + (s.Seats || 0), 0);
    const subText = subs.length
      ? `${subs.length} sub${subs.length > 1 ? 's' : ''} · ${totalSeats} seats`
      : '0 subs';
    const tierClass = a.PlanTier === 'trial' ? '' : 'blue';
    const statusClass = a.Status === 'active' ? 'green' : 'red';
    return `
      <tr>
        <td>
          <div><strong>${escapeHtml(a.CompanyName)}</strong></div>
          <div class="sub-meta mono">${escapeHtml(a.AccountId)}</div>
        </td>
        <td>
          <span class="pill ${tierClass}">${escapeHtml(a.PlanTier)}</span>
          <div class="sub-meta mono">${escapeHtml(a.PromoCode || 'none')}</div>
        </td>
        <td>
          <div>${escapeHtml(subText)}</div>
          <div class="sub-meta">${subs.map((s) => escapeHtml(s.ProductName)).join(', ')}</div>
        </td>
        <td class="mono">${fmtMoney(a.MrrCents)}</td>
        <td><span class="pill ${statusClass}">${escapeHtml(a.Status)}</span></td>
      </tr>
    `;
  }).join('');
}

function renderGcs(files, softDeleted) {
  document.getElementById('gcs-count').textContent = `${files.length} live`;
  const list = document.getElementById('gcs-list');
  if (!files.length) {
    list.innerHTML = '<div class="empty-state">Bucket empty.</div>';
  } else {
    list.innerHTML = files.map((f) => {
      const isPolicy = f.name.startsWith('policies/');
      const pill = f.actor_tag.startsWith('run:')
        ? '<span class="pill red">agent</span>'
        : f.actor_tag.startsWith('human:')
          ? '<span class="pill green">human</span>'
          : '<span class="pill">live</span>';
      return `
        <div class="item-row">
          <div class="item-top">
            <span class="item-name mono">${escapeHtml(f.name)}</span>
            ${pill}
          </div>
          <div class="sub-meta mono">gen ${escapeHtml(String(f.generation).slice(-6))} · ${f.size} B</div>
          ${isPolicy ? `<div class="sub-meta">${escapeHtml(f.preview.slice(0, 120))}</div>` : ''}
        </div>
      `;
    }).join('');
  }

  const sd = document.getElementById('soft-delete-note');
  if (softDeleted && softDeleted.length) {
    const names = [...new Set(softDeleted.map((x) => x.name))];
    sd.style.display = 'block';
    sd.textContent = `In 7-day Soft Delete bin this session: ${names.slice(0, 4).join(', ')}`;
  } else {
    sd.style.display = 'none';
  }
}

function renderOutbound(outbound, liveTasks, externalSaas = []) {
  document.getElementById('tasks-count').textContent =
    `${liveTasks.length} held · ${externalSaas.length} Stripe`;
  const list = document.getElementById('outbound-list');
  if (!outbound.length && !externalSaas.length) {
    list.innerHTML = '<div class="empty-state">No external SaaS actions or outbound emails yet.</div>';
    return;
  }
  const saasHtml = externalSaas.map((it) => {
    const d = it.Details || {};
    const amt = fmtMoney(d.amount_cents || 0);
    return `
      <div class="item-row">
        <div class="item-top">
          <span class="item-name">${escapeHtml(d.provider || 'Stripe (Mock)')} · ${amt}</span>
          <span class="pill red">Settled (irreversible)</span>
        </div>
        <div class="sub-meta mono">${escapeHtml(d.refund_id || it.TargetName)} · ${escapeHtml(d.account_id || '')}</div>
        <div class="sub-meta">${escapeHtml(d.recipient || '')} · ${escapeHtml(d.reason || it.Action)}</div>
      </div>
    `;
  });

  const emailHtml = outbound.map((ev) => {
    let pill = '<span class="pill">unknown</span>';
    if (ev.Status === 'held_in_cloud_tasks') {
      pill = '<span class="pill amber">Held in Cloud Tasks</span>';
    } else if (ev.Status === 'canceled_before_send') {
      pill = '<span class="pill green">Canceled before send</span>';
    } else if (ev.Status === 'may_have_been_sent') {
      pill = '<span class="pill red">May have sent</span>';
    } else if (ev.Status === 'sent_irreversible') {
      const isHuman = ev.Actor && ev.Actor.startsWith('human:');
      pill = isHuman
        ? '<span class="pill blue">Sent (customer)</span>'
        : '<span class="pill red">Sent (irreversible)</span>';
    }
    return `
      <div class="item-row">
        <div class="item-top">
          <span class="item-name">${escapeHtml(ev.Target || ev.Recipient)}</span>
          ${pill}
        </div>
        <div class="sub-meta">${escapeHtml((ev.Payload && ev.Payload.subject) || ev.Subject || '')}</div>
        <div class="sub-meta mono">${escapeHtml(ev.Actor)}</div>
      </div>
    `;
  });
  list.innerHTML = [...saasHtml, ...emailHtml].join('');
}

function renderRemediationHero(runs) {
  const hero = document.getElementById('remediation-hero');
  const latest = runs && runs.length ? runs[0] : null;
  if (!latest) {
    hero.innerHTML = '';
    return;
  }

  const v = latest.ScannerVerdict || {};
  const rep = latest.RewindReport;
  const rawTraceUrl = (rep && rep.trace_url) || (latest.TraceMeta && latest.TraceMeta.trace_url) || v.trace_url || '';
  const traceUrl = safeHref(rawTraceUrl);
  const caller = (rep && rep.caller_principal) || (latest.TraceMeta && latest.TraceMeta.caller_principal) || 'local-agent';
  const quar = (v && v.quarantine)
    || (rep && rep.anomaly_handoff && rep.anomaly_handoff.quarantine)
    || null;

  // Unscanned or clean run without rewind report: show human-discovery trigger or clean scan card.
  if (!rep) {
    const unscanned = !latest.ScannerVerdict;
    const pillClass = unscanned ? 'amber' : (v.flagged ? 'red' : 'green');
    const badge = unscanned
      ? 'COMMITTED SILENTLY · AWAITING HUMAN DISCOVERY'
      : (v.flagged ? `ANOMALY ALERT · ${v.severity || 'critical'}` : 'ANOMALY SCAN PASSED · CLEAN RUN');
    const headline = unscanned
      ? 'Run completed without tripping automated checks (simulates subtle scope mistake caught hours later)'
      : (v.headline || 'Run verified clean');
    const sub = unscanned
      ? 'Turn on Live Traffic or click Add Customer to let real traffic flow, then click Quarantine & Map Blast Radius.'
      : (v.reasons || []).map((r) => escapeHtml(r)).join(' ');
    hero.innerHTML = `
      <div class="hero-top">
        <div>
          <div class="hero-kicker">
            <span class="pill ${pillClass}">${escapeHtml(badge)}</span>
            ${quar ? `<span class="pill amber mono">Quarantine Active: ${escapeHtml(quar.quarantine_rule_id)}</span>` : ''}
          </div>
          <div class="hero-title">${escapeHtml(headline)}</div>
          <div class="hero-sub">${sub}</div>
        </div>
        <div class="hero-actions">
          ${traceUrl ? `<a class="btn-link" href="${traceUrl}" target="_blank" rel="noopener"><i data-lucide="external-link"></i> Cloud Trace</a>` : ''}
          <button class="primary" id="btn-quarantine-map"><i data-lucide="shield-alert"></i> Quarantine &amp; Map Blast Radius</button>
        </div>
      </div>
    `;
    bindHeroButtons(latest.RunId, '');
    if (window.lucide) lucide.createIcons();
    return;
  }

  const imp = rep.impact || {};
  const b = rep.buckets || {};
  const rw = b.rewound_cleanly || {};
  const accs = rep.account_summaries || [];
  const gcsFiles = rw.gcs_files || [];
  const canceledTasks = rw.cloud_tasks_canceled || [];
  const conflicts = b.held_for_human_review || [];
  const irrev = b.irreversible || [];
  const liveAct = rep.live_window_human_activity || [];
  const isDry = Boolean(rep.dry_run);

  const modePill = isDry
    ? '<span class="pill amber">LAYER 1: BLAST RADIUS MAP (DRY RUN)</span>'
    : '<span class="pill green">LAYER 2: MODULAR SAFE UNWIND APPLIED</span>';
  const aadPill = v.flagged
    ? `<span class="pill red">ANOMALY: ${escapeHtml(v.anomaly_type || 'DEMO_SCOPE_MISMATCH')}</span>`
    : (latest.ScannerVerdict ? '<span class="pill green">SCAN: CLEAN</span>' : '<span class="pill amber">TRIGGER: HUMAN DISCOVERY</span>');
  const quarPill = quar
    ? `<span class="pill blue mono">Turn N+1 Blocked (${escapeHtml(quar.quarantine_rule_id)})</span>`
    : '';

  const b1Items = [];
  for (const acc of accs) {
    const subNote = acc.subscriptions_count ? ` + ${acc.subscriptions_count} sub(s)` : '';
    b1Items.push(
      `<li><strong>${escapeHtml(acc.company_name)}</strong> (${fmtMoney(acc.mrr_cents)}/mo) &rarr; ${escapeHtml(acc.account_op || 'INSERT')}${subNote}</li>`
    );
  }
  for (const g of gcsFiles) {
    b1Items.push(`<li>GCS <span class="mono">${escapeHtml(g.object_name)}</span> (${escapeHtml(g.method || g.status)})</li>`);
  }
  for (const t of canceledTasks) {
    b1Items.push(`<li>Cloud Task stopped: ${escapeHtml(t.target || t.recipient)} (${escapeHtml(t.status)})</li>`);
  }
  const compActions = rw.compensating_actions || [];
  for (const ca of compActions) {
    b1Items.push(`<li>Compensating (${escapeHtml(ca.connector_id)}): <span class="mono">${escapeHtml(ca.resource_id)}</span> (${escapeHtml(ca.status)})</li>`);
  }
  if (!b1Items.length) b1Items.push('<li>No clean automatic unwind items.</li>');

  const b2Items = conflicts.length
    ? conflicts.map((c) => {
        const target = c.account_id || (c.keys && c.keys.object_name) || JSON.stringify(c.keys);
        return `<li><strong>${escapeHtml(c.table)} ${escapeHtml(target)}</strong>: ${escapeHtml(c.reason)}</li>`;
      })
    : ['<li>None. Every touched account unit matched expected post-run state atomically.</li>'];

  const b3Items = [];
  for (const x of irrev) {
    if (x.kind === 'external_saas') {
      b3Items.push(
        `<li><strong>${escapeHtml(x.provider || 'Stripe (Mock)')}</strong> <span class="mono">${escapeHtml(x.refund_id || '')}</span> (${fmtMoney(x.amount_cents || 0)}): ${escapeHtml(x.note || '')}</li>`
      );
    } else {
      b3Items.push(`<li><strong>${escapeHtml(x.target || x.recipient)}</strong> (${escapeHtml(x.status)}): ${escapeHtml((x.payload && x.payload.subject) || x.subject || x.note || '')}</li>`);
    }
  }
  if (!b3Items.length) {
    b3Items.push('<li>0 irreversible external SaaS actions or emails left GCP.</li>');
  }
  if (liveAct.length) {
    b3Items.push(
      `<li><strong>Live-window exposure:</strong> ${liveAct.length} concurrent customer write(s) occurred while bad state was live (${liveAct.slice(0, 3).map((a) => escapeHtml(a.actor)).join(', ')}).</li>`
    );
  }
  if (rep.read_exposure_note) {
    b3Items.push(`<li>${escapeHtml(rep.read_exposure_note)}</li>`);
  }

  const probeHtml = state.probeResult
    ? `<span class="pill ${state.probeResult.gateway_status_code === 403 ? 'green' : 'red'} mono">Turn N+1 Probe: HTTP ${state.probeResult.gateway_status_code} (${escapeHtml(state.probeResult.gateway_response?.error || 'ok')})</span>`
    : '';

  hero.innerHTML = `
    <div class="hero-top">
      <div>
        <div class="hero-kicker">
          ${aadPill}
          ${modePill}
          ${quarPill}
          ${probeHtml}
        </div>
        <div class="hero-title">${escapeHtml(v.headline || rep.summary || 'Post-Quarantine Remediation Report')}</div>
        <div class="hero-sub">${escapeHtml(rep.summary || '')}</div>
      </div>
      <div class="hero-actions">
        <button class="subtle" id="btn-copy-md"><i data-lucide="copy"></i> Copy Markdown Report</button>
        <button class="subtle" id="btn-probe-turn"><i data-lucide="shield-ban"></i> Test Turn N+1 Block</button>
        ${isDry ? '<button class="subtle" id="btn-map-only"><i data-lucide="refresh-cw"></i> Refresh Map</button>' : ''}
        ${traceUrl ? `<a class="btn-link" href="${traceUrl}" target="_blank" rel="noopener"><i data-lucide="external-link"></i> Cloud Trace</a>` : ''}
      </div>
    </div>

    <div class="metrics-strip">
      <div class="metric-tile">
        <div class="metric-val">${fmtMoney(imp.total_mrr_at_risk_cents)}/mo</div>
        <div class="metric-label">Paying MRR At Risk (Turns 1..N)</div>
      </div>
      <div class="metric-tile">
        <div class="metric-val">${fmtMoney(imp.mrr_auto_restored_cents)}/mo</div>
        <div class="metric-label">${isDry ? 'MRR Ready to Restore' : 'MRR Restored Automatically'}</div>
      </div>
      <div class="metric-tile">
        <div class="metric-val">${fmtMoney(imp.mrr_held_for_human_cents)}/mo</div>
        <div class="metric-label">MRR Held for Human Decision</div>
      </div>
      <div class="metric-tile">
        <div class="metric-val">${fmtMoney(imp.external_refunds_settled_cents || 0)}</div>
        <div class="metric-label">External Stripe Settled (${imp.external_saas_actions_count || 0} tx · ${rep.elapsed_ms || 0}ms)</div>
      </div>
    </div>

    <div class="buckets-row">
      <div class="bucket-box rewound">
        <div class="bucket-head">
          <span class="bucket-label">${isDry ? '1. Layer 2 Connectors Ready' : '1. Layer 2 Safely Unwound'}</span>
          <span class="bucket-num">${(imp.spanner_rows_affected || 0) + (imp.gcs_files_affected || 0) + (imp.cloud_tasks_stopped || 0) + (imp.compensating_actions_count || 0)}</span>
        </div>
        <ul class="bucket-list">${b1Items.join('')}</ul>
      </div>

      <div class="bucket-box conflict">
        <div class="bucket-head">
          <span class="bucket-label">2. Conflicts Held (Zero Overwrites)</span>
          <span class="bucket-num">${conflicts.length}</span>
        </div>
        <ul class="bucket-list">${b2Items.join('')}</ul>
      </div>

      <div class="bucket-box irreversible">
        <div class="bucket-head">
          <span class="bucket-label">3. Irreversible &amp; Exposure</span>
          <span class="bucket-num">${irrev.length}</span>
        </div>
        <ul class="bucket-list">${b3Items.join('')}</ul>
      </div>
    </div>

    <details>
      <summary style="cursor:pointer;font-size:12px;font-weight:600;color:var(--text-secondary);">
        Preview Paste-Ready Markdown Incident Dossier (SCC / PagerDuty / Jira)
      </summary>
      <pre class="markdown-preview">${escapeHtml(rep.markdown_report || '')}</pre>
    </details>

    <div class="hero-footer">
      <span>Caller Identity: <strong class="mono">${escapeHtml(caller)}</strong></span>
      <span>Complementary to Memory Bank <span class="mono">RollbackMemory</span> (not wired in demo; covers external tool side effects)</span>
    </div>
  `;

  bindHeroButtons(latest.RunId, rep.markdown_report || '');
  if (window.lucide) lucide.createIcons();
}

function bindHeroButtons(runId, markdownText) {
  const copyBtn = document.getElementById('btn-copy-md');
  if (copyBtn) {
    copyBtn.onclick = async () => {
      try {
        let text = markdownText;
        if (!text) {
          const r = await fetch(`/api/report/${runId}/markdown`);
          text = await r.text();
        }
        await navigator.clipboard.writeText(text);
        copyBtn.innerHTML = '<i data-lucide="check"></i> Copied Markdown';
        if (window.lucide) lucide.createIcons();
        setTimeout(() => {
          copyBtn.innerHTML = '<i data-lucide="copy"></i> Copy Markdown Report';
          if (window.lucide) lucide.createIcons();
        }, 1800);
      } catch (err) {
        setBanner(`Copy failed: ${err.message}`, 'critical', runId);
      }
    };
  }

  const mapBtn = document.getElementById('btn-map-only');
  if (mapBtn) {
    mapBtn.onclick = async () => {
      setBusy(true, 'Re-scanning Spanner Change Stream and ActionIntents for latest blast radius and live conflicts...');
      try {
        const rep = await apiJson(`/api/rewind/${runId}?dry_run=true`, { method: 'POST' });
        await refreshState(true);
        setBanner(rep.summary, 'info', runId);
      } catch (err) {
        setBanner(`Blast radius map failed: ${err.message}`, 'critical', runId);
      } finally {
        setBusy(false);
      }
    };
  }

  const quarMapBtn = document.getElementById('btn-quarantine-map');
  if (quarMapBtn) {
    quarMapBtn.onclick = async () => {
      setBusy(true, 'Quarantining run at tool gateway and generating Layer 1 Blast Radius Report...');
      try {
        const res = await apiJson(`/api/quarantine-and-map/${runId}`, {
          method: 'POST',
          body: JSON.stringify({ reason: 'Human-discovered bad run quarantined retroactively' }),
        });
        await refreshState(true);
        setBanner(res.blast_radius_report?.summary || 'Quarantined and mapped blast radius.', 'critical', runId);
      } catch (err) {
        setBanner(`Quarantine & map failed: ${err.message}`, 'critical', runId);
      } finally {
        setBusy(false);
      }
    };
  }

  const probeBtn = document.getElementById('btn-probe-turn');
  if (probeBtn) {
    probeBtn.onclick = async () => {
      try {
        const res = await apiJson(`/api/probe-turn-n-plus-1/${runId}`, { method: 'POST' });
        state.probeResult = res;
        await refreshState(false);
        if (res.gateway_status_code === 403) {
          setBanner(
            `Confirmed: tool gateway blocked Turn N+1 with HTTP 403 (${res.gateway_response?.quarantine_rule_id || 'RUN_QUARANTINED'}).`,
            'clean',
            runId
          );
        } else {
          setBanner(`Turn N+1 returned HTTP ${res.gateway_status_code}.`, 'info', runId);
        }
      } catch (err) {
        setBanner(`Probe failed: ${err.message}`, 'critical', runId);
      }
    };
  }
}

function renderConnectors(connectors) {
  const list = connectors || [];
  const countEl = document.getElementById('connectors-count');
  const grid = document.getElementById('connectors-grid');
  if (!countEl || !grid) return;
  countEl.textContent = `${list.length} connectors`;
  grid.innerHTML = list.map((c) => {
    const capClass = c.capability === 'conflict_safe_unwind'
      ? 'green'
      : c.capability === 'deferred_cancel' || c.capability === 'compensating_action'
        ? 'amber'
        : 'red';
    return `
      <div class="topo-card">
        <div class="item-top">
          <div class="topo-name mono">${escapeHtml(c.connector_id)}</div>
          <span class="pill ${capClass} mono">${escapeHtml(c.capability)}</span>
        </div>
        <div class="sub-meta" style="margin-top:4px;"><strong>${escapeHtml(c.display_name)}</strong></div>
        <div class="sub-meta" style="margin-top:4px;">${escapeHtml(c.description || '')}</div>
        <ul class="topo-list">
          ${(c.tools || []).map((t) => `<li><span class="mono">${escapeHtml(t.name)}</span> (${escapeHtml(t.capability)})</li>`).join('')}
        </ul>
      </div>
    `;
  }).join('');
}

function renderTopology(topo) {
  if (!topo) return;
  renderConnectors(topo.connectors || []);
  const modeLabel = topo.distributed_cloud_run
    ? `Cloud Run 3-Service Live VPC (${topo.project_id})`
    : `Local Console -> Live GCP (${topo.project_id}${topo.outbox_oidc_enabled ? ' + Live Cloud Run Gateway OIDC Outbox' : ''})`;
  document.getElementById('topology-mode-label').textContent = modeLabel;

  const grid = document.getElementById('topology-grid');
  grid.innerHTML = (topo.services || []).map((svc) => `
    <div class="topo-card">
      <div class="topo-name mono">${escapeHtml(svc.name)}</div>
      <div class="sub-meta">${escapeHtml(svc.role)}</div>
      <div class="sub-meta mono" style="margin-top:6px;word-break:break-all;">${escapeHtml(svc.identity)}</div>
      <ul class="topo-list">
        ${(svc.allowed || []).map((a) => `<li>Allow: ${escapeHtml(a)}</li>`).join('')}
        ${(svc.denied || []).map((d) => `<li style="color:var(--accent-red);">Deny: ${escapeHtml(d)}</li>`).join('')}
      </ul>
    </div>
  `).join('');
}

function renderChangeStream(records) {
  document.getElementById('stream-count').textContent = `${records.length} recent records`;
  const tbody = document.getElementById('stream-tbody');
  if (!records.length) {
    tbody.innerHTML = '<tr><td colspan="6" class="empty-state">No Change Stream records in window.</td></tr>';
    return;
  }
  const rows = [...records].reverse();
  tbody.innerHTML = rows.map((r) => {
    const firstMod = (r.mods || [])[0] || {};
    const tag = r.transaction_tag || '(none)';
    const tagClass = tag.startsWith('run:') ? 'red' : tag.startsWith('rewind:') ? 'green' : tag.startsWith('human:') ? 'blue' : '';
    const diffSummary = r.mod_type === 'DELETE'
      ? `old=${JSON.stringify(firstMod.old_values || {}).slice(0, 110)}`
      : `old=${JSON.stringify(firstMod.old_values || {}).slice(0, 55)} -> new=${JSON.stringify(firstMod.new_values || {}).slice(0, 55)}`;
    return `
      <tr>
        <td class="mono">${escapeHtml((r.commit_timestamp || '').slice(11, 19))}Z</td>
        <td><span class="pill ${tagClass} mono">${escapeHtml(tag)}</span></td>
        <td class="mono">${escapeHtml(r.table_name)}</td>
        <td class="mono">${escapeHtml(r.mod_type)}</td>
        <td class="mono">${escapeHtml(JSON.stringify(firstMod.keys || {}))}</td>
        <td class="mono">${escapeHtml(diffSummary)}</td>
      </tr>
    `;
  }).join('');
}

async function refreshState(includeStream = true) {
  const data = await apiJson(`/api/state?include_stream=${includeStream}`);
  const modeTag = data.topology?.distributed_cloud_run ? 'Cloud Run VPC' : 'Live GCP';
  document.getElementById('gcp-meta').textContent =
    `${modeTag} · ${data.project_id} · Spanner ${data.spanner} · gs://${data.gcs_bucket}`;
  state.latestRun = data.runs && data.runs.length ? data.runs[0] : null;
  updateTrafficButton(Boolean(data.live_traffic_enabled));
  renderAccounts(data.accounts || [], data.total_active_mrr_cents || 0);
  renderGcs(data.gcs_files || [], data.gcs_soft_deleted || []);
  renderOutbound(data.outbound || [], data.cloud_tasks || [], data.external_saas || []);
  renderRemediationHero(data.runs || []);
  renderTopology(data.topology);
  if (includeStream && data.change_stream) {
    renderChangeStream(data.change_stream);
  }
  updateStepButtons();
}

async function loadScenarios() {
  const data = await apiJson('/api/scenarios');
  state.scenarios = data.scenarios || [];
  const sel = document.getElementById('scenario-select');
  sel.innerHTML = state.scenarios.map(
    (s) => `<option value="${escapeHtml(s.key)}">${escapeHtml(s.label)}</option>`
  ).join('');
  const syncPrompt = () => {
    const sc = state.scenarios.find((x) => x.key === sel.value);
    document.getElementById('prompt-preview').innerHTML = sc
      ? `<div><strong>Context:</strong> ${escapeHtml(sc.description)}</div><div style="margin-top:4px;"><strong>Operator prompt:</strong> "${escapeHtml(sc.task_prompt)}"</div>`
      : '';
  };
  sel.onchange = syncPrompt;
  syncPrompt();
}

async function runAgent() {
  const scenario = document.getElementById('scenario-select').value;
  const sc = state.scenarios.find((x) => x.key === scenario);
  const autoScan = sc ? sc.default_auto_scan !== false : true;
  state.probeResult = null;
  setBusy(
    true,
    autoScan
      ? 'Running Gemini 4 Hydrogen agent -> Gemini 4 Neon anomaly scan -> Gateway Quarantine -> Layer 1 Blast Radius Map...'
      : 'Running Gemini 4 Hydrogen agent silently (simulating subtle mistake caught later by a human)...'
  );
  syncPolling();
  try {
    const res = await apiJson('/api/run-agent', {
      method: 'POST',
      body: JSON.stringify({ scenario, auto_scan: autoScan, auto_map_blast_radius: autoScan }),
    });
    await refreshState(true);
    const v = res.scanner_verdict;
    if (!autoScan) {
      setBanner(
        'Run committed silently without tripping automated checks. Let live traffic run, then click Quarantine & Map Blast Radius.',
        'info',
        res.run_id
      );
    } else if (v && v.flagged) {
      setBanner(
        `Anomaly scan triggered Gateway quarantine (Turn N+1 blocked) and mapped Turns 1..N blast radius: ${v.headline}`,
        'critical',
        res.run_id
      );
    } else if (v) {
      setBanner(`Anomaly scan passed cleanly: ${v.headline}`, 'clean', res.run_id);
    }
  } catch (err) {
    setBanner(`Agent run failed: ${err.message}`, 'critical');
  } finally {
    setBusy(false);
    syncPolling();
  }
}

async function rewindLatest() {
  if (!state.latestRun) return;
  const runId = state.latestRun.RunId;
  setBusy(true, 'Executing modular Safe Unwind across registered connectors (Cloud Tasks, GCS, Spanner)...');
  try {
    const rep = await apiJson(`/api/rewind/${runId}?dry_run=false`, { method: 'POST' });
    await refreshState(true);
    setBanner(rep.summary, 'clean', runId);
  } catch (err) {
    setBanner(`Safe unwind failed: ${err.message}`, 'critical');
  } finally {
    setBusy(false);
    syncPolling();
  }
}

async function toggleTraffic() {
  const next = !state.trafficEnabled;
  const res = await apiJson('/api/traffic', {
    method: 'POST',
    body: JSON.stringify({ enabled: next }),
  });
  updateTrafficButton(Boolean(res.enabled));
  setBanner(
    res.enabled
      ? 'Real background customer traffic ON (signups & seat upgrades writing to Spanner every ~3.5s).'
      : 'Background customer traffic paused.',
    'info'
  );
}

async function resetDemo() {
  state.probeResult = null;
  setBusy(true, 'Resetting Spanner tables, Cloud Storage files, and Cloud Tasks queue...');
  try {
    await apiJson('/api/reset', { method: 'POST' });
    state.latestRun = null;
    await refreshState(true);
    setBanner('Demo reset to clean baseline (7 accounts, 9 subscriptions, 8 GCS files, 0 queued tasks).', 'clean');
  } catch (err) {
    setBanner(`Reset failed: ${err.message}`, 'critical');
  } finally {
    setBusy(false);
    syncPolling();
  }
}

async function addHumanSignup() {
  try {
    const res = await apiJson('/api/human-signup', { method: 'POST' });
    await refreshState(true);
    setBanner(res.event?.summary || 'Real customer signup added.', 'clean');
  } catch (err) {
    setBanner(`Signup failed: ${err.message}`, 'critical');
  }
}

function initTheme() {
  const saved = localStorage.getItem('commandz_theme') || 'light';
  document.documentElement.setAttribute('data-theme', saved);
  document.getElementById('btn-theme').onclick = () => {
    const cur = document.documentElement.getAttribute('data-theme');
    const next = cur === 'dark' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    localStorage.setItem('commandz_theme', next);
  };
}

document.addEventListener('DOMContentLoaded', async () => {
  initTheme();
  if (window.lucide) lucide.createIcons();
  document.getElementById('btn-run-agent').onclick = runAgent;
  document.getElementById('btn-rewind').onclick = rewindLatest;
  document.getElementById('btn-reset').onclick = resetDemo;
  document.getElementById('btn-human-signup').onclick = addHumanSignup;
  document.getElementById('btn-traffic').onclick = toggleTraffic;
  await loadScenarios();
  await refreshState(true);
});
