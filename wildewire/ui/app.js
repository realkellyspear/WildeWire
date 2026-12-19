(() => {
  const TELEMETRY_ENGINES = [
    "google_web",
    "google_yt",
    "bing",
    "trends_rss",
    "wikimedia",
    "hn_algolia",
  ];

  const ENGINE_LABELS = {
    google_web: "Google",
    google_yt: "YouTube",
    bing: "Bing",
    trends_rss: "Trends",
    wikimedia: "Wikipedia",
    hn_algolia: "Hacker News",
  };

  function formatEngine(engineId) {
    if (!engineId) return "-";
    return ENGINE_LABELS[engineId] || String(engineId);
  }

  const TIER0_COLUMNS = [
    { key: "_rank", label: "#", type: "num", align: "num" },
    { key: "display_phrase", label: "Phrase", type: "text" },
    { key: "source_engine", label: "Primary Engine", type: "text" },
    { key: "relevance_score", label: "Score", type: "num", align: "num" },
    { key: "cross_engine_count", label: "Engines", type: "num", align: "num" },
    { key: "observation_count", label: "Hits", type: "num", align: "num" },
    { key: "first_seen_at", label: "First Seen", type: "date" },
  ];

  const CLASSIFIED_COLUMNS = [
    { key: "angle_score", label: "Rating", type: "num", align: "num" },
    { key: "intent_bucket", label: "Intent Bucket", type: "text" },
    { key: "canonical_topic", label: "Topic", type: "text" },
    { key: "display_phrase", label: "Phrase", type: "text" },
    { key: "relevance_score", label: "Score", type: "num", align: "num" },
    { key: "cross_engine_count", label: "Engines", type: "num", align: "num" },
    { key: "first_seen_at", label: "First Seen", type: "date" },
    { key: "rationale", label: "Rationale", type: "text" },
  ];

  const seedInput = document.getElementById("seed-input");
  const snipeBtn = document.getElementById("snipe-btn");
  const fastModeCheck = document.getElementById("fast-mode");
  const noLlmCheck = document.getElementById("no-llm");
  const progressStrip = document.getElementById("progress-strip");
  const progressText = document.getElementById("progress-text");
  const modeLiveSearch = document.getElementById("mode-live-search");
  const modeLiveAi = document.getElementById("mode-live-ai");
  const toolbar = document.getElementById("toolbar");
  const telemetryRow = document.getElementById("telemetry-row");
  const exportFormat = document.getElementById("export-format");
  const exportBtn = document.getElementById("export-btn");
  const copyMdBtn = document.getElementById("copy-md-btn");
  const emptyHero = document.getElementById("empty-hero");
  const resultsContainer = document.getElementById("results-container");
  const brandHeader = document.getElementById("brand-header");
  const brandFallback = document.getElementById("brand-fallback");
  const helpBtn = document.getElementById("help-btn");
  const helpModal = document.getElementById("help-modal");
  const helpCloseBtn = document.getElementById("help-close-btn");
  const aiSettingsTrigger = document.getElementById("ai-settings-trigger");
  const aiSettingsModal = document.getElementById("ai-settings-modal");
  const aiCloseBtn = document.getElementById("ai-close-btn");
  const aiUrlInput = document.getElementById("ai-url-input");
  const aiTestStatus = document.getElementById("ai-test-status");
  const aiTestBtn = document.getElementById("ai-test-btn");
  const aiSaveBtn = document.getElementById("ai-save-btn");
  const aiClearBtn = document.getElementById("ai-clear-btn");
  const presetPills = Array.from(document.querySelectorAll(".preset-pill"));
  const ctxMenu = document.getElementById("ctx-menu");
  const ctxButtons = ctxMenu ? Array.from(ctxMenu.querySelectorAll("[data-ctx-action]")) : [];

  let lastMarkdown = "";
  let isRunning = false;
  let llmOnline = false;
  let aiConfigured = true;
  let ctxTargetInput = null;
  let ctxCopyText = "";
  const tableRegistry = new Map();

  function openHelpModal() {
    if (!helpModal) return;
    helpModal.classList.remove("hidden");
  }

  function closeHelpModal() {
    if (!helpModal) return;
    helpModal.classList.add("hidden");
  }

  function syncPresetHighlights() {
    if (!aiUrlInput) return;
    const current = aiUrlInput.value.trim().replace(/\/+$/, "");
    for (const pill of presetPills) {
      const target = (pill.getAttribute("data-url") || "").replace(/\/+$/, "");
      pill.classList.toggle("active", Boolean(target) && current === target);
    }
  }

  function setAiTestStatus(message, state = "") {
    if (!aiTestStatus) return;
    aiTestStatus.classList.remove("hidden", "online", "offline");
    if (state === "online") aiTestStatus.classList.add("online");
    if (state === "offline") aiTestStatus.classList.add("offline");
    aiTestStatus.textContent = message;
  }

  function openAiModal() {
    if (!aiSettingsModal) return;
    if (aiTestStatus) aiTestStatus.classList.add("hidden");
    syncPresetHighlights();
    aiSettingsModal.classList.remove("hidden");
    if (aiUrlInput) aiUrlInput.focus();
  }

  function closeAiModal() {
    if (!aiSettingsModal) return;
    aiSettingsModal.classList.add("hidden");
  }

  function humanizeProgress(message) {
    let text = String(message || "Working...");
    for (const [rawId, label] of Object.entries(ENGINE_LABELS)) {
      text = text.replace(new RegExp(`\\b${rawId}\\b`, "g"), label);
    }
    return text;
  }

  function esc(val) {
    if (val === null || val === undefined) return "-";
    return String(val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function updateModeIndicator() {
    const useAi = aiConfigured && llmOnline && !noLlmCheck.checked;
    modeLiveSearch.classList.toggle("active", !useAi);
    modeLiveAi.classList.toggle("active", useAi);
  }

  function applyLlmStatus(payload) {
    llmOnline = Boolean(payload && payload.online);
    if (payload && typeof payload.configured === "boolean") {
      aiConfigured = payload.configured;
    } else {
      aiConfigured = true;
    }
    if (!aiConfigured) {
      noLlmCheck.checked = true;
    }
    updateModeIndicator();
  }

  function hideCtxMenu() {
    if (!ctxMenu) return;
    ctxMenu.classList.add("hidden");
  }

  function getSelectedText() {
    const sel = window.getSelection();
    return sel ? sel.toString() : "";
  }

  function isEditableInput(el) {
    if (!el) return false;
    const tag = el.tagName;
    return (tag === "INPUT" || tag === "TEXTAREA") && !el.disabled && !el.readOnly;
  }

  async function writeClipboardText(text) {
    if (!text) return false;
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (_err) {
      try {
        return document.execCommand("copy");
      } catch (_err2) {
        return false;
      }
    }
  }

  async function readClipboardText() {
    try {
      return await navigator.clipboard.readText();
    } catch (_err) {
      return null;
    }
  }

  function setProgress(msg, state = "idle") {
    progressStrip.classList.remove("running", "error");
    if (state === "running") progressStrip.classList.add("running");
    if (state === "error") progressStrip.classList.add("error");
    progressText.textContent = msg;
  }

  function setRunning(running) {
    isRunning = running;
    snipeBtn.disabled = running;
    seedInput.disabled = running;
    snipeBtn.textContent = running ? "Sniping..." : "Snipe";
  }

  function isMissingValue(val, type) {
    if (val === null || val === undefined) return true;
    const str = String(val).trim();
    if (str === "" || str === "-") return true;
    if (type === "num" && Number.isNaN(Number(val))) return true;
    return false;
  }

  function sortRows(rows, colDef, dir) {
    const mult = dir === "asc" ? 1 : -1;
    return [...rows].sort((a, b) => {
      let av = a[colDef.key];
      let bv = b[colDef.key];
      if (colDef.key === "source_engine") {
        av = formatEngine(av);
        bv = formatEngine(bv);
      }
      const aMissing = isMissingValue(av, colDef.type);
      const bMissing = isMissingValue(bv, colDef.type);

      // Always push missing / '-' values to the bottom
      if (aMissing && bMissing) return 0;
      if (aMissing) return 1;
      if (bMissing) return -1;

      if (colDef.type === "num") {
        return (Number(av) - Number(bv)) * mult;
      }
      if (colDef.type === "date") {
        return String(av).slice(0, 10).localeCompare(String(bv).slice(0, 10)) * mult;
      }
      return String(av).toLowerCase().localeCompare(String(bv).toLowerCase()) * mult;
    });
  }

  function renderTableMarkup(tableId) {
    const entry = tableRegistry.get(tableId);
    if (!entry) return "";
    const { kind, columns, rows, sortCol, sortDir } = entry;
    const colDef = columns.find((c) => c.key === sortCol);
    const displayRows = colDef ? sortRows(rows, colDef, sortDir) : rows;

    const headHtml = columns
      .map((c) => {
        const isSorted = c.key === sortCol;
        const indicator = isSorted
          ? `<span class="sort-indicator">${sortDir === "asc" ? "▲" : "▼"}</span>`
          : "";
        const classes = ["sortable"];
        if (c.align === "num") classes.push("num");
        if (isSorted) classes.push("sorted");
        return `<th class="${classes.join(" ")}" data-table-id="${esc(
          tableId
        )}" data-col-key="${esc(c.key)}">${esc(c.label)}${indicator}</th>`;
      })
      .join("");

    const bodyHtml = displayRows
      .map((row) => {
        if (kind === "classified") {
          return `<tr>
            <td class="num"><span class="score-pill">${esc(row.angle_score)}/5</span></td>
            <td><span class="bucket-badge">${esc(row.intent_bucket)}</span></td>
            <td>${esc(row.canonical_topic)}</td>
            <td class="phrase-cell">${esc(row.display_phrase)}</td>
            <td class="num">${esc(row.relevance_score)}</td>
            <td class="num">${esc(row.cross_engine_count)}</td>
            <td>${esc((row.first_seen_at || "").slice(0, 10) || "-")}</td>
            <td>${esc(row.rationale)}</td>
          </tr>`;
        }
        return `<tr>
          <td class="num">${esc(row._rank)}</td>
          <td class="phrase-cell">${esc(row.display_phrase)}</td>
          <td><span class="bucket-badge">${esc(formatEngine(row.source_engine))}</span></td>
          <td class="num">${esc(row.relevance_score)}</td>
          <td class="num">${esc(row.cross_engine_count)}</td>
          <td class="num">${esc(row.observation_count)}</td>
          <td>${esc((row.first_seen_at || "").slice(0, 10) || "-")}</td>
        </tr>`;
      })
      .join("");

    return `<thead><tr>${headHtml}</tr></thead><tbody>${bodyHtml}</tbody>`;
  }

  function renderTableCard(tableId, title, kind, rawRows, emptyMsg) {
    const header = title
      ? `<div class="table-card-header"><h3>${esc(title)}</h3></div>`
      : "";
    if (!rawRows.length) {
      return `<section class="table-card">${header}<div style="padding:16px;color:#A8D4FF;">${esc(
        emptyMsg
      )}</div></section>`;
    }

    const columns = kind === "classified" ? CLASSIFIED_COLUMNS : TIER0_COLUMNS;
    const rows =
      kind === "tier0"
        ? rawRows.map((r, idx) => ({ ...r, _rank: idx + 1 }))
        : [...rawRows];

    tableRegistry.set(tableId, {
      kind,
      columns,
      rows,
      sortCol: kind === "tier0" ? "_rank" : null,
      sortDir: "asc",
    });

    return `<section class="table-card">${header}<div class="table-wrap"><table data-table-id="${esc(
      tableId
    )}">${renderTableMarkup(tableId)}</table></div></section>`;
  }

  resultsContainer.addEventListener("click", (ev) => {
    const th = ev.target.closest("th.sortable[data-table-id][data-col-key]");
    if (!th) return;
    const tableId = th.getAttribute("data-table-id");
    const colKey = th.getAttribute("data-col-key");
    const entry = tableRegistry.get(tableId);
    if (!entry || !colKey) return;

    const colDef = entry.columns.find((c) => c.key === colKey);
    if (!colDef) return;

    if (entry.sortCol === colKey) {
      entry.sortDir = entry.sortDir === "asc" ? "desc" : "asc";
    } else {
      entry.sortCol = colKey;
      if (colKey === "_rank" || colDef.type === "text") {
        entry.sortDir = "asc";
      } else {
        entry.sortDir = "desc";
      }
    }

    const tableEl = resultsContainer.querySelector(
      `table[data-table-id="${CSS.escape(tableId)}"]`
    );
    if (tableEl) {
      tableEl.innerHTML = renderTableMarkup(tableId);
    }
  });

  window.__wildewireOnLlmStatus = (payload) => {
    applyLlmStatus(payload);
  };

  window.__wildewireOnProgress = (message) => {
    setProgress(humanizeProgress(message), "running");
  };

  window.__wildewireOnError = (message) => {
    setRunning(false);
    setProgress(message || "Scan failed.", "error");
  };

  window.__wildewireOnComplete = (payload) => {
    setRunning(false);
    if (!payload) return;
    lastMarkdown = payload.markdown || "";
    tableRegistry.clear();

    const hits = payload.collector_hits || {};
    telemetryRow.innerHTML = TELEMETRY_ENGINES.map(
      (eng) =>
        `<span class="telemetry-chip"><strong>${esc(formatEngine(eng))}</strong> ${Number(
          hits[eng] || 0
        )}</span>`
    ).join("");

    toolbar.classList.remove("hidden");
    emptyHero.classList.add("hidden");
    resultsContainer.classList.remove("hidden");

    const parts = [];
    if (payload.fatal_error) {
      parts.push(`<div class="note-box">${esc(payload.fatal_error)}</div>`);
    }

    if (payload.mode === "classified") {
      parts.push(
        renderTableCard(
          "top-angles",
          `Top Editorial Angles (${(payload.top_angles || []).length})`,
          "classified",
          payload.top_angles || [],
          "No high-leverage non-commodity angles classified for this seed."
        )
      );
      if ((payload.commodity_rows || []).length > 0) {
        parts.push(
          `<details class="drawer"><summary>Auto-Deprioritized: Commodity Definitions (${
            payload.commodity_rows.length
          })</summary>${renderTableCard(
            "commodity-rows",
            "",
            "classified",
            payload.commodity_rows,
            ""
          )}</details>`
        );
      }
      if ((payload.off_topic_rows || []).length > 0) {
        parts.push(
          `<details class="drawer"><summary>Less Relevant Results (${
            payload.off_topic_rows.length
          })</summary>${renderTableCard(
            "off-topic-classified",
            "",
            "classified",
            payload.off_topic_rows,
            ""
          )}</details>`
        );
      }
    } else {
      parts.push(
        renderTableCard(
          "live-signals",
          `Top Live Search Signals (${(payload.tier0_on_topic || []).length})`,
          "tier0",
          payload.tier0_on_topic || [],
          "No on-topic signals found for this seed."
        )
      );
      if ((payload.tier0_off_topic || []).length > 0) {
        parts.push(
          `<details class="drawer"><summary>Less Relevant Results (${
            payload.tier0_off_topic.length
          })</summary>${renderTableCard(
            "off-topic-tier0",
            "",
            "tier0",
            payload.tier0_off_topic,
            ""
          )}</details>`
        );
      }
    }

    resultsContainer.innerHTML = parts.join("");
    const merged = payload.merged_count || 0;
    const totalQ = payload.queries_persisted || 0;
    setProgress(
      `Done: ${totalQ} hits saved, ${merged} duplicates merged.`,
      "idle"
    );
  };

  async function triggerSnipe() {
    if (isRunning || !window.pywebview || !window.pywebview.api) return;
    const seed = seedInput.value.trim();
    if (!seed) {
      setProgress("Please enter a seed topic first.", "error");
      seedInput.focus();
      return;
    }
    setRunning(true);
    setProgress(`Starting scan for "${seed}"...`, "running");
    try {
      const res = await window.pywebview.api.start_snipe(
        seed,
        Boolean(noLlmCheck.checked),
        Boolean(fastModeCheck.checked)
      );
      if (res && res.error) {
        window.__wildewireOnError(res.error);
      }
    } catch (err) {
      window.__wildewireOnError(String(err));
    }
  }

  async function switchToLiveSearchMode() {
    noLlmCheck.checked = true;
    updateModeIndicator();
    if (!isRunning) {
      setProgress("Switched to Live Search mode.", "idle");
    }
  }

  async function switchToLiveAiMode() {
    if (!window.pywebview || !window.pywebview.api) {
      noLlmCheck.checked = false;
      updateModeIndicator();
      return;
    }
    try {
      const status = await window.pywebview.api.check_llm_status();
      applyLlmStatus(status);
      if (!status.configured) {
        openAiModal();
        setAiTestStatus("Enter a local AI endpoint URL and click Save.", "offline");
        return;
      }
      if (!status.online) {
        noLlmCheck.checked = true;
        updateModeIndicator();
        setProgress("Local AI server is offline; using Live Search.", "idle");
        return;
      }
      noLlmCheck.checked = false;
      updateModeIndicator();
      if (!isRunning) {
        setProgress("Switched to Live Search + AI mode.", "idle");
      }
    } catch (_err) {
      noLlmCheck.checked = true;
      updateModeIndicator();
    }
  }

  noLlmCheck.addEventListener("change", async () => {
    if (noLlmCheck.checked) {
      await switchToLiveSearchMode();
    } else {
      await switchToLiveAiMode();
    }
  });
  modeLiveSearch.addEventListener("click", switchToLiveSearchMode);
  modeLiveAi.addEventListener("click", switchToLiveAiMode);

  if (helpBtn) helpBtn.addEventListener("click", openHelpModal);
  if (helpCloseBtn) helpCloseBtn.addEventListener("click", closeHelpModal);
  if (helpModal) {
    helpModal.addEventListener("click", (ev) => {
      if (ev.target === helpModal) {
        closeHelpModal();
      }
    });
  }
  if (aiSettingsTrigger) aiSettingsTrigger.addEventListener("click", openAiModal);
  if (aiCloseBtn) aiCloseBtn.addEventListener("click", closeAiModal);
  if (aiSettingsModal) {
    aiSettingsModal.addEventListener("click", (ev) => {
      if (ev.target === aiSettingsModal) {
        closeAiModal();
      }
    });
  }
  if (aiUrlInput) {
    aiUrlInput.addEventListener("input", syncPresetHighlights);
  }
  for (const pill of presetPills) {
    pill.addEventListener("click", () => {
      const url = pill.getAttribute("data-url") || "";
      if (aiUrlInput && url) {
        aiUrlInput.value = url;
        syncPresetHighlights();
      }
    });
  }
  if (aiTestBtn) {
    aiTestBtn.addEventListener("click", async () => {
      if (!window.pywebview || !window.pywebview.api || !aiUrlInput) return;
      aiTestBtn.disabled = true;
      setAiTestStatus("Testing connection...", "");
      try {
        const res = await window.pywebview.api.test_ai_connection(aiUrlInput.value);
        if (res && res.error) {
          setAiTestStatus(res.error, "offline");
        } else if (res && res.online) {
          setAiTestStatus(res.message || "Online", "online");
        } else {
          setAiTestStatus((res && res.message) || "Offline", "offline");
        }
      } catch (err) {
        setAiTestStatus(String(err), "offline");
      } finally {
        aiTestBtn.disabled = false;
      }
    });
  }
  if (aiClearBtn) {
    aiClearBtn.addEventListener("click", async () => {
      if (!window.pywebview || !window.pywebview.api) return;
      aiClearBtn.disabled = true;
      try {
        const res = await window.pywebview.api.clear_ai_settings();
        if (res && res.cleared) {
          if (aiUrlInput) {
            aiUrlInput.value = "";
            syncPresetHighlights();
          }
          applyLlmStatus({ online: false, configured: false });
          setAiTestStatus("Local AI disabled and endpoint cleared.", "offline");
          setProgress("Local AI disabled; using Live Search.", "idle");
        }
      } catch (err) {
        setAiTestStatus(String(err), "offline");
      } finally {
        aiClearBtn.disabled = false;
      }
    });
  }
  if (aiSaveBtn) {
    aiSaveBtn.addEventListener("click", async () => {
      if (!window.pywebview || !window.pywebview.api || !aiUrlInput) return;
      aiSaveBtn.disabled = true;
      try {
        const res = await window.pywebview.api.save_ai_settings(aiUrlInput.value);
        if (res && res.saved) {
          aiUrlInput.value = res.llm_base_url || "";
          syncPresetHighlights();
          if (res.cleared) {
            applyLlmStatus({ online: false, configured: false });
            setAiTestStatus("Local AI disabled and endpoint cleared.", "offline");
          } else {
            if (res.online) {
              noLlmCheck.checked = false;
            }
            applyLlmStatus({ online: res.online, configured: true });
            setAiTestStatus(
              res.online
                ? `Saved! Connected to ${res.llm_base_url}`
                : `Saved ${res.llm_base_url} (currently offline)`,
              res.online ? "online" : "offline"
            );
          }
          setTimeout(closeAiModal, 450);
        } else if (res && res.error) {
          setAiTestStatus(res.error, "offline");
        }
      } catch (err) {
        setAiTestStatus(String(err), "offline");
      } finally {
        aiSaveBtn.disabled = false;
      }
    });
  }

  document.addEventListener("contextmenu", (ev) => {
    if (!ctxMenu) return;
    ev.preventDefault();
    const target = ev.target;
    ctxTargetInput = isEditableInput(target) ? target : null;

    let selected = "";
    if (ctxTargetInput) {
      const start = ctxTargetInput.selectionStart || 0;
      const end = ctxTargetInput.selectionEnd || 0;
      selected = ctxTargetInput.value.slice(start, end);
    } else {
      selected = getSelectedText();
      if (!selected && target && typeof target.closest === "function") {
        const cell = target.closest("td");
        if (cell) {
          selected = (cell.textContent || "").trim();
        }
      }
    }
    ctxCopyText = selected;

    for (const btn of ctxButtons) {
      const action = btn.getAttribute("data-ctx-action");
      if (action === "cut") {
        btn.disabled = !(ctxTargetInput && ctxCopyText.length > 0);
      } else if (action === "copy") {
        btn.disabled = ctxCopyText.length === 0;
      } else if (action === "paste") {
        btn.disabled = !ctxTargetInput;
      } else {
        btn.disabled = false;
      }
    }

    ctxMenu.classList.remove("hidden");
    const menuRect = ctxMenu.getBoundingClientRect();
    const x = Math.min(ev.clientX, Math.max(8, window.innerWidth - menuRect.width - 8));
    const y = Math.min(ev.clientY, Math.max(8, window.innerHeight - menuRect.height - 8));
    ctxMenu.style.left = `${x}px`;
    ctxMenu.style.top = `${y}px`;
  });

  if (ctxMenu) {
    ctxMenu.addEventListener("click", async (ev) => {
      const btn = ev.target.closest("[data-ctx-action]");
      if (!btn || btn.disabled) return;
      const action = btn.getAttribute("data-ctx-action");
      hideCtxMenu();

      if (action === "copy") {
        if (ctxCopyText) {
          await writeClipboardText(ctxCopyText);
        }
      } else if (action === "cut" && ctxTargetInput) {
        if (ctxCopyText) {
          await writeClipboardText(ctxCopyText);
          const start = ctxTargetInput.selectionStart || 0;
          const end = ctxTargetInput.selectionEnd || 0;
          ctxTargetInput.focus();
          ctxTargetInput.setRangeText("", start, end, "start");
          ctxTargetInput.dispatchEvent(new Event("input", { bubbles: true }));
        }
      } else if (action === "paste" && ctxTargetInput) {
        ctxTargetInput.focus();
        const clip = await readClipboardText();
        if (clip !== null) {
          const start = ctxTargetInput.selectionStart || 0;
          const end = ctxTargetInput.selectionEnd || 0;
          ctxTargetInput.setRangeText(clip, start, end, "end");
          ctxTargetInput.dispatchEvent(new Event("input", { bubbles: true }));
        } else {
          try {
            document.execCommand("paste");
          } catch (_err) {
            // Ignored
          }
        }
      } else if (action === "select-all") {
        if (ctxTargetInput) {
          ctxTargetInput.focus();
          ctxTargetInput.select();
        } else {
          const sel = window.getSelection();
          if (sel) {
            const range = document.createRange();
            const scope = !resultsContainer.classList.contains("hidden")
              ? resultsContainer
              : document.body;
            range.selectNodeContents(scope);
            sel.removeAllRanges();
            sel.addRange(range);
          }
        }
      }
    });
  }

  document.addEventListener("click", (ev) => {
    if (ctxMenu && !ctxMenu.classList.contains("hidden") && !ctxMenu.contains(ev.target)) {
      hideCtxMenu();
    }
  });
  window.addEventListener("blur", hideCtxMenu);
  window.addEventListener("resize", hideCtxMenu);
  document.addEventListener("scroll", hideCtxMenu, true);

  document.addEventListener("keydown", (ev) => {
    if (ev.key !== "Escape") return;
    hideCtxMenu();
    if (helpModal && !helpModal.classList.contains("hidden")) {
      closeHelpModal();
    }
    if (aiSettingsModal && !aiSettingsModal.classList.contains("hidden")) {
      closeAiModal();
    }
  });
  snipeBtn.addEventListener("click", triggerSnipe);
  seedInput.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") {
      ev.preventDefault();
      triggerSnipe();
    }
  });

  exportBtn.addEventListener("click", async () => {
    if (!window.pywebview || !window.pywebview.api) return;
    try {
      const res = await window.pywebview.api.export_brief(exportFormat.value);
      if (res && res.saved) {
        setProgress(`Exported ${res.format.toUpperCase()} brief to ${res.path}`, "idle");
      } else if (res && res.error) {
        setProgress(res.error, "error");
      }
    } catch (err) {
      setProgress(String(err), "error");
    }
  });

  copyMdBtn.addEventListener("click", async () => {
    if (!lastMarkdown) return;
    try {
      await navigator.clipboard.writeText(lastMarkdown);
      setProgress("Markdown brief copied to clipboard.", "idle");
    } catch (err) {
      setProgress("Clipboard copy failed; use Export instead.", "error");
    }
  });

  window.addEventListener("pywebviewready", async () => {
    updateModeIndicator();
    try {
      const init = await window.pywebview.api.get_initial_state();
      if (init && init.header_uri) {
        brandHeader.src = init.header_uri;
        brandHeader.classList.remove("hidden");
        brandFallback.classList.add("hidden");
      }
      if (init && typeof init.ai_enabled === "boolean") {
        aiConfigured = init.ai_enabled;
        if (!aiConfigured) {
          noLlmCheck.checked = true;
        }
      }
      if (init && typeof init.llm_base_url === "string" && aiUrlInput) {
        aiUrlInput.value = init.llm_base_url;
        syncPresetHighlights();
      }
      updateModeIndicator();
    } catch (err) {
      setProgress("UI initialization warning: " + String(err), "error");
    }
  });
})();
