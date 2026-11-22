// Local Kronos research jobs with optional held-out probability calibration.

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

function kronosProbabilityLabel(probability, low, high) {
  if (probability === undefined || probability === "") return "—";
  return `${(100 * Number(probability)).toFixed(0)}% (${(100 * Number(low)).toFixed(0)}–${(100 * Number(high)).toFixed(0)}%)`;
}

function kronosRawPathLabel(score) {
  return score === undefined || score === "" ? "—" : `${(100 * Number(score)).toFixed(1)}% of paths`;
}

async function showKronosValidationForControls() {
  const state = await kronosJson("/api/kronos/status");
  if (state.active) return;
  const study = await kronosJson("/api/kronos/validation-status", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(kronosPayload()),
  });
  if (!study.available) {
    setKronosStatus("No historical validation yet for these exact settings.");
  } else {
    const verdict = (name, result) => {
      if (result.calibrated_brier_test === null || result.calibrated_brier_test === undefined) {
        return `${name}: too few completed outcomes`;
      }
      const gate = Number(result.baseline_brier_test) * 0.95;
      return result.eligible ? `${name}: validated (${Number(result.calibrated_brier_test).toFixed(3)} Brier)` :
        `${name}: not validated (${Number(result.calibrated_brier_test).toFixed(3)} Brier; needed ≤${gate.toFixed(3)})`;
    };
    const profit = study.profit || {};
    const interval = profit.holdout_rate_interval;
    const cohort = profit.holdout_hit_rate === null || profit.holdout_hit_rate === undefined ? "" :
      ` Historical cohort: ${(100 * Number(profit.holdout_hit_rate)).toFixed(0)}% net profit at the deadline over ${profit.test} later trades${interval ? ` (95% date range ${(100 * interval[0]).toFixed(0)}–${(100 * interval[1]).toFixed(0)}%)` : ""}.`;
    setKronosStatus(`${verdict("Deadline profit", profit)} · ${verdict("Target touch", study)}.${cohort}`);
  }
}

async function showKronosRun(runId) {
  if (!runId) return;
  const result = await kronosJson(`/api/kronos/runs/${encodeURIComponent(runId)}`);
  const body = document.getElementById("kronos-results-body");
  body.replaceChildren();
  const threshold = Number(document.getElementById("kronos-min-probability").value) / 100;
  const hasProfitProbability = result.rows.some((row) => row.profit_probability !== undefined && row.profit_probability !== "");
  const visibleRows = hasProfitProbability ? result.rows.filter((row) => Number(row.profit_probability) >= threshold) : result.rows;
  visibleRows.forEach((row) => {
    const tr = document.createElement("tr");
    tr.className = "hover:bg-cyan-50/50";
    const cells = [
      row.rank || "", row.ticker || "", row.signal_date || "",
      kronosProbabilityLabel(row.profit_probability, row.profit_probability_low, row.profit_probability_high),
      kronosProbabilityLabel(row.calibrated_probability, row.probability_low, row.probability_high),
      kronosRawPathLabel(row.raw_profit_score),
      kronosRawPathLabel(row.raw_score),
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
      td.className = `px-3 py-3 ${index >= 3 && index <= 12 ? "text-right font-mono" : ""}`;
      if (index === 7) td.appendChild(kronosTrendGauge(row.candidate_return_20d_pct));
      else td.textContent = value;
      tr.appendChild(td);
    });
    body.appendChild(tr);
  });
  if (hasProfitProbability && !visibleRows.length) {
    const tr = document.createElement("tr");
    const td = document.createElement("td");
    td.colSpan = 14;
    td.className = "px-3 py-5 text-slate-600";
    td.textContent = `No stocks reached the ${Math.round(threshold * 100)}% deadline profit threshold in this scan.`;
    tr.appendChild(td);
    body.appendChild(tr);
  }
  const params = result.summary.parameters || {};
  const selection = result.summary.candidate_selection || {};
  const latest = selection.newest_market_date ? new Date(`${selection.newest_market_date}T00:00:00`) : null;
  const ageDays = latest ? Math.floor((Date.now() - latest.getTime()) / 86400000) : 0;
  const staleNote = ageDays > 7 ? ` Market history is ${ageDays} days old; refresh prices before using this watchlist.` : "";
  const excludedNote = selection.skipped_discontinuous_histories ? ` ${selection.skipped_discontinuous_histories} histories excluded for price-scale breaks.` : "";
  const targetValidation = result.summary.calibration_validation;
  const profitValidation = result.summary.profit_validation;
  const benchmark = result.summary.historical_benchmark || {};
  const cohortRange = benchmark.profit_holdout_range;
  const cohortNote = benchmark.profit_holdout_rate === null || benchmark.profit_holdout_rate === undefined ? "" :
    ` In the historical screened cohort, ${(100 * Number(benchmark.profit_holdout_rate)).toFixed(0)}% finished net positive at the deadline across ${benchmark.holdout_trades} later trades${cohortRange ? ` (95% date range ${(100 * cohortRange[0]).toFixed(0)}–${(100 * cohortRange[1]).toFixed(0)}%)` : ""}; this is a group frequency, not a stock-specific forecast.`;
  const profitNote = profitValidation ? ` ${visibleRows.length} of ${result.rows.length} stocks meet the ${Math.round(threshold * 100)}% validated deadline profit threshold; tested on ${profitValidation.test} later outcomes.` :
    ` No validated deadline profit probability for these settings; raw profit paths are research only.${cohortNote}`;
  const targetNote = targetValidation ? ` Target-touch estimate passed on ${targetValidation.test} later outcomes.` :
    " No validated target-touch probability; raw target paths are research only.";
  document.getElementById("kronos-results-meta").textContent =
    `${result.rows.length} scored from ${selection.eligible_count || "the selected"} eligible ${selection.market || "local"} histories · latest market date ${selection.newest_market_date || "see rows"} · profit at session ${params.days} close or net +${params.profit_pct}% touch by then · ${params.paths} paths each.${profitNote}${targetNote} 95% ranges resample historical signal dates.${excludedNote}${staleNote}`;
  const download = document.getElementById("kronos-download");
  download.href = result.download_url;
  download.classList.remove("hidden");
}

async function pollKronosStatus() {
  try {
    const status = await kronosJson("/api/kronos/status");
    document.getElementById("kronos-run").disabled = Boolean(status.active);
    document.getElementById("kronos-calibrate").disabled = Boolean(status.active);
    document.getElementById("kronos-cancel").classList.toggle("hidden", !status.active);
    if (status.active) {
      kronosActiveRunId = status.run_id;
      setKronosStatus(status.progress || (status.mode === "calibrate" ?
        "Loading dated histories for validation…" : "Kronos is loading and scoring…"));
      if (!kronosPollTimer) {
        kronosPollTimer = window.setInterval(pollKronosStatus, 2000);
      }
    } else {
      if (kronosPollTimer) window.clearInterval(kronosPollTimer);
      kronosPollTimer = null;
      if ((kronosActiveRunId || (status.mode === "calibrate" && status.run_id)) && status.exit_code === 0) {
        if (status.mode === "calibrate") {
          const summary = await kronosJson(`/api/kronos/calibrations/${encodeURIComponent(status.run_id)}`);
          const profit = summary.profit || {};
          const verdict = `Deadline profit ${profit.calibration_eligible ? "validated" : "not validated"} (${profit.test || 0} later outcomes); target touch ${summary.calibration_eligible ? "validated" : "not validated"} (${summary.test || 0} later outcomes). ${profit.calibration_eligible || summary.calibration_eligible ? "Run Find next-open candidates to see estimates." : "Raw paths remain research scores."}`;
          setKronosStatus(verdict);
        } else {
          setKronosStatus("Loading results…");
          await loadKronosRuns(kronosActiveRunId);
        }
        kronosActiveRunId = null;
      }
      if (status.exit_code !== null && status.exit_code !== undefined) {
        if (status.exit_code !== 0 || status.cancelled || status.mode !== "calibrate") {
          setKronosStatus(status.cancelled ? "Run stopped." : (status.exit_code === 0 ? "Scoring complete." :
            `Kronos job failed: ${status.error || "See server log."}`), status.exit_code !== 0 && !status.cancelled);
        }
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
    document.getElementById("kronos-min-probability").addEventListener("change", () => {
      const runId = document.getElementById("kronos-runs").value;
      if (runId) showKronosRun(runId).catch((error) => setKronosStatus(error.message, true));
    });
    ["kronos-market", "kronos-max-stocks", "kronos-min-turnover", "kronos-min-price",
      "kronos-volume-ratio", "kronos-drawdown", "kronos-return", "kronos-range",
      "kronos-profit", "kronos-days", "kronos-paths"].forEach((id) => {
      document.getElementById(id).addEventListener("change", () => {
        showKronosValidationForControls().catch((error) => setKronosStatus(error.message, true));
      });
    });
    if (!options.available) {
      document.getElementById("kronos-run").disabled = true;
      document.getElementById("kronos-calibrate").disabled = true;
      setKronosStatus("Kronos source or model weights are unavailable on this machine.", true);
      return;
    }
    kronosTabReady = true;
  }
  await loadKronosRuns();
  await pollKronosStatus();
  await showKronosValidationForControls();
}

function kronosPayload() {
  return {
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
}

async function startKronosJob(endpoint, message) {
  const payload = kronosPayload();
  if (!payload.max_stocks || payload.min_turnover < 0 || !payload.min_price || payload.min_volume_ratio < 0 || payload.max_drawdown_pct < 0 || payload.min_20d_return_pct < 0 || payload.min_range_pct < 0 || !payload.profit_pct || !payload.days || !payload.paths) {
    setKronosStatus("Check the scan, activity, risk, target, and path values.", true);
    return;
  }
  const button = document.getElementById("kronos-run");
  button.disabled = true;
  document.getElementById("kronos-calibrate").disabled = true;
  setKronosStatus(message);
  try {
    const response = await kronosJson(endpoint, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    kronosActiveRunId = response.run_id;
    await pollKronosStatus();
  } catch (error) {
    button.disabled = false;
    document.getElementById("kronos-calibrate").disabled = false;
    setKronosStatus(error.message, true);
  }
}

async function runKronosResearch() {
  await startKronosJob("/api/kronos/run", "Starting Kronos…");
}

async function calibrateKronosResearch() {
  await startKronosJob("/api/kronos/calibrate", "Starting historical validation; this can take several minutes…");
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
