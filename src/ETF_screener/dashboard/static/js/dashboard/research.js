// Sliding-window research UI inside the Backtester workspace.

let backtestWorkspaceMode = "backtest";
let researchAbortController = null;
let researchPatternAbortController = null;
let researchPatternFilename = "";

function researchPatternNumber(value, suffix = "") {
  if (value === null || value === undefined || value === "") return "—";
  const number = Number(value);
  return Number.isFinite(number) ? `${number.toFixed(3)}${suffix}` : "—";
}

function resetResearchPatternExplorer() {
  researchPatternFilename = "";
  if (researchPatternAbortController) researchPatternAbortController.abort();
  researchPatternAbortController = null;
  ["research-pattern-distribution", "research-pattern-binned", "research-pattern-heatmap"].forEach((id) => {
    const chart = document.getElementById(id);
    if (chart && window.Plotly) Plotly.purge(chart);
  });
  const status = document.getElementById("research-pattern-status");
  if (status) status.textContent = "Research is running; patterns will appear when the full dataset is ready.";
  ["research-pattern-success-median", "research-pattern-failure-median", "research-pattern-median-difference", "research-pattern-usable", "research-pattern-overall"].forEach((id) => {
    const node = document.getElementById(id);
    if (node) node.textContent = "—";
  });
}

function populateResearchPatternSelectors(catalog = [], selected = {}) {
  const controls = [
    ["research-pattern-feature", selected.feature],
    ["research-pattern-x", selected.xFeature],
    ["research-pattern-y", selected.yFeature],
  ];
  controls.forEach(([id, selectedValue]) => {
    const select = document.getElementById(id);
    if (!select) return;
    select.innerHTML = "";
    catalog.forEach((feature) => {
      const option = document.createElement("option");
      option.value = feature.key;
      option.textContent = feature.label;
      select.appendChild(option);
    });
    if (catalog.some((feature) => feature.key === selectedValue)) select.value = selectedValue;
  });
}

function renderResearchPatternCharts(data) {
  const single = data?.single || {};
  const heatmap = data?.heatmap || {};
  const overall = data?.overall || {};
  populateResearchPatternSelectors(data?.feature_catalog || [], {
    feature: single.feature,
    xFeature: heatmap.x_feature,
    yFeature: heatmap.y_feature,
  });

  const setText = (id, value) => {
    const node = document.getElementById(id);
    if (node) node.textContent = value;
  };
  setText("research-pattern-success-median", researchPatternNumber(single.success_median));
  setText("research-pattern-failure-median", researchPatternNumber(single.failure_median));
  setText("research-pattern-median-difference", researchPatternNumber(single.median_difference));
  setText("research-pattern-usable", `${Number(single.success_count || 0)} / ${Number(single.failure_count || 0)}`);
  setText("research-pattern-overall", researchPatternNumber(overall.hit_rate_pct, "%"));
  setText(
    "research-pattern-status",
    `Single feature: ${Number(single.usable_count || 0)} of ${Number(overall.labeled_count || 0)} resolved windows usable (${Number(single.excluded_count || 0)} excluded). Heatmap: ${Number(heatmap.usable_count || 0)} usable (${Number(heatmap.excluded_count || 0)} excluded).`,
  );

  if (!window.Plotly) return;
  const config = { responsive: true, displayModeBar: false, displaylogo: false };
  const commonLayout = {
    paper_bgcolor: "#ffffff",
    plot_bgcolor: "#ffffff",
    margin: { l: 58, r: 20, t: 20, b: 75 },
    legend: { orientation: "h", y: -0.22 },
  };

  const edges = Array.isArray(single.histogram_edges) ? single.histogram_edges.map(Number) : [];
  const centers = edges.slice(0, -1).map((edge, index) => (edge + edges[index + 1]) / 2);
  const widths = edges.slice(0, -1).map((edge, index) => Math.max(edges[index + 1] - edge, 1e-12));
  Plotly.newPlot("research-pattern-distribution", [
    {
      type: "bar",
      name: "Success",
      x: centers,
      y: single.success_distribution_pct || [],
      width: widths,
      marker: { color: "#10b981" },
      opacity: 0.62,
      hovertemplate: `${single.label || "Feature"}: %{x:.3f}<br>Success share: %{y:.3f}%<extra></extra>`,
    },
    {
      type: "bar",
      name: "Failure",
      x: centers,
      y: single.failure_distribution_pct || [],
      width: widths,
      marker: { color: "#f43f5e" },
      opacity: 0.52,
      hovertemplate: `${single.label || "Feature"}: %{x:.3f}<br>Failure share: %{y:.3f}%<extra></extra>`,
    },
  ], {
    ...commonLayout,
    barmode: "overlay",
    xaxis: { title: single.label || "Feature", automargin: true },
    yaxis: { title: "Share within outcome (%)", rangemode: "tozero" },
  }, config);

  const quantiles = Array.isArray(single.quantile_bins) ? single.quantile_bins : [];
  Plotly.newPlot("research-pattern-binned", [{
    type: "bar",
    x: quantiles.map((bin) => bin.label),
    y: quantiles.map((bin) => bin.hit_rate_pct),
    customdata: quantiles.map((bin) => [bin.successes, bin.failures, bin.count]),
    marker: { color: "#7c3aed" },
    hovertemplate: "Range: %{x}<br>Hit rate: %{y:.3f}%<br>Successes: %{customdata[0]}<br>Failures: %{customdata[1]}<br>Total: %{customdata[2]}<extra></extra>",
  }], {
    ...commonLayout,
    showlegend: false,
    xaxis: { title: `${single.label || "Feature"} quantiles`, tickangle: -28, automargin: true },
    yaxis: { title: "Hit rate (%)", range: [0, 100] },
    shapes: overall.hit_rate_pct !== null && overall.hit_rate_pct !== undefined && Number.isFinite(Number(overall.hit_rate_pct)) ? [{
      type: "line", xref: "paper", x0: 0, x1: 1,
      y0: Number(overall.hit_rate_pct), y1: Number(overall.hit_rate_pct),
      line: { color: "#0f172a", width: 2, dash: "dash" },
    }] : [],
    annotations: overall.hit_rate_pct !== null && overall.hit_rate_pct !== undefined && Number.isFinite(Number(overall.hit_rate_pct)) ? [{
      xref: "paper", x: 1, y: Number(overall.hit_rate_pct), xanchor: "right", yanchor: "bottom",
      text: `Overall ${Number(overall.hit_rate_pct).toFixed(3)}%`, showarrow: false,
      font: { size: 10, color: "#334155" },
    }] : [],
  }, config);

  const xBins = Array.isArray(heatmap.x_bins) ? heatmap.x_bins : [];
  const yBins = Array.isArray(heatmap.y_bins) ? heatmap.y_bins : [];
  const z = yBins.map(() => xBins.map(() => null));
  const text = yBins.map(() => xBins.map(() => ""));
  const customdata = yBins.map(() => xBins.map(() => [0, 0, 0, null, "", "", "Insufficient data"]));
  const sparseAnnotations = [];
  (heatmap.cells || []).forEach((cell) => {
    const xIndex = Number(cell.x_index);
    const yIndex = Number(cell.y_index);
    if (!z[yIndex] || xIndex < 0 || xIndex >= xBins.length) return;
    const observed = cell.observed_hit_rate_pct === null ? null : Number(cell.observed_hit_rate_pct);
    const sparse = cell.hit_rate_pct === null || cell.hit_rate_pct === undefined;
    z[yIndex][xIndex] = sparse ? null : Number(cell.hit_rate_pct);
    text[yIndex][xIndex] = sparse ? `n=${cell.count}<br>sparse` : `${Number(cell.hit_rate_pct).toFixed(1)}%<br>n=${cell.count}`;
    if (sparse && Number(cell.count) > 0) {
      sparseAnnotations.push({
        x: xBins[xIndex]?.label || "",
        y: yBins[yIndex]?.label || "",
        text: `n=${cell.count}<br>sparse`,
        showarrow: false,
        font: { size: 9, color: "#64748b" },
      });
    }
    customdata[yIndex][xIndex] = [
      cell.successes, cell.failures, cell.count, observed,
      xBins[xIndex]?.label || "", yBins[yIndex]?.label || "",
      sparse ? `Below minimum n=${heatmap.minimum_cell_count}` : "Included",
    ];
  });
  Plotly.newPlot("research-pattern-heatmap", [{
    type: "heatmap",
    x: xBins.map((bin) => bin.label),
    y: yBins.map((bin) => bin.label),
    z,
    text,
    texttemplate: "%{text}",
    textfont: { size: 10 },
    customdata,
    zmin: 0,
    zmax: 100,
    colorscale: [[0, "#be123c"], [0.5, "#fef3c7"], [1, "#047857"]],
    colorbar: { title: "Hit %" },
    hovertemplate: "X: %{customdata[4]}<br>Y: %{customdata[5]}<br>Observed hit rate: %{customdata[3]:.3f}%<br>Successes: %{customdata[0]}<br>Failures: %{customdata[1]}<br>Total: %{customdata[2]}<br>%{customdata[6]}<extra></extra>",
  }], {
    ...commonLayout,
    margin: { l: 130, r: 40, t: 20, b: 120 },
    xaxis: { title: heatmap.x_label || "X feature", tickangle: -30, automargin: true },
    yaxis: { title: heatmap.y_label || "Y feature", automargin: true },
    annotations: sparseAnnotations,
  }, config);
}

async function loadResearchPatterns(filename = "") {
  if (filename) researchPatternFilename = String(filename);
  if (!researchPatternFilename) return;
  if (researchPatternAbortController) researchPatternAbortController.abort();
  const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
  researchPatternAbortController = controller;
  const feature = document.getElementById("research-pattern-feature")?.value || "ema_20_slope_pct_10";
  const xFeature = document.getElementById("research-pattern-x")?.value || "ema_20_slope_pct_10";
  const yFeature = document.getElementById("research-pattern-y")?.value || "ema_20_reg_r_squared_20";
  const bins = Math.max(4, Math.min(20, Math.floor(Number(document.getElementById("research-pattern-bins")?.value || 10))));
  const minimum = Math.max(1, Math.floor(Number(document.getElementById("research-pattern-minimum")?.value || 20)));
  const status = document.getElementById("research-pattern-status");
  if (status) status.textContent = "Analyzing the full resolved dataset...";
  const params = new URLSearchParams({
    filename: researchPatternFilename,
    feature,
    x_feature: xFeature,
    y_feature: yFeature,
    bins: String(bins),
    minimum_cell_count: String(minimum),
  });
  try {
    const response = await fetch(
      `/api/research/sliding-window/patterns?${params.toString()}`,
      controller ? { signal: controller.signal } : undefined,
    );
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Pattern analysis failed");
    renderResearchPatternCharts(data);
  } catch (error) {
    if (error && error.name === "AbortError") return;
    if (status) status.textContent = `Pattern explorer failed: ${error.message || error}`;
  } finally {
    if (researchPatternAbortController === controller) researchPatternAbortController = null;
  }
}

function updateResearchRunButtonState() {
  const button = document.getElementById("research-run-btn");
  if (!button || button.dataset.running === "1") return;
  const universe = getUniverseFilterParams();
  const hasList = universe.get("scan_scope") !== "list" || Boolean(universe.get("ticker_list"));
  const ready = tickerUniverseExplicitlyChosen && hasList;
  button.disabled = !ready;
  button.title = ready ? "Run sliding-window research" : "Choose a ticker universe first";
  button.className = ready
    ? "rounded-lg border border-violet-500/60 bg-violet-600 px-4 py-2 text-sm font-bold text-white"
    : "cursor-not-allowed rounded-lg border border-slate-300 bg-slate-300 px-4 py-2 text-sm font-bold text-slate-500";
}

async function loadResearchEntryStrategies() {
  const chooser = document.getElementById("research-entry-strategy");
  if (!chooser) return;
  const savedEntry = String(readSavedBacktestSettings().research_entry_strategy || "");
  const selected = chooser.value || savedEntry;
  try {
    const response = await fetch("/api/dslx-strategies");
    if (!response.ok) throw new Error("DSLX catalogue unavailable");
    const names = await response.json();
    chooser.innerHTML = '<option value="">All eligible candles</option>';
    (Array.isArray(names) ? names : []).forEach((name) => {
      const option = document.createElement("option");
      option.value = String(name);
      option.textContent = `${name}.dslx`;
      chooser.appendChild(option);
    });
    chooser.value = Array.from(chooser.options).some((option) => option.value === selected) ? selected : "";
    persistBacktestSettings();
    updateResearchEntryDescription();
    updateResearchRunButtonState();
  } catch (error) {
    const empty = document.getElementById("research-empty");
    if (empty && backtestWorkspaceMode === "research") {
      empty.textContent = `Could not load DSLX files: ${error.message || error}`;
    }
  }
}

function updateResearchEntryDescription() {
  if (backtestWorkspaceMode !== "research") return;
  const strategy = document.getElementById("research-entry-strategy")?.value || "";
  const detail = document.getElementById("target-experiment-description");
  if (detail) detail.textContent = strategy
    ? "The complete DSLX entrystruct must match · d0 is its final candle · target uses actual daily close"
    : "Every eligible candle can be d0 · target uses actual daily close · misses restart at dmin";
  const source = document.getElementById("research-entry-source");
  if (source) source.textContent = strategy ? `${strategy}.dslx` : "All candles";
}

function setBacktestWorkspaceMode(mode) {
  backtestWorkspaceMode = ["research", "swarm"].includes(mode) ? mode : "backtest";
  const researchMode = backtestWorkspaceMode === "research";
  const swarmMode = backtestWorkspaceMode === "swarm";
  const standardMode = backtestWorkspaceMode === "backtest";
  const toggle = (id, hidden) => document.getElementById(id)?.classList.toggle("hidden", hidden);
  toggle("backtest-dsl-actions", !standardMode);
  toggle("backtest-strategy-panel", !standardMode);
  toggle("backtest-empty", !standardMode || document.getElementById("backtest-content")?.dataset.hasResults === "1");
  toggle("backtest-content", !standardMode || document.getElementById("backtest-content")?.dataset.hasResults !== "1");
  toggle("bt-target-experiment", swarmMode);
  toggle("swarm-panel", !swarmMode);
  toggle("research-actions", !researchMode);
  toggle("research-empty", !researchMode || document.getElementById("research-content")?.dataset.hasResults === "1");
  toggle("research-content", !researchMode || document.getElementById("research-content")?.dataset.hasResults !== "1");

  const backtestButton = document.getElementById("bt-mode-backtest");
  const researchButton = document.getElementById("bt-mode-research");
  const swarmButton = document.getElementById("bt-mode-swarm");
  if (backtestButton) {
    backtestButton.className = `rounded-md px-3 py-1.5 text-xs font-bold ${standardMode ? "bg-emerald-600 text-white" : "text-slate-600"}`;
  }
  if (researchButton) {
    researchButton.className = `rounded-md px-3 py-1.5 text-xs font-bold ${researchMode ? "bg-violet-600 text-white" : "text-slate-600"}`;
  }
  if (swarmButton) {
    swarmButton.className = `rounded-md px-3 py-1.5 text-xs font-bold ${swarmMode ? "bg-indigo-600 text-white" : "text-slate-600"}`;
  }

  const description = document.getElementById("backtest-workspace-description");
  const title = document.getElementById("target-experiment-title");
  const detail = document.getElementById("target-experiment-description");
  const help = document.getElementById("target-experiment-help");
  if (description) {
    description.textContent = {
      backtest: "Backtest saved DSLX programs or the current DSLX editor draft.",
      research: "Find close-based target windows from every candle or a saved DSLX entry rule.",
      swarm: "Compare fixed and evolving DSLX DNA across historical Nasdaq stocks.",
    }[backtestWorkspaceMode];
  }
  if (title) title.textContent = researchMode ? "Sliding-window parameters" : "Target quality experiment";
  if (detail) {
    detail.textContent = researchMode
      ? "Every eligible candle can be d0 · target uses daily close · misses restart at dmin"
      : "Every trigger opens an independent window · buy next open · sell at target or after the final session";
  }
  if (help) {
    help.textContent = researchMode
      ? "The history choice limits starting dates. DSLX entries use the file's candle style, while returns use actual closes."
      : "Overlapping trigger windows are counted separately. Faster hits receive a higher speed score; complete misses are demerits and incomplete windows are unresolved.";
  }
  updateResearchRunButtonState();
  if (researchMode) {
    void loadResearchEntryStrategies();
    updateResearchEntryDescription();
  }
  if (swarmMode && window.Plotly && document.getElementById("swarm-chart")?.data) {
    requestAnimationFrame(() => Plotly.Plots.resize("swarm-chart"));
  }
  if (typeof persistBacktestSettings === "function") {
    persistBacktestSettings();
  }
}

function updateSlidingWindowLiveCounters(summary = {}) {
  const setText = (id, value) => {
    const node = document.getElementById(id);
    if (node) node.textContent = String(value);
  };
  const successes = Number(summary.successful_windows || 0);
  const failures = Number(summary.failed_windows || 0);
  const completed = Number(summary.windows_completed ?? (successes + failures));
  const tickersCompleted = Number(summary.tickers_completed ?? summary.tickers_scanned ?? 0);
  const tickerTotal = Number(summary.total ?? summary.tickers_scanned ?? 0);
  const hitRate = summary.hit_rate_pct === null || summary.hit_rate_pct === undefined
    ? (completed > 0 ? successes * 100 / completed : null)
    : Number(summary.hit_rate_pct);
  let quotientText = "—";
  if (summary.success_failure_quotient_state === "no_failures" || (failures === 0 && successes > 0)) {
    quotientText = "No failures";
  } else if (failures > 0) {
    const quotient = summary.success_failure_quotient_pct === null || summary.success_failure_quotient_pct === undefined
      ? successes * 100 / failures
      : Number(summary.success_failure_quotient_pct);
    quotientText = `${quotient.toFixed(2)}%`;
  }
  setText("research-window-count", completed);
  setText("research-success-count", successes);
  setText("research-hit-rate", hitRate === null ? "—" : `${hitRate.toFixed(2)}%`);
  setText("research-success-failure", quotientText);
  setText("research-ticker-count", `${tickersCompleted} / ${tickerTotal}`);
  setText("research-failed-count", Number(summary.failed_windows || 0));
  setText("research-unresolved-count", Number(summary.unresolved_windows || 0));
  setText("research-skipped-count", Number(summary.skipped_insufficient_history || 0));
  setText("research-cache-count", `${Number(summary.cache_hits || 0)} hit / ${Number(summary.cache_misses || 0)} miss`);
  setText("research-entry-cache-count", `${Number(summary.entry_cache_hits || 0)} hit / ${Number(summary.entry_cache_misses || 0)} miss`);
  const entryCount = document.getElementById("research-entry-count");
  if (entryCount) {
    const missing = Number(summary.tickers_missing_entry_data || 0);
    entryCount.textContent = summary.entry_strategy
      ? `${Number(summary.entry_matches || 0)} entrystruct matches${missing ? ` · ${missing} ticker${missing === 1 ? "" : "s"} missing OHLCV` : ""}`
      : "";
  }
}

function resetSlidingWindowLiveCounters() {
  updateSlidingWindowLiveCounters({});
  resetResearchPatternExplorer();
  const median = document.getElementById("research-median-days");
  if (median) median.textContent = "—";
  const body = document.getElementById("research-table-body");
  if (body) {
    body.innerHTML = '<tr><td colspan="15" class="px-4 py-8 text-center text-slate-500">Research is running...</td></tr>';
  }
  const download = document.getElementById("research-download-btn");
  if (download) {
    download.classList.add("hidden");
    download.removeAttribute("href");
  }
  const content = document.getElementById("research-content");
  if (content) {
    content.dataset.hasResults = "0";
    content.classList.remove("hidden");
  }
}

function renderSlidingWindowResearch(data) {
  const summary = data?.summary || {};
  summary.entry_strategy = data?.parameters?.entry_strategy || "";
  updateSlidingWindowLiveCounters(summary);
  const source = document.getElementById("research-entry-source");
  if (source) source.textContent = summary.entry_strategy ? `${summary.entry_strategy}.dslx` : "All candles";
  const median = Number(summary.median_days_to_target || 0);
  const medianNode = document.getElementById("research-median-days");
  if (medianNode) medianNode.textContent = median > 0 ? `${median.toFixed(1)}d` : "—";

  const rows = Array.isArray(data?.rows) ? data.rows : [];
  const entryColumns = Array.isArray(data?.entry_columns) ? data.entry_columns : [];
  const head = document.getElementById("research-table-head");
  if (head) {
    Array.from(head.querySelectorAll(".research-entry-heading")).forEach((node) => node.remove());
    head.insertAdjacentHTML("beforeend", entryColumns.map((field) =>
      `<th class="research-entry-heading whitespace-nowrap px-3 py-3 text-right" title="${escapeHtml(field.label || "")}">${escapeHtml(field.label || field.column || "")}</th>`
    ).join(""));
  }
  const formatEntryValue = (value) => {
    if (value === null || value === undefined || value === "") return "—";
    if (typeof value === "boolean") return value ? "Yes" : "No";
    if (typeof value === "number") return Number.isFinite(value) ? value.toFixed(3) : "—";
    return escapeHtml(String(value));
  };
  const body = document.getElementById("research-table-body");
  if (body) {
    body.innerHTML = rows.length
      ? rows.map((row) => `
        <tr>
          <td class="whitespace-nowrap px-3 py-2 font-mono text-slate-700">${escapeHtml(row.window_name || "")}</td>
          <td class="px-3 py-2 font-bold text-slate-800">${escapeHtml(row.ticker || "")}</td>
          <td class="px-3 py-2 font-bold ${row.target_hit ? "text-emerald-700" : "text-rose-700"}">${row.target_hit ? "Success" : "Failure"}</td>
          <td class="whitespace-nowrap px-3 py-2">${escapeHtml(row.start_date || "")}</td>
          <td class="whitespace-nowrap px-3 py-2">${escapeHtml(row.window_end_date || row.target_date || "")}</td>
          <td class="px-3 py-2 text-right">${Number(row.profit_pct || 0).toFixed(2)}%</td>
          <td class="px-3 py-2 text-right">${Number(row.maximum_profit_pct || 0).toFixed(2)}%</td>
          <td class="px-3 py-2 text-right">${Number(row.maximum_drawdown_pct || 0).toFixed(2)}%</td>
          <td class="px-3 py-2 text-right">${row.days_to_target === null || row.days_to_target === undefined ? "—" : Number(row.days_to_target)}</td>
          <td class="px-3 py-2 text-right">${Number(row.rsi_21_point_slope_10 || 0).toFixed(3)}</td>
          <td class="px-3 py-2 text-right">${Number(row.ema_20_slope_pct_10 || 0).toFixed(3)}</td>
          <td class="px-3 py-2 text-right">${Number(row.ema_50_slope_pct_20 || 0).toFixed(3)}</td>
          <td class="px-3 py-2 text-right">${Number(row.ema_200_slope_pct_20 || 0).toFixed(3)}</td>
          <td class="px-3 py-2 text-right">${Number(row.ema_20_reg_slope_pct_20 || 0).toFixed(3)}</td>
          <td class="px-3 py-2 text-right">${Number(row.ema_20_reg_r_squared_20 || 0).toFixed(3)}</td>
          ${entryColumns.map((field) => `<td class="whitespace-nowrap px-3 py-2 text-right">${formatEntryValue(row[field.column])}</td>`).join("")}
        </tr>`).join("")
      : `<tr><td colspan="${15 + entryColumns.length}" class="px-4 py-8 text-center text-slate-500">No resolved windows found.</td></tr>`;
  }
  const note = document.getElementById("research-preview-note");
  if (note) {
    const resolved = Number(summary.windows_completed || 0);
    note.textContent = resolved > rows.length
      ? `Showing the first ${rows.length} of ${resolved} labeled rows.`
      : `Showing ${rows.length} resolved window${rows.length === 1 ? "" : "s"}.`;
  }
  const download = document.getElementById("research-download-btn");
  if (download && data?.download_url) {
    download.href = String(data.download_url);
    download.setAttribute("download", String(data.csv_filename || "sliding_window_research.csv"));
    download.classList.remove("hidden");
  }
  const content = document.getElementById("research-content");
  if (content) {
    content.dataset.hasResults = "1";
    content.classList.remove("hidden");
  }
  document.getElementById("research-empty")?.classList.add("hidden");
  void loadResearchPatterns(data.csv_filename || "");
}

async function runSlidingWindowResearch() {
  const button = document.getElementById("research-run-btn");
  const target = Number(document.getElementById("bt-target-return-pct")?.value ?? 25);
  const windowDays = Number(document.getElementById("bt-target-horizon-days")?.value ?? 30);
  const history = String(document.getElementById("research-history-years")?.value || "5");
  const entryStrategy = String(document.getElementById("research-entry-strategy")?.value || "");
  if (!(target > 0) || !(windowDays >= 1) || !["1", "3", "5", "all"].includes(history)) {
    document.getElementById("research-empty").textContent = "Set a positive profit target, a window of at least one trading day, and a valid research history.";
    return;
  }
  if (!tickerUniverseExplicitlyChosen) {
    document.getElementById("research-empty").textContent = "Choose a ticker universe first.";
    return;
  }
  const universe = getUniverseFilterParams();
  if (universe.get("scan_scope") === "list" && !universe.get("ticker_list")) {
    await openListEditorModal();
    return;
  }

  if (researchAbortController) researchAbortController.abort();
  researchAbortController = typeof AbortController !== "undefined" ? new AbortController() : null;
  button.disabled = true;
  button.dataset.running = "1";
  button.textContent = "Researching...";
  resetSlidingWindowLiveCounters();
  const empty = document.getElementById("research-empty");
  if (empty) {
    empty.classList.add("hidden");
  }
  setNavScanProgress({
    show: true,
    globalLabel: "Overall progress",
    globalText: "Preparing...",
    globalPct: 0,
    globalWorking: true,
    contextLabel: "Current phase",
    contextText: "Starting...",
    contextPct: 0,
    contextWorking: true,
  });

  try {
    await ensureGuiMarketBackbone({ allowRefresh: true });
    const params = new URLSearchParams(universe);
    params.set("target_return_pct", String(target));
    params.set("max_window_days", String(Math.floor(windowDays)));
    params.set("history_years", history);
    if (entryStrategy) params.set("entry_strategy", entryStrategy);
    startJobProgressPolling("sliding-window-research", "Overall progress", "Queued...");
    const response = await fetch(
      `/api/research/sliding-window?${params.toString()}`,
      researchAbortController ? { signal: researchAbortController.signal } : undefined,
    );
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Research request failed");
    renderSlidingWindowResearch(data);
    setNavScanProgress({
      show: true,
      globalLabel: "Overall progress",
      globalText: "Complete",
      globalPct: 100,
      globalWorking: false,
      contextLabel: "Preparing CSV",
      contextText: "Complete",
      contextPct: 100,
      contextWorking: false,
    });
  } catch (error) {
    const aborted = error && error.name === "AbortError";
    if (empty) {
      empty.textContent = aborted ? "Research stopped." : `Research failed: ${error.message || error}`;
      empty.classList.remove("hidden");
    }
    setNavScanProgress({
      show: true,
      globalLabel: "Overall progress",
      globalText: aborted ? "Stopped" : "Failed",
      globalPct: aborted ? 0 : 100,
      globalWorking: false,
      contextLabel: "Research",
      contextText: aborted ? "Stopped" : "Failed",
      contextPct: aborted ? 0 : 100,
      contextWorking: false,
    });
  } finally {
    stopJobProgressPolling();
    researchAbortController = null;
    delete button.dataset.running;
    button.textContent = "Run Research";
    updateResearchRunButtonState();
  }
}
