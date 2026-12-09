"use strict";

(function () {
  const CRITERION_LABELS = {
    monthly_cost_rub: "Стоимость",
    vcpu: "vCPU",
    ram_gb: "RAM",
    nvme_gb: "NVMe",
    annual_downtime_min: "SLA",
    latency_ms: "Задержка",
    network_gbps: "Сеть",
    security_score: "ИБ",
  };

  const LE_CRITERIA = new Set(["monthly_cost_rub", "annual_downtime_min", "latency_ms"]);

  function baseLayout(extra) {
    return Object.assign(
      {
        margin: { l: 48, r: 18, t: 24, b: 52 },
        paper_bgcolor: "#ffffff",
        plot_bgcolor: "#fafafa",
        font: {
          family: '-apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", Roboto, sans-serif',
          size: 11.5,
          color: "#111827",
        },
        autosize: true,
      },
      extra || {}
    );
  }

  function renderEmptyPlot(containerId, message) {
    const el = document.getElementById(containerId);
    if (!el || typeof window.Plotly === "undefined") return;
    window.Plotly.react(
      el,
      [],
      baseLayout({
        xaxis: { visible: false },
        yaxis: { visible: false },
        annotations: [
          {
            text: message,
            xref: "paper",
            yref: "paper",
            x: 0.5,
            y: 0.5,
            showarrow: false,
            font: { size: 12, color: "#6b7280" },
          },
        ],
      }),
      { responsive: true, displayModeBar: false }
    );
  }

  function renderDeviationsBarChart(containerId, deviations, lambdaValue) {
    const el = document.getElementById(containerId);
    if (!el || typeof window.Plotly === "undefined") return;
    if (!Array.isArray(deviations) || deviations.length === 0) {
      renderEmptyPlot(containerId, "Нет данных отклонений");
      return;
    }

    const labels = deviations.map(function (d) {
      return CRITERION_LABELS[d.criterion] || d.criterion;
    });
    const values = deviations.map(function (d) {
      return Number(d.weighted_deviation || 0);
    });
    const colors = deviations.map(function (d) {
      return d.is_bottleneck ? "#dc2626" : "#0f766e";
    });

    const lam = Number(lambdaValue || 0);
    window.Plotly.react(
      el,
      [
        {
          type: "bar",
          x: labels,
          y: values,
          marker: { color: colors, line: { width: 0 } },
          hovertemplate: "%{x}: z = %{y:.5f}<extra></extra>",
        },
      ],
      baseLayout({
        yaxis: { title: "z_k", rangemode: "tozero", gridcolor: "#e5e7eb" },
        xaxis: { tickangle: -20 },
        shapes: [
          {
            type: "line",
            xref: "paper",
            x0: 0,
            x1: 1,
            yref: "y",
            y0: lam,
            y1: lam,
            line: { color: "#dc2626", width: 1.5, dash: "dash" },
          },
        ],
        annotations: [
          {
            xref: "paper",
            x: 0.99,
            yref: "y",
            y: lam,
            text: "λ* = " + lam.toFixed(4),
            showarrow: false,
            xanchor: "right",
            yanchor: "bottom",
            font: { color: "#dc2626", size: 11 },
          },
        ],
      }),
      { responsive: true, displayModeBar: false }
    );
  }

  function renderRadarChart(containerId, deviations) {
    const el = document.getElementById(containerId);
    if (!el || typeof window.Plotly === "undefined") return;
    if (!Array.isArray(deviations) || deviations.length === 0) {
      renderEmptyPlot(containerId, "Нет данных для радара");
      return;
    }

    const theta = [];
    const targetVals = [];
    const achievedVals = [];

    deviations.forEach(function (d) {
      const label = CRITERION_LABELS[d.criterion] || d.criterion;
      const target = Math.max(Number(d.target_value || 0), 1e-6);
      const achieved = Math.max(Number(d.achieved_value || 0), 1e-6);
      const attainment = LE_CRITERIA.has(d.criterion)
        ? Math.min(1.5, target / achieved)
        : Math.min(1.5, achieved / target);
      theta.push(label);
      targetVals.push(1.0);
      achievedVals.push(Number(attainment.toFixed(3)));
    });

    theta.push(theta[0]);
    targetVals.push(targetVals[0]);
    achievedVals.push(achievedVals[0]);

    window.Plotly.react(
      el,
      [
        {
          type: "scatterpolar",
          r: targetVals,
          theta: theta,
          name: "Цель (100%)",
          line: { color: "#9ca3af", dash: "dot", width: 1.8 },
          fill: "none",
        },
        {
          type: "scatterpolar",
          r: achievedVals,
          theta: theta,
          name: "Факт",
          fill: "toself",
          fillcolor: "rgba(15, 118, 110, 0.18)",
          line: { color: "#0f766e", width: 2 },
        },
      ],
      baseLayout({
        margin: { l: 60, r: 60, t: 34, b: 28 },
        polar: {
          bgcolor: "#fafafa",
          radialaxis: { visible: true, range: [0, 1.5], tickformat: ".0%", gridcolor: "#e5e7eb" },
          angularaxis: { gridcolor: "#e5e7eb" },
        },
        legend: { orientation: "h", y: 1.15, x: 0 },
      }),
      { responsive: true, displayModeBar: false }
    );
  }

  function renderRomeroFrontierChart(containerId, points) {
    const el = document.getElementById(containerId);
    if (!el || typeof window.Plotly === "undefined") return;
    if (!Array.isArray(points) || points.length === 0) {
      renderEmptyPlot(containerId, "Ожидание расчёта кривой Romero...");
      return;
    }

    const alphas = points.map(function (p) { return Number(p.alpha); });
    const lambdas = points.map(function (p) { return Number(p.lambda_value); });
    const avgs = points.map(function (p) { return Number(p.weighted_sum_avg); });

    window.Plotly.react(
      el,
      [
        {
          type: "scatter",
          mode: "lines+markers",
          x: alphas,
          y: lambdas,
          name: "λ(α) макс.",
          line: { color: "#dc2626", width: 2 },
          marker: { size: 6 },
        },
        {
          type: "scatter",
          mode: "lines+markers",
          x: alphas,
          y: avgs,
          name: "z̄(α) среднее",
          line: { color: "#0f766e", width: 2 },
          marker: { size: 6 },
        },
      ],
      baseLayout({
        margin: { l: 48, r: 18, t: 38, b: 46 },
        xaxis: { title: "Параметр α", range: [-0.03, 1.03], gridcolor: "#e5e7eb" },
        yaxis: { title: "Отклонение", rangemode: "tozero", gridcolor: "#e5e7eb" },
        legend: { orientation: "h", y: 1.16, x: 0 },
      }),
      { responsive: true, displayModeBar: false }
    );
  }

  function renderSensitivityChart(containerId, sensitivityData, baseLambda) {
    const el = document.getElementById(containerId);
    if (!el || typeof window.Plotly === "undefined") return;
    if (!sensitivityData || !Array.isArray(sensitivityData.points) || sensitivityData.points.length === 0) {
      renderEmptyPlot(containerId, "Ожидание анализа устойчивости...");
      return;
    }

    const byCriterion = {};
    sensitivityData.points.forEach(function (pt) {
      if (!byCriterion[pt.criterion]) {
        byCriterion[pt.criterion] = { minus: 0, plus: 0 };
      }
      const diff = Number(pt.lambda_value) - Number(baseLambda || 0);
      if (Number(pt.delta_percent) < 0) {
        byCriterion[pt.criterion].minus = diff;
      } else {
        byCriterion[pt.criterion].plus = diff;
      }
    });

    const keys = Object.keys(byCriterion);
    const labels = keys.map(function (k) { return CRITERION_LABELS[k] || k; });
    const minusVals = keys.map(function (k) { return byCriterion[k].minus; });
    const plusVals = keys.map(function (k) { return byCriterion[k].plus; });
    const stabilityPct = Math.round(Number(sensitivityData.stability_index || 0) * 100);

    window.Plotly.react(
      el,
      [
        {
          type: "bar",
          orientation: "h",
          y: labels,
          x: minusVals,
          name: "Вес −20%",
          marker: { color: "#0f766e" },
        },
        {
          type: "bar",
          orientation: "h",
          y: labels,
          x: plusVals,
          name: "Вес +20%",
          marker: { color: "#d97706" },
        },
      ],
      baseLayout({
        margin: { l: 82, r: 16, t: 48, b: 44 },
        barmode: "relative",
        title: { text: "Устойчивость состава: " + stabilityPct + "%", font: { size: 11.5 }, y: 0.98 },
        xaxis: { title: "Δλ", zeroline: true, gridcolor: "#e5e7eb" },
        legend: { orientation: "h", y: 1.14, x: 0 },
      }),
      { responsive: true, displayModeBar: false }
    );
  }

  window.CloudDssCharts = {
    CRITERION_LABELS: CRITERION_LABELS,
    renderDeviationsBarChart: renderDeviationsBarChart,
    renderRadarChart: renderRadarChart,
    renderRomeroFrontierChart: renderRomeroFrontierChart,
    renderSensitivityChart: renderSensitivityChart,
    renderEmptyPlot: renderEmptyPlot,
  };
})();
