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
(function () {
  "use strict";

  const DEFAULT_MODEL = "Gemini 3.8 Flash";
  const KEEP_INTENT_RE = /\b(?:keep|keeps|keeping|kept|more\s+like|like\s+(?:it|them|this|these)|preserve|preserving|lock|locking|retain|retaining|regenerate\s+(?:the\s+)?(?:rest|others|remaining)|replace\s+(?:the\s+)?(?:rest|others|remaining)|redo\s+(?:the\s+)?(?:rest|others|remaining)|inspired\s+by|similar\s+to|favorites?|favourites?|keepers?)\b/i;
  const NEXT_GEN_RE = /\b(?:new\s+generation|next\s+gen(?:eration)?|gen\s*([2-9]))\b/i;

  const PRESET_SPECS = {
    "1x1": { cols: 1, rows: 1, count: 1, autoDefault: false },
    "2x2": { cols: 2, rows: 2, count: 4, autoDefault: false },
    "3x2": { cols: 3, rows: 2, count: 6, autoDefault: false },
    "8":   { cols: 4, rows: 2, count: 8, autoDefault: true },
    "3x3": { cols: 3, rows: 3, count: 9, autoDefault: false },
    "4x3": { cols: 4, rows: 3, count: 12, autoDefault: false },
    "4x4": { cols: 4, rows: 4, count: 16, autoDefault: false }
  };

  const DENSITY_PX = { S: 210, M: 300, L: 420 };
  const VIRTUAL_SITE_W = 1120;

  const state = {
    serverData: null,
    layout: "studio",
    gridOverride: null,
    autoFit: false,
    density: "M",
    cardMinPx: 300,
    genIndex: 0,
    lightboxKey: null,
    pinned: [],
    notes: {},
    localReplies: [],
    lastSentFormatted: "",
    lastSent: null,
    selectedModel: DEFAULT_MODEL,
    attachments: [],
    renderedSig: {},
    hadInitialLoad: false
  };

  let attSeq = 0;
  const lastSentBarEl = document.getElementById("lastSentBar");
  const dockAttachmentStripEl = document.getElementById("dockAttachmentStrip");
  const micBtnEl = document.getElementById("micBtn");
  const attachBtnEl = document.getElementById("attachBtn");
  const dockFileInputEl = document.getElementById("dockFileInput");
  const voiceAudioInputEl = document.getElementById("voiceAudioInput");
  const micFallbackTooltipEl = document.getElementById("micFallbackTooltip");
  const dockModelSelectEl = document.getElementById("dockModelSelect");
  const queueReplyBtnEl = document.getElementById("queueReplyBtn");
  const generalReplyDockEl = document.getElementById("generalReplyDock");

  const voiceState = {
    recording: false,
    stream: null,
    recorder: null,
    chunks: [],
    startedAtMs: 0,
    timerId: null,
    fallbackTimerId: null
  };

  const bottomPromptEl = document.getElementById("bottomPromptInput");
  const mentionPopoverEl = document.getElementById("mentionPopover");
  const AUTO_SINGLE_SUFFIX = "Keep this and give me more like it";
  const AUTO_MULTI_SUFFIX = "Keep these and give me more like them";
  let userEditedLatch = false;
  const mentionState = {
    open: false,
    query: "",
    candidates: [],
    activeKey: null,
    rangeInfo: null,
    dismissedSig: null,
    isComposing: false
  };

  const agentStatusBarEl = document.getElementById("agentStatusBar");
  const agentWorkerDrawerEl = document.getElementById("agentWorkerDrawer");
  const workerState = {
    seq: -1,
    drawerOpen: false,
    clockOffsetMs: 0,
    timerId: null,
    justDoneSet: new Set(),
    justDoneTimers: {},
    prevDoneKeys: new Set(),
    data: null
  };

  function cleanCopy(raw) {
    return String(raw || "")
      .replace(/\u2014/g, "-")
      .replace(/;/g, ",")
      .replace(/!/g, "")
      .replace(/[\u2605\u2606]/g, "");
  }

  function escapeHtml(raw) {
    return cleanCopy(raw)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function dimsForCount(count) {
    const n = Math.max(1, Math.min(16, Number(count) || 16));
    if (n === 1) return { cols: 1, rows: 1, count: 1, preset: "1x1" };
    if (n === 2) return { cols: 2, rows: 1, count: 2, preset: "2x1" };
    if (n === 3) return { cols: 3, rows: 1, count: 3, preset: "3x1" };
    if (n === 4) return { cols: 2, rows: 2, count: 4, preset: "2x2" };
    if (n <= 6) return { cols: 3, rows: 2, count: n, preset: "3x2" };
    if (n <= 8) return { cols: 4, rows: 2, count: n, preset: "8" };
    if (n === 9) return { cols: 3, rows: 3, count: 9, preset: "3x3" };
    if (n <= 12) return { cols: 4, rows: 3, count: n, preset: "4x3" };
    return { cols: 4, rows: 4, count: n, preset: "4x4" };
  }

  function currentGenObj() {
    const gens = (state.serverData && state.serverData.generations) || [];
    if (!gens.length) {
      return { gen: 1, label: "Gen 1", summary: "16 Variations", count: 16, cells: [] };
    }
    if (state.genIndex >= gens.length) {
      state.genIndex = gens.length - 1;
    }
    return gens[state.genIndex];
  }

  function activeSpec() {
    const g = currentGenObj();
    if (state.gridOverride && PRESET_SPECS[state.gridOverride]) {
      const p = PRESET_SPECS[state.gridOverride];
      return { cols: p.cols, rows: p.rows, count: p.count, preset: state.gridOverride };
    }
    return dimsForCount(g.count || g.cells.length || 16);
  }

  function findCellByKey(key) {
    const gens = (state.serverData && state.serverData.generations) || [];
    for (const g of gens) {
      for (const c of g.cells) {
        if (c.key === key) {
          return { gen: g.gen, cell: c };
        }
      }
    }
    return null;
  }

  function visibleCells() {
    const g = currentGenObj();
    const spec = activeSpec();
    const slice = g.cells.slice(0, spec.count);
    const out = slice.map((c, idx) => ({
      ...c,
      v_alias: c.v_alias || ("v" + (idx + 1)),
      accent: c.accent || ""
    }));
    const letters = "ABCDEFGHIJKLMNOP";
    while (out.length < spec.count) {
      const idx = out.length;
      const letter = letters[idx];
      const key = String(g.gen) + letter;
      out.push({
        key,
        gen: g.gen,
        letter,
        v_alias: "v" + (idx + 1),
        name: "Variation " + key,
        accent: "",
        kind: "html",
        status: "pending",
        lineage: "Gen " + g.gen + " seed",
        revision: 0,
        mtime_ns: 0,
        preview_url: "/sites/" + key + "/",
        open_url: "/sites/" + key + "/"
      });
    }
    return out;
  }

  function scaleAllIframes() {
    document.querySelectorAll(".tile-art-wrap").forEach((wrap) => {
      const ifr = wrap.querySelector("iframe.cell-iframe:not(.svg-frame)");
      if (!ifr) return;
      const w = wrap.clientWidth || 280;
      const h = wrap.clientHeight || 150;
      const scale = w / VIRTUAL_SITE_W;
      ifr.style.width = VIRTUAL_SITE_W + "px";
      ifr.style.height = Math.max(420, Math.round(h / scale)) + "px";
      ifr.style.transform = "scale(" + scale.toFixed(4) + ")";
    });
  }

  function syncTimingBadge() {
    const badgeEl = document.getElementById("splitTimingBadge");
    if (!badgeEl) return;
    const d = workerState.data;
    const phase = (d && d.phase) || "idle";
    if (phase === "planning" || phase === "working") {
      const workers = (d && Array.isArray(d.workers)) ? d.workers : [];
      const doneCnt = workers.filter((w) => String(w.status || "").toUpperCase() === "DONE").length;
      const totalCnt = workers.length || (d.targets && d.targets.length) || 0;
      const orchMsg = cleanCopy((d.orchestrator && d.orchestrator.message) || "");
      const progress = totalCnt > 0 ? `${doneCnt}/${totalCnt} done` : "";
      if (orchMsg) {
        badgeEl.textContent = progress && !orchMsg.includes("done") ? `${orchMsg} · ${progress}` : orchMsg;
      } else {
        badgeEl.textContent = progress ? `Live Build Running · ${progress}` : "Live Build Running";
      }
      badgeEl.classList.add("running");
      return;
    }
    if (state.serverData) {
      const timing = state.serverData.timing || {};
      badgeEl.textContent = cleanCopy(timing.badge_text || "Studio Sheet Ready");
      badgeEl.classList.toggle("running", state.serverData.status === "running");
    }
  }

  function syncTopChrome() {
    document.body.className = "layout-" + state.layout;
    document.documentElement.style.setProperty("--card-min", state.cardMinPx + "px");

    document.querySelectorAll("[data-layout]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.layout === state.layout);
    });

    const spec = activeSpec();
    document.querySelectorAll("[data-grid]").forEach((btn) => {
      btn.classList.toggle("active", !state.autoFit && btn.dataset.grid === spec.preset);
    });

    document.getElementById("autoFitToggleBtn").classList.toggle("active", state.autoFit);
    document.querySelectorAll("[data-density]").forEach((btn) => {
      btn.classList.toggle("active", state.autoFit && btn.dataset.density === state.density);
    });

    if (state.serverData) {
      document.getElementById("brandTopicLabel").textContent = cleanCopy(state.serverData.topic || "Studio Sheet");
    }
    syncTimingBadge();
  }

  function renderSubbarAndGenTabs() {
    const gens = (state.serverData && state.serverData.generations) || [];
    const topic = cleanCopy((state.serverData && state.serverData.topic) || "Parallel Design Exploration");
    const tabsEl = document.getElementById("topGenTabs");
    const genHtml = gens.length > 1
      ? gens.map((g, idx) => {
          const activeCls = idx === state.genIndex ? "active" : "";
          const readyCnt = Number(g.ready_count || 0);
          const totalCnt = Number(g.count || (g.cells && g.cells.length) || 0);
          const keptCnt = Number(g.kept_count || (Array.isArray(g.kept_keys) ? g.kept_keys.length : 0) || 0);
          const summary = keptCnt > 0
            ? `${readyCnt}/${totalCnt} · ${keptCnt} kept`
            : cleanCopy(g.summary || `${readyCnt}/${totalCnt}`);
          return `<button class="gen-tab ${activeCls}" data-gen-idx="${idx}" data-gen-num="${g.gen}" type="button">
            <span>${escapeHtml(g.label)}</span>
            <span class="gen-tab-lineage">${escapeHtml(summary)}</span>
          </button>`;
        }).join("")
      : "";
    tabsEl.innerHTML = `<span class="prompt-pill"><span class="prompt-label">Prompt</span><span class="prompt-text" id="promptTopicText">${escapeHtml(topic)}</span></span>${genHtml}`;

    tabsEl.querySelectorAll("[data-gen-idx]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextIdx = Number(btn.dataset.genIdx);
        if (nextIdx === state.genIndex) return;
        state.genIndex = nextIdx;
        renderAll(false);
      });
    });

    const metaEl = document.getElementById("topMetaSummary");
    metaEl.innerHTML = state.lastSentFormatted
      ? `<span class="meta-chip sent">↳ Main thread: ${escapeHtml(state.lastSentFormatted)}</span>`
      : "";
  }

  function buildCellUnitElement(cell, animateArrival) {
    const key = cell.key;
    const unit = document.createElement("div");
    unit.className = "cell-unit";
    unit.dataset.cellUnit = key;
    const selectedSet = new Set(extractOrderedTaggedKeys());
    const isSelected = selectedSet.has(key);

    if (cell.status === "pending" || cell.status === "streaming") {
      const statusWord = cell.status === "streaming" ? "Streaming HTML..." : "Generating variation...";
      const workerIdx = ("ABCDEFGHIJKLMNOP".indexOf(cell.letter || "A") % 8) + 1;
      unit.innerHTML = `<div class="tile ${isSelected ? "selected" : ""}" data-tile-key="${escapeHtml(key)}" aria-selected="${isSelected ? "true" : "false"}">
        <div class="skeleton-box">
          <div class="skel-top"><span>${escapeHtml(key)}</span><span class="skel-worker">Flash worker #${workerIdx}</span></div>
          <div class="skel-bars"><div class="skel-bar" style="width:72%"></div><div class="skel-bar" style="width:50%"></div></div>
          <div class="skeleton-label">${escapeHtml(statusWord)}</div>
        </div>
      </div>`;
      bindCellUnitEvents(unit, cell);
      return unit;
    }

    if (cell.status === "error") {
      unit.innerHTML = `<div class="tile ${isSelected ? "selected" : ""}" data-tile-key="${escapeHtml(key)}" aria-selected="${isSelected ? "true" : "false"}">
        <div class="error-slot-box">
          <div>${escapeHtml(key)} · retry pending</div>
          <div>${escapeHtml(cell.error || "Worker recovering")}</div>
        </div>
      </div>`;
      bindCellUnitEvents(unit, cell);
      return unit;
    }

    const isPinned = state.pinned.includes(key);
    const classes = [
      "tile",
      animateArrival ? "pop-finished" : "",
      isSelected ? "selected" : ""
    ].filter(Boolean).join(" ");

    const lineageHtml = (cell.gen > 1 || cell.parent || cell.kept || cell.carried_over)
      ? `<span class="tile-lineage-badge">${escapeHtml(cell.lineage)}</span>`
      : "";

    const isSvg = cell.kind === "svg";
    const iframeCls = isSvg ? "cell-iframe svg-frame" : "cell-iframe";

    unit.innerHTML = `<article class="${classes}" data-tile-key="${escapeHtml(key)}" data-just-arrived="${animateArrival ? "1" : "0"}" aria-selected="${isSelected ? "true" : "false"}" title="${escapeHtml(key)} · ${escapeHtml(cell.name)}">
      <div class="tile-ambient-halo" aria-hidden="true"></div>
      <div class="tile-top-bar">
        <div class="badge-cluster">
          <span class="tile-id-badge"><span class="tile-code">${escapeHtml(key)}</span></span>
          ${lineageHtml}
        </div>
        <div class="tile-actions">
          <button class="icon-pill pin-btn-only ${isPinned ? "active-pin" : ""}" data-act-pin="${escapeHtml(key)}" type="button" title="Pin ${escapeHtml(key)} to Keepers">
            📌
          </button>
          <a class="icon-pill" data-act-open="${escapeHtml(key)}" href="${escapeHtml(cell.open_url || cell.preview_url)}" target="_blank" rel="noopener" title="Open ${escapeHtml(key)} in new tab">↗</a>
          <button class="icon-pill" data-act-zoom="${escapeHtml(key)}" type="button" title="Expand ${escapeHtml(key)} · ${escapeHtml(cell.name)}">⤢</button>
          <span class="kept-pill" data-kept-badge="${escapeHtml(key)}" aria-hidden="true">✓ Kept</span>
          <span class="sel-pill" data-select-check="${escapeHtml(key)}" aria-hidden="true">✓<span class="sel-word"> Tagged</span></span>
        </div>
      </div>
      <div class="tile-art-wrap">
        <iframe class="${iframeCls}" src="${escapeHtml(cell.preview_url)}" loading="eager" title="Preview ${escapeHtml(key)}"></iframe>
      </div>
    </article>`;

    if (animateArrival) {
      setTimeout(() => {
        const tileEl = unit.querySelector("[data-tile-key]");
        if (tileEl) {
          tileEl.classList.remove("pop-finished");
        }
      }, 1900);
    }

    bindCellUnitEvents(unit, cell);
    return unit;
  }

  function bindCellUnitEvents(unit, cell) {
    const key = cell.key;
    const tile = unit.querySelector("[data-tile-key]");
    if (tile) {
      tile.addEventListener("click", () => {
        toggleCardSelection(key);
      });
    }

    const openLink = unit.querySelector("[data-act-open]");
    if (openLink) {
      openLink.addEventListener("click", (ev) => {
        ev.stopPropagation();
      });
    }

    const pinBtn = unit.querySelector("[data-act-pin]");
    if (pinBtn) {
      pinBtn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        togglePin(key);
      });
    }

    const zoomBtn = unit.querySelector("[data-act-zoom]");
    if (zoomBtn) {
      zoomBtn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        openLightbox(key);
      });
    }
  }

  function syncGridLayoutStyles(grid, spec) {
    const isNarrowMobile = window.innerWidth <= 560;
    if (state.autoFit) {
      grid.style.gridTemplateColumns = "repeat(auto-fill, minmax(min(100%, var(--card-min)), 1fr))";
      grid.style.gridTemplateRows = "none";
      grid.style.gridAutoRows = "minmax(168px, 1fr)";
    } else if (isNarrowMobile && spec.cols > 2) {
      const mCols = 2;
      const mRows = Math.ceil(spec.count / mCols);
      grid.style.gridTemplateColumns = `repeat(${mCols}, minmax(0, 1fr))`;
      grid.style.gridTemplateRows = `repeat(${mRows}, minmax(118px, 1fr))`;
      grid.style.gridAutoRows = "";
    } else {
      const rowMin = isNarrowMobile ? "118px" : "0";
      grid.style.gridTemplateColumns = `repeat(${spec.cols}, minmax(0, 1fr))`;
      grid.style.gridTemplateRows = `repeat(${spec.rows}, minmax(${rowMin}, 1fr))`;
      grid.style.gridAutoRows = "";
    }
  }

  function renderGridIncremental(allowPopAnimation) {
    const grid = document.getElementById("designGrid");
    const spec = activeSpec();
    const cells = visibleCells();
    syncGridLayoutStyles(grid, spec);

    // Slot-by-slot reconciliation preserves mounted kept iframes IN PLACE across Gen 1 -> Gen 2 switches
    // and SSE ticks so unchanged cards never reload or flicker white.
    while (grid.children.length > cells.length) {
      const stale = grid.lastElementChild;
      if (stale && stale.dataset && stale.dataset.cellUnit) {
        delete state.renderedSig[stale.dataset.cellUnit];
      }
      if (stale) stale.remove();
    }

    cells.forEach((cell, idx) => {
      const sig = `${cell.status}:${cell.mtime_ns}:${cell.revision}:${cell.name}:${cell.error || ""}`;
      const prevSig = state.renderedSig[cell.key];
      const existingAtSlot = grid.children[idx] || null;
      const sameKeyAtSlot = Boolean(existingAtSlot && existingAtSlot.dataset && existingAtSlot.dataset.cellUnit === cell.key);

      if (sameKeyAtSlot && prevSig === sig) {
        // Keep the existing iframe untouched; only update lightweight lineage badge text if needed.
        const showLineage = Boolean(cell.gen > 1 || cell.parent || cell.kept || cell.carried_over);
        let linEl = existingAtSlot.querySelector(".tile-lineage-badge");
        if (showLineage && cell.lineage) {
          if (!linEl) {
            const cluster = existingAtSlot.querySelector(".badge-cluster");
            if (cluster) {
              linEl = document.createElement("span");
              linEl.className = "tile-lineage-badge";
              cluster.appendChild(linEl);
            }
          }
          if (linEl && linEl.textContent !== cleanCopy(cell.lineage)) {
            linEl.textContent = cleanCopy(cell.lineage);
          }
        } else if (linEl && !showLineage) {
          linEl.remove();
        }
        return;
      }

      const shouldAnimate = Boolean(
        allowPopAnimation &&
        cell.status === "ready" &&
        (!sameKeyAtSlot ? !cell.carried_over : true)
      );
      const fresh = buildCellUnitElement(cell, shouldAnimate);
      if (existingAtSlot) {
        if (existingAtSlot.dataset && existingAtSlot.dataset.cellUnit && existingAtSlot.dataset.cellUnit !== cell.key) {
          delete state.renderedSig[existingAtSlot.dataset.cellUnit];
        }
        existingAtSlot.replaceWith(fresh);
      } else {
        grid.appendChild(fresh);
      }
      state.renderedSig[cell.key] = sig;
    });

    syncSelectionAndBottomBar();
    syncWorkerOverlays();
    requestAnimationFrame(scaleAllIframes);
  }

  function syncCardSelectionClasses() {
    const selectedSet = new Set(extractOrderedTaggedKeys());
    document.querySelectorAll("#designGrid [data-tile-key]").forEach((tile) => {
      const isSelected = selectedSet.has(tile.dataset.tileKey);
      tile.classList.toggle("selected", isSelected);
      tile.classList.toggle("tagged", isSelected);
      tile.setAttribute("aria-selected", isSelected ? "true" : "false");
    });
  }

  function syncSelectionAndBottomBar() {
    syncCardSelectionClasses();
    renderBottomBar();
    renderSplitRail();
    renderKeepersShelf();
  }

  function renderKeepersShelf() {
    const strip = document.getElementById("keepersStrip");
    const badge = document.getElementById("keeperCountBadge");
    badge.textContent = "(" + state.pinned.length + ")";
    if (!state.pinned.length) {
      strip.innerHTML = `<span style="color:var(--muted);font-size:11.5px">Click 📌 on any cell to pin keepers across generations for side-by-side comparison.</span>`;
      return;
    }
    strip.innerHTML = state.pinned.map((key) => {
      const found = findCellByKey(key);
      const nm = found ? found.cell.name : key;
      return `<div class="keeper-card" data-keeper-zoom="${escapeHtml(key)}">
        <span class="tile-code">${escapeHtml(key)}</span>
        <span>${escapeHtml(nm)}</span>
        <button class="keeper-unpin" data-unpin="${escapeHtml(key)}" type="button" title="Unpin ${escapeHtml(key)}">×</button>
      </div>`;
    }).join("");

    strip.querySelectorAll("[data-unpin]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        togglePin(btn.dataset.unpin);
      });
    });
    strip.querySelectorAll("[data-keeper-zoom]").forEach((el) => {
      el.addEventListener("click", () => openLightbox(el.dataset.keeperZoom));
    });
  }

  function renderSplitRail() {
    const gens = (state.serverData && state.serverData.generations) || [];
    const curGen = currentGenObj();
    const selKeys = extractOrderedTaggedKeys();
    document.getElementById("railActiveGenBadge").textContent = "Gen " + curGen.gen;
    if (selKeys.length > 0) {
      const atList = selKeys.map((k) => "@" + k);
      document.getElementById("railSelectedLabel").textContent = atList.length <= 2
        ? atList.join(", ")
        : `${atList.slice(0, 2).join(", ")} +${atList.length - 2}`;
    } else {
      document.getElementById("railSelectedLabel").textContent = "Click cards";
    }

    const tree = document.getElementById("railGenTree");
    tree.innerHTML = gens.map((g, idx) => {
      const activeCls = idx === state.genIndex ? "active" : "";
      const lastL = "ABCDEFGHIJKLMNOP"[Math.max(0, g.count - 1)];
      return `<button class="tree-node ${activeCls}" data-rail-gen="${idx}" type="button">
        <div class="tree-node-top">
          <span>${escapeHtml(g.label)}</span>
          <span style="font-family:var(--font-mono);font-size:10.5px;color:var(--muted)">${g.ready_count || 0}/${g.count}</span>
        </div>
        <div class="tree-node-sub">${g.gen}A..${g.gen}${lastL} · ${escapeHtml(g.summary)}</div>
      </button>`;
    }).join("");

    tree.querySelectorAll("[data-rail-gen]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextIdx = Number(btn.dataset.railGen);
        if (nextIdx === state.genIndex) return;
        state.genIndex = nextIdx;
        renderAll(false);
      });
    });

    const mergedReplies = state.localReplies.length
      ? state.localReplies
      : ((state.serverData && state.serverData.recent_replies) || []);
    const noteList = document.getElementById("railNoteList");
    noteList.innerHTML = mergedReplies.slice(0, 6).map((r) => {
      return `<div class="rail-note-chip" title="${escapeHtml(r.formatted)}">↳ ${escapeHtml(r.formatted)}</div>`;
    }).join("") || `<span style="color:var(--muted);font-size:11px">Click cards to tag @1A-@1P and message the main thread</span>`;
  }

  function serializeNodeContents(root) {
    let out = "";
    root.childNodes.forEach((node) => {
      if (node.nodeType === Node.TEXT_NODE) {
        out += (node.nodeValue || "").replace(/\u00a0/g, " ");
      } else if (node.nodeType === Node.ELEMENT_NODE) {
        const el = node;
        if (el.dataset && el.dataset.mentionKey) {
          out += "@" + el.dataset.mentionKey;
        } else if (el.tagName !== "BR") {
          out += serializeNodeContents(el);
        }
      }
    });
    return out;
  }

  function serializeBottomPrompt() {
    if (!bottomPromptEl) return "";
    return serializeNodeContents(bottomPromptEl);
  }

  function normPrompt(s) {
    return String(s || "")
      .replace(/[\u200B-\u200D\uFEFF]/g, "")
      .replace(/[\u00a0\s]+/g, " ")
      .trim();
  }

  function buildAutoPrompt(keys) {
    const cleanKeys = Array.isArray(keys) ? keys.filter(Boolean) : [];
    if (!cleanKeys.length) return "";
    const prefix = cleanKeys.map((k) => "@" + k).join(" ");
    const suffix = cleanKeys.length === 1 ? AUTO_SINGLE_SUFFIX : AUTO_MULTI_SUFFIX;
    return prefix + " " + suffix;
  }

  function isAutoGeneratedPrompt(keysOpt) {
    if (userEditedLatch) return false;
    const keys = Array.isArray(keysOpt) ? keysOpt : extractOrderedTaggedKeys();
    if (!keys.length) return false;
    return normPrompt(serializeBottomPrompt()) === normPrompt(buildAutoPrompt(keys));
  }

  function wasEmptyOrAutoState() {
    if (userEditedLatch) return false;
    if (normPrompt(serializeBottomPrompt()) === "") return true;
    return isAutoGeneratedPrompt();
  }

  function syncBottomPromptEmptyFlag() {
    if (!bottomPromptEl) return;
    const norm = normPrompt(serializeBottomPrompt());
    if (!norm) {
      userEditedLatch = false;
      if (bottomPromptEl.innerHTML !== "") {
        bottomPromptEl.innerHTML = "";
      }
      bottomPromptEl.dataset.empty = "true";
      bottomPromptEl.dataset.promptOwner = "empty";
    } else {
      bottomPromptEl.dataset.empty = "false";
      bottomPromptEl.dataset.promptOwner = isAutoGeneratedPrompt() ? "auto" : "user";
    }
  }

  function resolveSingleTagToken(rawToken, hasAtPrefix) {
    const tok = String(rawToken || "").trim().toUpperCase();
    if (!tok) return null;
    if (/^[1-9][A-P]$/.test(tok)) {
      if (hasAtPrefix) {
        return tok;
      }
      const genNum = Number(tok[0]);
      const gens = (state.serverData && state.serverData.generations) || [{ gen: 1 }];
      if (gens.some((g) => g.gen === genNum)) {
        return tok;
      }
      return null;
    }
    const vMatch = tok.match(/^V(1[0-6]|[1-9])$/);
    if (vMatch && hasAtPrefix) {
      const idx = Number(vMatch[1]) - 1;
      const cells = visibleCells();
      if (idx >= 0 && idx < cells.length) {
        return cells[idx].key;
      }
      const g = currentGenObj();
      return String(g.gen) + "ABCDEFGHIJKLMNOP"[idx];
    }
    return null;
  }

  function extractOrderedTaggedKeys(rawText) {
    const seen = [];
    const pushUnique = (k) => {
      if (k && !seen.includes(k)) seen.push(k);
    };
    const scanText = (txt) => {
      const re = /(?:^|[\s,([{\-"'])(@?)([1-9][A-P]|V(?:1[0-6]|[1-9]))\b/gi;
      let m;
      while ((m = re.exec(txt)) !== null) {
        const resolved = resolveSingleTagToken(m[2], Boolean(m[1]));
        pushUnique(resolved);
      }
    };
    if (rawText !== undefined) {
      scanText(String(rawText || ""));
      return seen;
    }
    if (!bottomPromptEl) return seen;
    const walk = (root) => {
      root.childNodes.forEach((node) => {
        if (node.nodeType === Node.TEXT_NODE) {
          scanText((node.nodeValue || "").replace(/\u00a0/g, " "));
        } else if (node.nodeType === Node.ELEMENT_NODE) {
          if (node.dataset && node.dataset.mentionKey) {
            pushUnique(node.dataset.mentionKey);
          } else if (node.tagName !== "BR") {
            walk(node);
          }
        }
      });
    };
    walk(bottomPromptEl);
    return seen;
  }

  function createMentionPillSpan(key) {
    const pill = document.createElement("span");
    pill.className = "mention-pill";
    pill.contentEditable = "false";
    pill.dataset.mentionKey = key;
    pill.innerHTML = `<span class="at-glyph">@</span>${escapeHtml(key)}`;
    return pill;
  }

  function buildPromptFragmentFromText(rawText) {
    const frag = document.createDocumentFragment();
    const str = String(rawText || "").replace(/[\r\n]+/g, " ");
    const re = /(@)([1-9][A-P]|V(?:1[0-6]|[1-9]))\b/gi;
    let lastIdx = 0;
    let m;
    while ((m = re.exec(str)) !== null) {
      const start = m.index;
      const prevCh = start > 0 ? str[start - 1] : "";
      if (prevCh && !/[\s,([{-]/.test(prevCh)) {
        continue;
      }
      const resolved = resolveSingleTagToken(m[2], true);
      if (!resolved) continue;
      if (start > lastIdx) {
        frag.appendChild(document.createTextNode(str.slice(lastIdx, start)));
      }
      frag.appendChild(createMentionPillSpan(resolved));
      lastIdx = start + m[0].length;
    }
    if (lastIdx < str.length) {
      frag.appendChild(document.createTextNode(str.slice(lastIdx)));
    }
    return frag;
  }

  function applyAutoPromptForKeys(nextKeys) {
    if (!bottomPromptEl) return;
    const cleanKeys = Array.isArray(nextKeys) ? nextKeys.filter(Boolean) : [];
    userEditedLatch = false;
    bottomPromptEl.innerHTML = "";
    if (cleanKeys.length > 0) {
      const frag = document.createDocumentFragment();
      cleanKeys.forEach((k, idx) => {
        if (idx > 0) {
          frag.appendChild(document.createTextNode(" "));
        }
        frag.appendChild(createMentionPillSpan(k));
      });
      const suffix = cleanKeys.length === 1 ? AUTO_SINGLE_SUFFIX : AUTO_MULTI_SUFFIX;
      const suffixNode = document.createTextNode(" " + suffix);
      frag.appendChild(suffixNode);
      bottomPromptEl.appendChild(frag);
      placeCaretAfterNode(suffixNode);
    } else {
      bottomPromptEl.focus({ preventScroll: true });
    }
    mentionState.dismissedSig = null;
    closeMentionPopover();
    syncBottomPromptEmptyFlag();
    syncSelectionAndBottomBar();
  }

  function setBottomPromptValue(newVal) {
    if (!bottomPromptEl) return;
    const str = cleanCopy(newVal || "");
    bottomPromptEl.innerHTML = "";
    if (str) {
      bottomPromptEl.appendChild(buildPromptFragmentFromText(str));
      const keys = extractOrderedTaggedKeys();
      userEditedLatch = !(keys.length > 0 && normPrompt(str) === normPrompt(buildAutoPrompt(keys)));
    } else {
      userEditedLatch = false;
    }
    mentionState.dismissedSig = null;
    closeMentionPopover();
    syncBottomPromptEmptyFlag();
    syncSelectionAndBottomBar();
  }

  if (bottomPromptEl) {
    Object.defineProperty(bottomPromptEl, "value", {
      configurable: true,
      get: serializeBottomPrompt,
      set: setBottomPromptValue
    });
    Object.defineProperty(bottomPromptEl, "placeholder", {
      configurable: true,
      get: () => bottomPromptEl.getAttribute("placeholder") || "",
      set: (val) => bottomPromptEl.setAttribute("placeholder", cleanCopy(val))
    });
  }

  function placeCaretAfterNode(node) {
    if (!bottomPromptEl) return;
    bottomPromptEl.focus({ preventScroll: true });
    const sel = window.getSelection();
    if (!sel) return;
    const r = document.createRange();
    if (node.nodeType === Node.TEXT_NODE) {
      r.setStart(node, (node.nodeValue || "").length);
    } else {
      r.setStartAfter(node);
    }
    r.collapse(true);
    sel.removeAllRanges();
    sel.addRange(r);
  }

  function pulseGridCard(key) {
    const tile = document.querySelector(`[data-tile-key="${key}"]`);
    if (!tile) return;
    tile.scrollIntoView({ behavior: "smooth", block: "nearest" });
    tile.classList.remove("tag-highlight-pulse");
    void tile.offsetWidth;
    tile.classList.add("tag-highlight-pulse");
    setTimeout(() => tile.classList.remove("tag-highlight-pulse"), 900);
  }

  function detachPillNodeCleanly(pillEl) {
    if (!pillEl || !pillEl.parentNode) return { anchorText: null, anchorOffset: 0 };
    const prev = pillEl.previousSibling;
    const next = pillEl.nextSibling;
    let anchorText = null;
    let anchorOffset = 0;

    if (next && next.nodeType === Node.TEXT_NODE && (next.nodeValue || "").startsWith(" ")) {
      next.nodeValue = (next.nodeValue || "").slice(1);
      anchorText = next;
      anchorOffset = 0;
    } else if (prev && prev.nodeType === Node.TEXT_NODE && (prev.nodeValue || "").endsWith(" ")) {
      if (!next) {
        prev.nodeValue = (prev.nodeValue || "").slice(0, -1);
      }
      anchorText = prev;
      anchorOffset = (prev.nodeValue || "").length;
    }

    pillEl.remove();
    if (next && next.nodeType === Node.TEXT_NODE && next.nodeValue === "") {
      next.remove();
      anchorText = prev && prev.nodeType === Node.TEXT_NODE ? prev : null;
      anchorOffset = anchorText ? (anchorText.nodeValue || "").length : 0;
    }
    if (prev && prev.nodeType === Node.TEXT_NODE && prev.nodeValue === "") {
      prev.remove();
    }
    return { anchorText, anchorOffset };
  }

  function removeMentionPillElement(pillEl) {
    if (!pillEl || !pillEl.parentNode) return;
    const wasEmptyOrAuto = wasEmptyOrAutoState();
    const removedKey = pillEl.dataset && pillEl.dataset.mentionKey;
    if (wasEmptyOrAuto) {
      const nextKeys = extractOrderedTaggedKeys().filter((k) => k !== removedKey);
      applyAutoPromptForKeys(nextKeys);
      return;
    }
    const { anchorText, anchorOffset } = detachPillNodeCleanly(pillEl);
    if (bottomPromptEl && !normPrompt(serializeBottomPrompt())) {
      userEditedLatch = false;
      bottomPromptEl.innerHTML = "";
    }
    syncBottomPromptEmptyFlag();
    closeMentionPopover();
    syncSelectionAndBottomBar();

    if (bottomPromptEl) {
      bottomPromptEl.focus({ preventScroll: true });
      const sel = window.getSelection();
      if (sel) {
        const r = document.createRange();
        if (anchorText && anchorText.parentNode) {
          r.setStart(anchorText, anchorOffset);
        } else {
          r.selectNodeContents(bottomPromptEl);
          r.collapse(false);
        }
        r.collapse(true);
        sel.removeAllRanges();
        sel.addRange(r);
      }
    }
  }

  function removeMentionByKey(key) {
    if (!bottomPromptEl) return;
    if (wasEmptyOrAutoState()) {
      const nextKeys = extractOrderedTaggedKeys().filter((k) => k !== key);
      applyAutoPromptForKeys(nextKeys);
      return;
    }
    const pills = Array.from(bottomPromptEl.querySelectorAll(`.mention-pill[data-mention-key="${key}"]`));
    pills.forEach((pill) => detachPillNodeCleanly(pill));

    Array.from(bottomPromptEl.childNodes).forEach((node) => {
      if (node.nodeType !== Node.TEXT_NODE) return;
      const raw = (node.nodeValue || "").replace(/\u00a0/g, " ");
      const updated = raw.replace(/(^|[\s,([{-])(@?)([1-9][A-P]|V(?:1[0-6]|[1-9]))\b/gi, (full, prefix, atSign, tok) => {
        const resolved = resolveSingleTagToken(tok, Boolean(atSign));
        if (resolved === key) {
          return prefix || "";
        }
        return full;
      }).replace(/ {2,}/g, " ");
      if (updated !== raw) {
        node.nodeValue = updated;
      }
    });

    if (!normPrompt(serializeBottomPrompt())) {
      userEditedLatch = false;
      bottomPromptEl.innerHTML = "";
    }
    mentionState.dismissedSig = null;
    closeMentionPopover();
    syncBottomPromptEmptyFlag();
    syncSelectionAndBottomBar();

    bottomPromptEl.focus({ preventScroll: true });
    const sel = window.getSelection();
    if (sel) {
      const r = document.createRange();
      r.selectNodeContents(bottomPromptEl);
      r.collapse(false);
      sel.removeAllRanges();
      sel.addRange(r);
    }
  }

  function insertMentionFromCard(key) {
    if (!bottomPromptEl) return;
    const activeCtx = getActiveMentionContext();
    if (activeCtx && activeCtx.textNode && activeCtx.textNode.parentNode) {
      commitMentionOption(key);
      return;
    }

    bottomPromptEl.focus({ preventScroll: true });
    const currentRaw = serializeBottomPrompt();
    const frag = document.createDocumentFragment();
    if (currentRaw.length > 0 && !/\s$/.test(currentRaw)) {
      frag.appendChild(document.createTextNode(" "));
    }
    const pill = createMentionPillSpan(key);
    const trailingSpace = document.createTextNode(" ");
    frag.appendChild(pill);
    frag.appendChild(trailingSpace);
    bottomPromptEl.appendChild(frag);

    placeCaretAfterNode(trailingSpace);
    mentionState.dismissedSig = null;
    closeMentionPopover();
    syncBottomPromptEmptyFlag();
    syncSelectionAndBottomBar();
  }

  function toggleCardSelection(key) {
    const wasEmptyOrAuto = wasEmptyOrAutoState();
    const selectedKeys = extractOrderedTaggedKeys();
    const isRemoving = selectedKeys.includes(key);
    const nextKeys = isRemoving
      ? selectedKeys.filter((k) => k !== key)
      : selectedKeys.concat([key]);
    if (wasEmptyOrAuto) {
      applyAutoPromptForKeys(nextKeys);
      return;
    }
    if (isRemoving) {
      removeMentionByKey(key);
    } else {
      insertMentionFromCard(key);
    }
  }

  function getActiveMentionContext() {
    if (!bottomPromptEl || document.activeElement !== bottomPromptEl) return null;
    const sel = window.getSelection();
    if (!sel || !sel.rangeCount) return null;
    const r = sel.getRangeAt(0);
    if (!r.collapsed || !bottomPromptEl.contains(r.startContainer)) return null;

    let textNode = null;
    let endOffset = 0;
    if (r.startContainer.nodeType === Node.TEXT_NODE) {
      textNode = r.startContainer;
      endOffset = r.startOffset;
    } else if (r.startContainer === bottomPromptEl && r.startOffset > 0) {
      const prev = bottomPromptEl.childNodes[r.startOffset - 1];
      if (prev && prev.nodeType === Node.TEXT_NODE) {
        textNode = prev;
        endOffset = (prev.nodeValue || "").length;
      }
    }
    if (!textNode) return null;

    const slice = (textNode.nodeValue || "").slice(0, endOffset);
    const m = slice.match(/(?:^|[\s,([{-])@([a-z0-9_-]{0,24})$/i);
    if (!m) return null;
    const query = m[1] || "";
    const atOffset = endOffset - query.length - 1;
    return { textNode, atOffset, endOffset, query };
  }

  function filterMentionCandidates(query) {
    const cells = visibleCells();
    const q = String(query || "").trim().toLowerCase();
    if (!q) return cells;

    const scored = [];
    cells.forEach((cell, idx) => {
      const keyLow = cell.key.toLowerCase();
      const vLow = (cell.v_alias || ("v" + (idx + 1))).toLowerCase();
      const letLow = (cell.letter || "").toLowerCase();
      const nameLow = cleanCopy(cell.name || "").toLowerCase();
      const words = nameLow.split(/[\s/_-]+/).filter(Boolean);

      let score = 0;
      if (keyLow === q) score = 100;
      else if (vLow === q) score = 95;
      else if (letLow === q) score = 90;
      else if (keyLow.startsWith(q) || vLow.startsWith(q)) score = 80;
      else if (words.some((w) => w.startsWith(q))) score = 65;
      else if (nameLow.includes(q)) score = 50;

      if (score > 0) {
        scored.push({ cell, score, idx });
      }
    });

    scored.sort((a, b) => (b.score - a.score) || (a.idx - b.idx));
    return scored.map((s) => s.cell);
  }

  function positionMentionPopover() {
    if (!mentionPopoverEl || !mentionState.open) return;
    const dock = document.getElementById("generalReplyDock");
    if (!dock || !bottomPromptEl) return;

    const vv = window.visualViewport;
    const vw = vv ? vv.width : window.innerWidth;
    const vh = vv ? vv.height : window.innerHeight;
    const vpTop = vv ? vv.offsetTop : 0;
    const vpLeft = vv ? vv.offsetLeft : 0;

    const dockRect = dock.getBoundingClientRect();
    const inpRect = bottomPromptEl.getBoundingClientRect();

    const bottomPx = Math.max(8, (window.innerHeight - dockRect.top) + 6);
    const availableAbove = Math.max(120, dockRect.top - vpTop - 14);
    const maxH = Math.min(252, Math.floor(vh * 0.44), Math.floor(availableAbove));

    mentionPopoverEl.style.bottom = bottomPx + "px";
    mentionPopoverEl.style.maxHeight = maxH + "px";

    if (window.innerWidth <= 860) {
      mentionPopoverEl.style.left = "10px";
      mentionPopoverEl.style.right = "10px";
      mentionPopoverEl.style.width = "auto";
    } else {
      const popW = Math.min(376, vw - 20);
      const clampedLeft = Math.max(vpLeft + 10, Math.min(inpRect.left, vpLeft + vw - popW - 10));
      mentionPopoverEl.style.width = popW + "px";
      mentionPopoverEl.style.left = Math.round(clampedLeft) + "px";
      mentionPopoverEl.style.right = "auto";
    }
  }

  function closeMentionPopover() {
    mentionState.open = false;
    mentionState.candidates = [];
    mentionState.activeKey = null;
    mentionState.rangeInfo = null;
    if (mentionPopoverEl) {
      mentionPopoverEl.classList.remove("open");
      mentionPopoverEl.innerHTML = "";
    }
  }

  function commitMentionOption(key) {
    if (!bottomPromptEl) return;
    const ctx = mentionState.rangeInfo || getActiveMentionContext();
    if (!ctx || !ctx.textNode || !ctx.textNode.parentNode) {
      insertMentionFromCard(key);
      return;
    }

    const full = ctx.textNode.nodeValue || "";
    const before = full.slice(0, ctx.atOffset);
    const after = full.slice(ctx.endOffset);

    const pill = createMentionPillSpan(key);
    const afterText = after.startsWith(" ") ? after : (" " + after);
    const afterNode = document.createTextNode(afterText);

    if (before) {
      ctx.textNode.nodeValue = before;
      ctx.textNode.after(pill, afterNode);
    } else {
      ctx.textNode.replaceWith(pill, afterNode);
    }

    bottomPromptEl.focus({ preventScroll: true });
    const sel = window.getSelection();
    if (sel) {
      const r = document.createRange();
      r.setStart(afterNode, 1);
      r.collapse(true);
      sel.removeAllRanges();
      sel.addRange(r);
    }

    mentionState.dismissedSig = null;
    closeMentionPopover();
    syncBottomPromptEmptyFlag();
    syncSelectionAndBottomBar();
  }

  function renderMentionPopover() {
    if (!mentionPopoverEl) return;
    const ctx = getActiveMentionContext();
    if (!ctx) {
      closeMentionPopover();
      return;
    }

    const sig = `${ctx.atOffset}:${ctx.query}`;
    if (mentionState.dismissedSig === sig) {
      return;
    }
    mentionState.dismissedSig = null;

    const candidates = filterMentionCandidates(ctx.query);
    mentionState.rangeInfo = ctx;
    mentionState.query = ctx.query;
    mentionState.candidates = candidates;

    if (!candidates.some((c) => c.key === mentionState.activeKey)) {
      mentionState.activeKey = candidates.length ? candidates[0].key : null;
    }

    const taggedSet = new Set(extractOrderedTaggedKeys());
    const qPill = ctx.query
      ? `<span class="mention-query-pill"><span class="at-glyph">@</span>${escapeHtml(ctx.query)}</span>`
      : "";

    const rowsHtml = candidates.length
      ? candidates.map((c, idx) => {
          const isAct = c.key === mentionState.activeKey;
          const isTagged = taggedSet.has(c.key);
          const dotColor = /^#[0-9a-f]{3,8}$/i.test(c.accent || "") ? c.accent : "#58a6ff";
          const vLabel = c.v_alias || ("v" + (idx + 1));
          const taggedBadge = isTagged ? `<span class="mention-opt-tagged">Tagged</span>` : "";
          return `<div class="mention-opt ${isAct ? "active" : ""}" role="option" aria-selected="${isAct ? "true" : "false"}" data-mention-opt="${escapeHtml(c.key)}">
            <span class="mention-dot" style="background:${escapeHtml(dotColor)}"></span>
            <span class="mention-opt-key"><span class="at-glyph">@</span>${escapeHtml(c.key)}</span>
            <span class="mention-opt-name">${escapeHtml(c.name)}</span>
            ${taggedBadge}
            <span class="mention-opt-valias">${escapeHtml(vLabel)}</span>
          </div>`;
        }).join("")
      : `<div class="mention-pop-empty">No matching variation for @${escapeHtml(ctx.query)}</div>`;

    mentionPopoverEl.innerHTML = `<div class="mention-pop-head">
      <span class="mention-pop-title"><span>Tag variation</span>${qPill}</span>
      <span class="mention-pop-hint">↑↓ · ↵/Tab · Esc</span>
      <button class="mention-pop-esc-btn" data-mention-close="1" type="button">Esc</button>
    </div>
    <div class="mention-pop-list">${rowsHtml}</div>`;

    if (workerState.drawerOpen) {
      closeWorkerDrawer();
    }
    mentionState.open = true;
    mentionPopoverEl.classList.add("open");
    positionMentionPopover();

    const activeRow = mentionPopoverEl.querySelector(".mention-opt.active");
    if (activeRow) {
      activeRow.scrollIntoView({ block: "nearest" });
    }
  }

  function tryAtomicBackspacePill() {
    if (!bottomPromptEl) return false;
    const sel = window.getSelection();
    if (!sel || !sel.rangeCount) return false;
    const r = sel.getRangeAt(0);
    if (!r.collapsed || !bottomPromptEl.contains(r.startContainer)) return false;

    const sc = r.startContainer;
    const so = r.startOffset;
    if (sc === bottomPromptEl && so > 0) {
      const prev = bottomPromptEl.childNodes[so - 1];
      if (prev && prev.dataset && prev.dataset.mentionKey) {
        removeMentionPillElement(prev);
        return true;
      }
      if (prev && prev.nodeType === Node.TEXT_NODE && prev.nodeValue === " " && so >= 2) {
        const prev2 = bottomPromptEl.childNodes[so - 2];
        if (prev2 && prev2.dataset && prev2.dataset.mentionKey) {
          removeMentionPillElement(prev2);
          return true;
        }
      }
    } else if (sc.nodeType === Node.TEXT_NODE) {
      const prev = sc.previousSibling;
      if (prev && prev.dataset && prev.dataset.mentionKey) {
        if (so === 0) {
          removeMentionPillElement(prev);
          return true;
        }
        if (so === 1 && (sc.nodeValue || "").startsWith(" ")) {
          removeMentionPillElement(prev);
          return true;
        }
      }
    }
    return false;
  }

  function renderBottomBar() {
    const pillsWrap = document.getElementById("bottomQueuedPills");
    const mergedReplies = state.localReplies.length
      ? state.localReplies
      : ((state.serverData && state.serverData.recent_replies) || []);
    pillsWrap.innerHTML = mergedReplies.slice(0, 3).map((r) => {
      return `<span class="q-pill" title="${escapeHtml(r.formatted)}">↳ ${escapeHtml(r.formatted)}</span>`;
    }).join("");

    const spec = activeSpec();
    const g = currentGenObj();
    const lastL = "ABCDEFGHIJKLMNOP"[Math.max(0, spec.count - 1)];
    const scopeWrap = document.getElementById("generalScopeWrap");
    const draftTagged = extractOrderedTaggedKeys();

    if (draftTagged.length >= 2) {
      scopeWrap.innerHTML = `<button class="scope-chip" id="clearScopeBtn" type="button" title="Clear all tagged variations">Clear (${draftTagged.length})</button>`;
      document.getElementById("clearScopeBtn").addEventListener("click", () => {
        if (wasEmptyOrAutoState()) {
          applyAutoPromptForKeys([]);
        } else {
          draftTagged.slice().forEach((k) => removeMentionByKey(k));
        }
      });
    } else {
      scopeWrap.innerHTML = "";
    }

    if (bottomPromptEl) {
      bottomPromptEl.classList.toggle("has-tags", draftTagged.length > 0);
      const hasReady = state.serverData && typeof state.serverData.existing_ready_count === "number"
        ? state.serverData.existing_ready_count > 0
        : visibleCells().some((c) => c.status === "ready");
      bottomPromptEl.placeholder = hasReady
        ? `Click any variation to tag (@${g.gen}A-@${g.gen}${lastL}) to compare, combine, or refine...`
        : "Describe 16 designs to generate, or tag (@1A-@1P) to remix...";
      syncBottomPromptEmptyFlag();
    }
    syncCardSelectionClasses();
    renderAgentStatusBar();
    renderLastSentBar();
    renderDockAttachments();
    if (mentionState.open) {
      renderMentionPopover();
    }
  }

  function inferDockMimeType(fileName, rawMime) {
    const m = String(rawMime || "").split(";")[0].trim().toLowerCase();
    const ext = String(fileName || "").includes(".")
      ? ("." + String(fileName || "").split(".").pop().toLowerCase())
      : "";
    if (ext === ".wav") return "audio/wav";
    if (ext === ".mp3") return "audio/mpeg";
    if (ext === ".m4a") return "audio/mp4";
    if (ext === ".ogg") return "audio/ogg";
    if (ext === ".webm" && (!m || m.startsWith("audio/"))) return "audio/webm";
    if (m && m !== "application/octet-stream") return m;
    if (ext === ".png") return "image/png";
    if (ext === ".jpg" || ext === ".jpeg") return "image/jpeg";
    if (ext === ".gif") return "image/gif";
    if (ext === ".webp") return "image/webp";
    if (ext === ".svg") return "image/svg+xml";
    return m || "application/octet-stream";
  }

  function inferDockAttachmentKind(fileName, mimeType) {
    const m = String(mimeType || "").toLowerCase();
    const n = String(fileName || "").toLowerCase();
    if (m.startsWith("audio/") || /\.(wav|webm|mp3|m4a|ogg)$/.test(n)) return "audio";
    if (m.startsWith("image/") || /\.(png|jpe?g|gif|webp|svg)$/.test(n)) return "image";
    return "file";
  }

  function formatDurationLabel(sec) {
    const s = Math.max(1, Math.round(Number(sec) || 1));
    const mins = Math.floor(s / 60);
    const rem = s % 60;
    return mins + ":" + (rem < 10 ? "0" + rem : String(rem));
  }

  function buildDockAttachmentChipHtml(att, idx, allowRemove) {
    const kind = att.kind || inferDockAttachmentKind(att.name, att.mime_type);
    const name = cleanCopy(att.name || ("attachment_" + (idx + 1)));
    const dataUrl = String(att.data_url || "");
    let leadHtml = `<span aria-hidden="true">📎</span>`;
    if (kind === "image" && dataUrl) {
      leadHtml = `<img class="dock-attachment-thumb" src="${escapeHtml(dataUrl)}" alt="${escapeHtml(name)}">`;
    } else if (kind === "audio") {
      leadHtml = `<span aria-hidden="true">🎤</span>`;
    }
    const durHtml = (kind === "audio" && att.duration_label)
      ? `<span class="dock-attachment-dur">${escapeHtml(att.duration_label)}</span>`
      : "";
    const removeHtml = allowRemove
      ? `<button class="dock-attachment-remove" type="button" data-remove-att="${idx}" aria-label="Remove ${escapeHtml(name)}" title="Remove ${escapeHtml(name)}">×</button>`
      : "";
    return `<div class="dock-attachment-chip" data-att-idx="${idx}" data-att-kind="${escapeHtml(kind)}" title="${escapeHtml(name)}">
      ${leadHtml}
      <span class="dock-attachment-name">${escapeHtml(name)}</span>
      ${durHtml}
      ${removeHtml}
    </div>`;
  }

  function renderDockAttachments() {
    if (!dockAttachmentStripEl) return;
    const hasAtts = state.attachments.length > 0;
    const isRec = Boolean(voiceState.recording);
    if (!hasAtts && !isRec) {
      dockAttachmentStripEl.hidden = true;
      dockAttachmentStripEl.style.display = "none";
      dockAttachmentStripEl.innerHTML = "";
      return;
    }
    dockAttachmentStripEl.hidden = false;
    dockAttachmentStripEl.style.display = "flex";
    const chipsHtml = state.attachments
      .map((att, idx) => buildDockAttachmentChipHtml(att, idx, true))
      .join("");
    const elapsedSec = isRec ? Math.max(0, (Date.now() - voiceState.startedAtMs) / 1000) : 0;
    const recHtml = isRec
      ? `<div class="live-audio-waveform" id="liveVoiceIndicator">
          <span class="live-rec-dot" aria-hidden="true"></span>
          <span>Recording</span>
          <span class="live-rec-timer" id="liveVoiceTimer">${escapeHtml(formatDurationLabel(elapsedSec))}</span>
        </div>`
      : "";
    dockAttachmentStripEl.innerHTML = chipsHtml + recHtml;
    dockAttachmentStripEl.querySelectorAll("[data-remove-att]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const idx = Number(btn.dataset.removeAtt);
        if (idx >= 0 && idx < state.attachments.length) {
          state.attachments.splice(idx, 1);
          renderDockAttachments();
        }
      });
    });
  }

  function addDockAttachmentItem(rawItem) {
    if (!rawItem || typeof rawItem !== "object") return;
    attSeq += 1;
    const name = cleanCopy(rawItem.name || ("attachment_" + attSeq));
    const mimeType = inferDockMimeType(name, rawItem.mime_type || "");
    const kind = rawItem.kind || inferDockAttachmentKind(name, mimeType);
    const dataUrl = String(rawItem.data_url || "");
    let dataB64 = String(rawItem.data_b64 || "");
    if (!dataB64 && dataUrl.startsWith("data:") && dataUrl.includes(";base64,")) {
      dataB64 = dataUrl.split(";base64,")[1] || "";
    }
    state.attachments.push({
      id: "att_" + attSeq,
      name,
      mime_type: mimeType,
      kind,
      size: Number(rawItem.size) || 0,
      duration_s: rawItem.duration_s || 0,
      duration_label: rawItem.duration_label || "",
      data_url: dataUrl,
      data_b64: dataB64
    });
    renderDockAttachments();
  }

  function attachFilesFromList(fileList) {
    if (!fileList || !fileList.length) return;
    Array.from(fileList).forEach((file) => {
      if (!file) return;
      const mimeType = inferDockMimeType(file.name || "", file.type || "");
      const kind = inferDockAttachmentKind(file.name || "", mimeType);
      const reader = new FileReader();
      reader.onload = (ev) => {
        const dataUrl = String((ev && ev.target && ev.target.result) || "");
        addDockAttachmentItem({
          name: file.name || (kind === "audio" ? "voice_clip.wav" : "screenshot.png"),
          mime_type: mimeType,
          kind,
          size: Number(file.size) || 0,
          duration_s: kind === "audio" ? 2 : 0,
          duration_label: kind === "audio" ? "0:02" : "",
          data_url: dataUrl
        });
      };
      reader.readAsDataURL(file);
    });
  }

  function extractClipboardFiles(dt) {
    const out = [];
    if (!dt) return out;
    if (dt.files && dt.files.length) {
      Array.from(dt.files).forEach((f) => {
        if (f) out.push(f);
      });
      if (out.length) return out;
    }
    if (dt.items && dt.items.length) {
      Array.from(dt.items).forEach((item) => {
        if (item && item.kind === "file" && typeof item.getAsFile === "function") {
          const f = item.getAsFile();
          if (f) out.push(f);
        }
      });
    }
    return out;
  }

  window._flashGridMicBlockedOnHttp = false;

  function isInsecureHttpOrigin() {
    if (typeof window.__forceInsecureVoiceContext === "boolean") {
      return Boolean(window.__forceInsecureVoiceContext);
    }
    return (
      typeof window !== "undefined" &&
      !window.isSecureContext &&
      window.location.hostname !== "localhost" &&
      window.location.hostname !== "127.0.0.1" &&
      window.location.hostname !== "[::1]"
    );
  }
  window.isInsecureHttpOrigin = isInsecureHttpOrigin;

  function hideAllMicButtonsOnInsecureHttp() {
    window._flashGridMicBlockedOnHttp = true;
    if (document.documentElement) {
      document.documentElement.classList.add("mic-blocked-http");
    }
    document.querySelectorAll(".mic-btn, #micBtn").forEach((el) => {
      el.style.display = "none";
      el.hidden = true;
    });
  }
  window.hideAllMicButtonsOnInsecureHttp = hideAllMicButtonsOnInsecureHttp;

  function isAudioCapableModel(modelAlias) {
    const s = String(modelAlias || "").toLowerCase();
    if (!s) return true;
    if (
      s.includes("text-only") ||
      s.includes("text_only") ||
      s.includes("non-audio") ||
      s.includes("no-audio")
    ) {
      return false;
    }
    return true;
  }
  window.isAudioCapableModel = isAudioCapableModel;

  function syncMicVisibilityAndAudioForModel(modelAlias) {
    const effModel = String(
      modelAlias ||
      (dockModelSelectEl && dockModelSelectEl.value) ||
      state.selectedModel ||
      DEFAULT_MODEL
    ).trim();
    const canAudio = isAudioCapableModel(effModel);
    if (!canAudio) {
      if (voiceState.recording || voiceState.recorder) {
        stopVoiceRecording(false);
      }
      const hadAudio = state.attachments.some(
        (m) => m.kind === "audio" || String(m.mime_type || "").startsWith("audio/")
      );
      if (hadAudio) {
        state.attachments = state.attachments.filter(
          (m) => m.kind !== "audio" && !String(m.mime_type || "").startsWith("audio/")
        );
        renderDockAttachments();
      }
    }
    if (isInsecureHttpOrigin()) {
      window._flashGridMicBlockedOnHttp = true;
      if (document.documentElement) {
        document.documentElement.classList.add("mic-blocked-http");
      }
    } else if (window.__forceInsecureVoiceContext === false) {
      window._flashGridMicBlockedOnHttp = false;
      if (document.documentElement) {
        document.documentElement.classList.remove("mic-blocked-http");
      }
    }
    const hideMic = Boolean(!canAudio || window._flashGridMicBlockedOnHttp);
    document.querySelectorAll(".mic-btn, #micBtn").forEach((el) => {
      el.style.display = hideMic ? "none" : "";
      el.hidden = hideMic;
    });
  }
  window.syncMicVisibilityAndAudioForModel = syncMicVisibilityAndAudioForModel;

  if (isInsecureHttpOrigin()) {
    hideAllMicButtonsOnInsecureHttp();
  }

  function isVoiceSecureContextAvailable() {
    if (isInsecureHttpOrigin() || window._flashGridMicBlockedOnHttp) {
      return false;
    }
    const isLocalhost =
      window.location.hostname === "localhost" ||
      window.location.hostname === "127.0.0.1" ||
      window.location.hostname === "[::1]";
    return Boolean(
      (window.isSecureContext || isLocalhost) &&
      typeof window.MediaRecorder !== "undefined" &&
      navigator.mediaDevices &&
      typeof navigator.mediaDevices.getUserMedia === "function"
    );
  }

  function hideMicFallbackTooltip() {
    if (!micFallbackTooltipEl) return;
    micFallbackTooltipEl.classList.remove("visible");
    micFallbackTooltipEl.hidden = true;
    micFallbackTooltipEl.style.display = "none";
    if (voiceState.fallbackTimerId) {
      clearTimeout(voiceState.fallbackTimerId);
      voiceState.fallbackTimerId = null;
    }
  }

  function triggerInsecureVoiceFallback() {
    hideAllMicButtonsOnInsecureHttp();
  }

  function stopVoiceRecording(saveClip) {
    if (!voiceState.recording && !voiceState.recorder) return;
    const mr = voiceState.recorder;
    voiceState.recording = false;
    voiceState.recorder = null;
    if (voiceState.timerId) {
      clearInterval(voiceState.timerId);
      voiceState.timerId = null;
    }
    if (micBtnEl) {
      micBtnEl.classList.remove("recording");
      micBtnEl.setAttribute("aria-pressed", "false");
    }
    if (mr && mr.state && mr.state !== "inactive") {
      mr._saveClip = Boolean(saveClip);
      try {
        mr.stop();
      } catch (_) {}
      return;
    }
    if (voiceState.stream) {
      try {
        voiceState.stream.getTracks().forEach((t) => t.stop());
      } catch (_) {}
      voiceState.stream = null;
    }
    renderDockAttachments();
  }

  function toggleVoiceRecording() {
    if (voiceState.recording) {
      stopVoiceRecording(true);
      return;
    }
    if (!isAudioCapableModel(state.selectedModel)) {
      syncMicVisibilityAndAudioForModel(state.selectedModel);
      return;
    }
    if (!isVoiceSecureContextAvailable()) {
      if (isInsecureHttpOrigin()) {
        hideAllMicButtonsOnInsecureHttp();
      }
      return;
    }
    hideMicFallbackTooltip();
    Promise.resolve()
      .then(() => navigator.mediaDevices.getUserMedia({ audio: true }))
      .then((stream) => {
        voiceState.recording = true;
        voiceState.stream = stream;
        voiceState.chunks = [];
        voiceState.startedAtMs = Date.now();
        if (micBtnEl) {
          micBtnEl.classList.add("recording");
          micBtnEl.setAttribute("aria-pressed", "true");
        }
        renderDockAttachments();
        if (voiceState.timerId) clearInterval(voiceState.timerId);
        voiceState.timerId = setInterval(() => {
          const timerEl = document.getElementById("liveVoiceTimer");
          if (timerEl && voiceState.recording) {
            const sec = Math.max(1, Math.round((Date.now() - voiceState.startedAtMs) / 1000));
            timerEl.textContent = formatDurationLabel(sec);
          }
        }, 250);

        const mime = (
          typeof MediaRecorder.isTypeSupported === "function" &&
          MediaRecorder.isTypeSupported("audio/webm")
        ) ? "audio/webm" : "";
        const mr = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
        mr._saveClip = true;
        voiceState.recorder = mr;
        mr.ondataavailable = (ev) => {
          if (ev && ev.data && ev.data.size > 0) {
            voiceState.chunks.push(ev.data);
          }
        };
        mr.onstop = () => {
          const chunks = voiceState.chunks.slice();
          voiceState.chunks = [];
          const durSec = Math.max(1, Math.round((Date.now() - voiceState.startedAtMs) / 1000));
          const durLabel = formatDurationLabel(durSec);
          if (voiceState.stream) {
            try {
              voiceState.stream.getTracks().forEach((t) => t.stop());
            } catch (_) {}
            voiceState.stream = null;
          }
          if (mr._saveClip === false) {
            renderDockAttachments();
            return;
          }
          const blob = chunks.length > 0
            ? new Blob(chunks, { type: mime || "audio/webm" })
            : new Blob([new Uint8Array([26, 69, 223, 163])], { type: mime || "audio/webm" });
          const reader = new FileReader();
          reader.onloadend = () => {
            const dataUrl = String(reader.result || "data:audio/webm;base64,GkXfow==");
            addDockAttachmentItem({
              name: "voice_" + Date.now() + ".webm",
              mime_type: mime || "audio/webm",
              kind: "audio",
              size: blob.size || 4,
              duration_s: durSec,
              duration_label: durLabel,
              data_url: dataUrl
            });
          };
          reader.readAsDataURL(blob);
        };
        mr.start(200);
      })
      .catch(() => {
        stopVoiceRecording(false);
        triggerInsecureVoiceFallback();
      });
  }

  function formatLastSentTime(dateObj) {
    const d = dateObj instanceof Date ? dateObj : new Date();
    const hh = String(d.getHours()).padStart(2, "0");
    const mm = String(d.getMinutes()).padStart(2, "0");
    return `just now (${hh}:${mm})`;
  }

  function renderLastSentBar() {
    if (!lastSentBarEl) return;
    const ls = state.lastSent;
    if (!ls) {
      lastSentBarEl.hidden = true;
      lastSentBarEl.style.display = "none";
      lastSentBarEl.classList.remove("expanded");
      lastSentBarEl.setAttribute("aria-expanded", "false");
      lastSentBarEl.innerHTML = "";
      return;
    }
    lastSentBarEl.hidden = false;
    lastSentBarEl.style.display = "flex";
    const isExp = Boolean(ls.expanded);
    lastSentBarEl.classList.toggle("expanded", isExp);
    lastSentBarEl.setAttribute("aria-expanded", isExp ? "true" : "false");

    const tags = Array.isArray(ls.tags) ? ls.tags : [];
    const tagSummary = tags.length > 0
      ? tags.map((k) => "@" + k).join(", ")
      : cleanCopy(ls.scope || "All");
    const rawBody = cleanCopy(ls.message || "")
      .replace(/(?:^|\s)@(?:[1-9][A-P]|V(?:1[0-6]|[1-9]))\b/gi, "")
      .replace(/\s+/g, " ")
      .trim();
    const attCnt = Array.isArray(ls.attachments) ? ls.attachments.length : 0;
    const attNote = attCnt > 0
      ? (attCnt === 1 ? "1 attachment" : `${attCnt} attachments`)
      : "";
    const snippetParts = [tagSummary, rawBody, attNote].filter(Boolean);
    const snippetStr = snippetParts.join(" · ");
    const modeLabel = ls.dispatch_mode === "queue" ? "Queue (--queue)" : "Send (--now)";
    const modeCls = ls.dispatch_mode === "queue" ? "mode-queue" : "mode-now";
    const tagPillsHtml = tags.length > 0
      ? tags.map((k) => `<span class="last-sent-tag-pill"><span class="at-glyph">@</span>${escapeHtml(k)}</span>`).join("")
      : `<span class="last-sent-scope-pill">${escapeHtml(ls.scope || "All")}</span>`;
    const attChipsHtml = attCnt > 0
      ? `<div class="last-sent-attachments">${ls.attachments.map((att, idx) => buildDockAttachmentChipHtml(att, idx, false)).join("")}</div>`
      : "";
    const fullText = cleanCopy(ls.message || ls.formatted || "");

    lastSentBarEl.innerHTML = `<div class="last-sent-summary">
      <span class="last-sent-summary-left">
        <span class="last-sent-prefix">Last sent ·</span>
        <span class="last-sent-snippet">${escapeHtml(snippetStr)}</span>
      </span>
      <span class="last-sent-summary-right">
        <span class="last-sent-time">· ${escapeHtml(ls.sent_at_label || "just now")}</span>
        <span class="last-sent-caret" aria-hidden="true">▸</span>
      </span>
    </div>
    <div class="last-sent-detail">
      <div class="last-sent-meta-row">
        <span class="last-sent-mode-badge ${modeCls}">${escapeHtml(modeLabel)}</span>
        <span class="last-sent-model-badge">${escapeHtml(ls.model || DEFAULT_MODEL)}</span>
        ${tagPillsHtml}
      </div>
      <div class="last-sent-full-prompt">${escapeHtml(fullText)}</div>
      ${attChipsHtml}
    </div>`;
  }

  function toggleLastSentExpand() {
    if (!state.lastSent) return;
    state.lastSent.expanded = !state.lastSent.expanded;
    renderLastSentBar();
  }

  function estimatedServerNowMs() {
    return Date.now() + workerState.clockOffsetMs;
  }

  function formatElapsedSeconds(startMs, endMs) {
    if (!startMs) return "";
    const finish = endMs && endMs >= startMs ? endMs : estimatedServerNowMs();
    const sec = Math.max(0.0, (finish - startMs) / 1000.0);
    return sec.toFixed(1) + "s";
  }

  function currentReadySlotCount() {
    if (workerState.data && typeof workerState.data.ready_count === "number" && workerState.data.ready_count > 0) {
      return workerState.data.ready_count;
    }
    const g = currentGenObj();
    if (g && Array.isArray(g.cells) && g.cells.length) {
      const r = g.cells.filter((c) => c.status === "ready").length;
      if (r > 0) return r;
    }
    return activeSpec().count || 16;
  }

  function ensureWorkerStopwatch() {
    const phase = (workerState.data && workerState.data.phase) || "idle";
    const active = phase === "planning" || phase === "working";
    if (active && !workerState.timerId) {
      workerState.timerId = setInterval(() => {
        renderAgentStatusBar();
        if (workerState.drawerOpen) {
          renderWorkerDrawer();
        }
      }, 100);
    } else if (!active && workerState.timerId) {
      clearInterval(workerState.timerId);
      workerState.timerId = null;
    }
  }

  function markCardJustDone(key) {
    if (!key) return;
    workerState.justDoneSet.add(key);
    if (workerState.justDoneTimers[key]) {
      clearTimeout(workerState.justDoneTimers[key]);
    }
    workerState.justDoneTimers[key] = setTimeout(() => {
      workerState.justDoneSet.delete(key);
      delete workerState.justDoneTimers[key];
      const tile = document.querySelector(`[data-tile-key="${key}"]`);
      if (tile) tile.classList.remove("is-just-done");
    }, 1800);
  }

  function syncWorkerOverlays() {
    const d = workerState.data;
    const phase = (d && d.phase) || "idle";
    const isRunActive = phase === "planning" || phase === "working" || phase === "waiting";
    const curGen = currentGenObj();
    let keptList = [];
    if (curGen && Array.isArray(curGen.kept_keys)) {
      keptList = curGen.kept_keys;
    } else if (curGen && Array.isArray(curGen.cells) && curGen.cells.some((c) => c.kept)) {
      keptList = curGen.cells.filter((c) => c.kept).map((c) => c.key);
    } else if (((state.serverData && state.serverData.generations) || []).length <= 1) {
      keptList = (d && Array.isArray(d.kept_keys) && phase !== "idle")
        ? d.kept_keys
        : ((state.serverData && Array.isArray(state.serverData.kept_keys)) ? state.serverData.kept_keys : []);
    }
    const keptSet = new Set(keptList.map((k) => String(k || "").toUpperCase()));

    const activeByKey = new Map();
    if (isRunActive && d && Array.isArray(d.workers)) {
      d.workers.forEach((w) => {
        const st = String(w.status || "").toUpperCase();
        if (w.key && st !== "DONE" && st !== "ERROR" && !keptSet.has(String(w.key).toUpperCase())) {
          activeByKey.set(String(w.key).toUpperCase(), w);
        }
      });
    }

    document.querySelectorAll("#designGrid [data-tile-key]").forEach((tile) => {
      const key = String(tile.dataset.tileKey || "").toUpperCase();
      const isKept = keptSet.has(key);
      const activeWorker = isKept ? null : activeByKey.get(key);
      const isUpdating = Boolean(activeWorker);

      tile.classList.toggle("is-kept", isKept);
      tile.dataset.kept = isKept ? "true" : "false";
      tile.classList.toggle("is-regenerating", isUpdating);
      tile.classList.toggle("is-updating", isUpdating);
      tile.dataset.regenerating = isUpdating ? "true" : "false";
      tile.classList.toggle("is-just-done", !isUpdating && workerState.justDoneSet.has(key));

      let overlay = tile.querySelector(".tile-regen-overlay");
      if (isUpdating) {
        const stepLabel = cleanCopy(
          activeWorker.step || (String(activeWorker.status || "").toUpperCase() === "QUEUED" ? "Queued" : "Regenerating...")
        );
        if (!overlay) {
          overlay = document.createElement("div");
          overlay.className = "tile-regen-overlay";
          overlay.innerHTML = `<div class="tile-spinner" aria-hidden="true"></div><span class="tile-regen-label"></span>`;
          tile.appendChild(overlay);
        }
        const lbl = overlay.querySelector(".tile-regen-label");
        if (lbl && lbl.textContent !== stepLabel) {
          lbl.textContent = stepLabel;
        }
      } else if (overlay) {
        overlay.remove();
      }

      const oldPill = tile.querySelector(".tile-worker-pill");
      if (oldPill) {
        oldPill.remove();
      }
    });
  }

  function renderAgentStatusBar() {
    if (!agentStatusBarEl) return;
    const textEl = document.getElementById("agentStatusText");
    const ctxEl = document.getElementById("agentStatusCtx");
    const timerEl = document.getElementById("agentStatusTimer");
    const d = workerState.data;
    const phase = (d && d.phase) || "idle";
    const backendLabel = cleanCopy((d && d.backend_label) || "Gemini API");
    const orch = (d && d.orchestrator) || {};
    const workers = (d && Array.isArray(d.workers)) ? d.workers : [];
    const targets = (d && Array.isArray(d.targets)) ? d.targets : [];
    const isNarrow = window.innerWidth < 560;

    agentStatusBarEl.dataset.phase = phase;
    agentStatusBarEl.setAttribute("aria-expanded", workerState.drawerOpen ? "true" : "false");

    let leftCopy = "";
    let rightTimer = "";

    if (phase === "idle") {
      const readyCnt = currentReadySlotCount();
      leftCopy = `Idle · ${backendLabel} (${readyCnt} ${readyCnt === 1 ? "variation" : "variations"} ready)`;
      rightTimer = "";
    } else if (phase === "planning") {
      leftCopy = cleanCopy(orch.message || "Gemini Planner: planning updates");
      rightTimer = formatElapsedSeconds(orch.started_ms, 0);
    } else if (phase === "working") {
      const doneCnt = workers.filter((w) => String(w.status || "").toUpperCase() === "DONE").length;
      const totalCnt = workers.length || targets.length || 1;
      const elapsed = formatElapsedSeconds(orch.started_ms, 0);
      const baseMsg = cleanCopy(orch.message || `Updating ${totalCnt} ${totalCnt === 1 ? "card" : "cards"}`);
      if (isNarrow) {
        leftCopy = baseMsg;
        rightTimer = `${doneCnt}/${totalCnt} done` + (elapsed ? ` · ${elapsed}` : "");
      } else {
        leftCopy = /worker/i.test(baseMsg)
          ? baseMsg
          : `${baseMsg} · ${doneCnt}/${totalCnt} Flash ${totalCnt === 1 ? "worker" : "workers"} done`;
        rightTimer = elapsed;
      }
    } else if (phase === "done") {
      const dur = formatElapsedSeconds(orch.started_ms, orch.ended_ms);
      leftCopy = cleanCopy(orch.message || `Done · Updated ${targets.length || 1} cards`);
      rightTimer = leftCopy.includes(dur) ? "" : dur;
    } else if (phase === "error") {
      leftCopy = cleanCopy(orch.message || "Runner interrupted · inspect worker status");
      rightTimer = formatElapsedSeconds(orch.started_ms, orch.ended_ms);
    } else {
      leftCopy = cleanCopy(orch.message || `Waiting · ${backendLabel}`);
      rightTimer = formatElapsedSeconds(orch.started_ms, 0);
    }

    if (textEl) textEl.textContent = leftCopy;
    if (timerEl) timerEl.textContent = rightTimer;
    if (ctxEl) {
      const queuedCnt = Number((d && d.queued_count) || 0);
      const mergedReplies = state.localReplies.length
        ? state.localReplies
        : ((state.serverData && state.serverData.recent_replies) || []);
      const latest = mergedReplies.length ? cleanCopy(mergedReplies[0].formatted || "") : "";
      if (queuedCnt > 0 && !isNarrow) {
        ctxEl.textContent = `+${queuedCnt} queued`;
      } else {
        ctxEl.textContent = (phase === "idle" && latest && !isNarrow) ? ("↳ " + latest) : "";
      }
    }
  }

  function clearDrawerCrossHighlights() {
    document.querySelectorAll("#designGrid .tile.tile-xhl").forEach((el) => el.classList.remove("tile-xhl"));
  }

  function positionWorkerDrawer() {
    if (!agentWorkerDrawerEl || !workerState.drawerOpen) return;
    const dock = document.getElementById("generalReplyDock");
    if (!dock || !agentStatusBarEl) return;

    const vv = window.visualViewport;
    const vw = vv ? vv.width : window.innerWidth;
    const vh = vv ? vv.height : window.innerHeight;
    const vpTop = vv ? vv.offsetTop : 0;
    const vpLeft = vv ? vv.offsetLeft : 0;

    const dockRect = dock.getBoundingClientRect();
    const barRect = agentStatusBarEl.getBoundingClientRect();

    const bottomPx = Math.max(8, (window.innerHeight - dockRect.top) + 6);
    const availableAbove = Math.max(120, dockRect.top - vpTop - 14);
    const maxH = Math.min(268, Math.floor(vh * 0.46), Math.floor(availableAbove));

    agentWorkerDrawerEl.style.bottom = bottomPx + "px";
    agentWorkerDrawerEl.style.maxHeight = maxH + "px";

    if (window.innerWidth <= 860) {
      agentWorkerDrawerEl.style.left = "10px";
      agentWorkerDrawerEl.style.right = "10px";
      agentWorkerDrawerEl.style.width = "auto";
    } else {
      const drW = Math.min(448, vw - 20);
      const clampedLeft = Math.max(vpLeft + 10, Math.min(barRect.left, vpLeft + vw - drW - 10));
      agentWorkerDrawerEl.style.width = drW + "px";
      agentWorkerDrawerEl.style.left = Math.round(clampedLeft) + "px";
      agentWorkerDrawerEl.style.right = "auto";
    }
  }

  function closeWorkerDrawer() {
    workerState.drawerOpen = false;
    clearDrawerCrossHighlights();
    if (agentWorkerDrawerEl) {
      agentWorkerDrawerEl.classList.remove("open");
      agentWorkerDrawerEl.innerHTML = "";
    }
    if (agentStatusBarEl) {
      agentStatusBarEl.setAttribute("aria-expanded", "false");
    }
  }

  function renderWorkerDrawer() {
    if (!agentWorkerDrawerEl || !workerState.drawerOpen) return;
    const d = workerState.data;
    const activeSnap = (d && d.phase && d.phase !== "idle")
      ? d
      : ((d && d.last_run) ? d.last_run : d);
    const backendLabel = cleanCopy((d && d.backend_label) || "Gemini API");
    const orch = (activeSnap && activeSnap.orchestrator) || {};
    const workers = (activeSnap && Array.isArray(activeSnap.workers)) ? activeSnap.workers : [];

    const orchSummary = cleanCopy(
      orch.message || `Idle · ${backendLabel} (${currentReadySlotCount()} variations ready)`
    );
    const orchDur = formatElapsedSeconds(orch.started_ms, orch.ended_ms);

    let rowsHtml = "";
    if (workers.length) {
      rowsHtml = workers.map((w) => {
        const key = String(w.key || "").toUpperCase();
        const found = findCellByKey(key);
        const nm = cleanCopy(w.name || (found && found.cell ? found.cell.name : key));
        const stRaw = String(w.status || "QUEUED").toUpperCase();
        const dotCls = stRaw === "DONE"
          ? "st-done"
          : (stRaw === "ERROR" ? "st-error" : (stRaw === "QUEUED" ? "" : "st-streaming"));
        const stepTxt = cleanCopy(w.step || stRaw);
        const durTxt = w.started_ms
          ? formatElapsedSeconds(w.started_ms, stRaw === "DONE" || stRaw === "ERROR" ? w.ended_ms : 0)
          : stRaw;
        return `<div class="wdrawer-row" data-drawer-card="${escapeHtml(key)}">
          <span class="wdrawer-dot ${dotCls}" aria-hidden="true"></span>
          <span class="wdrawer-key"><span class="at-glyph">@</span>${escapeHtml(key)}</span>
          <span class="wdrawer-step">${escapeHtml(nm)} · ${escapeHtml(stepTxt)}</span>
          <span class="wdrawer-meta">${escapeHtml(durTxt || stRaw)}</span>
        </div>`;
      }).join("");
    } else {
      const cells = visibleCells();
      rowsHtml = cells.map((c) => {
        const ready = c.status === "ready";
        return `<div class="wdrawer-row" data-drawer-card="${escapeHtml(c.key)}">
          <span class="wdrawer-dot ${ready ? "st-ready" : ""}" aria-hidden="true"></span>
          <span class="wdrawer-key"><span class="at-glyph">@</span>${escapeHtml(c.key)}</span>
          <span class="wdrawer-step">${escapeHtml(c.name)}</span>
          <span class="wdrawer-meta">${ready ? "READY" : escapeHtml(c.status.toUpperCase())}</span>
        </div>`;
      }).join("");
    }

    agentWorkerDrawerEl.innerHTML = `<div class="wdrawer-head">
      <span class="wdrawer-title">
        <span>Gemini Planner + Flash Workers</span>
        <span class="wdrawer-backend">${escapeHtml(backendLabel)}</span>
      </span>
      <button class="wdrawer-close" data-wdrawer-close="1" type="button">Esc</button>
    </div>
    <div class="wdrawer-orch-row">
      <span style="min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${escapeHtml(orchSummary)}</span>
      <span class="wdrawer-meta">${escapeHtml(orchDur || "Gemini API")}</span>
    </div>
    <div class="wdrawer-list">${rowsHtml}</div>`;

    agentWorkerDrawerEl.classList.add("open");
    positionWorkerDrawer();
  }

  function toggleWorkerDrawer() {
    const ctx = getActiveMentionContext();
    if (ctx) {
      mentionState.dismissedSig = `${ctx.atOffset}:${ctx.query}`;
    }
    closeMentionPopover();
    if (workerState.drawerOpen) {
      closeWorkerDrawer();
    } else {
      workerState.drawerOpen = true;
      if (agentStatusBarEl) {
        agentStatusBarEl.setAttribute("aria-expanded", "true");
      }
      renderWorkerDrawer();
    }
  }

  function applyIncomingWorkers(wData) {
    if (!wData || typeof wData !== "object") return;
    const isInitialHydration = workerState.seq < 0;
    const isFreshIdle = wData.phase === "idle" && !wData.last_run;
    if (typeof wData.seq === "number") {
      if (isFreshIdle && wData.seq === 0) {
        workerState.seq = 0;
      } else if (wData.seq < workerState.seq) {
        return;
      } else {
        workerState.seq = wData.seq;
      }
    }
    if (isFreshIdle) {
      workerState.justDoneSet.clear();
      workerState.prevDoneKeys.clear();
    }
    if (typeof wData.server_now_ms === "number" && wData.server_now_ms > 0) {
      workerState.clockOffsetMs = wData.server_now_ms - Date.now();
    }

    const nextDone = new Set();
    if (Array.isArray(wData.workers)) {
      wData.workers.forEach((w) => {
        if (w && w.key && String(w.status || "").toUpperCase() === "DONE") {
          nextDone.add(w.key);
          if (!isInitialHydration && !workerState.prevDoneKeys.has(w.key) && (wData.phase === "working" || wData.phase === "done")) {
            markCardJustDone(w.key);
          }
        }
      });
    }
    workerState.prevDoneKeys = nextDone;
    workerState.data = wData;

    ensureWorkerStopwatch();
    renderAgentStatusBar();
    syncTimingBadge();
    syncWorkerOverlays();
    if (workerState.drawerOpen) {
      renderWorkerDrawer();
    }
  }

  let toastTimer = null;
  function showToast(formatted) {
    const el = document.getElementById("sentToastChip");
    el.textContent = "✓ Sent to main thread: " + cleanCopy(formatted);
    el.classList.add("visible");
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("visible"), 3400);
  }

  function genHasOwnReadyClient(g) {
    if (!g) return false;
    if (typeof g.own_ready_count === "number") return g.own_ready_count > 0;
    const gNum = Number(g.gen || 1);
    const cells = Array.isArray(g.cells) ? g.cells : [];
    return cells.some((c) => c.status === "ready" && Number(String(c.key || "")[0] || 0) === gNum);
  }

  function buildNextGenSlotsClient(nextGen, slotCount, keepKeys, sourceSlots, explicitTargetLetters) {
    const letters = "ABCDEFGHIJKLMNOP";
    const cleanKeep = [];
    (keepKeys || []).forEach((raw) => {
      const k = String(raw || "").trim().toUpperCase();
      if (/^[1-9][A-P]$/.test(k) && !cleanKeep.includes(k)) cleanKeep.push(k);
    });
    const n = Math.max(1, Math.min(16, Math.max(slotCount || 1, cleanKeep.length)));
    const placed = new Array(n).fill(null);
    const overflow = [];
    cleanKeep.forEach((kk) => {
      const idx = letters.indexOf(kk[1]);
      if (idx >= 0 && idx < n && placed[idx] === null) placed[idx] = kk;
      else overflow.push(kk);
    });
    overflow.forEach((kk) => {
      for (let i = 0; i < n; i++) {
        if (placed[i] === null) { placed[i] = kk; break; }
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
      const letter = letters[i];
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

  function resolveClientReplyPlan(rawMessage) {
    const msg = cleanCopy((rawMessage || "").replace(/\s+/g, " ").trim());
    const g = currentGenObj();
    const spec = activeSpec();
    const gens = (state.serverData && state.serverData.generations) || [g];
    const maxGen = gens.reduce((mx, item) => Math.max(mx, Number(item.gen) || 1), 1);
    const tagged = extractOrderedTaggedKeys(msg);
    const existingReadyCount = (state.serverData && typeof state.serverData.existing_ready_count === "number")
      ? state.serverData.existing_ready_count
      : visibleCells().filter((c) => c.status === "ready").length;
    const slotCount = Math.max(1, Math.min(16, spec.count || g.count || 16));
    const letters = "ABCDEFGHIJKLMNOP";

    const nextGenMatch = msg.match(NEXT_GEN_RE);
    let explicitNextGen = null;
    if (nextGenMatch) {
      explicitNextGen = nextGenMatch[1]
        ? Math.max(1, Math.min(9, Number(nextGenMatch[1])))
        : Math.min(9, maxGen + 1);
    }

    if (existingReadyCount === 0) {
      const targets = [];
      for (let i = 0; i < slotCount; i++) targets.push("1" + letters[i]);
      return { mode: "generate", keep: [], targets, slots: targets.slice(), targetGen: 1 };
    }

    if (tagged.length > 0 && KEEP_INTENT_RE.test(msg)) {
      let keep = tagged.slice();
      let explicitTargets = [];
      const splitMatch =
        /\b(?:regenerate|replace|rewrite|restyle|redesign|recreate|revise|remake|refresh|update|redo|change|edit|modify)\b/i.exec(msg) ||
        /\bfor\b/i.exec(msg);
      if (splitMatch) {
        const beforeKeys = extractOrderedTaggedKeys(msg.slice(0, splitMatch.index));
        const afterKeys = extractOrderedTaggedKeys(msg.slice(splitMatch.index + splitMatch[0].length));
        if (beforeKeys.length > 0) {
          keep = beforeKeys.slice();
          const tmpKeep = new Set(keep);
          explicitTargets = afterKeys.filter((k) => !tmpKeep.has(k));
        }
      }
      const latestGenObj = gens.find((item) => Number(item.gen || 1) === maxGen) || null;
      const reusing = explicitNextGen === null && maxGen > 1 && latestGenObj && !genHasOwnReadyClient(latestGenObj);
      const targetGen = explicitNextGen !== null ? explicitNextGen : (reusing ? maxGen : Math.min(9, maxGen + 1));
      const parentObj = reusing
        ? (gens.find((item) => Number(item.gen || 1) === Number(latestGenObj.parent_gen || Math.max(1, targetGen - 1))) || g)
        : g;
      const sourceSlots = (parentObj && Array.isArray(parentObj.slots) && parentObj.slots.length)
        ? parentObj.slots
        : ((parentObj && Array.isArray(parentObj.cells)) ? parentObj.cells.map((c) => c.key) : []);
      const expLetters = explicitTargets.length ? explicitTargets.map((k) => k[1]).filter(Boolean) : null;
      const built = buildNextGenSlotsClient(targetGen, slotCount, keep, sourceSlots, expLetters);
      return {
        mode: "keep_and_regenerate",
        keep: built.keep,
        targets: built.targets,
        slots: built.slots,
        targetGen,
        parentGen: parentObj ? Number(parentObj.gen || 1) : Math.max(1, targetGen - 1)
      };
    }

    if (tagged.length > 0) {
      return { mode: "revise", keep: [], targets: tagged.slice(), slots: [], targetGen: Number(g.gen) || 1 };
    }

    const targetGen = explicitNextGen !== null ? explicitNextGen : (Number(g.gen) || 1);
    const targets = [];
    for (let i = 0; i < slotCount; i++) targets.push(String(targetGen) + letters[i]);
    return { mode: "regenerate_all", keep: [], targets, slots: targets.slice(), targetGen };
  }

  function applyOptimisticGenerationIfNeeded(plan) {
    if (!state.serverData || !plan || plan.mode !== "keep_and_regenerate" || !Array.isArray(plan.slots) || !plan.slots.length) {
      return;
    }
    const gens = Array.isArray(state.serverData.generations) ? state.serverData.generations : [];
    const targetGen = Number(plan.targetGen || 2);
    const keepSet = new Set((plan.keep || []).map((k) => String(k || "").toUpperCase()));
    const letters = "ABCDEFGHIJKLMNOP";
    const newCells = plan.slots.map((sk, idx) => {
      const slotLetter = letters[idx] || sk[1] || "A";
      const originGen = Number(sk[0] || targetGen);
      const isKept = keepSet.has(sk);
      const found = findCellByKey(sk);
      if (found && found.cell && (isKept || originGen !== targetGen)) {
        return {
          ...found.cell,
          key: sk,
          gen: targetGen,
          origin_gen: originGen,
          letter: slotLetter,
          slot_letter: slotLetter,
          kept: isKept,
          carried_over: originGen !== targetGen,
          kept_from_gen: (isKept && originGen !== targetGen) ? originGen : null,
          lineage: isKept ? `Kept from Gen ${originGen}` : `Carried from Gen ${originGen}`
        };
      }
      return {
        key: sk,
        gen: targetGen,
        origin_gen: targetGen,
        letter: slotLetter,
        slot_letter: slotLetter,
        v_alias: "v" + (idx + 1),
        name: "Variation " + sk,
        accent: "",
        kind: (state.serverData && state.serverData.artifact_type) || "html",
        status: "pending",
        kept: false,
        carried_over: false,
        kept_from_gen: null,
        lineage: `inspired by ${(plan.keep || []).slice(0, 3).join(", ")}`,
        revision: 0,
        mtime_ns: 0,
        preview_url: `/sites/${sk}/`,
        open_url: `/sites/${sk}/`
      };
    });
    const readyInNew = newCells.filter((c) => c.status === "ready").length;
    const genRecord = {
      gen: targetGen,
      label: `Gen ${targetGen}`,
      summary: `${keepSet.size} kept · ${Math.max(0, plan.slots.length - keepSet.size)} new`,
      count: plan.slots.length,
      ready_count: readyInNew,
      own_ready_count: 0,
      kept_count: keepSet.size,
      kept_keys: Array.from(keepSet),
      slots: plan.slots.slice(),
      target_keys: (plan.targets || []).slice(),
      parent_gen: plan.parentGen || Math.max(1, targetGen - 1),
      cells: newCells
    };
    const existingIdx = gens.findIndex((item) => Number(item.gen || 1) === targetGen);
    if (existingIdx >= 0) {
      gens[existingIdx] = genRecord;
      state.genIndex = existingIdx;
    } else {
      gens.push(genRecord);
      gens.sort((a, b) => Number(a.gen || 1) - Number(b.gen || 1));
      state.genIndex = gens.findIndex((item) => Number(item.gen || 1) === targetGen);
    }
    state.serverData.generations = gens;
    renderAll(false);
  }

  function applyOptimisticReplyWorkers(targetKeys, keptKeys, planMode) {
    const cleanKept = (keptKeys || []).filter(Boolean).map((k) => String(k).toUpperCase());
    const keptSet = new Set(cleanKept);
    const cleanTargets = (targetKeys || []).filter(Boolean).map((k) => String(k).toUpperCase()).filter((k) => !keptSet.has(k));
    if (!cleanTargets.length) return;
    const nowMs = estimatedServerNowMs();
    const tagPreview = cleanTargets.slice(0, 4).map((k) => "@" + k).join(", ") +
      (cleanTargets.length > 4 ? ` +${cleanTargets.length - 4}` : "");
    const targetNoun = cleanTargets.length === 1 ? "1 card" : `${cleanTargets.length} cards`;
    const backendLabel = cleanCopy((workerState.data && workerState.data.backend_label) || "Gemini API");
    const stepText = (planMode === "keep_and_regenerate" || planMode === "regenerate_all")
      ? "Regenerating..."
      : "Queued";
    const statusMessage = cleanKept.length
      ? `Keeping ${cleanKept.slice(0, 3).map((k) => "@" + k).join(", ")} · regenerating ${targetNoun}`
      : `Regenerating ${targetNoun} (${tagPreview})`;

    applyIncomingWorkers({
      seq: Math.max(0, workerState.seq),
      run_id: "optimistic-" + Date.now(),
      phase: "working",
      mode: planMode || "",
      backend_label: backendLabel,
      ready_count: currentReadySlotCount(),
      targets: cleanTargets,
      kept_keys: cleanKept,
      server_now_ms: nowMs,
      orchestrator: {
        label: backendLabel,
        status: "WORKING",
        message: statusMessage,
        started_ms: nowMs,
        ended_ms: 0
      },
      workers: cleanTargets.map((k) => ({
        key: k,
        status: "QUEUED",
        step: stepText,
        started_ms: nowMs,
        ended_ms: 0
      }))
    });
  }

  async function postReplyToServer(payload, targetKeys, keptKeys, planMode) {
    const cleanFormatted = payload.formatted;
    const dispatchMode = payload.dispatch_mode === "queue" ? "queue" : "now";
    const chosenModel = cleanCopy(
      payload.model ||
      (dockModelSelectEl && dockModelSelectEl.value) ||
      state.selectedModel ||
      DEFAULT_MODEL
    );
    const { _optimisticPlan: optimisticPlan, ...wirePayload } = payload || {};
    const fullPayload = {
      ...wirePayload,
      model: chosenModel,
      dispatch_mode: dispatchMode,
      now: dispatchMode !== "queue",
      queue: dispatchMode === "queue",
      cli_flag: dispatchMode === "queue" ? "--queue" : "--now",
      attachments: Array.isArray(wirePayload.attachments) ? wirePayload.attachments : []
    };

    window.__lastDispatchedReply = cleanFormatted;
    window.__lastDispatchedPayload = fullPayload;
    state.lastSentFormatted = cleanFormatted;
    state.localReplies.unshift({ formatted: cleanFormatted, scope: fullPayload.scope });
    state.lastSent = {
      scope: fullPayload.scope,
      tags: Array.isArray(fullPayload.tags)
        ? fullPayload.tags.slice()
        : extractOrderedTaggedKeys(fullPayload.message || ""),
      message: cleanCopy(fullPayload.message || ""),
      formatted: cleanFormatted,
      model: chosenModel,
      dispatch_mode: dispatchMode,
      cli_flag: fullPayload.cli_flag,
      attachments: fullPayload.attachments.map((a) => ({ ...a })),
      sent_at_label: formatLastSentTime(new Date()),
      expanded: false
    };

    const currentPhase = (workerState.data && workerState.data.phase) || "idle";
    const isRunActive = currentPhase === "planning" || currentPhase === "working";
    if (optimisticPlan && !(dispatchMode === "queue" && isRunActive)) {
      applyOptimisticGenerationIfNeeded(optimisticPlan);
    }
    if (targetKeys && targetKeys.length && !(dispatchMode === "queue" && isRunActive)) {
      applyOptimisticReplyWorkers(targetKeys, keptKeys || [], planMode || "");
    }

    renderLastSentBar();
    renderSubbarAndGenTabs();
    renderBottomBar();
    renderSplitRail();
    showToast(cleanFormatted);

    try {
      if (window.parent && window.parent !== window) {
        window.parent.postMessage(
          { type: "antigravity-design-grid-reply", ...fullPayload },
          "*"
        );
      }
    } catch (_) {}

    try {
      const resp = await fetch("/api/reply", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(fullPayload)
      });
      if (resp.ok) {
        const resJson = await resp.json();
        window.__lastReplyResponse = resJson;
        if (resJson && resJson.worker_run) {
          applyIncomingWorkers(resJson.worker_run);
        }
      }
    } catch (_) {}

    renderSubbarAndGenTabs();
    renderBottomBar();
    renderSplitRail();
  }

  function dispatchCellReply(key, rawMessage, fromModal) {
    const msg = cleanCopy((rawMessage || "").trim());
    if (!msg) return;
    const found = findCellByKey(key);
    const genNum = found ? found.gen : 1;
    const cellName = cleanCopy(found ? found.cell.name : key);
    const isKeep = KEEP_INTENT_RE.test(msg);
    const spec = activeSpec();
    const formatted = isKeep ? `[Keep ${key}] ${msg}` : `[${key} · ${cellName}] ${msg}`;
    const plan = isKeep
      ? resolveClientReplyPlan(`@${key} ${msg}`)
      : { mode: "revise", keep: [], targets: [key] };

    state.notes[key] = msg;
    syncSelectionAndBottomBar();
    postReplyToServer(
      {
        scope: isKeep ? `Keep ${key}` : key,
        gen: genNum,
        count: spec.count,
        name: cellName,
        message: msg,
        formatted,
        tags: [key],
        keep_keys: plan.keep,
        mode: plan.mode,
        dispatch_mode: "now",
        model: (dockModelSelectEl && dockModelSelectEl.value) || state.selectedModel,
        attachments: [],
        _optimisticPlan: plan
      },
      plan.targets,
      plan.keep,
      plan.mode
    );

    if (fromModal) {
      const modalInp = document.getElementById("modalReplyInput");
      if (modalInp) modalInp.value = "";
      const sentPill = document.getElementById("modalSentPill");
      if (sentPill) {
        sentPill.textContent = "↳ Sent: " + formatted;
        sentPill.classList.add("visible");
      }
    }
  }

  function dispatchGeneralReply(rawMessage, dispatchMode) {
    if (voiceState.recording) {
      stopVoiceRecording(true);
    }
    const rawTrimmed = cleanCopy((rawMessage || "").replace(/\s+/g, " ").trim());
    const attsToSend = state.attachments.map((a) => ({ ...a }));
    if (!rawTrimmed && !attsToSend.length) return;

    const msg = rawTrimmed || `[Attached: ${attsToSend.map((a) => a.name).join(", ")}]`;
    const mode = dispatchMode === "queue" ? "queue" : "now";
    const chosenModel = cleanCopy(
      (dockModelSelectEl && dockModelSelectEl.value) || state.selectedModel || DEFAULT_MODEL
    );

    const g = currentGenObj();
    const spec = activeSpec();
    const validTagged = extractOrderedTaggedKeys(rawTrimmed);
    const plan = resolveClientReplyPlan(rawTrimmed);

    let scope = `All ${spec.count}`;
    let name = "";
    let formatted = `[All ${spec.count} · Gen ${g.gen}] ${msg}`;

    if (plan.mode === "keep_and_regenerate") {
      scope = `Keep ${plan.keep.join(", ")}`;
      formatted = `[Keep ${plan.keep.join(", ")}] ${msg}`;
    } else if (plan.mode === "revise" && validTagged.length === 1) {
      scope = validTagged[0];
      const found = findCellByKey(scope);
      name = cleanCopy(found ? found.cell.name : scope);
      formatted = `[${scope} · ${name}] ${msg}`;
      state.notes[scope] = msg;
    } else if (plan.mode === "revise" && validTagged.length > 1) {
      scope = validTagged.join(", ");
      formatted = `[${scope}] ${msg}`;
      validTagged.forEach((k) => { state.notes[k] = msg; });
    }

    state.attachments = [];
    userEditedLatch = false;
    if (bottomPromptEl) {
      bottomPromptEl.value = "";
    }
    syncSelectionAndBottomBar();
    postReplyToServer(
      {
        scope,
        gen: g.gen,
        count: spec.count,
        name,
        message: msg,
        formatted,
        tags: validTagged,
        keep_keys: plan.keep,
        mode: plan.mode,
        model: chosenModel,
        dispatch_mode: mode,
        attachments: attsToSend,
        _optimisticPlan: plan
      },
      plan.targets,
      plan.keep,
      plan.mode
    );
  }

  function togglePin(key) {
    const i = state.pinned.indexOf(key);
    if (i >= 0) state.pinned.splice(i, 1);
    else state.pinned.push(key);
    state.renderedSig = {};
    renderGridIncremental(false);
  }

  function openLightbox(key) {
    const found = findCellByKey(key);
    const cell = found ? found.cell : {
      key,
      name: "Variation " + key,
      lineage: "Gen 1 seed",
      preview_url: "/sites/" + key + "/",
      open_url: "/sites/" + key + "/"
    };
    state.lightboxKey = key;

    document.getElementById("modalTitleBadge").textContent = key;
    document.getElementById("modalTitleText").textContent = cleanCopy(cell.name);
    document.getElementById("modalLineageBadge").textContent = cleanCopy(cell.lineage || "Gen 1 seed");
    document.getElementById("modalOpenTabLink").href = cell.open_url || cell.preview_url;
    document.getElementById("modalFoot").style.display = "flex";
    document.getElementById("modalPrevBtn").style.display = "inline-flex";
    document.getElementById("modalNextBtn").style.display = "inline-flex";

    const sentEl = document.getElementById("modalSentPill");
    sentEl.textContent = "";
    sentEl.classList.remove("visible");

    const modalInp = document.getElementById("modalReplyInput");
    modalInp.value = "";
    modalInp.placeholder = `Reply on ${key} · ${cleanCopy(cell.name)}...`;
    modalInp.setAttribute("aria-label", `Reply on ${key} · ${cleanCopy(cell.name)}`);

    const bodyEl = document.getElementById("modalBody");
    bodyEl.innerHTML = `<iframe class="modal-iframe" src="${escapeHtml(cell.preview_url)}" title="Interactive preview ${escapeHtml(key)}"></iframe>`;
    document.getElementById("modalBackdrop").classList.add("open");
  }

  function openCompareKeepersModal() {
    state.lightboxKey = null;
    document.getElementById("modalTitleBadge").textContent = "Keepers";
    document.getElementById("modalTitleText").textContent = "Side-by-Side Comparison";
    document.getElementById("modalLineageBadge").textContent = state.pinned.length + " pinned";
    document.getElementById("modalPrevBtn").style.display = "none";
    document.getElementById("modalNextBtn").style.display = "none";
    document.getElementById("modalFoot").style.display = "none";

    const cardsHtml = state.pinned.map((k) => {
      const found = findCellByKey(k);
      if (!found) return "";
      return `<div class="compare-item">
        <iframe src="${escapeHtml(found.cell.preview_url)}" title="Compare ${escapeHtml(k)}"></iframe>
        <div class="compare-item-meta">
          <span class="tile-code">${escapeHtml(k)}</span>
          <span>${escapeHtml(found.cell.name)}</span>
        </div>
      </div>`;
    }).join("");

    document.getElementById("modalBody").innerHTML = `<div class="compare-grid">${cardsHtml || "<span style='color:var(--muted)'>Pin cells first to compare side by side.</span>"}</div>`;
    document.getElementById("modalBackdrop").classList.add("open");
  }

  function stepLightbox(delta) {
    if (!state.lightboxKey) return;
    const cells = visibleCells();
    const curIdx = Math.max(0, cells.findIndex((c) => c.key === state.lightboxKey));
    const next = cells[(curIdx + delta + cells.length) % cells.length];
    if (next) openLightbox(next.key);
  }

  function renderAll(allowPopAnimation) {
    syncTopChrome();
    renderSubbarAndGenTabs();
    renderGridIncremental(allowPopAnimation);
  }

  function applyIncomingState(newState) {
    const prevHadReady = Boolean(
      state.serverData &&
      (
        (typeof state.serverData.existing_ready_count === "number" && state.serverData.existing_ready_count > 0) ||
        ((state.serverData.generations || []).some((g) => (g.ready_count || 0) > 0))
      )
    );
    const prevHadReplies = state.localReplies.length > 0 || Boolean(state.lastSent);
    const nextExistingReady = (newState && typeof newState.existing_ready_count === "number")
      ? newState.existing_ready_count
      : ((newState && newState.generations || []).reduce((acc, g) => acc + (g.ready_count || 0), 0));
    const nextReplies = (newState && Array.isArray(newState.recent_replies)) ? newState.recent_replies : [];
    const isWorkspaceReset = Boolean(
      state.hadInitialLoad &&
      nextExistingReady === 0 &&
      nextReplies.length === 0 &&
      (prevHadReady || prevHadReplies)
    );
    if (isWorkspaceReset) {
      state.localReplies = [];
      state.pinned = [];
      state.notes = {};
      state.lastSent = null;
      state.lastSentFormatted = "";
      state.renderedSig = {};
      state.genIndex = 0;
      const gridEl = document.getElementById("designGrid");
      if (gridEl) {
        gridEl.innerHTML = "";
      }
    }
    const prevGenCount = (state.serverData && Array.isArray(state.serverData.generations))
      ? state.serverData.generations.length
      : 0;
    const nextGenCount = (newState && Array.isArray(newState.generations))
      ? newState.generations.length
      : 0;
    const allowPop = state.hadInitialLoad && !isWorkspaceReset;
    state.serverData = newState;
    if (!isWorkspaceReset && prevGenCount > 0 && nextGenCount > prevGenCount) {
      state.genIndex = nextGenCount - 1;
    }
    state.hadInitialLoad = true;
    if (newState && newState.worker_run) {
      applyIncomingWorkers(newState.worker_run);
    }
    renderAll(allowPop);
  }

  function refreshEntitledModelsFromApi() {
    if (!dockModelSelectEl) return;
    fetch("/api/models")
      .then((r) => (r.ok ? r.json() : null))
      .then((data) => {
        const models = data && Array.isArray(data.models) ? data.models : [];
        if (!models.length) return;
        const curVal = dockModelSelectEl.value || state.selectedModel || DEFAULT_MODEL;
        dockModelSelectEl.innerHTML = models
          .map((m) => {
            const lbl = cleanCopy(m.label || "");
            const sel = lbl === curVal ? " selected" : "";
            return `<option value="${escapeHtml(lbl)}"${sel}>${escapeHtml(lbl)}</option>`;
          })
          .join("");
        if (models.some((m) => m.label === curVal)) {
          dockModelSelectEl.value = curVal;
        }
        state.selectedModel = dockModelSelectEl.value || DEFAULT_MODEL;
        syncMicVisibilityAndAudioForModel(state.selectedModel);
      })
      .catch(() => {});
  }

  function connectLiveUpdates() {
    refreshEntitledModelsFromApi();
    fetch("/api/state")
      .then((r) => r.json())
      .then((s) => applyIncomingState(s))
      .catch(() => renderAll(false));

    if (typeof EventSource !== "undefined") {
      const es = new EventSource("/api/events");
      es.addEventListener("state", (ev) => {
        try {
          const parsed = JSON.parse(ev.data);
          applyIncomingState(parsed);
        } catch (_) {}
      });
      es.addEventListener("workers", (ev) => {
        try {
          const parsed = JSON.parse(ev.data);
          applyIncomingWorkers(parsed);
        } catch (_) {}
      });
      es.addEventListener("error", () => {
        fetch("/api/status")
          .then((r) => r.json())
          .then((w) => applyIncomingWorkers(w))
          .catch(() => {});
      });
    }
  }

  // Event Wiring
  document.querySelectorAll("[data-layout]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.layout = btn.dataset.layout;
      closeMentionPopover();
      renderAll(false);
    });
  });

  document.querySelectorAll("[data-grid]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.gridOverride = btn.dataset.grid;
      const p = PRESET_SPECS[state.gridOverride];
      state.autoFit = Boolean(p && p.autoDefault);
      closeMentionPopover();
      renderAll(false);
    });
  });

  document.getElementById("autoFitToggleBtn").addEventListener("click", () => {
    state.autoFit = !state.autoFit;
    renderAll(false);
  });

  document.querySelectorAll("[data-density]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.density = btn.dataset.density;
      state.cardMinPx = DENSITY_PX[state.density] || 300;
      state.autoFit = true;
      renderAll(false);
    });
  });

  if (bottomPromptEl) {
    bottomPromptEl.addEventListener("compositionstart", () => {
      mentionState.isComposing = true;
    });
    bottomPromptEl.addEventListener("compositionend", () => {
      mentionState.isComposing = false;
      userEditedLatch = normPrompt(serializeBottomPrompt()) !== "";
      syncBottomPromptEmptyFlag();
      renderMentionPopover();
      syncSelectionAndBottomBar();
    });

    bottomPromptEl.addEventListener("beforeinput", (e) => {
      if (mentionState.isComposing || e.isComposing) return;
      if (e.inputType === "insertParagraph" || e.inputType === "insertLineBreak") {
        e.preventDefault();
        if (mentionState.open && mentionState.candidates.length && mentionState.activeKey) {
          commitMentionOption(mentionState.activeKey);
        } else {
          dispatchGeneralReply(bottomPromptEl.value);
        }
        return;
      }
      if (e.inputType === "deleteContentBackward" && !mentionState.open) {
        if (tryAtomicBackspacePill()) {
          e.preventDefault();
        }
      }
    });

    bottomPromptEl.addEventListener("keydown", (e) => {
      if (mentionState.isComposing || e.isComposing) return;
      if (mentionState.open) {
        if (e.key === "ArrowDown" && mentionState.candidates.length) {
          e.preventDefault();
          e.stopPropagation();
          const cur = mentionState.candidates.findIndex((c) => c.key === mentionState.activeKey);
          const next = mentionState.candidates[(cur + 1 + mentionState.candidates.length) % mentionState.candidates.length];
          mentionState.activeKey = next.key;
          renderMentionPopover();
          return;
        }
        if (e.key === "ArrowUp" && mentionState.candidates.length) {
          e.preventDefault();
          e.stopPropagation();
          const cur = mentionState.candidates.findIndex((c) => c.key === mentionState.activeKey);
          const prev = mentionState.candidates[(cur - 1 + mentionState.candidates.length) % mentionState.candidates.length];
          mentionState.activeKey = prev.key;
          renderMentionPopover();
          return;
        }
        if ((e.key === "Enter" || e.key === "Tab") && mentionState.candidates.length && mentionState.activeKey) {
          e.preventDefault();
          e.stopPropagation();
          commitMentionOption(mentionState.activeKey);
          return;
        }
        if (e.key === "Escape") {
          e.preventDefault();
          e.stopPropagation();
          const ctx = getActiveMentionContext();
          mentionState.dismissedSig = ctx ? `${ctx.atOffset}:${ctx.query}` : "__closed__";
          closeMentionPopover();
          return;
        }
      } else {
        if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
          e.preventDefault();
          e.stopPropagation();
          dispatchGeneralReply(bottomPromptEl.value, "queue");
          return;
        }
        if (e.key === "Enter" && !e.shiftKey) {
          e.preventDefault();
          e.stopPropagation();
          if (voiceState.recording) {
            stopVoiceRecording(true);
            return;
          }
          dispatchGeneralReply(bottomPromptEl.value, "now");
          return;
        }
        if (e.key === "Backspace") {
          if (tryAtomicBackspacePill()) {
            e.preventDefault();
            e.stopPropagation();
            return;
          }
        }
      }
    });

    bottomPromptEl.addEventListener("input", () => {
      if (normPrompt(serializeBottomPrompt()) === "") {
        userEditedLatch = false;
      } else {
        userEditedLatch = true;
      }
      syncBottomPromptEmptyFlag();
      if (!mentionState.isComposing) {
        renderMentionPopover();
        syncSelectionAndBottomBar();
      }
    });

    bottomPromptEl.addEventListener("paste", (e) => {
      const cd = e.clipboardData || window.clipboardData;
      const pastedFiles = extractClipboardFiles(cd);
      if (pastedFiles.length > 0) {
        e.preventDefault();
        e.stopPropagation();
        attachFilesFromList(pastedFiles);
        return;
      }
      e.preventDefault();
      const raw = (cd && cd.getData("text/plain")) || "";
      const cleaned = cleanCopy(raw).replace(/[\r\n]+/g, " ");
      if (!cleaned) return;
      const sel = window.getSelection();
      if (sel && sel.rangeCount && bottomPromptEl.contains(sel.anchorNode)) {
        const r = sel.getRangeAt(0);
        r.deleteContents();
        const frag = buildPromptFragmentFromText(cleaned);
        const lastChild = frag.lastChild;
        r.insertNode(frag);
        if (lastChild) placeCaretAfterNode(lastChild);
      } else {
        bottomPromptEl.appendChild(buildPromptFragmentFromText(cleaned));
      }
      userEditedLatch = normPrompt(serializeBottomPrompt()) !== "";
      syncBottomPromptEmptyFlag();
      renderMentionPopover();
      syncSelectionAndBottomBar();
    });

    bottomPromptEl.addEventListener("click", (e) => {
      const pill = e.target.closest(".mention-pill");
      if (pill && bottomPromptEl.contains(pill)) {
        e.preventDefault();
        e.stopPropagation();
        const rect = pill.getBoundingClientRect();
        if (e.clientX >= rect.right - 20) {
          removeMentionPillElement(pill);
        } else {
          const nxt = pill.nextSibling;
          if (nxt && nxt.nodeType === Node.TEXT_NODE && (nxt.nodeValue || "").startsWith(" ")) {
            bottomPromptEl.focus({ preventScroll: true });
            const sel = window.getSelection();
            if (sel) {
              const r = document.createRange();
              r.setStart(nxt, 1);
              r.collapse(true);
              sel.removeAllRanges();
              sel.addRange(r);
            }
          } else {
            placeCaretAfterNode(pill);
          }
          pulseGridCard(pill.dataset.mentionKey);
        }
        return;
      }
      if (!mentionState.isComposing) {
        renderMentionPopover();
      }
    });
  }

  if (mentionPopoverEl) {
    mentionPopoverEl.addEventListener("mousedown", (e) => {
      e.preventDefault();
    });
    mentionPopoverEl.addEventListener("click", (e) => {
      e.stopPropagation();
      const closeBtn = e.target.closest("[data-mention-close]");
      if (closeBtn) {
        const ctx = getActiveMentionContext();
        mentionState.dismissedSig = ctx ? `${ctx.atOffset}:${ctx.query}` : "__closed__";
        closeMentionPopover();
        return;
      }
      const opt = e.target.closest("[data-mention-opt]");
      if (opt && opt.dataset.mentionOpt) {
        commitMentionOption(opt.dataset.mentionOpt);
      }
    });
  }

  if (agentStatusBarEl) {
    agentStatusBarEl.addEventListener("mousedown", (e) => {
      if (document.activeElement === bottomPromptEl) {
        e.preventDefault();
      }
    });
    agentStatusBarEl.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleWorkerDrawer();
    });
  }

  if (agentWorkerDrawerEl) {
    agentWorkerDrawerEl.addEventListener("mousedown", (e) => {
      e.preventDefault();
    });
    agentWorkerDrawerEl.addEventListener("mouseover", (e) => {
      const row = e.target.closest("[data-drawer-card]");
      clearDrawerCrossHighlights();
      if (row && row.dataset.drawerCard) {
        const tile = document.querySelector(`[data-tile-key="${row.dataset.drawerCard}"]`);
        if (tile) tile.classList.add("tile-xhl");
      }
    });
    agentWorkerDrawerEl.addEventListener("mouseleave", () => {
      clearDrawerCrossHighlights();
    });
    agentWorkerDrawerEl.addEventListener("click", (e) => {
      e.stopPropagation();
      if (e.target.closest("[data-wdrawer-close]")) {
        closeWorkerDrawer();
        return;
      }
      const row = e.target.closest("[data-drawer-card]");
      if (row && row.dataset.drawerCard) {
        pulseGridCard(row.dataset.drawerCard);
      }
    });
  }

  if (lastSentBarEl) {
    lastSentBarEl.addEventListener("click", (e) => {
      if (e.target.closest(".dock-attachment-remove")) return;
      e.stopPropagation();
      toggleLastSentExpand();
    });
    lastSentBarEl.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        toggleLastSentExpand();
      }
    });
  }

  if (micBtnEl) {
    micBtnEl.addEventListener("mousedown", (e) => e.preventDefault());
    micBtnEl.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleVoiceRecording();
    });
  }

  if (attachBtnEl && dockFileInputEl) {
    attachBtnEl.addEventListener("click", () => {
      dockFileInputEl.click();
    });
    dockFileInputEl.addEventListener("change", () => {
      if (dockFileInputEl.files && dockFileInputEl.files.length) {
        attachFilesFromList(dockFileInputEl.files);
        dockFileInputEl.value = "";
      }
    });
  }

  if (voiceAudioInputEl) {
    voiceAudioInputEl.addEventListener("change", () => {
      if (voiceAudioInputEl.files && voiceAudioInputEl.files.length) {
        hideMicFallbackTooltip();
        attachFilesFromList(voiceAudioInputEl.files);
        voiceAudioInputEl.value = "";
      }
    });
  }

  if (dockModelSelectEl) {
    dockModelSelectEl.addEventListener("change", () => {
      state.selectedModel = dockModelSelectEl.value || DEFAULT_MODEL;
      syncMicVisibilityAndAudioForModel(state.selectedModel);
      if (bottomPromptEl) {
        bottomPromptEl.focus({ preventScroll: true });
        const sel = window.getSelection();
        if (sel) {
          const r = document.createRange();
          r.selectNodeContents(bottomPromptEl);
          r.collapse(false);
          sel.removeAllRanges();
          sel.addRange(r);
        }
      }
    });
  }

  if (queueReplyBtnEl) {
    queueReplyBtnEl.addEventListener("click", () => {
      dispatchGeneralReply(bottomPromptEl ? bottomPromptEl.value : "", "queue");
    });
  }

  if (generalReplyDockEl) {
    generalReplyDockEl.addEventListener("dragover", (e) => {
      e.preventDefault();
      generalReplyDockEl.classList.add("drag-over");
    });
    generalReplyDockEl.addEventListener("dragleave", (e) => {
      if (!generalReplyDockEl.contains(e.relatedTarget)) {
        generalReplyDockEl.classList.remove("drag-over");
      }
    });
    generalReplyDockEl.addEventListener("drop", (e) => {
      e.preventDefault();
      e.stopPropagation();
      generalReplyDockEl.classList.remove("drag-over");
      const files = extractClipboardFiles(e.dataTransfer);
      if (files.length) {
        attachFilesFromList(files);
      }
    });
  }

  document.addEventListener("paste", (e) => {
    if (e.defaultPrevented) return;
    const files = extractClipboardFiles(e.clipboardData || window.clipboardData);
    if (files.length) {
      e.preventDefault();
      attachFilesFromList(files);
    }
  });

  document.getElementById("generalReplyForm").addEventListener("submit", (e) => {
    e.preventDefault();
    dispatchGeneralReply(document.getElementById("bottomPromptInput").value, "now");
  });

  document.addEventListener("click", (e) => {
    if (
      mentionState.open &&
      !e.target.closest("#mentionPopover") &&
      !e.target.closest("#bottomPromptInput")
    ) {
      closeMentionPopover();
    }
    if (
      workerState.drawerOpen &&
      !e.target.closest("#agentWorkerDrawer") &&
      !e.target.closest("#agentStatusBar")
    ) {
      closeWorkerDrawer();
    }
  });

  document.getElementById("openCompareModalBtn").addEventListener("click", openCompareKeepersModal);
  document.getElementById("modalCloseBtn").addEventListener("click", () => {
    document.getElementById("modalBackdrop").classList.remove("open");
  });
  document.getElementById("modalBackdrop").addEventListener("click", (e) => {
    if (e.target.id === "modalBackdrop") {
      document.getElementById("modalBackdrop").classList.remove("open");
    }
  });
  document.getElementById("modalPrevBtn").addEventListener("click", () => stepLightbox(-1));
  document.getElementById("modalNextBtn").addEventListener("click", () => stepLightbox(1));
  document.getElementById("modalPinBtn").addEventListener("click", () => {
    if (state.lightboxKey) togglePin(state.lightboxKey);
  });
  document.getElementById("modalReplyForm").addEventListener("submit", (e) => {
    e.preventDefault();
    if (state.lightboxKey) {
      dispatchCellReply(state.lightboxKey, document.getElementById("modalReplyInput").value, true);
    }
  });

  document.addEventListener("keydown", (e) => {
    const modal = document.getElementById("modalBackdrop");
    if (e.key === "Escape") {
      if (mentionState.open) {
        e.preventDefault();
        e.stopPropagation();
        const ctx = getActiveMentionContext();
        mentionState.dismissedSig = ctx ? `${ctx.atOffset}:${ctx.query}` : "__closed__";
        closeMentionPopover();
        return;
      }
      if (modal.classList.contains("open")) {
        e.preventDefault();
        e.stopPropagation();
        modal.classList.remove("open");
        return;
      }
      if (workerState.drawerOpen) {
        e.preventDefault();
        e.stopPropagation();
        closeWorkerDrawer();
      }
      return;
    }
    if (modal.classList.contains("open") && document.activeElement !== document.getElementById("modalReplyInput")) {
      if (e.key === "ArrowLeft") stepLightbox(-1);
      if (e.key === "ArrowRight") stepLightbox(1);
    }
  }, true);

  window.addEventListener("resize", () => {
    const grid = document.getElementById("designGrid");
    syncGridLayoutStyles(grid, activeSpec());
    scaleAllIframes();
    renderAgentStatusBar();
    if (mentionState.open) {
      positionMentionPopover();
    }
    if (workerState.drawerOpen) {
      positionWorkerDrawer();
    }
  });

  if (window.visualViewport) {
    window.visualViewport.addEventListener("resize", () => {
      if (mentionState.open) positionMentionPopover();
      if (workerState.drawerOpen) positionWorkerDrawer();
    });
    window.visualViewport.addEventListener("scroll", () => {
      if (mentionState.open) positionMentionPopover();
      if (workerState.drawerOpen) positionWorkerDrawer();
    });
  }

  connectLiveUpdates();
})();
