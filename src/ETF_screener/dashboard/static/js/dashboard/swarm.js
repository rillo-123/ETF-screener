function renderSwarmTable(title, headers, rows) {
  const table = document.createElement("table");
  table.className = "w-full text-left text-sm";
  table.createCaption().textContent = title;
  table.caption.className = "pb-2 text-left font-semibold text-slate-800";
  const header = table.createTHead().insertRow();
  for (const label of headers) {
    const cell = document.createElement("th");
    cell.scope = "col";
    cell.className = "bg-indigo-50 p-2";
    cell.textContent = label;
    header.append(cell);
  }
  const body = table.createTBody();
  for (const values of rows) {
    const row = body.insertRow();
    for (const value of values) {
      const cell = row.insertCell();
      cell.className = "border-b border-slate-100 p-2";
      cell.textContent = value;
    }
  }
  return table;
}

async function runSwarmBacktest(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector('button[type="submit"]');
  const status = document.getElementById("swarm-status");
  const results = document.getElementById("swarm-results");
  const chart = document.getElementById("swarm-chart");
  const tables = document.getElementById("swarm-tables");
  const query = new URLSearchParams();
  for (const [field, value] of new FormData(form)) {
    if (value !== "") query.set(field, value);
  }
  results.classList.add("hidden");
  button.disabled = true;
  status.textContent = "Screening local Nasdaq history and replaying the swarm…";
  try {
    const response = await fetch(`/api/backtest/swarm?${query}`, { method: "POST" });
    const result = await response.json();
    if (!response.ok) {
      throw new Error(typeof result.detail === "string" ? result.detail : "Check the backtest settings.");
    }
    const methods = [["Fixed DNA", result.outcomes.fixed], ["Evolving DNA", result.outcomes.mutation]];
    const traits = [
      ["atr_min_pct", "Minimum ATR (%)"], ["volume_multiple", "Volume multiple"],
      ["rsi_floor", "RSI floor"], ["ema_slope_floor", "EMA slope floor"], ["scan_sessions", "Scan candles"],
    ];
    tables.replaceChildren(
      renderSwarmTable("Replay outcomes", ["Treatment", "Births", "Final residents", "Final descendants",
        "Distinct hosts", "Deepest generation", "Top surviving DNA"],
      methods.map(([label, row]) => [label, row.births, row.residents, row.descendants, row.hosts,
        row.deepest_generation, row.genomes[0]?.id ?? "None"])),
      renderSwarmTable("Founder and surviving DNA", ["Genome", "Final residents", ...traits.map(([, label]) => label)], [
        [`Founder (${result.founder_genome})`, "—", ...traits.map(([key]) => result.founder_dna[key])],
        ...result.outcomes.mutation.genomes.map(({ id, residents, dna }) =>
          [id, residents, ...traits.map(([key]) => dna[key])]),
      ]),
      renderSwarmTable("Price coverage", ["Year", "Trading sessions", "Stocks with any bars", "Stocks with every bar"],
        result.coverage.map((year) => [year.year, year.sessions, year.with_any, year.with_all])),
    );
    status.textContent = `${result.days[0]} through ${result.days.at(-1)} · ${result.days.length} sessions · ${result.founders} founders per replay · ${100 * result.mutation_probability}% mutation chance per birth · ${result.rent} daily rent · seed ${result.seed}`;
    results.classList.remove("hidden");
    if (window.Plotly) {
      chart.hidden = false;
      Plotly.react(chart, methods.map(([name, row]) => ({
        name, x: result.days, y: row.population, type: "scatter", mode: "lines",
      })), {
        margin: { t: 12, b: 45, l: 55, r: 12 },
        yaxis: { title: "Attached population", rangemode: "tozero" },
        legend: { orientation: "h" },
      }, { responsive: true });
    } else {
      chart.hidden = true;
    }
  } catch (error) {
    status.textContent = `Swarm backtest failed. ${error.message}`;
  } finally {
    button.disabled = false;
  }
}
