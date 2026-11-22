// Local Kronos research jobs. Scores are model path fractions, not probabilities.

let kronosTabReady = false;
let kronosPollTimer = null;
let kronosActiveRunId = null;

function setKronosStatus(message, isError = false) {
  const node = document.getElementById("kronos-status");
  if (!node) return;
  node.textContent = message;
  node.classList.toggle("text-rose-700", isError);
  node.classList.toggle("text-slate-600", !isError);
}

async function kronosJson(url, options) {
  const response = await fetch(url, options);
  const body = await response.json();
  if (!response.ok) {
    const detail = Array.isArray(body.detail)
      ? body.detail.map((item) => item.msg || "Invalid input").join("; ")
      : body.detail;
    throw new Error(detail || `Kronos request failed (${response.status})`);
  }
  return body;
}

function fillKronosSelect(select, values, placeholder) {
  select.replaceChildren();
  const first = document.createElement("option");
  first.value = "";
  first.textContent = placeholder;
  select.appendChild(first);
  values.forEach(({ value, label }) => {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = label;
    select.appendChild(option);
  });
}

async function loadKronosRuns(preferredRunId = null) {
  const response = await kronosJson("/api/kronos/runs");
  const select = document.getElementById("kronos-runs");
  const previous = preferredRunId || select.value;
  fillKronosSelect(select, response.runs.map((run) => {
    const when = new Date(run.created_at).toLocaleString();
    const target = `${run.parameters.profit_pct}% / ${run.parameters.days}d`;
    const market = run.parameters.universe || "Selected stocks";
    return { value: run.run_id, label: `${when} · ${market} · ${run.scored} scored · ${target}` };
  }), "Select a saved run");
  const chosen = response.runs.some((run) => run.run_id === previous)
    ? previous : (response.runs[0] && response.runs[0].run_id);
  if (chosen) {
    select.value = chosen;
    await showKronosRun(chosen);
  }
}

function kronosTrendGauge(rawReturn) {
  if (rawReturn === undefined || rawReturn === "" || !Number.isFinite(Number(rawReturn))) {
    return document.createTextNode("—");
  }
  const value = Number(rawReturn);
  const bounded = Math.max(-50, Math.min(50, value));
  const gauge = document.createElement("span");
  gauge.className = "kronos-trend-gauge";
  const track = document.createElement("span");
  track.className = "kronos-trend-track";
  track.setAttribute("role", "meter");
  track.setAttribute("aria-label", "20-session price return");
  track.setAttribute("aria-valuemin", "-50");
  track.setAttribute("aria-valuemax", "50");
  track.setAttribute("aria-valuenow", String(bounded));
  track.setAttribute("aria-valuetext", `${value >= 0 ? "+" : ""}${value.toFixed(1)}% over 20 sessions`);
  track.title = "20-session return; bar scale −50% to +50%";
  const zero = document.createElement("span");
  zero.className = "kronos-trend-zero";
  const fill = document.createElement("span");
  fill.className = "kronos-trend-fill";
  fill.style.left = `${bounded >= 0 ? 50 : 50 + bounded}%`;
  fill.style.width = `${Math.abs(bounded)}%`;
  fill.style.backgroundColor = value >= 0 ? "#059669" : "#e11d48";
  const label = document.createElement("span");
  label.className = "kronos-trend-value";
  label.textContent = `${value >= 0 ? "+" : ""}${value.toFixed(1)}%`;
  track.append(zero, fill);
  gauge.append(track, label);
  return gauge;
}

async function showKronosRun(runId) {
  if (!runId) return;
  const result = await kronosJson(`/api/kronos/runs/${encodeURIComponent(runId)}`);
  const body = document.getElementById("kronos-results-body");
  body.replaceChildren();
  result.rows.forEach((row) => {
    const tr = document.createElement("tr");
    tr.className = "hover:bg-cyan-50/50";
    const cells = [
      row.rank || "", row.ticker || "", row.signal_date || "",
      Number.isFinite(Number(row.raw_score)) ? `${(Number(row.raw_score) * 100).toFixed(1)}% of paths` : "—",
      null,
      row.candidate_return_50d_pct !== undefined && row.candidate_return_50d_pct !== "" ? `${Number(row.candidate_return_50d_pct) >= 0 ? "+" : ""}${Number(row.candidate_return_50d_pct).toFixed(1)}%` : "—",
      row.candidate_volume_ratio !== undefined && row.candidate_volume_ratio !== "" ? `${Number(row.candidate_volume_ratio).toFixed(2)}×` : "—",
      row.candidate_drawdown_pct !== undefined && row.candidate_drawdown_pct !== "" ? `${Number(row.candidate_drawdown_pct).toFixed(1)}%` : "—",
      row.candidate_median_turnover ? Number(row.candidate_median_turnover).toLocaleString() : "—",
      row.candidate_atr_pct ? `${Number(row.candidate_atr_pct).toFixed(2)}%` : "—",
      row.dslx_match === "True" ? "Yes" : (row.dslx_match === "False" ? "No" : "—"),
    ];
    cells.forEach((value, index) => {
      const td = document.createElement("td");
      td.className = `px-3 py-3 ${index >= 3 && index <= 9 ? "text-right font-mono" : ""}`;
      if (index === 4) td.appendChild(kronosTrendGauge(row.candidate_return_20d_pct));
      else td.textContent = value;
      tr.appendChild(td);
    });
    body.appendChild(tr);
  });
  const params = result.summary.parameters || {};
  const selection = result.summary.candidate_selection || {};
  const latest = selection.newest_market_date ? new Date(`${selection.newest_market_date}T00:00:00`) : null;
  const ageDays = latest ? Math.floor((Date.now() - latest.getTime()) / 86400000) : 0;
  const staleNote = ageDays > 7 ? ` Market history is ${ageDays} days old; refresh prices before using this watchlist.` : "";
  const excludedNote = selection.skipped_discontinuous_histories ? ` ${selection.skipped_discontinuous_histories} histories excluded for price-scale breaks.` : "";
  document.getElementById("kronos-results-meta").textContent =
    `${result.rows.length} scored from ${selection.eligible_count || "the selected"} eligible ${selection.market || "local"} histories · latest market date ${selection.newest_market_date || "see rows"} · net +${params.profit_pct}% within ${params.days} sessions · ${params.paths} paths each. Raw path scores are not calibrated probabilities.${excludedNote}${staleNote}`;
  const download = document.getElementById("kronos-download");
  download.href = result.download_url;
  download.classList.remove("hidden");
}

async function pollKronosStatus() {
  try {
    const status = await kronosJson("/api/kronos/status");
    document.getElementById("kronos-run").disabled = Boolean(status.active);
    document.getElementById("kronos-cancel").classList.toggle("hidden", !status.active);
    if (status.active) {
      kronosActiveRunId = status.run_id;
      setKronosStatus(status.progress || "Kronos is loading and scoring…");
      if (!kronosPollTimer) {
        kronosPollTimer = window.setInterval(pollKronosStatus, 2000);
      }
    } else {
      if (kronosPollTimer) window.clearInterval(kronosPollTimer);
      kronosPollTimer = null;
      if (kronosActiveRunId && status.exit_code === 0) {
        setKronosStatus("Loading results…");
        await loadKronosRuns(kronosActiveRunId);
        kronosActiveRunId = null;
      }
      if (status.exit_code !== null && status.exit_code !== undefined) {
        setKronosStatus(status.cancelled ? "Run stopped." : (status.exit_code === 0 ? "Scoring complete." :
          `Scoring failed: ${status.error || "See server log."}`), status.exit_code !== 0 && !status.cancelled);
      }
    }
  } catch (error) {
    setKronosStatus(error.message, true);
    if (kronosPollTimer) window.clearInterval(kronosPollTimer);
    kronosPollTimer = null;
  }
}

async function activateKronosTab() {
  if (!kronosTabReady) {
    const options = await kronosJson("/api/kronos/options");
    const select = document.getElementById("kronos-dslx");
    fillKronosSelect(select, options.dslx_files.map((name) => ({ value: name, label: name })), "None");
    select.value = "";
    document.getElementById("kronos-runs").addEventListener("change", (event) => {
      showKronosRun(event.target.value).catch((error) => setKronosStatus(error.message, true));
    });
    if (!options.available) {
      document.getElementById("kronos-run").disabled = true;
      setKronosStatus("Kronos source or model weights are unavailable on this machine.", true);
      return;
    }
    kronosTabReady = true;
  }
  await loadKronosRuns();
  await pollKronosStatus();
}

async function runKronosResearch() {
  const payload = {
    market: document.getElementById("kronos-market").value,
    max_stocks: Number(document.getElementById("kronos-max-stocks").value),
    min_turnover: Number(document.getElementById("kronos-min-turnover").value),
    min_price: Number(document.getElementById("kronos-min-price").value),
    min_volume_ratio: Number(document.getElementById("kronos-volume-ratio").value),
    max_drawdown_pct: Number(document.getElementById("kronos-drawdown").value),
    min_20d_return_pct: Number(document.getElementById("kronos-return").value),
    min_range_pct: Number(document.getElementById("kronos-range").value),
    profit_pct: Number(document.getElementById("kronos-profit").value),
    days: Number(document.getElementById("kronos-days").value),
    paths: Number(document.getElementById("kronos-paths").value),
    dslx_file: document.getElementById("kronos-dslx").value || null,
  };
  if (!payload.max_stocks || payload.min_turnover < 0 || !payload.min_price || payload.min_volume_ratio < 0 || payload.max_drawdown_pct < 0 || payload.min_20d_return_pct < 0 || payload.min_range_pct < 0 || !payload.profit_pct || !payload.days || !payload.paths) {
    setKronosStatus("Check the scan, activity, risk, target, and path values.", true);
    return;
  }
  const button = document.getElementById("kronos-run");
  button.disabled = true;
  setKronosStatus("Starting Kronos…");
  try {
    const response = await kronosJson("/api/kronos/run", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    kronosActiveRunId = response.run_id;
    await pollKronosStatus();
  } catch (error) {
    button.disabled = false;
    setKronosStatus(error.message, true);
  }
}

async function cancelKronosResearch() {
  try {
    await kronosJson("/api/kronos/cancel", { method: "POST" });
    setKronosStatus("Stopping Kronos…");
    await pollKronosStatus();
  } catch (error) {
    setKronosStatus(error.message, true);
  }
}
