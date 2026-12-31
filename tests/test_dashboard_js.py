import json
import shutil
import subprocess
import textwrap

import pytest

from ETF_screener.dashboard.assets import DASHBOARD_SCRIPTS, JAVASCRIPT_DIR

DASHBOARD_SCRIPT_PATHS = json.dumps(
    [str(JAVASCRIPT_DIR / name) for name in DASHBOARD_SCRIPTS]
)


def test_dashboard_js_exposes_core_tabs_and_helpers():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for dashboard JavaScript smoke tests")

    script = textwrap.dedent(f"""
        const fs = require("fs");

        class ClassList {{
          constructor() {{ this.values = new Set(); }}
          add(...names) {{ names.forEach((name) => this.values.add(name)); }}
          remove(...names) {{ names.forEach((name) => this.values.delete(name)); }}
          contains(name) {{ return this.values.has(name); }}
          toggle(name, force) {{
            const shouldAdd = force === undefined ? !this.values.has(name) : Boolean(force);
            if (shouldAdd) this.values.add(name);
            else this.values.delete(name);
            return shouldAdd;
          }}
        }}

        class Element {{
          constructor(id = "") {{
            this.id = id;
            this.classList = new ClassList();
            this.children = [];
            this.dataset = {{}};
            this.style = {{}};
            this.options = [];
            this.value = "";
            this.textContent = "";
            this.innerHTML = "";
            this.disabled = false;
            this.clientWidth = 900;
            this.clientHeight = 520;
          }}
          addEventListener() {{}}
          setAttribute(name, value) {{ this[name] = value; }}
          appendChild(child) {{ this.children.push(child); return child; }}
          remove() {{}}
          getBoundingClientRect() {{
            return {{ width: this.clientWidth, height: this.clientHeight, left: 0, top: 0, right: this.clientWidth, bottom: this.clientHeight }};
          }}
          getContext() {{
            const gradient = {{ addColorStop() {{}} }};
            const noop = () => {{}};
            return {{
              save: noop,
              restore: noop,
              scale: noop,
              translate: noop,
              rotate: noop,
              clearRect: noop,
              fillRect: noop,
              beginPath: noop,
              arc: noop,
              ellipse: noop,
              closePath: noop,
              fill: noop,
              stroke: noop,
              moveTo: noop,
              lineTo: noop,
              createLinearGradient: () => gradient,
              createRadialGradient: () => gradient,
              lineCap: "",
              lineJoin: "",
              globalAlpha: 1,
              fillStyle: "",
              strokeStyle: "",
              lineWidth: 1,
            }};
          }}
        }}

        const elements = new Map();
        const getElement = (id) => {{
          if (!elements.has(id)) elements.set(id, new Element(id));
          return elements.get(id);
        }};

        ["screener", "shortlist", "query", "playbook", "backtest"].forEach((tab) => {{
          getElement(`tab-${{tab}}`).classList.add("hidden");
          getElement(`tab-btn-${{tab}}`).classList.add("tab-btn");
        }});

        global.window = global;
        global.window.addEventListener = () => {{}};
        global.document = {{
          body: new Element("body"),
          createElement: (tag) => new Element(tag),
          getElementById: getElement,
          querySelectorAll: (selector) => selector === ".tab-btn"
            ? ["screener", "shortlist", "query", "playbook", "backtest"].map((tab) => getElement(`tab-btn-${{tab}}`))
            : [],
          addEventListener: (event, handler) => {{
            if (event === "DOMContentLoaded" && typeof handler === "function") {{
              handler();
            }}
          }},
        }};
        const storage = new Map();
        global.localStorage = {{
          getItem: (key) => storage.has(key) ? storage.get(key) : "",
          setItem: (key, value) => {{ storage.set(key, String(value)); }},
          removeItem: (key) => {{ storage.delete(key); }},
        }};
        global.fetch = async (url) => ({{
          ok: true,
          json: async () => String(url).includes("ticker-universe")
            ? {{ count: 0, items: [] }}
            : String(url).includes("custom-ticker-list")
              ? {{ count: 0, tickers: [] }}
              : {{}},
        }});
        global.requestAnimationFrame = () => 1;
        global.cancelAnimationFrame = () => {{}};
        global.setTimeout = () => 1;
        global.setInterval = () => 1;
        global.clearInterval = () => {{}};
        global.alert = () => {{}};
        global.Plotly = {{ purge: () => {{}}, relayout: () => {{}}, downloadImage: () => {{}} }};

        const vm = require("vm");
        for (const scriptPath of {DASHBOARD_SCRIPT_PATHS}) {{
          vm.runInThisContext(fs.readFileSync(scriptPath, "utf8"), {{ filename: scriptPath }});
        }}

        (async () => {{
          if (window.dashboardReadyPromise) {{
            await window.dashboardReadyPromise;
          }}
          if (document.getElementById("tab-screener").classList.contains("hidden")) {{
            throw new Error("Dashboard did not start on Screener");
          }}
          if (!document.getElementById("tab-btn-screener").classList.contains("active")) {{
            throw new Error("Screener tab button was not active on startup");
          }}
          if (typeof window.showTab !== "function") {{
            throw new Error("showTab is not exposed on window");
          }}
          if (typeof window.exportTopMatches !== "function") {{
            throw new Error("exportTopMatches is not exposed on window");
          }}
          if (typeof window.resetDashboardTabPreference !== "function") {{
            throw new Error("resetDashboardTabPreference is not exposed on window");
          }}
          localStorage.setItem("etf-discovery:last-dashboard-tab", "screener");
          window.resetDashboardTabPreference();
          if (localStorage.getItem("etf-discovery:last-dashboard-tab") != "screener") {{
            throw new Error("Reset did not restore the dashboard tab to Screener");
          }}
          window.showTab("playbook");
          if (document.getElementById("tab-playbook").classList.contains("hidden")) {{
            throw new Error("Playbook tab stayed hidden after showTab('playbook')");
          }}
          if (!document.getElementById("tab-btn-playbook").classList.contains("active")) {{
            throw new Error("Playbook tab button did not become active");
          }}
        }})().catch((err) => {{
          console.error(err);
          process.exit(1);
        }});
        """)

    result = subprocess.run(
        [node, "-e", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_dashboard_js_query_tab_loads_catalog_and_renders_rows():
    pytest.skip("Query tab was intentionally removed from the dashboard UI")
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for dashboard JavaScript smoke tests")

    script = textwrap.dedent(f"""
        const fs = require("fs");

        class ClassList {{
          constructor() {{ this.values = new Set(); }}
          add(...names) {{ names.forEach((name) => this.values.add(name)); }}
          remove(...names) {{ names.forEach((name) => this.values.delete(name)); }}
          contains(name) {{ return this.values.has(name); }}
          toggle(name, force) {{
            const shouldAdd = force === undefined ? !this.values.has(name) : Boolean(force);
            if (shouldAdd) this.values.add(name);
            else this.values.delete(name);
            return shouldAdd;
          }}
        }}

        class Element {{
          constructor(id = "") {{
            this.id = id;
            this.classList = new ClassList();
            this.children = [];
            this.listeners = {{}};
            this.dataset = {{}};
            this.style = {{}};
            this.options = [];
            this.value = "";
            this.textContent = "";
            this._innerHTML = "";
            this.disabled = false;
            this.clientWidth = 900;
            this.clientHeight = 520;
          }}
          addEventListener(name, handler) {{
            this.listeners[name] = handler;
          }}
          setAttribute(name, value) {{ this[name] = value; }}
          appendChild(child) {{ this.children.push(child); return child; }}
          click() {{
            if (typeof this.listeners.click === "function") {{
              this.listeners.click({{ target: this }});
            }}
          }}
          remove() {{}}
          get innerHTML() {{ return this._innerHTML; }}
          set innerHTML(value) {{ this._innerHTML = value; this.children = []; }}
          getBoundingClientRect() {{
            return {{ width: this.clientWidth, height: this.clientHeight, left: 0, top: 0, right: this.clientWidth, bottom: this.clientHeight }};
          }}
          getContext() {{
            const gradient = {{ addColorStop() {{}} }};
            const noop = () => {{}};
            return {{
              save: noop,
              restore: noop,
              scale: noop,
              translate: noop,
              rotate: noop,
              clearRect: noop,
              fillRect: noop,
              beginPath: noop,
              arc: noop,
              ellipse: noop,
              closePath: noop,
              fill: noop,
              stroke: noop,
              moveTo: noop,
              lineTo: noop,
              createLinearGradient: () => gradient,
              createRadialGradient: () => gradient,
              lineCap: "",
              lineJoin: "",
              globalAlpha: 1,
              fillStyle: "",
              strokeStyle: "",
              lineWidth: 1,
            }};
          }}
        }}

        const elements = new Map();
        const getElement = (id) => {{
          if (!elements.has(id)) elements.set(id, new Element(id));
          return elements.get(id);
        }};

        ["screener", "shortlist", "query", "playbook", "backtest"].forEach((tab) => {{
          getElement(`tab-${{tab}}`).classList.add("hidden");
          getElement(`tab-btn-${{tab}}`).classList.add("tab-btn");
        }});

        [
          "query-dataset",
          "ticker-select",
          "strategy-select",
          "active-ticker-title",
          "plotly-chart",
          "plotly-tools-actions",
          "query-source-readout",
          "query-source-note",
          "query-signal",
          "query-signal-age-max",
          "query-min-reliability",
          "query-refresh-if-needed",
          "query-ticker",
          "query-label",
          "query-days",
          "query-start-date",
          "query-end-date",
          "query-limit",
          "query-columns",
          "query-sort-by",
          "query-status",
          "query-run-btn",
          "query-progress-shell",
          "query-progress-label",
          "query-progress-message",
          "query-progress-pct",
          "query-progress-bar",
          "query-activity-caption",
          "query-activity-log",
          "query-empty",
          "query-content",
          "query-results-head",
          "query-results-body",
          "query-summary-dataset",
          "query-summary-rows",
          "query-summary-returned",
          "query-summary-range",
          "query-summary-source",
          "query-api-call",
          "query-cli-call",
          "query-source-group",
          "query-signal-group",
          "query-signal-age-group",
          "query-reliability-group",
          "query-refresh-group",
          "query-ticker-group",
          "query-label-group",
          "query-days-group",
          "query-start-group",
          "query-end-group",
          "query-sort-group",
        ].forEach(getElement);
        getElement("query-dataset").value = "signal_scan";
        getElement("query-signal").value = "trend_forming";
        getElement("query-signal-age-max").value = "5";
        getElement("query-min-reliability").value = "6.0";
        getElement("query-refresh-if-needed").checked = true;
        getElement("query-limit").value = "5";
        getElement("query-columns").value = "ticker,reliability_score";

        global.window = global;
        global.window.addEventListener = () => {{}};
        global.document = {{
          body: new Element("body"),
          createElement: (tag) => new Element(tag),
          getElementById: getElement,
          querySelectorAll: (selector) => selector === ".tab-btn"
            ? ["screener", "shortlist", "query", "playbook", "backtest"].map((tab) => getElement(`tab-btn-${{tab}}`))
            : [],
          addEventListener: (event, handler) => {{
            if (event === "DOMContentLoaded" && typeof handler === "function") {{
              handler();
            }}
          }},
        }};
        const storage = new Map();
        global.localStorage = {{
          getItem: (key) => storage.has(key) ? storage.get(key) : "",
          setItem: (key, value) => storage.set(key, String(value)),
          removeItem: (key) => storage.delete(key),
        }};
        global.fetch = async (url) => {{
          const text = String(url);
          if (text.includes("/api/query/catalog")) {{
            return {{
              ok: true,
              json: async () => ({{
                datasets: [
                  {{ key: "signal_scan", label: "Signal Scan" }},
                  {{ key: "price_history", label: "Ticker History" }},
                  {{ key: "shortlist", label: "Shortlist Snapshot" }},
                ],
                tickers: ["AAA.DE", "BBB.ST"],
                signal_scan: {{
                  default_columns: ["ticker", "reliability_score"],
                  signals: [
                    {{
                      key: "trend_forming",
                      label: "Trend Forming",
                      default_age_max: 5,
                      default_min_reliability: 6.0,
                    }},
                    {{
                      key: "trend_weakening",
                      label: "Trend Weakening",
                      default_age_max: 3,
                      default_min_reliability: 6.0,
                    }},
                  ],
                }},
                price_history: {{ default_columns: ["date", "close"], default_days: 90 }},
                shortlist: {{ labels: ["All", "Buy", "Watch", "Skip"] }},
              }}),
            }};
          }}
          if (text.includes("/api/query/run")) {{
            return {{
              ok: true,
              json: async () => ({{
                dataset: "signal_scan",
                source: "xetra",
                row_count: 2,
                returned_rows: 2,
                columns: ["ticker", "reliability_score"],
                rows: [
                  {{ ticker: "AAA.DE", reliability_score: 7.4 }},
                  {{ ticker: "BBB.DE", reliability_score: 6.8 }},
                ],
                summary: {{
                  signal: "trend_forming",
                  signal_label: "Trend Forming",
                  latest_market_date: "2026-06-15",
                }},
                refresh: {{
                  requested: false,
                  result: null,
                }},
              }}),
            }};
          }}
          if (text.includes("/api/chart/")) {{
            return {{
              ok: true,
              json: async () => ({{
                strategy_name: "Strategy Analysis",
                figure: {{
                  data: [{{ x: ["2026-06-14", "2026-06-15"], y: [100, 101], type: "scatter", name: "Close" }}],
                  layout: {{}},
                }},
              }}),
            }};
          }}
          if (text.includes("/api/market-status")) {{
            return {{
              ok: true,
              json: async () => ({{
                today: "2026-06-15",
                latest_market_date: "2026-06-15",
                days_stale: 0,
                is_stale: false,
                tracked_tickers: 2,
                fresh_tickers: 2,
                missing_tickers: 0,
                stale_tickers: 0,
              }}),
            }};
          }}
          if (text.includes("/api/log")) {{
            return {{ ok: true, json: async () => ({{ ok: true }}) }};
          }}
          return {{ ok: true, json: async () => ({{}}) }};
        }};
        global.requestAnimationFrame = () => 1;
        global.cancelAnimationFrame = () => {{}};
        global.setTimeout = (fn) => {{ fn(); return 1; }};
        global.clearTimeout = () => {{}};
        global.Plotly = {{
          newPlot: async () => {{}},
          purge: () => {{}},
          relayout: () => {{}},
          downloadImage: () => {{}},
        }};

        const vm = require("vm");
        for (const scriptPath of {DASHBOARD_SCRIPT_PATHS}) {{
          vm.runInThisContext(fs.readFileSync(scriptPath, "utf8"), {{ filename: scriptPath }});
        }}

        (async () => {{
          await window.dashboardReadyPromise;
          window.showTab("query");
          await window.loadQueryResults();
          const body = document.getElementById("query-results-body");
          if (body.children.length !== 2) {{
            throw new Error(`Expected 2 query rows, got ${{body.children.length}}`);
          }}
          if (document.getElementById("query-summary-source").textContent !== "Xetra") {{
            throw new Error(`Expected Xetra source summary, got ${{document.getElementById("query-summary-source").textContent}}`);
          }}
          if (document.getElementById("query-source-readout").textContent !== "Xetra") {{
            throw new Error(`Expected top-bar universe readout to show Xetra, got ${{document.getElementById("query-source-readout").textContent}}`);
          }}
          if (!document.getElementById("query-progress-shell").classList.contains("hidden")) {{
            throw new Error("Expected the query progress gutter to hide after a successful run");
          }}
          if (document.getElementById("query-activity-log").children.length < 2) {{
            throw new Error("Expected the query activity gutter to record staged progress updates");
          }}
          if (!String(document.getElementById("query-api-call").textContent || "").includes("dataset=signal_scan")) {{
            throw new Error("Expected API preview to include the signal scan dataset");
          }}
          if (!String(document.getElementById("query-cli-call").textContent || "").includes("--signal trend_forming")) {{
            throw new Error("Expected CLI preview to include the chosen signal");
          }}
          if (document.getElementById("query-summary-range").textContent !== "2026-06-15") {{
            throw new Error("Expected signal scan summary to show latest market date");
          }}
          const tickerButton = document.getElementById("query-results-body").children[0].children[0].children[0];
          if (!tickerButton || tickerButton.textContent !== "AAA.DE") {{
            throw new Error("Expected the first query ticker cell to render as a clickable button");
          }}
          tickerButton.click();
          await Promise.resolve();
          await Promise.resolve();
          if (document.getElementById("tab-screener").classList.contains("hidden")) {{
            throw new Error("Expected ticker drill-down to switch back to Screener");
          }}
          if (document.getElementById("active-ticker-title").textContent.indexOf("AAA.DE") === -1) {{
            throw new Error("Expected Screener chart drill-down to load the clicked ticker");
          }}
          if (!document.getElementById("tab-query").classList.contains("hidden")) {{
            throw new Error("Expected Query to hide after drilling into the Screener chart");
          }}
          process.exit(0);
        }})().catch((err) => {{
          console.error(err);
          process.exit(1);
        }});
        """)

    result = subprocess.run(
        [node, "-e", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_dashboard_js_playbook_tab_loads_rows_and_renders_table():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for dashboard JavaScript smoke tests")

    script = textwrap.dedent(f"""
        const fs = require("fs");

        class ClassList {{
          constructor() {{ this.values = new Set(); }}
          add(...names) {{ names.forEach((name) => this.values.add(name)); }}
          remove(...names) {{ names.forEach((name) => this.values.delete(name)); }}
          contains(name) {{ return this.values.has(name); }}
          toggle(name, force) {{
            const shouldAdd = force === undefined ? !this.values.has(name) : Boolean(force);
            if (shouldAdd) this.values.add(name);
            else this.values.delete(name);
            return shouldAdd;
          }}
        }}

        class Element {{
          constructor(id = "") {{
            this.id = id;
            this.classList = new ClassList();
            this.children = [];
            this.listeners = {{}};
            this.dataset = {{}};
            this.style = {{}};
            this.options = [];
            this.value = "";
            this.textContent = "";
            this._innerHTML = "";
            this.disabled = false;
            this.clientWidth = 900;
            this.clientHeight = 520;
          }}
          addEventListener(name, handler) {{
            this.listeners[name] = handler;
          }}
          setAttribute(name, value) {{ this[name] = value; }}
          appendChild(child) {{ this.children.push(child); return child; }}
          remove() {{}}
          closest() {{ return null; }}
          querySelector() {{ return null; }}
          querySelectorAll() {{ return []; }}
          contains() {{ return false; }}
          focus() {{}}
          dispatchEvent() {{}}
          get innerHTML() {{ return this._innerHTML; }}
          set innerHTML(value) {{ this._innerHTML = value; this.children = []; }}
          getBoundingClientRect() {{
            return {{ width: this.clientWidth, height: this.clientHeight, left: 0, top: 0, right: this.clientWidth, bottom: this.clientHeight }};
          }}
          getContext() {{
            const gradient = {{ addColorStop() {{}} }};
            const noop = () => {{}};
            return {{
              save: noop,
              restore: noop,
              scale: noop,
              translate: noop,
              rotate: noop,
              clearRect: noop,
              fillRect: noop,
              beginPath: noop,
              arc: noop,
              ellipse: noop,
              closePath: noop,
              fill: noop,
              stroke: noop,
              moveTo: noop,
              lineTo: noop,
              createLinearGradient: () => gradient,
              createRadialGradient: () => gradient,
              lineCap: "",
              lineJoin: "",
              globalAlpha: 1,
              fillStyle: "",
              strokeStyle: "",
              lineWidth: 1,
            }};
          }}
        }}

        const elements = new Map();
        const getElement = (id) => {{
          if (!elements.has(id)) elements.set(id, new Element(id));
          return elements.get(id);
        }};

        ["screener", "shortlist", "query", "playbook", "backtest"].forEach((tab) => {{
          getElement(`tab-${{tab}}`).classList.add("hidden");
          getElement(`tab-btn-${{tab}}`).classList.add("tab-btn");
        }});

        [
          "playbook-empty",
          "playbook-content",
          "playbook-status",
          "playbook-as-of",
          "playbook-trade-count",
          "playbook-watch-count",
          "playbook-risk-capped-count",
          "playbook-table-body",
          "playbook-risk-pct",
          "playbook-run-btn",
          "ticker-select",
          "strategy-select",
        ].forEach(getElement);
        getElement("playbook-risk-pct").value = "5";

        global.window = global;
        global.window.addEventListener = () => {{}};
        global.document = {{
          body: new Element("body"),
          documentElement: new Element("html"),
          createElement: (tag) => new Element(tag),
          getElementById: getElement,
          querySelectorAll: (selector) => selector === ".tab-btn"
            ? ["screener", "shortlist", "query", "playbook", "backtest"].map((tab) => getElement(`tab-btn-${{tab}}`))
            : [],
          addEventListener: (event, handler) => {{
            if (event === "DOMContentLoaded" && typeof handler === "function") {{
              handler();
            }}
          }},
        }};
        const storage = new Map();
        global.localStorage = {{
          getItem: (key) => storage.has(key) ? storage.get(key) : "",
          setItem: (key, value) => storage.set(key, String(value)),
          removeItem: (key) => storage.delete(key),
        }};
        global.fetch = async (url) => {{
          const text = String(url);
          if (text.includes("/api/playbook")) {{
            return {{
              ok: true,
              json: async () => ({{
                as_of_date: "2026-07-06",
                risk_pct: 5,
                summary: {{
                  trade_count: 2,
                  watch_count: 0,
                  risk_capped_count: 1,
                }},
                rows: [
                  {{
                    ticker: "AAA.DE",
                    name: "Alpha ETF",
                    decision: "Trade",
                    label: "Buy",
                    entry: 100,
                    stop: 99,
                    target: 102,
                    target_basis: "2R minimum",
                    reward_risk_ratio: 2,
                    support_basis: "20D low",
                    support_level: 99,
                    max_loss_pct: 1,
                    technical_risk_pct: 1,
                    stop_basis: "technical",
                    note: "Nearest support fits inside risk.",
                    recent_entry_days: 2,
                    reasons: ["Recent signal 2d ago"],
                  }},
                  {{
                    ticker: "BBB.DE",
                    name: "Beta ETF",
                    decision: "Trade With Tight Cap",
                    label: "Buy",
                    entry: 90,
                    stop: 85.5,
                    target: 99,
                    target_basis: "2R minimum",
                    reward_risk_ratio: 2,
                    support_basis: "EMA 50",
                    support_level: 84,
                    max_loss_pct: 5,
                    technical_risk_pct: 6.67,
                    stop_basis: "risk_cap",
                    note: "Risk cap is tighter than support.",
                    recent_entry_days: 4,
                    reasons: ["Needs more confirmation"],
                  }},
                ],
              }}),
            }};
          }}
          return {{ ok: true, json: async () => ({{}}) }};
        }};
        global.requestAnimationFrame = () => 1;
        global.cancelAnimationFrame = () => {{}};
        global.setTimeout = (fn) => {{ fn(); return 1; }};
        global.clearTimeout = () => {{}};
        global.setInterval = () => 1;
        global.clearInterval = () => {{}};
        global.alert = () => {{}};
        global.Plotly = {{
          newPlot: async () => {{}},
          purge: () => {{}},
          relayout: () => {{}},
          downloadImage: () => {{}},
        }};

        const vm = require("vm");
        for (const scriptPath of {DASHBOARD_SCRIPT_PATHS}) {{
          vm.runInThisContext(fs.readFileSync(scriptPath, "utf8"), {{ filename: scriptPath }});
        }}

        (async () => {{
          await window.dashboardReadyPromise;
          window.showTab("playbook");
          await window.loadPlaybook();
          const body = document.getElementById("playbook-table-body");
          if (body.children.length !== 2) {{
            throw new Error(`Expected 2 playbook rows, got ${{body.children.length}}`);
          }}
          if (document.getElementById("playbook-as-of").textContent !== "2026-07-06") {{
            throw new Error("Playbook did not render the as-of date");
          }}
          if (document.getElementById("playbook-trade-count").textContent !== "2") {{
            throw new Error("Playbook did not render trade count");
          }}
          if (document.getElementById("playbook-watch-count").textContent !== "0") {{
            throw new Error("Playbook did not render watch count");
          }}
          if (document.getElementById("playbook-risk-capped-count").textContent !== "1") {{
            throw new Error("Playbook did not render risk-capped count");
          }}
          if (document.getElementById("playbook-content").classList.contains("hidden")) {{
            throw new Error("Playbook content stayed hidden after load");
          }}
          if (!String(body.children[0].innerHTML || "").includes("Trade")) {{
            throw new Error("Playbook did not render the trade decision");
          }}
          if (!String(body.children[0].innerHTML || "").includes("102.00")) {{
            throw new Error("Playbook did not render the target price");
          }}
          if (!String(body.children[1].innerHTML || "").includes("Trade With Tight Cap")) {{
            throw new Error("Playbook did not render the risk-capped trade decision");
          }}
        }})().catch((err) => {{
          console.error(err);
          process.exit(1);
        }});
        """)

    result = subprocess.run(
        [node, "-e", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def obsolete_dashboard_js_renders_backtest_race_lanes():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for dashboard JavaScript smoke tests")

    script = textwrap.dedent(f"""
        const fs = require("fs");

        class ClassList {{
          constructor() {{ this.values = new Set(); }}
          add(...names) {{ names.forEach((name) => this.values.add(name)); }}
          remove(...names) {{ names.forEach((name) => this.values.delete(name)); }}
          contains(name) {{ return this.values.has(name); }}
          toggle(name, force) {{
            const shouldAdd = force === undefined ? !this.values.has(name) : Boolean(force);
            if (shouldAdd) this.values.add(name);
            else this.values.delete(name);
            return shouldAdd;
          }}
        }}

        class Element {{
          constructor(id = "") {{
            this.id = id;
            this.classList = new ClassList();
            this.children = [];
            this.dataset = {{}};
            this.style = {{}};
            this.options = [];
            this.value = "";
            this.textContent = "";
            this.innerHTML = "";
            this.disabled = false;
            this.clientWidth = 900;
            this.clientHeight = 520;
          }}
          addEventListener() {{}}
          setAttribute(name, value) {{ this[name] = value; }}
          appendChild(child) {{ this.children.push(child); return child; }}
          remove() {{}}
          getBoundingClientRect() {{
            return {{ width: this.clientWidth, height: this.clientHeight, left: 0, top: 0, right: this.clientWidth, bottom: this.clientHeight }};
          }}
          getContext() {{
            const gradient = {{ addColorStop() {{}} }};
            const noop = () => {{}};
            return {{
              save: noop,
              restore: noop,
              scale: noop,
              translate: noop,
              rotate: noop,
              clearRect: noop,
              fillRect: noop,
              beginPath: noop,
              arc: noop,
              ellipse: noop,
              closePath: noop,
              fill: noop,
              stroke: noop,
              moveTo: noop,
              lineTo: noop,
              createLinearGradient: () => gradient,
              createRadialGradient: () => gradient,
              lineCap: "",
              lineJoin: "",
              globalAlpha: 1,
              fillStyle: "",
              strokeStyle: "",
              lineWidth: 1,
            }};
          }}
        }}

        const elements = new Map();
        const getElement = (id) => {{
          if (!elements.has(id)) elements.set(id, new Element(id));
          return elements.get(id);
        }};

        ["screener", "shortlist", "backtest"].forEach((tab) => {{
          getElement(`tab-${{tab}}`).classList.add("hidden");
          getElement(`tab-btn-${{tab}}`).classList.add("tab-btn");
        }});

        global.window = global;
        global.window.addEventListener = () => {{}};
        global.document = {{
          body: new Element("body"),
          createElement: (tag) => new Element(tag),
          getElementById: getElement,
          querySelectorAll: (selector) => selector === ".tab-btn"
            ? ["screener", "shortlist", "backtest"].map((tab) => getElement(`tab-btn-${{tab}}`))
            : [],
          addEventListener: (event, handler) => {{
            if (event === "DOMContentLoaded" && typeof handler === "function") {{
              handler();
            }}
          }},
        }};
        const storage = new Map();
        global.localStorage = {{
          getItem: (key) => storage.has(key) ? storage.get(key) : "",
          setItem: (key, value) => {{ storage.set(key, String(value)); }},
          removeItem: (key) => {{ storage.delete(key); }},
        }};
        global.fetch = async () => ({{
          ok: true,
          json: async () => ({{}}),
        }});
        global.requestAnimationFrame = () => 1;
        global.cancelAnimationFrame = () => {{}};
        global.setTimeout = () => 1;
        global.setInterval = () => 1;
        global.clearInterval = () => {{}};
        global.alert = () => {{}};
        global.Plotly = {{ purge: () => {{}}, relayout: () => {{}}, downloadImage: () => {{}} }};

        const vm = require("vm");
        for (const scriptPath of {DASHBOARD_SCRIPT_PATHS}) {{
          vm.runInThisContext(fs.readFileSync(scriptPath, "utf8"), {{ filename: scriptPath }});
        }}

        (async () => {{
          if (window.dashboardReadyPromise) {{
            await window.dashboardReadyPromise;
          }}
          if (typeof window.updateBacktestRaceFromSnapshot !== "function") {{
            throw new Error("updateBacktestRaceFromSnapshot is not exposed on window");
          }}
          if (typeof window.renderBacktestRace !== "function") {{
            throw new Error("renderBacktestRace is not exposed on window");
          }}
          if (typeof window.startBacktestRacePlayback !== "function") {{
            throw new Error("startBacktestRacePlayback is not exposed on window");
          }}
          if (typeof window.restartBacktestRacePlayback !== "function") {{
            throw new Error("restartBacktestRacePlayback is not exposed on window");
          }}
          window.updateBacktestRaceFromSnapshot({{
            backtest_race: {{
              selected_strategies: ["Alpha", "Beta", "Gamma"],
              active_strategy: "Alpha",
              completed: 1,
              total: 3,
              pct: 42,
              phase: "running",
              detail: "Alpha (1/3)",
              lanes: [
                {{ strategy: "Alpha", status: "complete", progress_pct: 100, detail: "Alpha", speed_score: 5.2, avg_quality_score: 5.2, return_pct: 1500.0, trades: 9, processed_tickers: 12, total_tickers: 15, scored_tickers: 3, no_trade_tickers: 9 }},
                {{ strategy: "Beta", status: "complete", progress_pct: 100, detail: "Queued", speed_score: 2.0, avg_quality_score: 2.0, return_pct: 200.0, trades: 4, processed_tickers: 8, total_tickers: 15, scored_tickers: 2, no_trade_tickers: 6 }},
                {{ strategy: "Gamma", status: "complete", progress_pct: 100, detail: "Queued", speed_score: 1.0, avg_quality_score: 1.0, return_pct: 50.0, trades: 1, processed_tickers: 5, total_tickers: 15, scored_tickers: 1, no_trade_tickers: 4 }}
              ]
            }}
          }});
          window.renderBacktestRace();
          const panel = document.getElementById("backtest-race-panel");
          const track = document.getElementById("backtest-race-track");
          if (panel.classList.contains("hidden")) {{
            throw new Error("Race panel should be visible after rendering lanes");
          }}
          if (!track.innerHTML.includes("Alpha") || !track.innerHTML.includes("Beta") || !track.innerHTML.includes("Gamma")) {{
            throw new Error("Race track did not render all selected strategies");
          }}
          if (!track.innerHTML.includes("Fuel Profitability")) {{
            throw new Error("Race track did not render fuel metadata");
          }}
          if (!track.innerHTML.includes("Profitability")) {{
            throw new Error("Race track did not render profitability metadata");
          }}
          if (!track.innerHTML.includes("Trades 9")) {{
            throw new Error("Race track did not render the trade count in the lane header");
          }}
          if (!track.innerHTML.includes("Processed 12/15") || !track.innerHTML.includes("Scored 3") || !track.innerHTML.includes("No trade 9")) {{
            throw new Error("Race track did not render processed/scored/no-trade lane counters");
          }}
          if (!track.innerHTML.includes("transform: translate")) {{
            throw new Error("Race track did not include the motion transform");
          }}
          if (!track.innerHTML.includes("width: 100%")) {{
            throw new Error("Race track did not autoscale the leader to full lane width");
          }}
          if (!track.innerHTML.includes("width: 13.33%")) {{
            throw new Error("Race track did not scale the runner-up lane to 200/1500");
          }}
          if (!track.innerHTML.includes("width: 3.33%")) {{
            throw new Error("Race track did not scale the third lane to 50/1500");
          }}
          window.updateBacktestRaceFromSnapshot({{
            backtest_race: {{
              selected_strategies: ["Alpha", "Beta", "Gamma"],
              active_strategy: "Alpha",
              completed: 0,
              total: 3,
              pct: 10,
              phase: "running",
              detail: "Only Alpha has emitted so far",
              lanes: [
                {{ strategy: "Alpha", status: "running", progress_pct: 10, detail: "Alpha started" }}
              ]
            }}
          }});
          if (!track.innerHTML.includes("Alpha") || !track.innerHTML.includes("Beta") || !track.innerHTML.includes("Gamma")) {{
            throw new Error("Partial race snapshots should still render every selected strategy lane");
          }}
          if (!track.innerHTML.includes("Beta") || !track.innerHTML.includes("Queued")) {{
            throw new Error("Missing selected strategies should render as queued lanes");
          }}
        }})().catch((err) => {{
          console.error(err);
          process.exit(1);
        }});
        """)

    result = subprocess.run(
        [node, "-e", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def obsolete_dashboard_js_restart_backtest_race_resets_to_start():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for dashboard JavaScript smoke tests")

    script = textwrap.dedent(f"""
        const fs = require("fs");

        class ClassList {{
          constructor() {{ this.values = new Set(); }}
          add(...names) {{ names.forEach((name) => this.values.add(name)); }}
          remove(...names) {{ names.forEach((name) => this.values.delete(name)); }}
          contains(name) {{ return this.values.has(name); }}
          toggle(name, force) {{
            const shouldAdd = force === undefined ? !this.values.has(name) : Boolean(force);
            if (shouldAdd) this.values.add(name);
            else this.values.delete(name);
            return shouldAdd;
          }}
        }}

        class Element {{
          constructor(id = "") {{
            this.id = id;
            this.classList = new ClassList();
            this.children = [];
            this.dataset = {{}};
            this.style = {{}};
            this.options = [];
            this.value = "";
            this.textContent = "";
            this.innerHTML = "";
            this.disabled = false;
            this.clientWidth = 900;
            this.clientHeight = 520;
          }}
          addEventListener() {{}}
          setAttribute(name, value) {{ this[name] = value; }}
          appendChild(child) {{ this.children.push(child); return child; }}
          remove() {{}}
          getBoundingClientRect() {{
            return {{ width: this.clientWidth, height: this.clientHeight, left: 0, top: 0, right: this.clientWidth, bottom: this.clientHeight }};
          }}
          getContext() {{
            const gradient = {{ addColorStop() {{}} }};
            const noop = () => {{}};
            return {{
              save: noop,
              restore: noop,
              scale: noop,
              translate: noop,
              rotate: noop,
              clearRect: noop,
              fillRect: noop,
              beginPath: noop,
              arc: noop,
              ellipse: noop,
              closePath: noop,
              fill: noop,
              stroke: noop,
              moveTo: noop,
              lineTo: noop,
              createLinearGradient: () => gradient,
              createRadialGradient: () => gradient,
              lineCap: "",
              lineJoin: "",
              globalAlpha: 1,
              fillStyle: "",
              strokeStyle: "",
              lineWidth: 1,
            }};
          }}
        }}

        const elements = new Map();
        const getElement = (id) => {{
          if (!elements.has(id)) elements.set(id, new Element(id));
          return elements.get(id);
        }};

        ["screener", "shortlist", "backtest"].forEach((tab) => {{
          getElement(`tab-${{tab}}`).classList.add("hidden");
          getElement(`tab-btn-${{tab}}`).classList.add("tab-btn");
        }});
        getElement("backtest-race-panel").classList.add("hidden");

        global.window = global;
        global.window.addEventListener = () => {{}};
        global.document = {{
          body: new Element("body"),
          createElement: (tag) => new Element(tag),
          getElementById: getElement,
          querySelectorAll: (selector) => selector === ".tab-btn"
            ? ["screener", "shortlist", "backtest"].map((tab) => getElement(`tab-btn-${{tab}}`))
            : [],
          addEventListener: (event, handler) => {{
            if (event === "DOMContentLoaded" && typeof handler === "function") {{
              handler();
            }}
          }},
        }};
        const storage = new Map();
        global.localStorage = {{
          getItem: (key) => storage.has(key) ? storage.get(key) : "",
          setItem: (key, value) => {{ storage.set(key, String(value)); }},
          removeItem: (key) => {{ storage.delete(key); }},
        }};
        global.fetch = async () => ({{
          ok: true,
          json: async () => ({{}}),
        }});
        global.requestAnimationFrame = () => 1;
        global.cancelAnimationFrame = () => {{}};
        global.setTimeout = () => 1;
        global.setInterval = () => 1;
        global.clearInterval = () => {{}};
        global.alert = () => {{}};
        global.Plotly = {{ purge: () => {{}}, relayout: () => {{}}, downloadImage: () => {{}} }};

        const vm = require("vm");
        for (const scriptPath of {DASHBOARD_SCRIPT_PATHS}) {{
          vm.runInThisContext(fs.readFileSync(scriptPath, "utf8"), {{ filename: scriptPath }});
        }}

        (async () => {{
          if (window.dashboardReadyPromise) {{
            await window.dashboardReadyPromise;
          }}
          window.updateBacktestRaceFromSnapshot({{
            backtest_race: {{
              selected_strategies: ["Alpha", "Beta"],
              active_strategy: "Beta",
              pct: 100,
              phase: "done",
              detail: "Finished 2 lanes",
              lanes: [
                {{ strategy: "Alpha", status: "done", progress_pct: 100, detail: "Done", speed_score: 4.2, avg_quality_score: 4.2 }},
                {{ strategy: "Beta", status: "done", progress_pct: 100, detail: "Done", speed_score: 1.1, avg_quality_score: 1.1 }}
              ]
            }}
          }});
          window.restartBacktestRacePlayback();
          const status = document.getElementById("backtest-race-status").textContent;
          const track = document.getElementById("backtest-race-track").innerHTML;
          if (!status.includes("Running") && !status.includes("Paused at 0%")) {{
            throw new Error(`Restart did not put the race back into a live starting state: ${{status}}`);
          }}
          if (!track.includes("width: 0%")) {{
            throw new Error("Restart did not reset the lane positions to the starting line");
          }}
        }})().catch((err) => {{
          console.error(err);
          process.exit(1);
        }});
        """)

    result = subprocess.run(
        [node, "-e", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def obsolete_dashboard_js_race_lanes_follow_selected_strategies():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for dashboard JavaScript smoke tests")

    script = textwrap.dedent(f"""
        const fs = require("fs");

        class ClassList {{
          constructor() {{ this.values = new Set(); }}
          add(...names) {{ names.forEach((name) => this.values.add(name)); }}
          remove(...names) {{ names.forEach((name) => this.values.delete(name)); }}
          contains(name) {{ return this.values.has(name); }}
          toggle(name, force) {{
            const shouldAdd = force === undefined ? !this.values.has(name) : Boolean(force);
            if (shouldAdd) this.values.add(name);
            else this.values.delete(name);
            return shouldAdd;
          }}
        }}

        class Element {{
          constructor(id = "") {{
            this.id = id;
            this.classList = new ClassList();
            this.children = [];
            this.dataset = {{}};
            this.style = {{}};
            this.options = [];
            this.value = "";
            this.textContent = "";
            this.innerHTML = "";
            this.disabled = false;
          }}
          addEventListener() {{}}
          setAttribute(name, value) {{ this[name] = value; }}
          appendChild(child) {{ this.children.push(child); return child; }}
          remove() {{}}
          closest() {{ return null; }}
        }}

        const elements = new Map();
        const getElement = (id) => {{
          if (!elements.has(id)) elements.set(id, new Element(id));
          return elements.get(id);
        }};

        ["screener", "shortlist", "backtest"].forEach((tab) => {{
          getElement(`tab-${{tab}}`).classList.add("hidden");
          getElement(`tab-btn-${{tab}}`).classList.add("tab-btn");
        }});
        getElement("backtest-race-panel").classList.add("hidden");
        getElement("backtest-selected-count");
        getElement("backtest-run-btn");
        getElement("ticker-select");
        getElement("strategy-select");

        const alpha = new Element("alpha-check");
        alpha.className = "backtest-strategy-checkbox";
        alpha.value = "Alpha";
        alpha.checked = true;
        const beta = new Element("beta-check");
        beta.className = "backtest-strategy-checkbox";
        beta.value = "Beta";
        beta.checked = false;
        const gamma = new Element("gamma-check");
        gamma.className = "backtest-strategy-checkbox";
        gamma.value = "Gamma";
        gamma.checked = false;
        const checkboxes = [alpha, beta, gamma];

        global.window = global;
        global.window.addEventListener = () => {{}};
        global.document = {{
          body: new Element("body"),
          createElement: (tag) => new Element(tag),
          getElementById: getElement,
          querySelectorAll: (selector) => {{
            if (selector === ".tab-btn") {{
              return ["screener", "shortlist", "backtest"].map((tab) => getElement(`tab-btn-${{tab}}`));
            }}
            if (selector === ".backtest-strategy-checkbox") {{
              return checkboxes;
            }}
            return [];
          }},
          addEventListener: (event, handler) => {{
            if (event === "DOMContentLoaded" && typeof handler === "function") {{
              handler();
            }}
          }},
        }};
        const storage = new Map();
        global.localStorage = {{
          getItem: (key) => storage.has(key) ? storage.get(key) : "",
          setItem: (key, value) => {{ storage.set(key, String(value)); }},
          removeItem: (key) => {{ storage.delete(key); }},
        }};
        global.fetch = async () => ({{
          ok: true,
          json: async () => ({{ content: "ENTRY: close > ema_50\\nEXIT: false" }}),
        }});
        global.requestAnimationFrame = () => 1;
        global.cancelAnimationFrame = () => {{}};
        global.setTimeout = () => 1;
        global.setInterval = () => 1;
        global.clearInterval = () => {{}};
        global.alert = () => {{}};
        global.Plotly = {{ purge: () => {{}}, relayout: () => {{}}, downloadImage: () => {{}} }};

        const vm = require("vm");
        for (const scriptPath of {DASHBOARD_SCRIPT_PATHS}) {{
          vm.runInThisContext(fs.readFileSync(scriptPath, "utf8"), {{ filename: scriptPath }});
        }}

        (async () => {{
          if (window.dashboardReadyPromise) {{
            await window.dashboardReadyPromise;
          }}
          window.updateBacktestRaceFromSnapshot({{
            backtest_race: {{
              selected_strategies: ["OldOne", "OldTwo"],
              active_strategy: "OldOne",
              pct: 100,
              phase: "done",
              detail: "Cached old run",
              lanes: [
                {{ strategy: "OldOne", status: "done", progress_pct: 100, detail: "Done" }},
                {{ strategy: "OldTwo", status: "done", progress_pct: 100, detail: "Done" }},
              ],
            }},
          }});
          let track = document.getElementById("backtest-race-track").innerHTML;
          if (!track.includes("OldOne") || !track.includes("OldTwo")) {{
            throw new Error("Test setup did not render the old cached lanes");
          }}

          alpha.checked = false;
          beta.checked = true;
          gamma.checked = true;
          window.handleBacktestStrategyChooserChange();

          track = document.getElementById("backtest-race-track").innerHTML;
          if (!track.includes("Beta") || !track.includes("Gamma")) {{
            throw new Error("Race lanes did not update to the selected strategies");
          }}
          if (track.includes("OldOne") || track.includes("OldTwo") || track.includes("Alpha")) {{
            throw new Error("Race lanes still contain stale or unselected strategies");
          }}
        }})().catch((err) => {{
          console.error(err);
          process.exit(1);
        }});
        """)

    result = subprocess.run(
        [node, "-e", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_dashboard_js_restores_last_strategy_without_checking_backtest_lane():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for dashboard JavaScript smoke tests")

    script = textwrap.dedent(f"""
        const fs = require("fs");

        class ClassList {{
          constructor() {{ this.values = new Set(); }}
          add(...names) {{ names.forEach((name) => this.values.add(name)); }}
          remove(...names) {{ names.forEach((name) => this.values.delete(name)); }}
          contains(name) {{ return this.values.has(name); }}
          toggle(name, force) {{
            const shouldAdd = force === undefined ? !this.values.has(name) : Boolean(force);
            if (shouldAdd) this.values.add(name);
            else this.values.delete(name);
            return shouldAdd;
          }}
        }}

        class Element {{
          constructor(id = "") {{
            this.id = id;
            this.classList = new ClassList();
            this.children = [];
            this.dataset = {{}};
            this.style = {{}};
            this.options = [];
            this.value = "";
            this.textContent = "";
            this.innerHTML = "";
            this.disabled = false;
            this.checked = false;
          }}
          addEventListener() {{}}
          setAttribute(name, value) {{ this[name] = value; }}
          appendChild(child) {{ this.children.push(child); return child; }}
          remove() {{}}
          closest() {{ return null; }}
        }}

        const savedName = "supertrend_st_crossdown_ema50_slope_turnup";
        const elements = new Map();
        const getElement = (id) => {{
          if (!elements.has(id)) elements.set(id, new Element(id));
          return elements.get(id);
        }};

        ["screener", "shortlist", "backtest"].forEach((tab) => {{
          getElement(`tab-${{tab}}`).classList.add("hidden");
          getElement(`tab-btn-${{tab}}`).classList.add("tab-btn");
        }});
        getElement("backtest-selected-count");
        getElement("backtest-run-btn");
        getElement("ticker-select");
        getElement("strategy-editor");
        getElement("strategy-filename");
        const strategySelect = getElement("strategy-select");
        strategySelect.options = [{{ value: savedName }}];

        const savedCheckbox = new Element("saved-check");
        savedCheckbox.className = "backtest-strategy-checkbox";
        savedCheckbox.value = savedName;
        savedCheckbox.checked = false;
        const otherCheckbox = new Element("other-check");
        otherCheckbox.className = "backtest-strategy-checkbox";
        otherCheckbox.value = "super_loose";
        otherCheckbox.checked = false;
        const checkboxes = [savedCheckbox, otherCheckbox];

        global.window = global;
        global.window.addEventListener = () => {{}};
        global.document = {{
          body: new Element("body"),
          createElement: (tag) => new Element(tag),
          getElementById: getElement,
          querySelectorAll: (selector) => {{
            if (selector === ".tab-btn") {{
              return ["screener", "shortlist", "backtest"].map((tab) => getElement(`tab-btn-${{tab}}`));
            }}
            if (selector === ".backtest-strategy-checkbox") {{
              return checkboxes;
            }}
            return [];
          }},
          addEventListener: (event, handler) => {{
            if (event === "DOMContentLoaded" && typeof handler === "function") {{
              handler();
            }}
          }},
        }};
        const storage = new Map();
        storage.set("etf-discovery:last-completed-strategy", savedName);
        global.localStorage = {{
          getItem: (key) => storage.has(key) ? storage.get(key) : "",
          setItem: (key, value) => {{ storage.set(key, String(value)); }},
          removeItem: (key) => {{ storage.delete(key); }},
        }};
        global.fetch = async (url) => {{
          if (String(url).includes("/api/strategy/")) {{
            return {{ ok: true, json: async () => ({{ content: "ENTRY: close > ema_50\\nEXIT: false" }}) }};
          }}
          return {{ ok: true, json: async () => ({{}}) }};
        }};
        global.requestAnimationFrame = () => 1;
        global.cancelAnimationFrame = () => {{}};
        global.setTimeout = () => 1;
        global.setInterval = () => 1;
        global.clearInterval = () => {{}};
        global.alert = () => {{}};
        global.Plotly = {{ purge: () => {{}}, relayout: () => {{}}, downloadImage: () => {{}} }};

        const vm = require("vm");
        for (const scriptPath of {DASHBOARD_SCRIPT_PATHS}) {{
          vm.runInThisContext(fs.readFileSync(scriptPath, "utf8"), {{ filename: scriptPath }});
        }}

        (async () => {{
          if (window.dashboardReadyPromise) {{
            await window.dashboardReadyPromise;
          }}
          if (strategySelect.value !== savedName) {{
            throw new Error("Last completed strategy should still restore into the strategy select");
          }}
          if (savedCheckbox.checked || otherCheckbox.checked) {{
            throw new Error("Restoring the last completed strategy should not auto-check Backtester lanes");
          }}
          if (document.getElementById("backtest-selected-count").textContent !== "0 selected") {{
            throw new Error("Backtester selected count should remain zero after restore");
          }}
        }})().catch((err) => {{
          console.error(err);
          process.exit(1);
        }});
        """)

    result = subprocess.run(
        [node, "-e", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_dashboard_js_terminal_inactive_backtest_progress_stops_polling():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for dashboard JavaScript smoke tests")

    script = textwrap.dedent(f"""
        const fs = require("fs");

        class ClassList {{
          constructor() {{ this.values = new Set(); }}
          add(...names) {{ names.forEach((name) => this.values.add(name)); }}
          remove(...names) {{ names.forEach((name) => this.values.delete(name)); }}
          contains(name) {{ return this.values.has(name); }}
          toggle(name, force) {{
            const shouldAdd = force === undefined ? !this.values.has(name) : Boolean(force);
            if (shouldAdd) this.values.add(name);
            else this.values.delete(name);
            return shouldAdd;
          }}
        }}

        class Element {{
          constructor(id = "") {{
            this.id = id;
            this.classList = new ClassList();
            this.children = [];
            this.dataset = {{}};
            this.style = {{}};
            this.options = [];
            this.value = "";
            this.textContent = "";
            this.innerHTML = "";
            this.disabled = false;
          }}
          addEventListener() {{}}
          setAttribute(name, value) {{ this[name] = value; }}
          appendChild(child) {{ this.children.push(child); return child; }}
          remove() {{}}
          closest() {{ return null; }}
        }}

        const elements = new Map();
        const getElement = (id) => {{
          if (!elements.has(id)) elements.set(id, new Element(id));
          return elements.get(id);
        }};

        ["screener", "shortlist", "backtest"].forEach((tab) => {{
          getElement(`tab-${{tab}}`).classList.add("hidden");
          getElement(`tab-btn-${{tab}}`).classList.add("tab-btn");
        }});
        [
          "nav-scan-progress",
          "nav-scan-context-bar",
          "nav-scan-context-text",
          "nav-scan-context-label",
          "nav-scan-global-bar",
          "nav-scan-global-text",
          "nav-scan-global-label",
          "backtest-progress-panel",
          "backtest-progress-detail",
          "backtest-progress-percent",
          "backtest-context-label",
          "backtest-context-text",
          "backtest-context-bar",
          "backtest-global-label",
          "backtest-global-text",
          "backtest-global-bar",
        ].forEach(getElement);
        getElement("nav-scan-global-bar").classList.add("animate-pulse");
        getElement("backtest-global-bar").classList.add("animate-pulse");

        global.window = global;
        global.window.addEventListener = () => {{}};
        global.document = {{
          body: new Element("body"),
          createElement: (tag) => new Element(tag),
          getElementById: getElement,
          querySelectorAll: (selector) => selector === ".tab-btn"
            ? ["screener", "shortlist", "backtest"].map((tab) => getElement(`tab-btn-${{tab}}`))
            : [],
          addEventListener: (event, handler) => {{
            if (event === "DOMContentLoaded" && typeof handler === "function") {{
              handler();
            }}
          }},
        }};
        global.localStorage = {{
          getItem: () => "",
          setItem: () => {{}},
          removeItem: () => {{}},
        }};
        global.fetch = async () => ({{ ok: true, json: async () => ({{}}) }});
        global.requestAnimationFrame = () => 1;
        global.cancelAnimationFrame = () => {{}};
        global.setTimeout = () => 1;
        global.setInterval = () => 1;
        global.clearInterval = () => {{}};
        global.alert = () => {{}};
        global.Plotly = {{ purge: () => {{}}, relayout: () => {{}}, downloadImage: () => {{}} }};

        const vm = require("vm");
        for (const scriptPath of {DASHBOARD_SCRIPT_PATHS}) {{
          vm.runInThisContext(fs.readFileSync(scriptPath, "utf8"), {{ filename: scriptPath }});
        }}

        (async () => {{
          if (window.dashboardReadyPromise) {{
            await window.dashboardReadyPromise;
          }}
          if (typeof window.applyJobProgressSnapshot !== "function") {{
            throw new Error("applyJobProgressSnapshot is not exposed on window");
          }}
          const done = window.applyJobProgressSnapshot({{
            job: "backtest",
            phase: "done",
            active: false,
            pct: 100,
            label: "Backtest Matrix",
            detail: "Finished 12 rows.",
          }}, "backtest");
          if (!done) {{
            throw new Error("Inactive done backtest snapshot should stop polling");
          }}
          if (document.getElementById("nav-scan-global-bar").classList.contains("animate-pulse")) {{
            throw new Error("Nav progress should stop pulsing on terminal snapshot");
          }}
          if (document.getElementById("backtest-global-bar").classList.contains("animate-pulse")) {{
            throw new Error("Backtest progress should stop pulsing on terminal snapshot");
          }}
          if (document.getElementById("backtest-global-text").textContent !== "Finished 12 rows.") {{
            throw new Error("Backtest progress text did not apply terminal detail");
          }}
          if (document.getElementById("backtest-global-bar").style.width !== "100%") {{
            throw new Error("Backtest progress did not land at 100%");
          }}
          window.setNavScanProgress({{ show: false }});
          window.setNavScanProgress({{
            show: true,
            globalLabel: "Overall scan",
            globalPct: 60,
            contextLabel: "Loading cache",
            contextPct: 80,
          }});
          window.setNavScanProgress({{
            globalPct: 40,
            contextLabel: "Loading cache",
            contextPct: 20,
          }});
          if (document.getElementById("page-progress-bar").style.width !== "60%") {{
            throw new Error("Overall progress moved backwards");
          }}
          if (document.getElementById("page-phase-progress-bar").style.width !== "80%") {{
            throw new Error("Current phase progress moved backwards");
          }}
          window.setNavScanProgress({{
            globalPct: 61,
            contextLabel: "Evaluating strategy",
            contextPct: 5,
          }});
          if (document.getElementById("page-phase-progress-bar").style.width !== "5%") {{
            throw new Error("A newly named phase did not restart its progress");
          }}
          window.setNavScanProgress({{ show: false }});
          if (document.getElementById("page-progress-bar").style.width !== "0%") {{
            throw new Error("Overall progress did not reset after the run");
          }}
          if (document.getElementById("page-phase-progress-bar").style.width !== "0%") {{
            throw new Error("Current phase progress did not reset after the run");
          }}
        }})().catch((err) => {{
          console.error(err);
          process.exit(1);
        }});
        """)

    result = subprocess.run(
        [node, "-e", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_dashboard_js_disables_backtest_controls_without_ticker_universe():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for dashboard JavaScript smoke tests")

    script = textwrap.dedent(f"""
        const fs = require("fs");

        class ClassList {{
          constructor() {{ this.values = new Set(); }}
          add(...names) {{ names.forEach((name) => this.values.add(name)); }}
          remove(...names) {{ names.forEach((name) => this.values.delete(name)); }}
          contains(name) {{ return this.values.has(name); }}
          toggle(name, force) {{
            const shouldAdd = force === undefined ? !this.values.has(name) : Boolean(force);
            if (shouldAdd) this.values.add(name);
            else this.values.delete(name);
            return shouldAdd;
          }}
        }}

        class Element {{
          constructor(id = "") {{
            this.id = id;
            this.classList = new ClassList();
            this.children = [];
            this.dataset = {{}};
            this.style = {{}};
            this.options = [];
            this.value = "";
            this.textContent = "";
            this.innerHTML = "";
            this.disabled = false;
            this.checked = false;
            this.title = "";
            this.clientWidth = 900;
            this.clientHeight = 520;
          }}
          addEventListener() {{}}
          setAttribute(name, value) {{ this[name] = value; }}
          appendChild(child) {{ this.children.push(child); return child; }}
          remove() {{}}
          focus() {{}}
          getBoundingClientRect() {{
            return {{ width: this.clientWidth, height: this.clientHeight, left: 0, top: 0, right: this.clientWidth, bottom: this.clientHeight }};
          }}
          getContext() {{
            const gradient = {{ addColorStop() {{}} }};
            const noop = () => {{}};
            return {{
              save: noop,
              restore: noop,
              scale: noop,
              translate: noop,
              rotate: noop,
              clearRect: noop,
              fillRect: noop,
              beginPath: noop,
              arc: noop,
              ellipse: noop,
              closePath: noop,
              fill: noop,
              stroke: noop,
              moveTo: noop,
              lineTo: noop,
              createLinearGradient: () => gradient,
              createRadialGradient: () => gradient,
              lineCap: "",
              lineJoin: "",
              globalAlpha: 1,
              fillStyle: "",
              strokeStyle: "",
              lineWidth: 1,
            }};
          }}
        }}

        const elements = new Map();
        const getElement = (id) => {{
          if (!elements.has(id)) elements.set(id, new Element(id));
          return elements.get(id);
        }};

        ["screener", "shortlist", "backtest"].forEach((tab) => {{
          getElement(`tab-${{tab}}`).classList.add("hidden");
          getElement(`tab-btn-${{tab}}`).classList.add("tab-btn");
        }});
        getElement("backtest-run-btn");
        const strategyCheckbox = getElement("strategy-checkbox-alpha");
        strategyCheckbox.className = "backtest-strategy-checkbox";
        strategyCheckbox.value = "Alpha";
        strategyCheckbox.checked = true;

        global.window = global;
        global.window.addEventListener = () => {{}};
        global.document = {{
          body: new Element("body"),
          createElement: (tag) => new Element(tag),
          getElementById: getElement,
          querySelectorAll: (selector) => {{
            if (selector === ".tab-btn") {{
              return ["screener", "shortlist", "backtest"].map((tab) => getElement(`tab-btn-${{tab}}`));
            }}
            if (selector === ".backtest-strategy-checkbox") {{
              return [strategyCheckbox];
            }}
            if (selector === "#scan-source-toggle .scan-source-btn") {{
              return [];
            }}
            return [];
          }},
          addEventListener: (event, handler) => {{
            if (event === "DOMContentLoaded" && typeof handler === "function") {{
              handler();
            }}
          }},
        }};
        const storage = new Map();
        global.localStorage = {{
          getItem: (key) => storage.has(key) ? storage.get(key) : "",
          setItem: (key, value) => {{ storage.set(key, String(value)); }},
          removeItem: (key) => {{ storage.delete(key); }},
        }};
        global.fetch = async () => ({{
          ok: true,
          json: async () => ({{ items: [] }}),
        }});
        global.requestAnimationFrame = () => 1;
        global.cancelAnimationFrame = () => {{}};
        global.setTimeout = () => 1;
        global.setInterval = () => 1;
        global.clearInterval = () => {{}};
        global.alert = () => {{}};
        global.Plotly = {{ purge: () => {{}}, relayout: () => {{}}, downloadImage: () => {{}} }};

        const vm = require("vm");
        for (const scriptPath of {DASHBOARD_SCRIPT_PATHS}) {{
          vm.runInThisContext(fs.readFileSync(scriptPath, "utf8"), {{ filename: scriptPath }});
        }}

        (async () => {{
          if (window.dashboardReadyPromise) {{
            await window.dashboardReadyPromise;
          }}
          const runBtn = document.getElementById("backtest-run-btn");
          if (runBtn.disabled) {{
            throw new Error("Backtest run button should be ready when the startup universe is restored");
          }}
          if (!String(runBtn.title || "").includes("Evaluate selected strategies")) {{
            throw new Error("Backtest run button should explain that the restored universe is ready");
          }}
        }})().catch((err) => {{
          console.error(err);
          process.exit(1);
        }});
        """)

    result = subprocess.run(
        [node, "-e", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_dashboard_js_restores_screener_run_after_startup_universe_selection():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for dashboard JavaScript smoke tests")

    script = textwrap.dedent(f"""
        const fs = require("fs");

        class ClassList {{
          constructor() {{ this.values = new Set(); }}
          add(...names) {{ names.forEach((name) => this.values.add(name)); }}
          remove(...names) {{ names.forEach((name) => this.values.delete(name)); }}
          contains(name) {{ return this.values.has(name); }}
          toggle(name, force) {{
            const shouldAdd = force === undefined ? !this.values.has(name) : Boolean(force);
            if (shouldAdd) this.values.add(name);
            else this.values.delete(name);
            return shouldAdd;
          }}
        }}

        class Element {{
          constructor(id = "") {{
            this.id = id;
            this.classList = new ClassList();
            this.children = [];
            this.dataset = {{}};
            this.style = {{}};
            this.options = [];
            this.value = "";
            this.textContent = "";
            this.innerHTML = "";
            this.disabled = false;
            this.checked = false;
            this.title = "";
            this.className = "";
            this.clientWidth = 900;
            this.clientHeight = 520;
          }}
          addEventListener() {{}}
          setAttribute(name, value) {{ this[name] = value; }}
          appendChild(child) {{ this.children.push(child); return child; }}
          remove() {{}}
          focus() {{}}
          getBoundingClientRect() {{
            return {{ width: this.clientWidth, height: this.clientHeight, left: 0, top: 0, right: this.clientWidth, bottom: this.clientHeight }};
          }}
          getContext() {{
            const gradient = {{ addColorStop() {{}} }};
            const noop = () => {{}};
            return {{
              save: noop,
              restore: noop,
              scale: noop,
              translate: noop,
              rotate: noop,
              clearRect: noop,
              fillRect: noop,
              beginPath: noop,
              arc: noop,
              ellipse: noop,
              closePath: noop,
              fill: noop,
              stroke: noop,
              moveTo: noop,
              lineTo: noop,
              createLinearGradient: () => gradient,
              createRadialGradient: () => gradient,
              lineCap: "",
              lineJoin: "",
              globalAlpha: 1,
              fillStyle: "",
              strokeStyle: "",
              lineWidth: 1,
            }};
          }}
        }}

        const elements = new Map();
        const getElement = (id) => {{
          if (!elements.has(id)) elements.set(id, new Element(id));
          return elements.get(id);
        }};

        ["screener", "shortlist", "backtest"].forEach((tab) => {{
          getElement(`tab-${{tab}}`).classList.add("hidden");
          getElement(`tab-btn-${{tab}}`).classList.add("tab-btn");
        }});
        getElement("run-btn");

        global.window = global;
        global.window.addEventListener = () => {{}};
        global.document = {{
          body: new Element("body"),
          createElement: (tag) => new Element(tag),
          getElementById: getElement,
          querySelectorAll: (selector) => {{
            if (selector === ".tab-btn") {{
              return ["screener", "shortlist", "backtest"].map((tab) => getElement(`tab-btn-${{tab}}`));
            }}
            if (selector === ".backtest-strategy-checkbox") {{
              return [];
            }}
            if (selector === "#scan-source-toggle .scan-source-btn") {{
              return [];
            }}
            return [];
          }},
          addEventListener: (event, handler) => {{
            if (event === "DOMContentLoaded" && typeof handler === "function") {{
              handler();
            }}
          }},
        }};
        const storage = new Map();
        storage.set("etf-discovery:last-scan-scope", "xetra");
        global.localStorage = {{
          getItem: (key) => storage.has(key) ? storage.get(key) : "",
          setItem: (key, value) => {{ storage.set(key, String(value)); }},
          removeItem: (key) => {{ storage.delete(key); }},
        }};
        global.fetch = async () => ({{
          ok: true,
          json: async () => ({{ items: [] }}),
        }});
        global.requestAnimationFrame = () => 1;
        global.cancelAnimationFrame = () => {{}};
        global.setTimeout = () => 1;
        global.setInterval = () => 1;
        global.clearInterval = () => {{}};
        global.alert = () => {{}};
        global.Plotly = {{ purge: () => {{}}, relayout: () => {{}}, downloadImage: () => {{}} }};

        const vm = require("vm");
        for (const scriptPath of {DASHBOARD_SCRIPT_PATHS}) {{
          vm.runInThisContext(fs.readFileSync(scriptPath, "utf8"), {{ filename: scriptPath }});
        }}

        (async () => {{
          if (window.dashboardReadyPromise) {{
            await window.dashboardReadyPromise;
          }}
          const runBtn = document.getElementById("run-btn");
          if (runBtn.disabled) {{
            throw new Error("Screener run button should be ready when the startup universe is restored");
          }}
          if (!String(runBtn.title || "").includes("Run the control-based screener")) {{
            throw new Error("Screener run button should explain that the restored universe is ready");
          }}
        }})().catch((err) => {{
          console.error(err);
          process.exit(1);
        }});
        """)

    result = subprocess.run(
        [node, "-e", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_dashboard_js_backtest_row_click_loads_chart_for_row_strategy():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for dashboard JavaScript smoke tests")

    script = textwrap.dedent(f"""
        const fs = require("fs");

        class ClassList {{
          constructor() {{ this.values = new Set(); }}
          add(...names) {{ names.forEach((name) => this.values.add(name)); }}
          remove(...names) {{ names.forEach((name) => this.values.delete(name)); }}
          contains(name) {{ return this.values.has(name); }}
          toggle(name, force) {{
            const shouldAdd = force === undefined ? !this.values.has(name) : Boolean(force);
            if (shouldAdd) this.values.add(name);
            else this.values.delete(name);
            return shouldAdd;
          }}
        }}

        class Element {{
          constructor(id = "") {{
            this.id = id;
            this.classList = new ClassList();
            this.children = [];
            this.dataset = {{}};
            this.style = {{}};
            this.options = [];
            this.value = "";
            this.textContent = "";
            this.innerHTML = "";
            this.disabled = false;
            this.checked = false;
            this.title = "";
            this.className = "";
            this.clientWidth = 900;
            this.clientHeight = 520;
          }}
          addEventListener() {{}}
          setAttribute(name, value) {{ this[name] = value; }}
          appendChild(child) {{ this.children.push(child); return child; }}
          remove() {{}}
          focus() {{}}
          getBoundingClientRect() {{
            return {{ width: this.clientWidth, height: this.clientHeight, left: 0, top: 0, right: this.clientWidth, bottom: this.clientHeight }};
          }}
          getContext() {{
            const gradient = {{ addColorStop() {{}} }};
            const noop = () => {{}};
            return {{
              save: noop,
              restore: noop,
              scale: noop,
              translate: noop,
              rotate: noop,
              clearRect: noop,
              fillRect: noop,
              beginPath: noop,
              arc: noop,
              ellipse: noop,
              closePath: noop,
              fill: noop,
              stroke: noop,
              moveTo: noop,
              lineTo: noop,
              createLinearGradient: () => gradient,
              createRadialGradient: () => gradient,
              lineCap: "",
              lineJoin: "",
              globalAlpha: 1,
              fillStyle: "",
              strokeStyle: "",
              lineWidth: 1,
            }};
          }}
        }}

        const elements = new Map();
        const getElement = (id) => {{
          if (!elements.has(id)) elements.set(id, new Element(id));
          return elements.get(id);
        }};

        [
          "backtest-table-body",
          "backtest-chart",
          "plotly-chart",
          "ticker-select",
          "strategy-select",
          "active-ticker-title",
          "plotly-tools-actions",
          "tab-screener",
          "tab-shortlist",
          "tab-backtest",
          "tab-btn-screener",
          "tab-btn-shortlist",
          "tab-btn-backtest",
          "backtest-selected-count",
          "bt-strategy",
          "bt-count",
          "bt-best-quality",
          "bt-avg-return",
          "bt-avg-sharpe",
        ].forEach(getElement);
        getElement("tab-screener").classList.add("hidden");
        getElement("tab-btn-screener").classList.add("tab-btn");
        getElement("tab-btn-backtest").classList.add("tab-btn");

        const strategySelect = getElement("strategy-select");
        strategySelect.value = "supertrend_st_crossdown_ema50_slope_turnup";
        strategySelect.options = [
          {{ value: "" }},
          {{ value: "supertrend_st_crossdown_ema50_slope_turnup" }},
          {{ value: "anchored_vwap_reclaim" }},
        ];

        global.window = global;
        global.window.addEventListener = () => {{}};
        global.document = {{
          body: new Element("body"),
          createElement: (tag) => new Element(tag),
          getElementById: getElement,
          querySelectorAll: (selector) => {{
            if (selector === ".tab-btn") {{
              return ["screener", "shortlist", "backtest"].map((tab) => getElement(`tab-btn-${{tab}}`));
            }}
            if (selector === ".backtest-strategy-checkbox") {{
              return [];
            }}
            if (selector === "#scan-source-toggle .scan-source-btn") {{
              return [];
            }}
            if (selector === ".plotly-tool-btn[data-mode]") {{
              return [];
            }}
            return [];
          }},
          addEventListener: (event, handler) => {{
            if (event === "DOMContentLoaded" && typeof handler === "function") {{
              handler();
            }}
          }},
        }};
        global.localStorage = {{
          getItem: () => "",
          setItem: () => {{}},
          removeItem: () => {{}},
        }};
        const fetchCalls = [];
        global.fetch = async (url) => {{
          fetchCalls.push(String(url));
          if (String(url).includes("/api/chart/")) {{
            return {{
              ok: true,
              json: async () => ({{
                strategy_name: "anchored_vwap_reclaim",
                data: [{{ type: "scatter", x: ["2026-01-01"], y: [1] }}],
                layout: {{}},
              }}),
            }};
          }}
          return {{
            ok: true,
            json: async () => ({{ items: [] }}),
          }};
        }};
        global.requestAnimationFrame = () => 1;
        global.cancelAnimationFrame = () => {{}};
        global.setTimeout = (fn) => {{ if (typeof fn === "function") fn(); return 1; }};
        global.setInterval = () => 1;
        global.clearInterval = () => {{}};
        global.alert = () => {{}};
        global.Plotly = {{
          newPlot: async () => {{}},
          purge: () => {{}},
          relayout: () => {{}},
          downloadImage: () => {{}},
        }};

        const vm = require("vm");
        for (const scriptPath of {DASHBOARD_SCRIPT_PATHS}) {{
          vm.runInThisContext(fs.readFileSync(scriptPath, "utf8"), {{ filename: scriptPath }});
        }}

        (async () => {{
          if (window.dashboardReadyPromise) {{
            await window.dashboardReadyPromise;
          }}
          window.mergeBacktestScatterRows([{{
            ticker: "AAA.ST",
            strategy: "anchored_vwap_reclaim",
            quality_score: 10,
            return_pct: 12,
            win_rate_pct: 55,
            profit_factor: 1.4,
            sharpe: 1.1,
            max_dd_pct: 5,
            trades: 3,
            days_since_entry: 2,
          }}], {{ render: false }});
          const body = document.getElementById("backtest-table-body");
          if (!body.children.length) {{
            throw new Error("Expected a rendered backtest row");
          }}
          await body.children[0].onclick();
          const chartCall = fetchCalls.find((url) => url.includes("/api/chart/AAA.ST"));
          if (!chartCall) {{
            throw new Error("Expected chart fetch after clicking backtest row");
          }}
          if (!chartCall.includes("strategy=anchored_vwap_reclaim")) {{
            throw new Error(`Expected clicked row strategy in chart URL, got: ${{chartCall}}`);
          }}
        }})().catch((err) => {{
          console.error(err);
          process.exit(1);
        }});
        """)

    result = subprocess.run(
        [node, "-e", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_dashboard_js_backtest_table_keeps_zero_trade_rows_visible():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for dashboard JavaScript smoke tests")

    script = textwrap.dedent(f"""
        const fs = require("fs");

        class ClassList {{
          constructor() {{ this.values = new Set(); }}
          add(...names) {{ names.forEach((name) => this.values.add(name)); }}
          remove(...names) {{ names.forEach((name) => this.values.delete(name)); }}
          contains(name) {{ return this.values.has(name); }}
          toggle(name, force) {{
            const shouldAdd = force === undefined ? !this.values.has(name) : Boolean(force);
            if (shouldAdd) this.values.add(name);
            else this.values.delete(name);
            return shouldAdd;
          }}
        }}

        class Element {{
          constructor(id = "") {{
            this.id = id;
            this.classList = new ClassList();
            this.children = [];
            this.dataset = {{}};
            this.style = {{}};
            this.options = [];
            this.value = "";
            this.textContent = "";
            this.innerHTML = "";
            this.disabled = false;
            this.checked = false;
            this.title = "";
            this.className = "";
            this.clientWidth = 900;
            this.clientHeight = 520;
          }}
          addEventListener() {{}}
          setAttribute(name, value) {{ this[name] = value; }}
          appendChild(child) {{ this.children.push(child); return child; }}
          remove() {{}}
          focus() {{}}
          getBoundingClientRect() {{
            return {{ width: this.clientWidth, height: this.clientHeight, left: 0, top: 0, right: this.clientWidth, bottom: this.clientHeight }};
          }}
          getContext() {{
            const gradient = {{ addColorStop() {{}} }};
            const noop = () => {{}};
            return {{
              save: noop,
              restore: noop,
              scale: noop,
              translate: noop,
              rotate: noop,
              clearRect: noop,
              fillRect: noop,
              beginPath: noop,
              arc: noop,
              ellipse: noop,
              closePath: noop,
              fill: noop,
              stroke: noop,
              moveTo: noop,
              lineTo: noop,
              createLinearGradient: () => gradient,
              createRadialGradient: () => gradient,
              lineCap: "",
              lineJoin: "",
              globalAlpha: 1,
              fillStyle: "",
              strokeStyle: "",
              lineWidth: 1,
            }};
          }}
        }}

        const elements = new Map();
        const getElement = (id) => {{
          if (!elements.has(id)) elements.set(id, new Element(id));
          return elements.get(id);
        }};

        [
          "backtest-table-body",
          "backtest-chart",
          "backtest-selected-count",
          "bt-strategy",
          "bt-count",
          "bt-best-quality",
          "bt-avg-return",
          "bt-avg-sharpe",
          "tab-screener",
          "tab-shortlist",
          "tab-backtest",
          "tab-btn-screener",
          "tab-btn-shortlist",
          "tab-btn-backtest",
        ].forEach(getElement);
        getElement("tab-btn-screener").classList.add("tab-btn");
        getElement("tab-btn-backtest").classList.add("tab-btn");

        global.window = global;
        global.window.addEventListener = () => {{}};
        global.document = {{
          body: new Element("body"),
          createElement: (tag) => new Element(tag),
          getElementById: getElement,
          querySelectorAll: (selector) => {{
            if (selector === ".tab-btn") {{
              return ["screener", "shortlist", "backtest"].map((tab) => getElement(`tab-btn-${{tab}}`));
            }}
            if (selector === ".backtest-strategy-checkbox") {{
              return [];
            }}
            if (selector === "#scan-source-toggle .scan-source-btn") {{
              return [];
            }}
            return [];
          }},
          addEventListener: (event, handler) => {{
            if (event === "DOMContentLoaded" && typeof handler === "function") {{
              handler();
            }}
          }},
        }};
        global.localStorage = {{
          getItem: () => "",
          setItem: () => {{}},
          removeItem: () => {{}},
        }};
        global.fetch = async () => ({{
          ok: true,
          json: async () => ({{ items: [] }}),
        }});
        global.requestAnimationFrame = () => 1;
        global.cancelAnimationFrame = () => {{}};
        global.setTimeout = () => 1;
        global.setInterval = () => 1;
        global.clearInterval = () => {{}};
        global.alert = () => {{}};
        global.Plotly = {{ newPlot: async () => {{}}, purge: () => {{}}, relayout: () => {{}}, downloadImage: () => {{}} }};

        const vm = require("vm");
        for (const scriptPath of {DASHBOARD_SCRIPT_PATHS}) {{
          vm.runInThisContext(fs.readFileSync(scriptPath, "utf8"), {{ filename: scriptPath }});
        }}

        (async () => {{
          if (window.dashboardReadyPromise) {{
            await window.dashboardReadyPromise;
          }}
          window.mergeBacktestScatterRows([
            {{
              ticker: "AAA.ST",
              strategy: "alpha",
              quality_score: 10,
              return_pct: 12,
              win_rate_pct: 55,
              profit_factor: 1.4,
              sharpe: 1.1,
              max_dd_pct: 5,
              trades: 3,
              days_since_entry: 2,
            }},
            {{
              ticker: "BBB.ST",
              strategy: "beta",
              quality_score: 0,
              return_pct: 0,
              win_rate_pct: 0,
              profit_factor: 0,
              sharpe: 0,
              max_dd_pct: 0,
              trades: 0,
              days_since_entry: 7,
            }},
          ], {{ render: false }});
          const body = document.getElementById("backtest-table-body");
          if (body.children.length !== 2) {{
            throw new Error(`Expected 2 table rows, got ${{body.children.length}}`);
          }}
          if (!String(body.children[1].innerHTML || "").includes("No trades")) {{
            throw new Error("Expected zero-trade row to display a 'No trades' badge");
          }}
        }})().catch((err) => {{
          console.error(err);
          process.exit(1);
        }});
        """)

    result = subprocess.run(
        [node, "-e", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_dashboard_js_backtest_table_headers_sort_rows():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for dashboard JavaScript smoke tests")

    script = textwrap.dedent(f"""
        const fs = require("fs");

        class ClassList {{
          constructor() {{ this.values = new Set(); }}
          add(...names) {{ names.forEach((name) => this.values.add(name)); }}
          remove(...names) {{ names.forEach((name) => this.values.delete(name)); }}
          contains(name) {{ return this.values.has(name); }}
          toggle(name, force) {{
            const shouldAdd = force === undefined ? !this.values.has(name) : Boolean(force);
            if (shouldAdd) this.values.add(name);
            else this.values.delete(name);
            return shouldAdd;
          }}
        }}

        class Element {{
          constructor(id = "") {{
            this.id = id;
            this.classList = new ClassList();
            this.children = [];
            this.dataset = {{}};
            this.style = {{}};
            this.options = [];
            this.value = "";
            this.textContent = "";
            this.disabled = false;
            this.checked = false;
            this.title = "";
            this.className = "";
            this.clientWidth = 900;
            this.clientHeight = 520;
            this._innerHTML = "";
          }}
          addEventListener() {{}}
          setAttribute(name, value) {{ this[name] = value; }}
          appendChild(child) {{ this.children.push(child); return child; }}
          remove() {{}}
          focus() {{}}
          get innerHTML() {{ return this._innerHTML; }}
          set innerHTML(value) {{ this._innerHTML = value; this.children = []; }}
          getBoundingClientRect() {{
            return {{ width: this.clientWidth, height: this.clientHeight, left: 0, top: 0, right: this.clientWidth, bottom: this.clientHeight }};
          }}
          getContext() {{
            const gradient = {{ addColorStop() {{}} }};
            const noop = () => {{}};
            return {{
              save: noop,
              restore: noop,
              scale: noop,
              translate: noop,
              rotate: noop,
              clearRect: noop,
              fillRect: noop,
              beginPath: noop,
              arc: noop,
              ellipse: noop,
              closePath: noop,
              fill: noop,
              stroke: noop,
              moveTo: noop,
              lineTo: noop,
              createLinearGradient: () => gradient,
              createRadialGradient: () => gradient,
              lineCap: "",
              lineJoin: "",
              globalAlpha: 1,
              fillStyle: "",
              strokeStyle: "",
              lineWidth: 1,
            }};
          }}
        }}

        const elements = new Map();
        const getElement = (id) => {{
          if (!elements.has(id)) elements.set(id, new Element(id));
          return elements.get(id);
        }};

        [
          "backtest-table-body",
          "backtest-chart",
          "backtest-selected-count",
          "bt-strategy",
          "bt-count",
          "bt-best-quality",
          "bt-avg-return",
          "bt-avg-sharpe",
          "backtest-sort-ticker",
          "backtest-sort-strategy",
          "backtest-sort-quality_score",
          "backtest-sort-return_pct",
          "backtest-sort-win_rate_pct",
          "backtest-sort-sharpe",
          "backtest-sort-profit_factor",
          "backtest-sort-max_dd_pct",
          "backtest-sort-trades",
          "backtest-sort-days_since_entry",
          "tab-screener",
          "tab-shortlist",
          "tab-backtest",
        ].forEach(getElement);

        global.window = global;
        global.window.addEventListener = () => {{}};
        global.document = {{
          addEventListener: () => {{}},
          getElementById: (id) => getElement(id),
          querySelectorAll: (selector) => selector === ".tab-btn" ? [] : [],
          createElement: () => new Element(),
        }};
        global.localStorage = {{
          getItem: () => null,
          setItem: () => {{}},
          removeItem: () => {{}},
        }};
        global.fetch = async () => ({{
          ok: true,
          json: async () => ({{ history: {{}}, count: 0, rows: [] }}),
        }});
        global.requestAnimationFrame = () => 1;
        global.cancelAnimationFrame = () => {{}};
        global.setTimeout = (fn) => {{ fn(); return 1; }};
        global.clearTimeout = () => {{}};
        global.Plotly = {{
          newPlot: async () => {{}},
          purge: () => {{}},
          relayout: () => {{}},
          downloadImage: () => {{}},
        }};

        const vm = require("vm");
        for (const scriptPath of {DASHBOARD_SCRIPT_PATHS}) {{
          vm.runInThisContext(fs.readFileSync(scriptPath, "utf8"), {{ filename: scriptPath }});
        }}

        window.mergeBacktestScatterRows([
          {{
            ticker: "ZZZ.ST",
            strategy: "strat_b",
            quality_score: 4,
            return_pct: 5,
            win_rate_pct: 52,
            profit_factor: 1.1,
            sharpe: 0.7,
            max_dd_pct: 7,
            trades: 2,
            days_since_entry: 4,
          }},
          {{
            ticker: "AAA.ST",
            strategy: "strat_a",
            quality_score: 11,
            return_pct: 1,
            win_rate_pct: 48,
            profit_factor: 0.9,
            sharpe: 0.2,
            max_dd_pct: 3,
            trades: 1,
            days_since_entry: 1,
          }},
        ], {{ render: false }});

        const body = document.getElementById("backtest-table-body");
        if (!body.children.length) {{
          throw new Error("Expected sorted backtest rows");
        }}
        if (!body.children[0].innerHTML.includes("AAA.ST")) {{
          throw new Error(`Expected default quality sort to put AAA.ST first, got: ${{body.children[0].innerHTML}}`);
        }}

        window.setBacktestTableSort("ticker");
        if (!body.children[0].innerHTML.includes("AAA.ST")) {{
          throw new Error(`Expected ascending ticker sort to keep AAA.ST first, got: ${{body.children[0].innerHTML}}`);
        }}

        window.setBacktestTableSort("ticker");
        if (!body.children[0].innerHTML.includes("ZZZ.ST")) {{
          throw new Error(`Expected descending ticker sort to put ZZZ.ST first, got: ${{body.children[0].innerHTML}}`);
        }}

        const tickerHeader = document.getElementById("backtest-sort-ticker");
        if (!String(tickerHeader.textContent || "").includes("v")) {{
          throw new Error(`Expected ticker header to show descending indicator, got: ${{tickerHeader.textContent}}`);
        }}
        process.exit(0);
        """)

    result = subprocess.run(
        [node, "-e", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def obsolete_dashboard_js_restores_backtest_race_after_reload():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for dashboard JavaScript smoke tests")

    script = textwrap.dedent(f"""
        const fs = require("fs");

        class ClassList {{
          constructor() {{ this.values = new Set(); }}
          add(...names) {{ names.forEach((name) => this.values.add(name)); }}
          remove(...names) {{ names.forEach((name) => this.values.delete(name)); }}
          contains(name) {{ return this.values.has(name); }}
          toggle(name, force) {{
            const shouldAdd = force === undefined ? !this.values.has(name) : Boolean(force);
            if (shouldAdd) this.values.add(name);
            else this.values.delete(name);
            return shouldAdd;
          }}
        }}

        class Element {{
          constructor(id = "") {{
            this.id = id;
            this.classList = new ClassList();
            this.children = [];
            this.dataset = {{}};
            this.style = {{}};
            this.options = [];
            this.value = "";
            this.textContent = "";
            this.innerHTML = "";
            this.disabled = false;
            this.clientWidth = 900;
            this.clientHeight = 520;
          }}
          addEventListener() {{}}
          setAttribute(name, value) {{ this[name] = value; }}
          appendChild(child) {{ this.children.push(child); return child; }}
          remove() {{}}
          getBoundingClientRect() {{
            return {{ width: this.clientWidth, height: this.clientHeight, left: 0, top: 0, right: this.clientWidth, bottom: this.clientHeight }};
          }}
          getContext() {{
            const gradient = {{ addColorStop() {{}} }};
            const noop = () => {{}};
            return {{
              save: noop,
              restore: noop,
              scale: noop,
              translate: noop,
              rotate: noop,
              clearRect: noop,
              fillRect: noop,
              beginPath: noop,
              arc: noop,
              ellipse: noop,
              closePath: noop,
              fill: noop,
              stroke: noop,
              moveTo: noop,
              lineTo: noop,
              createLinearGradient: () => gradient,
              createRadialGradient: () => gradient,
              lineCap: "",
              lineJoin: "",
              globalAlpha: 1,
              fillStyle: "",
              strokeStyle: "",
              lineWidth: 1,
            }};
          }}
        }}

        const elements = new Map();
        const getElement = (id) => {{
          if (!elements.has(id)) elements.set(id, new Element(id));
          return elements.get(id);
        }};

        ["screener", "shortlist", "backtest"].forEach((tab) => {{
          getElement(`tab-${{tab}}`).classList.add("hidden");
          getElement(`tab-btn-${{tab}}`).classList.add("tab-btn");
        }});
        getElement("backtest-race-panel").classList.add("hidden");

        global.window = global;
        global.window.addEventListener = () => {{}};
        global.document = {{
          body: new Element("body"),
          createElement: (tag) => new Element(tag),
          getElementById: getElement,
          querySelectorAll: (selector) => selector === ".tab-btn"
            ? ["screener", "shortlist", "backtest"].map((tab) => getElement(`tab-btn-${{tab}}`))
            : [],
          addEventListener: (event, handler) => {{
            if (event === "DOMContentLoaded" && typeof handler === "function") {{
              handler();
            }}
          }},
        }};
        const storage = new Map();
        storage.set(
          "etf-discovery:last-backtest-race",
          JSON.stringify({{
            signature: "saved::race",
            strategies: ["Alpha", "Beta"],
            lanes: [
              {{ strategy: "Alpha", index: 1, status: "done", progress_pct: 100, detail: "Done", speed_score: 4.2, avg_quality_score: 4.2, speed_factor: 1.2 }},
              {{ strategy: "Beta", index: 2, status: "done", progress_pct: 100, detail: "Done", speed_score: 1.1, avg_quality_score: 1.1, speed_factor: 0.7 }}
            ],
            targetProgress: 100,
            displayProgress: 100,
            status: "done",
            activeStrategy: "Beta",
            detail: "Finished 2 lanes",
            motionTick: 12
          }})
        );
        global.localStorage = {{
          getItem: (key) => storage.has(key) ? storage.get(key) : "",
          setItem: (key, value) => {{ storage.set(key, String(value)); }},
          removeItem: (key) => {{ storage.delete(key); }},
        }};
        global.fetch = async () => ({{
          ok: true,
          json: async () => ({{}}),
        }});
        global.requestAnimationFrame = () => 1;
        global.cancelAnimationFrame = () => {{}};
        global.setTimeout = () => 1;
        global.setInterval = () => 1;
        global.clearInterval = () => {{}};
        global.alert = () => {{}};
        global.Plotly = {{ purge: () => {{}}, relayout: () => {{}}, downloadImage: () => {{}} }};

        const vm = require("vm");
        for (const scriptPath of {DASHBOARD_SCRIPT_PATHS}) {{
          vm.runInThisContext(fs.readFileSync(scriptPath, "utf8"), {{ filename: scriptPath }});
        }}

        (async () => {{
          if (window.dashboardReadyPromise) {{
            await window.dashboardReadyPromise;
          }}
          const panel = document.getElementById("backtest-race-panel");
          const track = document.getElementById("backtest-race-track");
          const status = document.getElementById("backtest-race-status");
          if (panel.classList.contains("hidden")) {{
            throw new Error("Restored race panel should be visible after reload");
          }}
          if (!track.innerHTML.includes("Alpha") || !track.innerHTML.includes("Beta")) {{
            throw new Error("Restored race lanes were not rendered from cache");
          }}
          if (!String(status.textContent || "").includes("Finished 2 lanes")) {{
            throw new Error("Restored race detail text was not preserved");
          }}
        }})().catch((err) => {{
          console.error(err);
          process.exit(1);
        }});
        """)

    result = subprocess.run(
        [node, "-e", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_dashboard_js_run_screen_does_not_auto_refresh_market_data():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for dashboard JavaScript smoke tests")

    script = textwrap.dedent(f"""
        const fs = require("fs");

        class ClassList {{
          constructor() {{ this.values = new Set(); }}
          add(...names) {{ names.forEach((name) => this.values.add(name)); }}
          remove(...names) {{ names.forEach((name) => this.values.delete(name)); }}
          contains(name) {{ return this.values.has(name); }}
          toggle(name, force) {{
            const shouldAdd = force === undefined ? !this.values.has(name) : Boolean(force);
            if (shouldAdd) this.values.add(name);
            else this.values.delete(name);
            return shouldAdd;
          }}
        }}

        class Element {{
          constructor(id = "") {{
            this.id = id;
            this.classList = new ClassList();
            this.children = [];
            this.dataset = {{}};
            this.style = {{}};
            this.options = [];
            this.value = "";
            this.textContent = "";
            this.innerHTML = "";
            this.disabled = false;
            this.hidden = false;
            this.clientWidth = 900;
            this.clientHeight = 520;
          }}
          addEventListener() {{}}
          setAttribute(name, value) {{ this[name] = value; }}
          appendChild(child) {{ this.children.push(child); return child; }}
          remove() {{}}
          getBoundingClientRect() {{
            return {{ width: this.clientWidth, height: this.clientHeight, left: 0, top: 0, right: this.clientWidth, bottom: this.clientHeight }};
          }}
          getContext() {{
            const gradient = {{ addColorStop() {{}} }};
            const noop = () => {{}};
            return {{
              save: noop,
              restore: noop,
              scale: noop,
              translate: noop,
              rotate: noop,
              clearRect: noop,
              fillRect: noop,
              beginPath: noop,
              arc: noop,
              ellipse: noop,
              closePath: noop,
              fill: noop,
              stroke: noop,
              moveTo: noop,
              lineTo: noop,
              createLinearGradient: () => gradient,
              createRadialGradient: () => gradient,
              lineCap: "",
              lineJoin: "",
              globalAlpha: 1,
              fillStyle: "",
              strokeStyle: "",
              lineWidth: 1,
            }};
          }}
        }}

        const elements = new Map();
        const getElement = (id) => {{
          if (!elements.has(id)) elements.set(id, new Element(id));
          return elements.get(id);
        }};

        [
          "ticker-list",
          "loading-spinner",
          "scan-btn",
          "run-btn",
          "strategy-select",
          "error-section",
          "error-list",
          "match-count",
          "shortlist-market-status",
          "shortlist-status",
          "shortlist-refresh-btn",
          "shortlist-as-of",
          "shortlist-buy-count",
          "shortlist-watch-count",
          "shortlist-skip-count",
          "shortlist-empty",
          "shortlist-content",
          "tab-screener",
          "tab-shortlist",
          "tab-backtest",
          "tab-btn-screener",
          "tab-btn-shortlist",
          "tab-btn-backtest",
        ].forEach(getElement);

        global.window = global;
        global.window.addEventListener = () => {{}};
        global.document = {{
          body: new Element("body"),
          createElement: (tag) => new Element(tag),
          getElementById: getElement,
          querySelectorAll: (selector) => selector === ".tab-btn"
            ? ["screener", "shortlist", "backtest"].map((tab) => getElement(`tab-btn-${{tab}}`))
            : [],
          addEventListener: (event, handler) => {{
            if (event === "DOMContentLoaded" && typeof handler === "function") {{
              handler();
            }}
          }},
        }};
        global.localStorage = {{
          getItem: () => "",
          setItem: () => {{}},
          removeItem: () => {{}},
        }};
        const calls = [];
        let marketStatusCalls = 0;
        global.fetch = async (url) => {{
          calls.push(String(url));
          if (String(url).includes("/api/market-status")) {{
            marketStatusCalls += 1;
            return {{
              ok: true,
              json: async () => ({{
                today: "2026-04-29",
                latest_market_date: "2026-04-15",
                days_stale: 14,
                is_stale: true,
                tracked_tickers: 2,
                fresh_tickers: 0,
                missing_tickers: 0,
                stale_tickers: 2,
              }}),
            }};
          }}
          if (String(url).includes("/api/screen")) {{
            return {{
              ok: true,
              json: async () => ({{
                matches: [],
                errors: [],
                total_errors: 0,
                total_candidates: 0,
              }}),
            }};
          }}
          if (String(url).includes("/api/shortlist")) {{
            return {{
              ok: true,
              json: async () => ({{
                as_of_date: "2026-04-29",
                rows: [],
                labels: {{ Buy: 0, Watch: 0, Skip: 0 }},
              }}),
            }};
          }}
          return {{
            ok: true,
            json: async () => ({{}}),
          }};
        }};
        global.requestAnimationFrame = () => 1;
        global.cancelAnimationFrame = () => {{}};
        global.setTimeout = () => 1;
        global.setInterval = () => 1;
        global.clearInterval = () => {{}};
        global.alert = () => {{}};
        global.showToast = () => {{}};
        global.Plotly = {{ purge: () => {{}}, relayout: () => {{}}, downloadImage: () => {{}} }};

        const vm = require("vm");
        for (const scriptPath of {DASHBOARD_SCRIPT_PATHS}) {{
          vm.runInThisContext(fs.readFileSync(scriptPath, "utf8"), {{ filename: scriptPath }});
        }}

        (async () => {{
          if (window.dashboardReadyPromise) {{
            await window.dashboardReadyPromise;
          }}
          calls.length = 0;
          await window.setScanSource("sweden");
          calls.length = 0;
          await window.runScreen();

          if (!calls.some((call) => call.includes("/api/screen"))) {{
            throw new Error("Expected the screener to call /api/screen");
          }}
          if (calls.some((call) => call.includes("/api/market-data/refresh"))) {{
            throw new Error("Screener should not auto-refresh market data");
          }}
        }})().catch((err) => {{
          console.error(err);
          process.exit(1);
        }});
        """)

    result = subprocess.run(
        [node, "-e", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_dashboard_js_run_screen_includes_disqualifier_params():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for dashboard JavaScript smoke tests")

    script = textwrap.dedent(f"""
        const fs = require("fs");

        class ClassList {{
          constructor() {{ this.values = new Set(); }}
          add(...names) {{ names.forEach((name) => this.values.add(name)); }}
          remove(...names) {{ names.forEach((name) => this.values.delete(name)); }}
          contains(name) {{ return this.values.has(name); }}
          toggle(name, force) {{
            const shouldAdd = force === undefined ? !this.values.has(name) : Boolean(force);
            if (shouldAdd) this.values.add(name);
            else this.values.delete(name);
            return shouldAdd;
          }}
        }}

        class Element {{
          constructor(id = "") {{
            this.id = id;
            this.classList = new ClassList();
            this.children = [];
            this.dataset = {{}};
            this.style = {{}};
            this.options = [];
            this.value = "";
            this.checked = false;
            this.textContent = "";
            this.innerHTML = "";
            this.disabled = false;
            this.hidden = false;
            this.clientWidth = 900;
            this.clientHeight = 520;
          }}
          addEventListener() {{}}
          setAttribute(name, value) {{ this[name] = value; }}
          appendChild(child) {{ this.children.push(child); return child; }}
          remove() {{}}
          focus() {{}}
          getBoundingClientRect() {{
            return {{ width: this.clientWidth, height: this.clientHeight, left: 0, top: 0, right: this.clientWidth, bottom: this.clientHeight }};
          }}
          getContext() {{
            const gradient = {{ addColorStop() {{}} }};
            const noop = () => {{}};
            return {{
              save: noop,
              restore: noop,
              scale: noop,
              translate: noop,
              rotate: noop,
              clearRect: noop,
              fillRect: noop,
              beginPath: noop,
              arc: noop,
              ellipse: noop,
              closePath: noop,
              fill: noop,
              stroke: noop,
              moveTo: noop,
              lineTo: noop,
              createLinearGradient: () => gradient,
              createRadialGradient: () => gradient,
              lineCap: "",
              lineJoin: "",
              globalAlpha: 1,
              fillStyle: "",
              strokeStyle: "",
              lineWidth: 1,
            }};
          }}
        }}

        const elements = new Map();
        const getElement = (id) => {{
          if (!elements.has(id)) elements.set(id, new Element(id));
          return elements.get(id);
        }};

        [
          "ticker-list",
          "loading-spinner",
          "scan-btn",
          "run-btn",
          "strategy-select",
          "error-section",
          "error-list",
          "match-count",
          "shortlist-market-status",
          "shortlist-status",
          "shortlist-refresh-btn",
          "shortlist-as-of",
          "shortlist-buy-count",
          "shortlist-watch-count",
          "shortlist-skip-count",
          "shortlist-empty",
          "shortlist-content",
          "tab-screener",
          "tab-shortlist",
          "tab-backtest",
          "tab-btn-screener",
          "tab-btn-shortlist",
          "tab-btn-backtest",
          "disqualify-overbought",
          "disqualify-weak-liquidity",
          "disqualify-unprofitable",
          "screen-rsi-event-enabled",
          "screen-macd-event-enabled",
          "screen-stoch-event-enabled",
        ].forEach(getElement);

        global.window = global;
        global.window.addEventListener = () => {{}};
        global.document = {{
          body: new Element("body"),
          createElement: (tag) => new Element(tag),
          getElementById: getElement,
          querySelectorAll: (selector) => selector === ".tab-btn"
            ? ["screener", "shortlist", "backtest"].map((tab) => getElement(`tab-btn-${{tab}}`))
            : [],
          addEventListener: (event, handler) => {{
            if (event === "DOMContentLoaded" && typeof handler === "function") {{
              handler();
            }}
          }},
        }};
        const storage = new Map();
        global.localStorage = {{
          getItem: (key) => storage.has(key) ? storage.get(key) : "",
          setItem: (key, value) => {{ storage.set(key, String(value)); }},
          removeItem: (key) => {{ storage.delete(key); }},
        }};
        const calls = [];
        global.fetch = async (url) => {{
          calls.push(String(url));
          if (String(url).includes("/api/market-status")) {{
            return {{
              ok: true,
              json: async () => ({{
                today: "2026-04-29",
                latest_market_date: "2026-04-15",
                days_stale: 14,
                is_stale: true,
                tracked_tickers: 2,
                fresh_tickers: 0,
                missing_tickers: 0,
                stale_tickers: 2,
              }}),
            }};
          }}
          if (String(url).includes("/api/screen")) {{
            return {{
              ok: true,
              json: async () => ({{
                matches: [],
                errors: [],
                total_errors: 0,
                total_candidates: 0,
              }}),
            }};
          }}
          if (String(url).includes("/api/shortlist")) {{
            return {{
              ok: true,
              json: async () => ({{
                as_of_date: "2026-04-29",
                rows: [],
                labels: {{ Buy: 0, Watch: 0, Skip: 0 }},
              }}),
            }};
          }}
          return {{
            ok: true,
            json: async () => ({{}}),
          }};
        }};
        global.requestAnimationFrame = () => 1;
        global.cancelAnimationFrame = () => {{}};
        global.setTimeout = () => 1;
        global.setInterval = () => 1;
        global.clearInterval = () => {{}};
        global.alert = () => {{}};
        global.showToast = () => {{}};
        global.Plotly = {{ purge: () => {{}}, relayout: () => {{}}, downloadImage: () => {{}} }};

        const vm = require("vm");
        for (const scriptPath of {DASHBOARD_SCRIPT_PATHS}) {{
          vm.runInThisContext(fs.readFileSync(scriptPath, "utf8"), {{ filename: scriptPath }});
        }}

        (async () => {{
          if (window.dashboardReadyPromise) {{
            await window.dashboardReadyPromise;
          }}
          await window.setScanSource("sweden");
          window.setScreenDisqualifier("exclude_overbought", true);
          window.setScreenDisqualifier("exclude_unprofitable", true);
          getElement("strategy-select").value = "legacy_strategy_should_be_ignored";
          getElement("screen-rsi-event-enabled").checked = true;
          getElement("screen-macd-event-enabled").checked = false;
          getElement("screen-stoch-event-enabled").checked = false;
          calls.length = 0;
          await window.runScreen();

          const screenCall = calls.find((call) => call.includes("/api/screen"));
          if (!screenCall) {{
            throw new Error("Expected the screener to call /api/screen");
          }}
          if (!screenCall.includes("exclude_overbought=true")) {{
            throw new Error(`Missing overbought disqualifier in ${{screenCall}}`);
          }}
          if (!screenCall.includes("exclude_unprofitable=true")) {{
            throw new Error(`Missing unprofitable disqualifier in ${{screenCall}}`);
          }}
          if (!screenCall.includes("rsi_event_enabled=true")) {{
            throw new Error(`Missing RSI event flag in ${{screenCall}}`);
          }}
          if (!screenCall.includes("macd_event_enabled=false")) {{
            throw new Error(`Missing MACD event flag in ${{screenCall}}`);
          }}
          if (!screenCall.includes("stoch_event_enabled=false")) {{
            throw new Error(`Missing StochRSI event flag in ${{screenCall}}`);
          }}
          if (screenCall.includes("strategy=legacy_strategy_should_be_ignored")) {{
            throw new Error(`Legacy strategy selector should not override screener controls: ${{screenCall}}`);
          }}
          if (screenCall.includes("exclude_weak_liquidity=true")) {{
            throw new Error(`Unexpected weak-liquidity disqualifier in ${{screenCall}}`);
          }}
          if (!getElement("disqualify-overbought").checked) {{
            throw new Error("Overbought checkbox should stay synced");
          }}
          if (!getElement("disqualify-unprofitable").checked) {{
            throw new Error("Unprofitable checkbox should stay synced");
          }}
          const persisted = storage.get("etf-discovery:last-screen-disqualifiers") || "";
          if (!persisted.includes("exclude_overbought")) {{
            throw new Error("Disqualifiers should be persisted to localStorage");
          }}
        }})().catch((err) => {{
          console.error(err);
          process.exit(1);
        }});
        """)

    result = subprocess.run(
        [node, "-e", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_dashboard_js_run_screen_auto_exports_to_google_drive():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for dashboard JavaScript smoke tests")

    script = textwrap.dedent(f"""
        const fs = require("fs");

        class ClassList {{
          constructor() {{ this.values = new Set(); }}
          add(...names) {{ names.forEach((name) => this.values.add(name)); }}
          remove(...names) {{ names.forEach((name) => this.values.delete(name)); }}
          contains(name) {{ return this.values.has(name); }}
          toggle(name, force) {{
            const shouldAdd = force === undefined ? !this.values.has(name) : Boolean(force);
            if (shouldAdd) this.values.add(name);
            else this.values.delete(name);
            return shouldAdd;
          }}
        }}

        class Element {{
          constructor(id = "") {{
            this.id = id;
            this.classList = new ClassList();
            this.children = [];
            this.dataset = {{}};
            this.style = {{}};
            this.options = [];
            this.value = "";
            this.checked = false;
            this.textContent = "";
            this.innerHTML = "";
            this.disabled = false;
            this.hidden = false;
            this.clientWidth = 900;
            this.clientHeight = 520;
          }}
          addEventListener() {{}}
          setAttribute(name, value) {{ this[name] = value; }}
          appendChild(child) {{ this.children.push(child); return child; }}
          remove() {{}}
          focus() {{}}
          getContext() {{
            const gradient = {{ addColorStop() {{}} }};
            const noop = () => {{}};
            return {{
              save: noop,
              restore: noop,
              scale: noop,
              translate: noop,
              rotate: noop,
              clearRect: noop,
              fillRect: noop,
              beginPath: noop,
              arc: noop,
              ellipse: noop,
              closePath: noop,
              fill: noop,
              stroke: noop,
              moveTo: noop,
              lineTo: noop,
              createLinearGradient: () => gradient,
              createRadialGradient: () => gradient,
              lineCap: "",
              lineJoin: "",
              globalAlpha: 1,
              fillStyle: "",
              strokeStyle: "",
              lineWidth: 1,
            }};
          }}
        }}

        const elements = new Map();
        const getElement = (id) => {{
          if (!elements.has(id)) elements.set(id, new Element(id));
          return elements.get(id);
        }};

        [
          "ticker-list",
          "loading-spinner",
          "scan-btn",
          "run-btn",
          "strategy-select",
          "error-section",
          "error-list",
          "match-count",
          "shortlist-market-status",
          "shortlist-status",
          "shortlist-refresh-btn",
          "shortlist-as-of",
          "shortlist-buy-count",
          "shortlist-watch-count",
          "shortlist-skip-count",
          "shortlist-empty",
          "shortlist-content",
          "tab-screener",
          "tab-shortlist",
          "tab-backtest",
          "tab-btn-screener",
          "tab-btn-shortlist",
          "tab-btn-backtest",
          "auto-export-google-drive",
        ].forEach(getElement);

        global.window = global;
        global.window.addEventListener = () => {{}};
        global.document = {{
          body: new Element("body"),
          createElement: (tag) => new Element(tag),
          getElementById: getElement,
          querySelectorAll: (selector) => selector === ".tab-btn"
            ? ["screener", "shortlist", "backtest"].map((tab) => getElement(`tab-btn-${{tab}}`))
            : [],
          addEventListener: (event, handler) => {{
            if (event === "DOMContentLoaded" && typeof handler === "function") {{
              handler();
            }}
          }},
        }};
        const storage = new Map();
        global.localStorage = {{
          getItem: (key) => storage.has(key) ? storage.get(key) : "",
          setItem: (key, value) => {{ storage.set(key, String(value)); }},
          removeItem: (key) => {{ storage.delete(key); }},
        }};
        const calls = [];
        global.fetch = async (url, options = {{}}) => {{
          calls.push({{ url: String(url), body: String(options.body || "") }});
          if (String(url).includes("/api/market-status")) {{
            return {{
              ok: true,
              json: async () => ({{
                today: "2026-04-29",
                latest_market_date: "2026-04-15",
                days_stale: 14,
                is_stale: true,
                tracked_tickers: 2,
                fresh_tickers: 0,
                missing_tickers: 0,
                stale_tickers: 2,
              }}),
            }};
          }}
          if (String(url).includes("/api/screen/export/google")) {{
            return {{
              ok: true,
              json: async () => ({{
                status: "success",
                title: "screen-sweden-demo-base-260617T1435",
                spreadsheet_url: "https://docs.google.com/spreadsheets/d/demo",
              }}),
            }};
          }}
          if (String(url).includes("/api/screen")) {{
            return {{
              ok: true,
              json: async () => ({{
                matches: [
                  {{
                    ticker: "AAA.ST",
                    status: "Entry Signal",
                    close: 12.3,
                    volume: 123456,
                    return_pct: 4.5,
                    change_pct: 1.2,
                    ema_50_slope: 0.33,
                    days_since_entry: 0,
                    score: 0.88,
                  }},
                ],
                errors: [],
                total_errors: 0,
                total_candidates: 1,
              }}),
            }};
          }}
          if (String(url).includes("/api/shortlist")) {{
            return {{
              ok: true,
              json: async () => ({{
                as_of_date: "2026-04-29",
                rows: [],
                labels: {{ Buy: 0, Watch: 0, Skip: 0 }},
              }}),
            }};
          }}
          return {{
            ok: true,
            json: async () => ({{}}),
          }};
        }};
        global.requestAnimationFrame = () => 1;
        global.cancelAnimationFrame = () => {{}};
        global.setTimeout = () => 1;
        global.setInterval = () => 1;
        global.clearInterval = () => {{}};
        global.alert = () => {{}};
        global.showToast = () => {{}};
        global.Plotly = {{ purge: () => {{}}, relayout: () => {{}}, downloadImage: () => {{}} }};

        const vm = require("vm");
        for (const scriptPath of {DASHBOARD_SCRIPT_PATHS}) {{
          vm.runInThisContext(fs.readFileSync(scriptPath, "utf8"), {{ filename: scriptPath }});
        }}

        (async () => {{
          if (window.dashboardReadyPromise) {{
            await window.dashboardReadyPromise;
          }}
          await window.setScanSource("sweden");
          window.setScreenAutoExportEnabled(true);
          calls.length = 0;
          await window.runScreen();

          const exportCall = calls.find((call) => call.url.includes("/api/screen/export/google"));
          if (!exportCall) {{
            throw new Error("Expected auto-export to call /api/screen/export/google");
          }}
          const payload = JSON.parse(exportCall.body || "{{}}");
          if (payload.scan_scope !== "sweden") {{
            throw new Error(`Expected sweden scan scope in export payload, got ${{payload.scan_scope}}`);
          }}
          if (!Array.isArray(payload.matches) || payload.matches.length !== 1) {{
            throw new Error("Expected export payload to include screen matches");
          }}
          if (!getElement("auto-export-google-drive").checked) {{
            throw new Error("Auto-export checkbox should stay synced");
          }}
        }})().catch((err) => {{
          console.error(err);
          process.exit(1);
        }});
        """)

    result = subprocess.run(
        [node, "-e", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_dashboard_js_modify_strategy_bumps_existing_version():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for dashboard JavaScript smoke tests")

    script = textwrap.dedent(f"""
        const fs = require("fs");

        class ClassList {{
          constructor() {{ this.values = new Set(); }}
          add(...names) {{ names.forEach((name) => this.values.add(name)); }}
          remove(...names) {{ names.forEach((name) => this.values.delete(name)); }}
          contains(name) {{ return this.values.has(name); }}
          toggle(name, force) {{
            const shouldAdd = force === undefined ? !this.values.has(name) : Boolean(force);
            if (shouldAdd) this.values.add(name);
            else this.values.delete(name);
            return shouldAdd;
          }}
        }}

        class Element {{
          constructor(id = "") {{
            this.id = id;
            this.classList = new ClassList();
            this.children = [];
            this.dataset = {{}};
            this.style = {{}};
            this.options = [];
            this.value = "";
            this.textContent = "";
            this.innerHTML = "";
            this.disabled = false;
            this.clientWidth = 900;
            this.clientHeight = 520;
          }}
          addEventListener() {{}}
          setAttribute(name, value) {{ this[name] = value; }}
          appendChild(child) {{ this.children.push(child); return child; }}
          remove() {{}}
          focus() {{}}
          getContext() {{
            const noop = () => {{}};
            return new Proxy({{}}, {{ get: () => noop, set: () => true }});
          }}
        }}

        const elements = new Map();
        const getElement = (id) => {{
          if (!elements.has(id)) elements.set(id, new Element(id));
          return elements.get(id);
        }};

        [
          "strategy-select",
          "strategy-editor",
          "strategy-filename",
          "modify-modal",
          "modify-modal-editor",
          "modify-modal-name",
          "modify-modal-source",
          "shortlist-market-status",
          "tab-screener",
          "tab-shortlist",
          "tab-backtest",
          "tab-btn-screener",
          "tab-btn-shortlist",
          "tab-btn-backtest",
        ].forEach(getElement);

        getElement("strategy-select").value = "my_strategy_v2";
        getElement("strategy-editor").value = "FILTER: close > ema_20";
        getElement("strategy-filename").value = "my_strategy_v2";
        getElement("modify-modal").style.display = "none";

        global.window = global;
        global.window.addEventListener = () => {{}};
        global.document = {{
          body: new Element("body"),
          createElement: (tag) => new Element(tag),
          getElementById: getElement,
          querySelectorAll: (selector) => selector === ".tab-btn"
            ? ["screener", "shortlist", "backtest"].map((tab) => getElement(`tab-btn-${{tab}}`))
            : [],
          addEventListener: () => {{}},
        }};
        global.localStorage = {{
          getItem: () => "",
          setItem: () => {{}},
          removeItem: () => {{}},
        }};
        global.fetch = async (url) => {{
          if (String(url).includes("/api/strategy/")) {{
            return {{
              ok: true,
              json: async () => ({{ name: "my_strategy_v2", content: "TRIGGER: close > ema_20" }}),
            }};
          }}
          if (String(url).includes("/api/market-status")) {{
            return {{
              ok: true,
              json: async () => ({{
                today: "2026-04-29",
                latest_market_date: "2026-04-29",
                days_stale: 0,
                is_stale: false,
                tracked_tickers: 1,
                fresh_tickers: 1,
                missing_tickers: 0,
                stale_tickers: 0,
              }}),
            }};
          }}
          if (String(url).includes("/api/custom-ticker-list")) {{
            return {{
              ok: true,
              json: async () => ({{ count: 0, tickers: [] }}),
            }};
          }}
          return {{
            ok: true,
            json: async () => ({{}}),
          }};
        }};
        global.requestAnimationFrame = () => 1;
        global.cancelAnimationFrame = () => {{}};
        global.setTimeout = () => 1;
        global.setInterval = () => 1;
        global.clearInterval = () => {{}};
        global.alert = () => {{}};
        global.showToast = () => {{}};
        global.Plotly = {{ purge: () => {{}}, relayout: () => {{}}, downloadImage: () => {{}} }};

        const vm = require("vm");
        for (const scriptPath of {DASHBOARD_SCRIPT_PATHS}) {{
          vm.runInThisContext(fs.readFileSync(scriptPath, "utf8"), {{ filename: scriptPath }});
        }}

        (async () => {{
          if (window.dashboardReadyPromise) {{
            await window.dashboardReadyPromise;
          }}
          await Promise.resolve();
          await window.modifyStrategy();
          const name = document.getElementById("modify-modal-name").value;
          if (name !== "my_strategy_v3") {{
            throw new Error(`Expected version bump to my_strategy_v3, got ${{name}}`);
          }}
        }})().catch((err) => {{
          console.error(err);
          process.exit(1);
        }});
        """)

    result = subprocess.run(
        [node, "-e", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_dashboard_js_adds_dslx_volume_averages_to_encoded_volume_trace():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for dashboard JavaScript smoke tests")

    script = textwrap.dedent(f"""
        const assert = require("node:assert/strict");
        const fs = require("node:fs");
        const vm = require("node:vm");
        vm.runInThisContext(fs.readFileSync({json.dumps(str(JAVASCRIPT_DIR / 'dashboard/charts.js'))}, "utf8"));

        const buffer = Buffer.alloc(12);
        [3, 5, 9].forEach((value, index) => buffer.writeInt32LE(value, index * 4));
        const volume = {{
          type: "bar", name: "Volume", x: [1, 2, 3], xaxis: "x3", yaxis: "y3",
          y: {{ dtype: "i4", bdata: buffer.toString("base64") }},
        }};
        const figure = {{ data: [volume] }};
        addDslxVolumeOverlays(figure, 'volume_ema(2) + ema("volume", 2) + sma("volume", 2) + sma("close", 2)');
        assert.deepEqual(figure.data.map((trace) => trace.name), ["Volume", "Volume EMA 2", "Volume SMA 2"]);
        for (const trace of figure.data.slice(1)) {{
          assert.equal(trace.xaxis, "x3");
          assert.equal(trace.yaxis, "y3");
        }}
        assert.equal(figure.data[1].y[0], null);
        assert.ok(Math.abs(figure.data[1].y[1] - 13 / 3) < 1e-10);
        assert.deepEqual(figure.data[2].y, [null, 4, 7]);
        """)
    result = subprocess.run([node, "-e", script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr or result.stdout


def test_dashboard_js_applies_chart_range_to_all_date_axes():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for dashboard JavaScript smoke tests")

    script = textwrap.dedent(f"""
        const fs = require("fs");

        class ClassList {{
          constructor() {{ this.values = new Set(); }}
          add(...names) {{ names.forEach((name) => this.values.add(name)); }}
          remove(...names) {{ names.forEach((name) => this.values.delete(name)); }}
          contains(name) {{ return this.values.has(name); }}
          toggle(name, force) {{
            const shouldAdd = force === undefined ? !this.values.has(name) : Boolean(force);
            if (shouldAdd) this.values.add(name);
            else this.values.delete(name);
            return shouldAdd;
          }}
        }}

        class Element {{
          constructor(id = "") {{
            this.id = id;
            this.classList = new ClassList();
            this.children = [];
            this.dataset = {{}};
            this.style = {{}};
            this.options = [];
            this.value = "";
            this.textContent = "";
            this.innerHTML = "";
            this.disabled = false;
            this.clientWidth = 900;
            this.clientHeight = 520;
          }}
          addEventListener() {{}}
          setAttribute(name, value) {{ this[name] = value; }}
          appendChild(child) {{ this.children.push(child); return child; }}
          remove() {{}}
          getContext() {{
            const noop = () => {{}};
            return new Proxy({{}}, {{ get: () => noop, set: () => true }});
          }}
        }}

        const elements = new Map();
        const getElement = (id) => {{
          if (!elements.has(id)) elements.set(id, new Element(id));
          return elements.get(id);
        }};

        ["screener", "shortlist", "backtest"].forEach((tab) => {{
          getElement(`tab-${{tab}}`).classList.add("hidden");
          getElement(`tab-btn-${{tab}}`).classList.add("tab-btn");
        }});
        getElement("chart-range-label");
        getElement("range-btn-1m");
        getElement("range-btn-3m");
        getElement("range-btn-1w");
        getElement("range-btn-1d");

        const storage = new Map();

        global.window = global;
        global.window.addEventListener = () => {{}};
        global.document = {{
          body: new Element("body"),
          createElement: (tag) => new Element(tag),
          getElementById: getElement,
          querySelectorAll: (selector) => selector === ".tab-btn"
            ? ["screener", "shortlist", "backtest"].map((tab) => getElement(`tab-btn-${{tab}}`))
            : [],
          addEventListener: () => {{}},
        }};
        global.localStorage = {{
          getItem: (key) => storage.has(key) ? storage.get(key) : "",
          setItem: (key, value) => {{ storage.set(key, String(value)); }},
          removeItem: (key) => {{ storage.delete(key); }},
        }};
        global.fetch = async () => ({{
          ok: true,
          json: async () => ({{ count: 0, items: [], world: {{ layout: "grid", rows: 1, columns: 1, cell_width: 1, cell_height: 1 }}, nodes: [], count: 0 }}),
        }});
        global.requestAnimationFrame = () => 1;
        global.cancelAnimationFrame = () => {{}};
        global.setTimeout = () => 1;
        global.setInterval = () => 1;
        global.clearInterval = () => {{}};
        global.alert = () => {{}};
        const relayouts = [];
        global.Plotly = {{ purge: () => {{}}, relayout: (chart, update) => relayouts.push(update), downloadImage: () => {{}} }};

        const vm = require("vm");
        for (const scriptPath of {DASHBOARD_SCRIPT_PATHS}) {{
          vm.runInThisContext(fs.readFileSync(scriptPath, "utf8"), {{ filename: scriptPath }});
        }}

        (async () => {{
          if (window.dashboardReadyPromise) {{
            await window.dashboardReadyPromise;
          }}
          await Promise.resolve();

          if (document.getElementById("chart-range-label").textContent !== "90D chart") {{
            throw new Error("Dashboard did not use the fixed chart range");
          }}

          const chart = getElement("plotly-chart");
          chart.data = [{{ type: "candlestick", x: ["2026-12-24", "2026-12-28T00:00:00.000000000"] }}];
          chart.layout = {{ xaxis: {{}}, xaxis2: {{}}, yaxis: {{}} }};
          for (const [days, label] of [[90, "3M"], [30, "1M"], [7, "1W"], [1, "1D"]]) {{
            window.setRange(days);
            const update = relayouts.at(-1);
            const [start, end] = update["xaxis.range"];
            if (end !== "2026-12-28T12:00:00.000Z" || Date.parse(end) - Date.parse(start) !== days * 86400000) {{
              throw new Error("Unexpected date window for " + label);
            }}
            if (JSON.stringify(update["xaxis2.range"]) !== JSON.stringify([start, end])) {{
              throw new Error("The subplot did not receive the same date window");
            }}
            if (getElement("chart-range-label").textContent !== label + " chart"
                || getElement("range-btn-" + label.toLowerCase())["aria-pressed"] !== "true") {{
              throw new Error("Selected range was not reflected in the controls");
            }}
          }}
          if (getElement("range-btn-1w")["aria-pressed"] !== "false") {{
            throw new Error("Previously selected range was not cleared");
          }}
        }})().catch((err) => {{
          console.error(err);
          process.exit(1);
        }});
        """)

    result = subprocess.run(
        [node, "-e", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_dashboard_js_auto_refreshes_stale_market_data():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for dashboard JavaScript smoke tests")

    script = textwrap.dedent(f"""
        const fs = require("fs");

        class ClassList {{
          constructor() {{ this.values = new Set(); }}
          add(...names) {{ names.forEach((name) => this.values.add(name)); }}
          remove(...names) {{ names.forEach((name) => this.values.delete(name)); }}
          contains(name) {{ return this.values.has(name); }}
          toggle(name, force) {{
            const shouldAdd = force === undefined ? !this.values.has(name) : Boolean(force);
            if (shouldAdd) this.values.add(name);
            else this.values.delete(name);
            return shouldAdd;
          }}
        }}

        class Element {{
          constructor(id = "") {{
            this.id = id;
            this.classList = new ClassList();
            this.children = [];
            this.dataset = {{}};
            this.style = {{}};
            this.options = [];
            this.value = "";
            this.textContent = "";
            this.innerHTML = "";
            this.disabled = false;
            this.clientWidth = 900;
            this.clientHeight = 520;
          }}
          addEventListener() {{}}
          setAttribute(name, value) {{ this[name] = value; }}
          appendChild(child) {{ this.children.push(child); return child; }}
          remove() {{}}
          getContext() {{
            const noop = () => {{}};
            return new Proxy({{}}, {{ get: () => noop, set: () => true }});
          }}
        }}

        const elements = new Map();
        const getElement = (id) => {{
          if (!elements.has(id)) elements.set(id, new Element(id));
          return elements.get(id);
        }};

        [
          "shortlist-market-status",
          "shortlist-refresh-btn",
          "shortlist-status",
          "shortlist-as-of",
          "shortlist-buy-count",
          "shortlist-watch-count",
          "shortlist-skip-count",
          "shortlist-empty",
          "shortlist-content",
          "ticker-select",
          "strategy-select",
          "tab-screener",
          "tab-shortlist",
          "tab-backtest",
          "tab-btn-screener",
          "tab-btn-shortlist",
          "tab-btn-backtest",
        ].forEach(getElement);

        global.window = global;
        global.window.addEventListener = () => {{}};
        global.document = {{
          body: new Element("body"),
          createElement: (tag) => new Element(tag),
          getElementById: getElement,
          querySelectorAll: (selector) => selector === ".tab-btn"
            ? ["screener", "shortlist", "backtest"].map((tab) => getElement(`tab-btn-${{tab}}`))
            : [],
          addEventListener: () => {{}},
        }};
        global.localStorage = {{
          getItem: () => "",
          setItem: () => {{}},
          removeItem: () => {{}},
        }};
        const calls = [];
        let marketStatusCalls = 0;
        global.fetch = async (url) => {{
          calls.push(String(url));
          if (String(url).includes("/api/market-status")) {{
            marketStatusCalls += 1;
            return {{
              ok: true,
              json: async () => marketStatusCalls === 1
                ? {{
                    today: "2026-04-29",
                    latest_market_date: "2026-04-29",
                    days_stale: 0,
                    is_stale: false,
                    tracked_tickers: 2,
                    fresh_tickers: 2,
                    missing_tickers: 0,
                    stale_tickers: 0,
                  }}
                : marketStatusCalls === 2
                ? {{
                    today: "2026-04-29",
                    latest_market_date: "2026-04-15",
                    days_stale: 14,
                    is_stale: true,
                    tracked_tickers: 2,
                    fresh_tickers: 0,
                    missing_tickers: 0,
                    stale_tickers: 2,
                  }}
                : {{
                    today: "2026-04-29",
                    latest_market_date: "2026-04-29",
                    days_stale: 0,
                    is_stale: false,
                    tracked_tickers: 2,
                    fresh_tickers: 2,
                    missing_tickers: 0,
                    stale_tickers: 0,
                  }},
            }};
          }}
          if (String(url).includes("/api/market-data/refresh")) {{
            return {{
              ok: true,
              json: async () => ({{
                refreshed: 2,
                failed: 0,
                latest_market_date: "2026-04-29",
                shortlist_rebuilt: true,
              }}),
            }};
          }}
          if (String(url).includes("/api/shortlist")) {{
            return {{
              ok: true,
              json: async () => ({{
                as_of_date: "2026-04-29",
                rows: [],
                labels: {{ Buy: 0, Watch: 0, Skip: 0 }},
              }}),
            }};
          }}
          if (String(url).includes("/api/ticker-universe")) {{
            return {{
              ok: true,
              json: async () => ({{
                count: 0,
                items: [],
              }}),
            }};
          }}
          if (String(url).includes("/api/custom-ticker-list")) {{
            return {{
              ok: true,
              json: async () => ({{
                count: 0,
                tickers: [],
              }}),
            }};
          }}
          return {{
            ok: true,
            json: async () => ({{}}),
          }};
        }};
        global.requestAnimationFrame = () => 1;
        global.cancelAnimationFrame = () => {{}};
        global.setTimeout = () => 1;
        global.setInterval = () => 1;
        global.clearInterval = () => {{}};
        global.alert = () => {{}};
        global.showToast = () => {{}};
        global.Plotly = {{ purge: () => {{}}, relayout: () => {{}}, downloadImage: () => {{}} }};

        const vm = require("vm");
        for (const scriptPath of {DASHBOARD_SCRIPT_PATHS}) {{
          vm.runInThisContext(fs.readFileSync(scriptPath, "utf8"), {{ filename: scriptPath }});
        }}

        (async () => {{
          if (window.dashboardReadyPromise) {{
            await window.dashboardReadyPromise;
          }}
          await Promise.resolve();
          await Promise.resolve();
          await Promise.resolve();
          await window.ensureFreshMarketData();
          if (!calls.some((call) => call.includes("/api/market-data/refresh"))) {{
            throw new Error("Expected stale market data to trigger an automatic refresh");
          }}
          if (document.getElementById("shortlist-market-status").textContent.indexOf("fresh through 2026-04-29") === -1) {{
            throw new Error("Expected market status to update after refresh");
          }}
        }})().catch((err) => {{
          console.error(err);
          process.exit(1);
        }});
        """)

    result = subprocess.run(
        [node, "-e", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_market_refresh_snapshot_updates_both_progress_bars():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required")
    script = """
const fs = require('fs');
const vm = require('vm');
let navScanProgressJob = 'market-refresh';
const updates = [];
vm.runInThisContext(fs.readFileSync(process.argv[1], 'utf8'));
setNavScanProgress = state => updates.push(state);
applyJobProgressSnapshot({job:'market-refresh', phase:'refreshing', active:true,
  pct:42.5, detail:'5/10 tickers processed'});
if (updates[0].globalPct !== 42.5 || updates[1].contextPct !== 50)
  throw new Error(JSON.stringify(updates));
if (updates[1].contextText !== '5/10 tickers processed') throw new Error('Missing count');
"""
    result = subprocess.run(
        [node, "-e", script, str(JAVASCRIPT_DIR / "dashboard/progress.js")],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_history_selector_enables_fresh_universe_and_sends_selected_period():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required")
    script = """
const fs = require('fs');
const vm = require('vm');
const nodes = {};
const document = {getElementById: id => nodes[id] ||= {
  value: id === 'refresh-history-years' ? '10' : '',
  classList: {contains: () => true}
}};
let tickerScanScope = 'nasdaq';
let playbookLoaded = false, playbookSourceSignature = '';
const normalizeScanScope = x => x;
const getActiveSourceLabel = x => x;
const setNavScanProgress = () => {};
const startJobProgressPolling = () => {};
const stopJobProgressPolling = () => {};
const showToast = () => {};
const requests = [];
const fetch = async url => {
  requests.push(url);
  return {ok: true, json: async () => ({is_stale: false, refreshed: 1})};
};
vm.runInThisContext(fs.readFileSync(process.argv[1], 'utf8'));
(async () => {
  await loadMarketStatus();
  if (nodes['shortlist-refresh-btn'].disabled) throw new Error('Fresh history disabled');
  await refreshMarketData({historyYears: 10});
  if (!requests.some(url => url.includes('history_years=10'))) throw new Error('Missing period');
  if (nodes['refresh-history-years'].disabled) throw new Error('Selector still disabled');
})().catch(err => {console.error(err); process.exit(1)});
"""
    result = subprocess.run(
        [node, "-e", script, str(JAVASCRIPT_DIR / "dashboard/market-data.js")],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
