/* orchcompare — Lane G UI. Vanilla JS, no build step. */
(function () {
  "use strict";

  var TOOL_COLORS = [
    "#58a6ff", "#f0883e", "#3fb950", "#bc8cff", "#f778ba", "#56d4dd", "#d29922"
  ];
  function colorFor(i) { return TOOL_COLORS[i % TOOL_COLORS.length]; }
  function rgba(hex, a) {
    var n = parseInt(hex.slice(1), 16);
    return "rgba(" + ((n >> 16) & 255) + "," + ((n >> 8) & 255) + "," + (n & 255) + "," + a + ")";
  }

  var RADAR_AXES = ["subagents_spawned", "max_depth", "parallel_peak", "tool_calls", "retries"];

  var state = {
    data: null,
    sortKey: "orch_score",
    sortDir: "desc",
    selectedTool: null,
    charts: { radar: null, scatter: null }
  };

  /* ---------- formatting helpers (null-safe) ---------- */
  function isNil(v) { return v === null || v === undefined; }
  function dash() { return '<span class="na">—</span>'; }
  function num(v, d) {
    if (isNil(v) || isNaN(v)) return dash();
    return Number(v).toFixed(d === undefined ? 2 : d);
  }
  function pct(v) { // v is 0-1
    if (isNil(v) || isNaN(v)) return dash();
    return (Number(v) * 100).toFixed(1) + "%";
  }
  function money(v) {
    if (isNil(v) || isNaN(v)) return dash();
    return "$" + Number(v).toFixed(3);
  }
  function esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function failChips(fb) {
    if (!fb || Object.keys(fb).length === 0) return '<span class="fail-none">none</span>';
    return '<span class="fail-chips">' + Object.keys(fb).map(function (k) {
      return '<span class="fail-chip">' + esc(k) + ":" + fb[k] + "</span>";
    }).join("") + "</span>";
  }

  /* ---------- data load (real -> sample fallback) ---------- */
  function load() {
    tryFetch("leaderboard.json")
      .then(function (d) { boot(d, "leaderboard.json"); })
      .catch(function () {
        tryFetch("sample_leaderboard.json")
          .then(function (d) {
            boot(d, "sample_leaderboard.json");
            banner("Live leaderboard.json not found — showing sample_leaderboard.json (development mode).", false);
          })
          .catch(function (e) {
            banner("Failed to load leaderboard data: " + e.message, true);
          });
      });
  }
  function tryFetch(url) {
    return fetch(url, { cache: "no-store" }).then(function (r) {
      if (!r.ok) throw new Error(url + " HTTP " + r.status);
      return r.json();
    });
  }

  function banner(msg, isError) {
    var el = document.getElementById("banner");
    el.textContent = msg;
    el.className = "banner" + (isError ? " error" : "");
  }

  function boot(data, source) {
    state.data = data;
    var tools = data.tools || [];
    state.selectedTool = tools.length ? tools[0].tool : null;

    document.getElementById("meta-run").textContent = "run: " + (data.run_id || "—");
    document.getElementById("meta-generated").textContent = "generated: " + (data.generated_at || "—");
    document.getElementById("meta-schema").textContent = "schema: " + (data.schema_version || "—");
    document.getElementById("meta-source").textContent = "source: " + source;

    renderTable();
    renderRadar();
    renderScatter();
    buildToolSelect();
    renderDrill();
  }

  /* ---------- leaderboard table ---------- */
  var COLUMNS = [
    { key: "rank", label: "#", align: "left", render: function (t, i) {
        var r = isNil(t.rank) ? (i + 1) : t.rank;
        return '<span class="rank-badge rank-' + r + '">' + r + "</span>";
      }, sortVal: function (t, i) { return isNil(t.rank) ? (i + 1) : t.rank; } },
    { key: "tool", label: "Tool", align: "left", render: function (t) {
        var par = t.on_pareto_frontier ? ' <span class="pareto-dot" title="On Pareto frontier">●</span>' : "";
        return esc(t.tool) + par;
      }, sortVal: function (t) { return t.tool; } },
    { key: "model_reported", label: "Model", align: "left",
      render: function (t) { return isNil(t.model_reported) ? dash() : esc(t.model_reported); },
      sortVal: function (t) { return t.model_reported || ""; } },
    { key: "orch_score", label: "OrchScore", render: function (t) { return num(t.orch_score, 1); }, sortVal: function (t) { return t.orch_score; } },
    { key: "success_rate", label: "Success", render: function (t) { return pct(t.success_rate); }, sortVal: function (t) { return t.success_rate; } },
    { key: "judge_mean", label: "Judge", render: function (t) { return num(t.judge_mean, 2); }, sortVal: function (t) { return t.judge_mean; } },
    { key: "cost_usd_mean", label: "Cost (mean)", render: function (t) { return money(t.cost_usd_mean); }, sortVal: function (t) { return t.cost_usd_mean; } },
    { key: "success_per_dollar", label: "Success/$", render: function (t) { return num(t.success_per_dollar, 2); }, sortVal: function (t) { return t.success_per_dollar; } },
    { key: "wall_clock_s_mean", label: "Wall (s)", render: function (t) { return num(t.wall_clock_s_mean, 1); }, sortVal: function (t) { return t.wall_clock_s_mean; } },
    { key: "failure_breakdown", label: "Failures", align: "left", render: function (t) { return failChips(t.failure_breakdown); }, sortVal: function (t) {
        var fb = t.failure_breakdown || {}; var s = 0; Object.keys(fb).forEach(function (k) { s += fb[k]; }); return s;
      } }
  ];

  function sortedTools() {
    var tools = (state.data.tools || []).slice();
    var col = COLUMNS.filter(function (c) { return c.key === state.sortKey; })[0];
    if (!col) return tools;
    var dir = state.sortDir === "asc" ? 1 : -1;
    // keep original index for rank fallback stability
    tools.forEach(function (t, i) { t.__i = i; });
    tools.sort(function (a, b) {
      var va = col.sortVal(a, a.__i), vb = col.sortVal(b, b.__i);
      if (isNil(va) && isNil(vb)) return 0;
      if (isNil(va)) return 1;   // nulls sink
      if (isNil(vb)) return -1;
      if (typeof va === "string") return va.localeCompare(vb) * dir;
      return (va - vb) * dir;
    });
    return tools;
  }

  function renderTable() {
    var thead = document.querySelector("#leaderboard-table thead");
    var tbody = document.querySelector("#leaderboard-table tbody");

    thead.innerHTML = "<tr>" + COLUMNS.map(function (c) {
      var sorted = c.key === state.sortKey;
      var arrow = sorted ? ' <span class="arrow">' + (state.sortDir === "asc" ? "▲" : "▼") + "</span>" : "";
      return '<th class="' + (c.align === "left" ? "left" : "") + (sorted ? " sorted" : "") +
        '" data-key="' + c.key + '">' + esc(c.label) + arrow + "</th>";
    }).join("") + "</tr>";

    Array.prototype.forEach.call(thead.querySelectorAll("th"), function (th) {
      th.addEventListener("click", function () {
        var k = th.getAttribute("data-key");
        if (state.sortKey === k) {
          state.sortDir = state.sortDir === "asc" ? "desc" : "asc";
        } else {
          state.sortKey = k;
          // numeric columns default to desc, text to asc
          state.sortDir = (k === "tool" || k === "model_reported") ? "asc" : "desc";
        }
        renderTable();
      });
    });

    var tools = sortedTools();
    tbody.innerHTML = tools.map(function (t, i) {
      var sel = t.tool === state.selectedTool ? " selected" : "";
      return '<tr class="' + sel + '" data-tool="' + esc(t.tool) + '">' + COLUMNS.map(function (c) {
        return '<td class="' + (c.align === "left" ? "left" : "") + '">' + c.render(t, t.__i) + "</td>";
      }).join("") + "</tr>";
    }).join("");

    Array.prototype.forEach.call(tbody.querySelectorAll("tr"), function (tr) {
      tr.addEventListener("click", function () {
        state.selectedTool = tr.getAttribute("data-tool");
        document.getElementById("tool-select").value = state.selectedTool;
        renderTable();
        renderDrill();
        document.getElementById("drilldown-panel").scrollIntoView({ behavior: "smooth", block: "nearest" });
      });
    });
  }

  /* ---------- radar (normalized per axis) ---------- */
  function renderRadar() {
    var tools = state.data.tools || [];
    // axis maxima across tools (nulls -> 0)
    var maxes = {};
    RADAR_AXES.forEach(function (ax) {
      var m = 0;
      tools.forEach(function (t) {
        var v = t.orchestration ? t.orchestration[ax] : null;
        if (!isNil(v) && v > m) m = v;
      });
      maxes[ax] = m || 1; // avoid divide-by-zero
    });

    var datasets = tools.map(function (t, i) {
      var c = colorFor(i);
      return {
        label: t.tool,
        data: RADAR_AXES.map(function (ax) {
          var v = t.orchestration ? t.orchestration[ax] : null;
          if (isNil(v)) v = 0;
          return v / maxes[ax];
        }),
        borderColor: c,
        backgroundColor: rgba(c, 0.15),
        pointBackgroundColor: c,
        borderWidth: 2
      };
    });

    if (state.charts.radar) state.charts.radar.destroy();
    state.charts.radar = new Chart(document.getElementById("radar-chart"), {
      type: "radar",
      data: { labels: RADAR_AXES.map(function (a) { return a.replace(/_/g, " "); }), datasets: datasets },
      options: {
        responsive: true, maintainAspectRatio: false,
        scales: {
          r: {
            min: 0, max: 1,
            ticks: { color: "#8b949e", backdropColor: "transparent", stepSize: 0.25 },
            grid: { color: "#2d3742" }, angleLines: { color: "#2d3742" },
            pointLabels: { color: "#e6edf3", font: { size: 12 } }
          }
        },
        plugins: {
          legend: { labels: { color: "#e6edf3" } },
          tooltip: {
            callbacks: {
              label: function (ctx) {
                var ax = RADAR_AXES[ctx.dataIndex];
                var t = tools[ctx.datasetIndex];
                var raw = t.orchestration ? t.orchestration[ax] : null;
                return ctx.dataset.label + " — " + ax + ": " + (isNil(raw) ? "N/A (0)" : raw) +
                  " (norm " + ctx.parsed.r.toFixed(2) + ")";
              }
            }
          }
        }
      }
    });
  }

  /* ---------- scatter: cost vs success, pareto highlighted ---------- */
  function renderScatter() {
    var tools = state.data.tools || [];
    var points = tools.map(function (t, i) {
      return {
        x: isNil(t.cost_usd_mean) ? null : t.cost_usd_mean,
        y: isNil(t.success_rate) ? null : t.success_rate * 100,
        tool: t.tool,
        pareto: !!t.on_pareto_frontier,
        color: colorFor(i)
      };
    }).filter(function (p) { return p.x !== null && p.y !== null; });

    var dataset = {
      label: "tools",
      data: points,
      pointBackgroundColor: points.map(function (p) { return p.pareto ? p.color : rgba(p.color, 0.55); }),
      pointBorderColor: points.map(function (p) { return p.pareto ? "#ffffff" : p.color; }),
      pointBorderWidth: points.map(function (p) { return p.pareto ? 3 : 1; }),
      pointRadius: points.map(function (p) { return p.pareto ? 11 : 6; }),
      pointHoverRadius: points.map(function (p) { return p.pareto ? 13 : 8; })
    };

    // draw tool-name labels next to each point
    var labelPlugin = {
      id: "pointLabels",
      afterDatasetsDraw: function (chart) {
        var ctx = chart.ctx;
        var meta = chart.getDatasetMeta(0);
        ctx.save();
        ctx.font = "12px sans-serif";
        ctx.fillStyle = "#e6edf3";
        meta.data.forEach(function (pt, idx) {
          var p = points[idx];
          ctx.fillText(p.tool + (p.pareto ? " ★" : ""), pt.x + 12, pt.y + 4);
        });
        ctx.restore();
      }
    };

    if (state.charts.scatter) state.charts.scatter.destroy();
    state.charts.scatter = new Chart(document.getElementById("scatter-chart"), {
      type: "scatter",
      data: { datasets: [dataset] },
      options: {
        responsive: true, maintainAspectRatio: false,
        scales: {
          x: {
            title: { display: true, text: "mean cost (USD)", color: "#8b949e" },
            ticks: { color: "#8b949e" }, grid: { color: "#2d3742" }
          },
          y: {
            title: { display: true, text: "success rate (%)", color: "#8b949e" },
            min: 0, max: 100,
            ticks: { color: "#8b949e" }, grid: { color: "#2d3742" }
          }
        },
        plugins: {
          legend: { display: false },
          tooltip: {
            callbacks: {
              label: function (ctx) {
                var p = points[ctx.dataIndex];
                return p.tool + " — cost $" + p.x.toFixed(3) + ", success " + p.y.toFixed(1) +
                  "%" + (p.pareto ? " (Pareto frontier)" : "");
              }
            }
          }
        }
      },
      plugins: [labelPlugin]
    });
  }

  /* ---------- drill-down ---------- */
  function buildToolSelect() {
    var sel = document.getElementById("tool-select");
    var tools = state.data.tools || [];
    sel.innerHTML = tools.map(function (t) {
      return '<option value="' + esc(t.tool) + '">' + esc(t.tool) + "</option>";
    }).join("");
    if (state.selectedTool) sel.value = state.selectedTool;
    sel.onchange = function () {
      state.selectedTool = sel.value;
      renderTable();
      renderDrill();
    };
  }

  var DRILL_COLS = [
    { label: "Task", left: true },
    { label: "Success", left: false },
    { label: "Judge", left: false },
    { label: "Cost (mean)", left: false },
    { label: "Wall (s)", left: false },
    { label: "Failures", left: true },
    { label: "Sample rationale", left: true }
  ];

  function taskTitle(id) {
    var tasks = state.data.tasks || [];
    var t = tasks.filter(function (x) { return x.task_id === id; })[0];
    return t && t.title ? t.title : id;
  }

  function renderDrill() {
    var thead = document.querySelector("#drill-table thead");
    var tbody = document.querySelector("#drill-table tbody");
    thead.innerHTML = "<tr>" + DRILL_COLS.map(function (c) {
      return '<th class="' + (c.left ? "left" : "") + '">' + esc(c.label) + "</th>";
    }).join("") + "</tr>";

    var rows = (state.data.matrix || []).filter(function (m) { return m.tool === state.selectedTool; });
    if (!rows.length) {
      tbody.innerHTML = '<tr><td class="left muted" colspan="' + DRILL_COLS.length + '">No matrix rows for this tool.</td></tr>';
      return;
    }
    tbody.innerHTML = rows.map(function (m) {
      return "<tr>" +
        '<td class="left"><strong>' + esc(taskTitle(m.task_id)) + "</strong><br><span class=\"muted\">" + esc(m.task_id) + "</span></td>" +
        "<td>" + pct(m.success_rate) + "</td>" +
        "<td>" + num(m.judge_mean, 2) + "</td>" +
        "<td>" + money(m.cost_usd_mean) + "</td>" +
        "<td>" + num(m.wall_clock_s_mean, 1) + "</td>" +
        '<td class="left">' + failChips(m.failure_breakdown) + "</td>" +
        '<td class="rationale">' + (m.sample_rationale ? esc(m.sample_rationale) : dash()) + "</td>" +
        "</tr>";
    }).join("");
  }

  document.addEventListener("DOMContentLoaded", load);
})();
