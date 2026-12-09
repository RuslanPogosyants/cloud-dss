"use strict";

(function () {
  const MINUTES_PER_YEAR = 525600.0;
  const CRITERION_META = [
    { key: "monthly_cost_rub", label: "Стоимость", dir: "<=", dirLabel: "₽/мес · меньше", isSla: false },
    { key: "vcpu", label: "vCPU", dir: ">=", dirLabel: "ядер · больше", isSla: false },
    { key: "ram_gb", label: "RAM", dir: ">=", dirLabel: "ГБ · больше", isSla: false },
    { key: "nvme_gb", label: "NVMe", dir: ">=", dirLabel: "ГБ · больше", isSla: false },
    { key: "annual_downtime_min", label: "Надёжность (SLA)", dir: "<=", dirLabel: "% · выше", isSla: true },
    { key: "latency_ms", label: "Задержка", dir: "<=", dirLabel: "мс · меньше", isSla: false },
    { key: "network_gbps", label: "Сеть", dir: ">=", dirLabel: "Гбит/с · больше", isSla: false },
    { key: "security_score", label: "Безопасность", dir: ">=", dirLabel: "1..10 · выше", isSla: false },
  ];

  const PRESET_SHORT_DESC = {
    fintech_fz152: "ФЗ-152, HA ≥ 2, высокий SLA",
    startup_mvp: "Минимальный бюджет для старта",
    ml_data_analytics: "Максимум vCPU, RAM и NVMe",
    ecommerce_highload: "2+ провайдера, низкая задержка",
  };

  const state = {
    user: null,
    presets: [],
    activePresetCode: null,
    servers: [],
    selectedServerIds: new Set(),
    scenarios: [],
    activeScenarioId: null,
    activeRun: null,
    sse: null,
    pendingFallbackTimer: null,
  };

  function escapeHtml(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function slaToDowntime(slaPercent) {
    return MINUTES_PER_YEAR * (1.0 - Number(slaPercent) / 100.0);
  }

  function downtimeToSla(downtimeMin) {
    return 100.0 * (1.0 - Number(downtimeMin) / MINUTES_PER_YEAR);
  }

  function fmtNum(val, digits) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
    return Number(val).toLocaleString("ru-RU", {
      minimumFractionDigits: digits || 0,
      maximumFractionDigits: digits === undefined ? 2 : digits,
    });
  }

  function showToast(message, kind) {
    const box = document.getElementById("toast-container");
    if (!box) return;
    const toast = document.createElement("div");
    toast.className = "toast" + (kind ? " toast-" + kind : "");
    toast.textContent = message;
    box.appendChild(toast);
    window.setTimeout(function () {
      toast.remove();
    }, 4200);
  }

  async function apiFetch(url, options) {
    const opts = Object.assign({ credentials: "same-origin", headers: {} }, options || {});
    opts.headers = Object.assign({ "X-Requested-With": "XMLHttpRequest" }, opts.headers || {});
    if (opts.body && typeof opts.body === "object" && !(opts.body instanceof FormData)) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    }
    const resp = await fetch(url, opts);
    if (!resp.ok) {
      let detail = "Ошибка запроса (" + resp.status + ")";
      try {
        const errData = await resp.json();
        if (errData && errData.detail) {
          detail = typeof errData.detail === "string" ? errData.detail : JSON.stringify(errData.detail);
        }
      } catch (_err) {
        // ignore JSON parse failure
      }
      throw new Error(detail);
    }
    const contentType = resp.headers.get("content-type") || "";
    if (contentType.includes("application/json")) {
      return resp.json();
    }
    return resp.text();
  }

  function switchTab(tabName) {
    document.querySelectorAll(".nav-tab").forEach(function (btn) {
      btn.classList.toggle("active", btn.getAttribute("data-tab") === tabName);
    });
    document.querySelectorAll(".tab-panel").forEach(function (panel) {
      panel.classList.toggle("active", panel.id === "tab-" + tabName);
    });
    if (tabName === "catalog") {
      loadCatalog();
    } else if (tabName === "scenarios") {
      loadScenarios();
    } else if (tabName === "system") {
      loadSystemStats();
    }
  }

  function setSseState(label, dotClass) {
    const dot = document.getElementById("sse-dot");
    const txt = document.getElementById("sse-label");
    if (dot) dot.className = "status-dot " + dotClass;
    if (txt) txt.textContent = label;
  }

  function closeSse() {
    if (state.sse) {
      state.sse.close();
      state.sse = null;
    }
    setSseState("Офлайн", "dot-off");
  }

  function openSse() {
    closeSse();
    if (!state.user) return;
    const es = new EventSource("/api/v1/events/stream");
    state.sse = es;
    es.onopen = function () {
      setSseState("Live SSE", "dot-on");
    };
    es.onmessage = function (ev) {
      try {
        handleSseEvent(JSON.parse(ev.data));
      } catch (_err) {
        // ignore keepalive comments
      }
    };
    es.onerror = function () {
      setSseState("Реконнект...", "dot-warn");
      if (state.activeRun && state.activeRun.analytics_status === "pending") {
        refreshActiveRun(state.activeRun.id);
      }
    };
  }

  function handleSseEvent(msg) {
    if (!msg || !msg.event) return;
    if (msg.event === "analytics_ready" || msg.event === "infeasibility_ready" || msg.event === "analytics_failed") {
      if (state.activeRun && state.activeRun.id === msg.run_id) {
        refreshActiveRun(msg.run_id);
      }
      if (msg.event === "analytics_ready") {
        showToast("Графики Romero, устойчивости и бенчмарк готовы", "success");
      } else if (msg.event === "infeasibility_ready") {
        showToast("Рекомендации по ослаблению ограничений готовы", "warning");
      }
    } else if (msg.event === "scenario_stale") {
      showToast("Каталог изменён: сценарий помечен как устаревший", "warning");
      loadScenarios();
    }
  }

  function updateAuthUi() {
    const isLoggedIn = Boolean(state.user);
    const isAdmin = isLoggedIn && state.user.role === "admin";

    const badge = document.getElementById("user-badge");
    if (badge) {
      badge.textContent = isLoggedIn
        ? state.user.full_name + (isAdmin ? " · admin" : "")
        : "Войти";
    }

    document.getElementById("guest-quickstart").classList.toggle("hidden", isLoggedIn);
    document.getElementById("auth-forms-view").classList.toggle("hidden", isLoggedIn);
    document.getElementById("profile-view").classList.toggle("hidden", !isLoggedIn);
    document.getElementById("scenarios-guest").classList.toggle("hidden", isLoggedIn);
    document.getElementById("system-guest").classList.toggle("hidden", isLoggedIn);
    document.getElementById("system-content").classList.toggle("hidden", !isLoggedIn);

    document.querySelectorAll(".admin-only").forEach(function (el) {
      el.classList.toggle("hidden", !isAdmin);
    });

    if (isLoggedIn) {
      document.getElementById("profile-email-role").textContent =
        state.user.email + " · Роль: " + state.user.role;
      document.getElementById("prof-name").value = state.user.full_name;
      document.getElementById("prof-norm").value = state.user.default_normalization;
      document.getElementById("prof-mode").value = state.user.default_mode;
      openSse();
    } else {
      closeSse();
      document.getElementById("admin-server-form-wrap").classList.add("hidden");
    }
  }

  function renderGoalsList() {
    const container = document.getElementById("goals-list");
    if (!container) return;
    container.textContent = "";

    CRITERION_META.forEach(function (item) {
      const row = document.createElement("div");
      row.className = "goal-row";

      const top = document.createElement("div");
      top.className = "goal-row-top";

      const title = document.createElement("div");
      title.className = "goal-name";
      title.textContent = item.label;
      const dirSpan = document.createElement("span");
      dirSpan.className = "goal-dir-hint";
      dirSpan.textContent = item.dirLabel;
      title.appendChild(dirSpan);

      const share = document.createElement("span");
      share.className = "goal-share";
      share.id = "goal-share-" + item.key;
      share.textContent = "12.5%";

      top.appendChild(title);
      top.appendChild(share);
      row.appendChild(top);

      const controls = document.createElement("div");
      controls.className = "goal-row-controls";

      const targetWrap = document.createElement("div");
      targetWrap.className = "goal-target-wrap";
      const inputTarget = document.createElement("input");
      inputTarget.type = "number";
      inputTarget.id = "goal-target-" + item.key;
      inputTarget.className = "goal-target-input";
      inputTarget.step = "any";
      if (item.isSla) {
        inputTarget.min = "90";
        inputTarget.max = "99.999";
      }
      targetWrap.appendChild(inputTarget);
      if (item.isSla) {
        const hint = document.createElement("small");
        hint.id = "goal-sla-hint";
        hint.className = "field-hint";
        targetWrap.appendChild(hint);
        inputTarget.addEventListener("input", updateGoalSlaHint);
      }

      const weightWrap = document.createElement("div");
      weightWrap.className = "goal-weight-wrap";
      const slider = document.createElement("input");
      slider.type = "range";
      slider.id = "goal-weight-" + item.key;
      slider.className = "goal-weight-slider";
      slider.min = "1";
      slider.max = "100";
      slider.step = "1";
      slider.value = "12";
      slider.title = "Приоритет критерия";
      slider.addEventListener("input", updateWeightShares);
      weightWrap.appendChild(slider);

      controls.appendChild(targetWrap);
      controls.appendChild(weightWrap);
      row.appendChild(controls);

      container.appendChild(row);
    });
  }

  function updateWeightShares() {
    let total = 0;
    const rawVals = {};
    CRITERION_META.forEach(function (item) {
      const val = Number(document.getElementById("goal-weight-" + item.key).value || 1);
      rawVals[item.key] = val;
      total += val;
    });
    CRITERION_META.forEach(function (item) {
      const pct = total > 0 ? (rawVals[item.key] / total) * 100 : 12.5;
      const el = document.getElementById("goal-share-" + item.key);
      if (el) el.textContent = pct.toFixed(0) + "%";
    });
  }

  function updateGoalSlaHint() {
    const input = document.getElementById("goal-target-annual_downtime_min");
    const hint = document.getElementById("goal-sla-hint");
    if (!input || !hint) return;
    const sla = Number(input.value);
    if (sla > 0 && sla < 100) {
      hint.textContent = "≈ " + slaToDowntime(sla).toFixed(1) + " мин/год";
    } else {
      hint.textContent = "0..100%";
    }
  }

  function updateHcSlaHint() {
    const input = document.getElementById("hc-min-sla");
    const hint = document.getElementById("hc-min-sla-hint");
    if (!input || !hint) return;
    if (!input.value) {
      hint.textContent = "";
      return;
    }
    const sla = Number(input.value);
    hint.textContent = sla > 0 && sla < 100 ? "≤ " + slaToDowntime(sla).toFixed(1) + " мин/год" : "0..100%";
  }

  function updateAccordionSummaries() {
    let activeConstraints = 0;
    ["hc-max-cost", "hc-min-vcpu", "hc-min-ram", "hc-min-nvme", "hc-min-sla", "hc-max-latency", "hc-min-network", "hc-min-security", "hc-regions"].forEach(function (id) {
      if (document.getElementById(id).value.trim()) activeConstraints += 1;
    });
    if (document.getElementById("hc-fz152").checked) activeConstraints += 1;
    if (document.getElementById("hc-ha").checked) activeConstraints += 1;
    const cBadge = document.getElementById("constraints-summary-badge");
    if (cBadge) cBadge.textContent = activeConstraints > 0 ? activeConstraints + " активн." : "Нет лимитов";

    const mode = document.getElementById("opt-mode").value === "discrete_selection" ? "Discrete" : "Cluster";
    const alpha = Number(document.getElementById("opt-alpha").value || 0).toFixed(2);
    const sBadge = document.getElementById("solver-summary-badge");
    if (sBadge) sBadge.textContent = mode + " · α=" + alpha;
  }

  function applyScenarioDataToForm(data, scenarioId, presetCode) {
    state.activeScenarioId = scenarioId || null;
    state.activePresetCode = presetCode || null;
    document.querySelectorAll(".preset-card").forEach(function (card) {
      card.classList.toggle("selected", card.getAttribute("data-code") === state.activePresetCode);
    });

    document.getElementById("sc-title").value = data.title || "Новый сценарий";
    document.getElementById("sc-description").value = data.description || "";

    const goalsByKey = {};
    let weightSum = 0;
    (data.goals || []).forEach(function (g) {
      goalsByKey[g.criterion] = g;
      weightSum += Number(g.weight || 0);
    });
    CRITERION_META.forEach(function (item) {
      const g = goalsByKey[item.key];
      if (!g) return;
      const tInput = document.getElementById("goal-target-" + item.key);
      const wInput = document.getElementById("goal-weight-" + item.key);
      tInput.value = item.isSla ? downtimeToSla(g.target_value).toFixed(2) : g.target_value;
      const scaled = weightSum > 0 ? Math.max(1, Math.round((Number(g.weight) / weightSum) * 100)) : 12;
      wInput.value = String(Math.min(100, scaled));
    });
    updateGoalSlaHint();
    updateWeightShares();

    const hc = data.hard_constraints || {};
    document.getElementById("hc-max-cost").value = hc.max_monthly_cost_rub != null ? hc.max_monthly_cost_rub : "";
    document.getElementById("hc-min-vcpu").value = hc.min_vcpu != null ? hc.min_vcpu : "";
    document.getElementById("hc-min-ram").value = hc.min_ram_gb != null ? hc.min_ram_gb : "";
    document.getElementById("hc-min-nvme").value = hc.min_nvme_gb != null ? hc.min_nvme_gb : "";
    document.getElementById("hc-min-sla").value =
      hc.max_annual_downtime_min != null ? downtimeToSla(hc.max_annual_downtime_min).toFixed(2) : "";
    updateHcSlaHint();
    document.getElementById("hc-max-latency").value = hc.max_latency_ms != null ? hc.max_latency_ms : "";
    document.getElementById("hc-min-network").value = hc.min_network_gbps != null ? hc.min_network_gbps : "";
    document.getElementById("hc-min-security").value = hc.min_security_score != null ? hc.min_security_score : "";
    document.getElementById("hc-min-nodes").value = hc.min_nodes != null ? hc.min_nodes : 1;
    document.getElementById("hc-max-nodes").value = hc.max_nodes != null ? hc.max_nodes : 8;
    document.getElementById("hc-min-providers").value = hc.min_distinct_providers != null ? hc.min_distinct_providers : 1;
    document.getElementById("hc-regions").value = Array.isArray(hc.allowed_regions) ? hc.allowed_regions.join(", ") : "";
    document.getElementById("hc-fz152").checked = Boolean(hc.is_fz152_required);
    document.getElementById("hc-ha").checked = Boolean(hc.is_ha_required);

    const st = data.settings || {};
    document.getElementById("opt-mode").value = st.mode || "cluster_synthesis";
    document.getElementById("opt-normalization").value = st.normalization || "payoff_table";
    const alpha = st.alpha != null ? Number(st.alpha) : 0;
    document.getElementById("opt-alpha").value = String(alpha);
    document.getElementById("opt-alpha-val").textContent = alpha.toFixed(2);
    document.getElementById("opt-pareto").checked = st.is_pareto_restoration_enabled !== false;

    syncModeConstraints();
    updateAccordionSummaries();
    const meta = document.getElementById("active-scenario-meta");
    meta.textContent = state.activeScenarioId
      ? "Редактируется сохранённый сценарий"
      : "Новый сценарий — сохранится автоматически при расчёте";
  }

  function syncModeConstraints() {
    const isDiscrete = document.getElementById("opt-mode").value === "discrete_selection";
    const minNodes = document.getElementById("hc-min-nodes");
    const maxNodes = document.getElementById("hc-max-nodes");
    const ha = document.getElementById("hc-ha");
    const minProv = document.getElementById("hc-min-providers");

    if (isDiscrete) {
      minNodes.value = "1";
      maxNodes.value = "1";
      ha.checked = false;
      minProv.value = "1";
    }
    minNodes.disabled = isDiscrete;
    maxNodes.disabled = isDiscrete;
    ha.disabled = isDiscrete;
    minProv.disabled = isDiscrete;
    updateAccordionSummaries();
  }

  function readOptionalNumber(id, isInt) {
    const raw = document.getElementById(id).value.trim();
    if (!raw) return null;
    const num = Number(raw);
    return isInt ? Math.round(num) : num;
  }

  function collectScenarioPayload() {
    const goals = CRITERION_META.map(function (item) {
      const rawTarget = Number(document.getElementById("goal-target-" + item.key).value);
      const targetValue = item.isSla ? slaToDowntime(rawTarget) : rawTarget;
      return {
        criterion: item.key,
        target_value: targetValue,
        weight: Number(document.getElementById("goal-weight-" + item.key).value || 1),
        direction: item.dir,
      };
    });

    const minSlaRaw = document.getElementById("hc-min-sla").value.trim();
    const maxDowntime = minSlaRaw ? slaToDowntime(Number(minSlaRaw)) : null;
    const regionsRaw = document.getElementById("hc-regions").value.trim();
    const allowedRegions = regionsRaw
      ? regionsRaw.split(",").map(function (s) { return s.trim(); }).filter(Boolean)
      : [];

    const mode = document.getElementById("opt-mode").value;
    const isDiscrete = mode === "discrete_selection";
    let minNodes = isDiscrete ? 1 : Number(document.getElementById("hc-min-nodes").value || 1);
    const maxNodes = isDiscrete ? 1 : Number(document.getElementById("hc-max-nodes").value || 8);
    const isHa = isDiscrete ? false : document.getElementById("hc-ha").checked;
    if (isHa && minNodes < 2) {
      minNodes = 2;
      document.getElementById("hc-min-nodes").value = "2";
    }

    return {
      title: document.getElementById("sc-title").value.trim() || "Сценарий СППР",
      description: document.getElementById("sc-description").value.trim(),
      goals: goals,
      hard_constraints: {
        max_monthly_cost_rub: readOptionalNumber("hc-max-cost", false),
        min_vcpu: readOptionalNumber("hc-min-vcpu", true),
        min_ram_gb: readOptionalNumber("hc-min-ram", true),
        min_nvme_gb: readOptionalNumber("hc-min-nvme", true),
        max_annual_downtime_min: maxDowntime,
        max_latency_ms: readOptionalNumber("hc-max-latency", false),
        min_network_gbps: readOptionalNumber("hc-min-network", false),
        min_security_score: readOptionalNumber("hc-min-security", true),
        is_fz152_required: document.getElementById("hc-fz152").checked,
        allowed_regions: allowedRegions,
        allowed_providers: [],
        min_nodes: minNodes,
        max_nodes: maxNodes,
        is_ha_required: isHa,
        min_distinct_providers: isDiscrete ? 1 : Number(document.getElementById("hc-min-providers").value || 1),
      },
      settings: {
        mode: mode,
        normalization: document.getElementById("opt-normalization").value,
        alpha: Number(document.getElementById("opt-alpha").value || 0),
        is_pareto_restoration_enabled: document.getElementById("opt-pareto").checked,
      },
    };
  }

  async function saveCurrentScenario() {
    if (!state.user) {
      showToast("Войдите в аккаунт (например, кнопкой «Войти как Аналитик»)", "warning");
      return null;
    }
    const payload = collectScenarioPayload();
    let saved;
    if (state.activeScenarioId) {
      saved = await apiFetch("/api/v1/scenarios/" + state.activeScenarioId, {
        method: "PATCH",
        body: payload,
      });
    } else {
      saved = await apiFetch("/api/v1/scenarios", {
        method: "POST",
        body: payload,
      });
      state.activeScenarioId = saved.id;
    }
    document.getElementById("active-scenario-meta").textContent = "Сценарий сохранён (" + saved.title + ")";
    return saved;
  }

  async function runOptimizationFlow() {
    if (!state.user) {
      showToast("Войдите в аккаунт для запуска оптимизации", "warning");
      return;
    }
    const btn = document.getElementById("btn-run-optimize");
    btn.disabled = true;
    btn.textContent = "Считаем MILP...";
    try {
      const saved = await saveCurrentScenario();
      if (!saved) return;
      const run = await apiFetch("/api/v1/scenarios/" + saved.id + "/optimize", { method: "POST" });
      state.activeRun = run;
      renderRunResult(run);
      schedulePendingFallback(run.id);
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "Подобрать инфраструктуру";
    }
  }

  function schedulePendingFallback(runId) {
    if (state.pendingFallbackTimer) {
      window.clearTimeout(state.pendingFallbackTimer);
      state.pendingFallbackTimer = null;
    }
    if (!state.activeRun || state.activeRun.id !== runId || state.activeRun.analytics_status !== "pending") {
      return;
    }
    state.pendingFallbackTimer = window.setTimeout(function () {
      if (state.activeRun && state.activeRun.id === runId && state.activeRun.analytics_status === "pending") {
        refreshActiveRun(runId);
      }
    }, 2000);
  }

  async function refreshActiveRun(runId) {
    try {
      const updated = await apiFetch("/api/v1/runs/" + runId);
      if (state.activeRun && state.activeRun.id === runId) {
        state.activeRun = updated;
        renderRunResult(updated);
        if (updated.analytics_status === "pending") {
          schedulePendingFallback(runId);
        }
      }
    } catch (_err) {
      // ignore transient error
    }
  }

  function buildVerdictText(run) {
    if (run.status !== "optimal") {
      return {
        headline: "Не найдено допустимое решение",
        explanation: "Жёсткие ограничения противоречат друг другу на текущем каталоге. Ниже показана минимальная релаксация Phase-0.",
      };
    }
    const nodes = run.selected_nodes || [];
    const summary = nodes.map(function (n) {
      return n.count + " × " + n.name;
    }).join(" + ");
    const cost = run.achieved_criteria ? fmtNum(run.achieved_criteria.monthly_cost_rub, 0) + " ₽/мес" : "";
    const lam = Number(run.lambda_value || 0);
    const lamMeaning =
      lam <= 1e-4
        ? "Все 8 целевых показателей полностью достигнуты (λ* = 0)."
        : "Максимальное взвешенное отклонение λ* = " + lam.toFixed(4) + " (ближе к 0 — точнее попадание в цели).";
    return {
      headline: (summary || "Кластер подобран") + (cost ? " — " + cost : ""),
      explanation: lamMeaning,
    };
  }

  function renderKpiCards(run) {
    const grid = document.getElementById("kpi-grid");
    grid.textContent = "";
    const achieved = run.achieved_criteria || {};
    const totalNodes = (run.selected_nodes || []).reduce(function (acc, n) {
      return acc + Number(n.count || 0);
    }, 0);
    const gapPct =
      run.integrality_gap != null ? (Number(run.integrality_gap) * 100).toFixed(1) + "%" : "—";
    const lpText =
      run.lp_relaxation_lambda != null ? "LP-граница " + Number(run.lp_relaxation_lambda).toFixed(4) : "—";

    const cards = [
      {
        label: "Стоимость / мес",
        value: achieved.monthly_cost_rub != null ? fmtNum(achieved.monthly_cost_rub, 0) + " ₽" : "—",
        sub: totalNodes + " нод(ы)",
      },
      {
        label: "Отклонение λ*",
        value: run.lambda_value != null ? Number(run.lambda_value).toFixed(4) : "—",
        sub: "α = " + Number(run.alpha || 0).toFixed(2) + " · " + run.normalization,
      },
      {
        label: "Вычислительные ресурсы",
        value:
          achieved.vcpu != null ? fmtNum(achieved.vcpu, 0) + " vCPU · " + fmtNum(achieved.ram_gb, 0) + " ГБ" : "—",
        sub: achieved.nvme_gb != null ? "NVMe " + fmtNum(achieved.nvme_gb, 0) + " ГБ" : "",
      },
      {
        label: "Integrality Gap",
        value: gapPct,
        sub: lpText,
      },
      {
        label: "Время HiGHS",
        value: fmtNum(run.solve_time_ms, 1) + " мс",
        sub: run.mode === "discrete_selection" ? "Discrete" : "Cluster MILP",
      },
    ];

    cards.forEach(function (c) {
      const cell = document.createElement("div");
      cell.className = "metric-cell";
      const lbl = document.createElement("div");
      lbl.className = "metric-label";
      lbl.textContent = c.label;
      const val = document.createElement("div");
      val.className = "metric-value";
      val.textContent = c.value;
      const sub = document.createElement("div");
      sub.className = "metric-sub";
      sub.textContent = c.sub;
      cell.appendChild(lbl);
      cell.appendChild(val);
      cell.appendChild(sub);
      grid.appendChild(cell);
    });
  }

  function renderRunResult(run) {
    document.getElementById("results-empty-state").classList.add("hidden");
    document.getElementById("results-section").classList.remove("hidden");

    const isOptimal = run.status === "optimal";
    const statusBadge = document.getElementById("result-status-badge");
    statusBadge.textContent = isOptimal ? "Оптимально" : "Несовместно";
    statusBadge.className = isOptimal ? "tag tag-success" : "tag tag-danger";

    const verdict = buildVerdictText(run);
    document.getElementById("verdict-headline").textContent = verdict.headline;
    document.getElementById("verdict-explanation").textContent = verdict.explanation;
    document.getElementById("result-subtitle").textContent = "run:" + String(run.id).slice(0, 8);

    const statusPill = document.getElementById("analytics-status-pill");
    const isPending = run.analytics_status === "pending";
    if (run.analytics_status === "ready") {
      statusPill.textContent = "Аналитика готова (SSE)";
      statusPill.className = "tag tag-success";
    } else if (run.analytics_status === "failed") {
      statusPill.textContent = "Ошибка аналитики";
      statusPill.className = "tag tag-danger";
    } else {
      statusPill.textContent = "Считаем аналитику...";
      statusPill.className = "tag tag-warn";
    }

    document.getElementById("pareto-tag").classList.toggle("hidden", !run.is_pareto_restored);

    renderKpiCards(run);

    const warningsBox = document.getElementById("warnings-box");
    if (Array.isArray(run.warnings) && run.warnings.length > 0) {
      warningsBox.textContent = "Примечания нормализации: " + run.warnings.join(", ");
      warningsBox.classList.remove("hidden");
    } else {
      warningsBox.classList.add("hidden");
    }

    const paretoBanner = document.getElementById("pareto-banner");
    if (run.is_pareto_restored) {
      const deltaText = run.pareto_delta
        ? " (∑z снижена с " +
          Number(run.pareto_delta.phase1_weighted_sum).toFixed(4) +
          " до " +
          Number(run.pareto_delta.phase2_weighted_sum).toFixed(4) +
          ")"
        : "";
      paretoBanner.textContent = "3-фазное восстановление Парето улучшило решение без ухудшения λ*" + deltaText + ".";
      paretoBanner.classList.remove("hidden");
    } else {
      paretoBanner.classList.add("hidden");
    }

    document.getElementById("infeasible-panel").classList.toggle("hidden", isOptimal);
    document.getElementById("charts-section").classList.toggle("hidden", !isOptimal);
    document.getElementById("benchmark-card").classList.toggle("hidden", !isOptimal);

    if (!isOptimal) {
      renderInfeasiblePanel(run);
      document.getElementById("cluster-result-block").classList.add("hidden");
      document.getElementById("ranking-result-block").classList.add("hidden");
      return;
    }

    renderSelectedNodesTable(run.selected_nodes || []);
    renderDiscreteRankingTable(run.ranking || []);

    document.getElementById("romero-loading").classList.toggle("hidden", !isPending);
    document.getElementById("sensitivity-loading").classList.toggle("hidden", !isPending);
    document.getElementById("benchmark-loading").classList.toggle("hidden", !isPending);

    window.CloudDssCharts.renderDeviationsBarChart("chart-deviations", run.deviations, run.lambda_value);
    window.CloudDssCharts.renderRadarChart("chart-radar", run.deviations);
    window.CloudDssCharts.renderRomeroFrontierChart("chart-romero", run.romero_frontier);
    window.CloudDssCharts.renderSensitivityChart("chart-sensitivity", run.weight_sensitivity, run.lambda_value);
    renderBenchmarkTable(run.method_benchmark || []);
  }

  function renderInfeasiblePanel(run) {
    const report = run.infeasibility_report;
    const loadingEl = document.getElementById("infeasible-loading");
    const summaryEl = document.getElementById("infeasible-summary");
    const listEl = document.getElementById("infeasible-suggestions");
    const applyBtn = document.getElementById("btn-apply-relaxation");

    listEl.textContent = "";
    if (!report) {
      summaryEl.textContent = "Ограничения несовместны на текущем каталоге.";
      loadingEl.classList.toggle("hidden", run.analytics_status !== "pending");
      applyBtn.classList.add("hidden");
      return;
    }
    loadingEl.classList.add("hidden");
    summaryEl.textContent = report.summary || "Ограничения противоречивы.";

    const suggestions = Array.isArray(report.suggestions) ? report.suggestions : [];
    suggestions.forEach(function (sug) {
      const li = document.createElement("li");
      li.textContent = sug.explanation;
      listEl.appendChild(li);
    });
    applyBtn.classList.toggle("hidden", suggestions.length === 0);
  }

  async function applyElasticRelaxationAndRecalculate() {
    const report = state.activeRun && state.activeRun.infeasibility_report;
    if (!report || !Array.isArray(report.suggestions) || report.suggestions.length === 0) return;

    report.suggestions.forEach(function (sug) {
      const name = sug.constraint_name;
      const val = sug.suggested_limit;
      if (name === "max_monthly_cost_rub") document.getElementById("hc-max-cost").value = val;
      else if (name === "min_vcpu") document.getElementById("hc-min-vcpu").value = Math.floor(val);
      else if (name === "min_ram_gb") document.getElementById("hc-min-ram").value = Math.floor(val);
      else if (name === "min_nvme_gb") document.getElementById("hc-min-nvme").value = Math.floor(val);
      else if (name === "min_network_gbps") document.getElementById("hc-min-network").value = val;
      else if (name === "max_latency_ms") document.getElementById("hc-max-latency").value = val;
      else if (name === "max_annual_downtime_min") {
        document.getElementById("hc-min-sla").value = downtimeToSla(val).toFixed(2);
        updateHcSlaHint();
      } else if (name === "min_security_score") document.getElementById("hc-min-security").value = Math.floor(val);
      else if (name === "max_nodes") document.getElementById("hc-max-nodes").value = Math.ceil(val);
      else if (name === "min_distinct_providers") {
        document.getElementById("hc-min-providers").value = Math.floor(val);
      }
    });
    updateAccordionSummaries();
    showToast("Ослабление применено — пересчитываем...", "success");
    await runOptimizationFlow();
  }

  function renderSelectedNodesTable(nodes) {
    const block = document.getElementById("cluster-result-block");
    const tbody = document.getElementById("selected-nodes-tbody");
    tbody.textContent = "";
    block.classList.toggle("hidden", nodes.length === 0);
    nodes.forEach(function (node) {
      const tr = document.createElement("tr");
      const cells = [
        { t: node.provider, num: false },
        { t: node.name, num: false },
        { t: node.region, num: false },
        { t: String(node.count), num: true },
        { t: fmtNum(node.unit_cost_rub, 0) + " ₽", num: true },
        { t: fmtNum(Number(node.unit_cost_rub) * Number(node.count), 0) + " ₽", num: true },
      ];
      cells.forEach(function (c) {
        const td = document.createElement("td");
        if (c.num) td.className = "num";
        td.textContent = c.t;
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
  }

  function renderDiscreteRankingTable(ranking) {
    const block = document.getElementById("ranking-result-block");
    const tbody = document.getElementById("ranking-tbody");
    tbody.textContent = "";
    block.classList.toggle("hidden", ranking.length === 0);
    ranking.forEach(function (item, idx) {
      const tr = document.createElement("tr");
      const cells = [
        { t: String(idx + 1), num: false },
        { t: item.provider, num: false },
        { t: item.name, num: false },
        { t: item.region, num: false },
        { t: Number(item.lambda_value).toFixed(4), num: true },
        { t: Number(item.weighted_sum).toFixed(4), num: true },
        { t: fmtNum(item.monthly_cost_rub, 0), num: true },
        { t: item.is_pareto_efficient ? "Парето" : "Доминир.", num: false },
      ];
      cells.forEach(function (c) {
        const td = document.createElement("td");
        if (c.num) td.className = "num";
        td.textContent = c.t;
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
  }

  function renderBenchmarkTable(items) {
    const tbody = document.getElementById("benchmark-tbody");
    tbody.textContent = "";
    if (!items.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 7;
      td.className = "hint-text";
      td.textContent = "Ожидание 3-методного сравнения от фонового воркера...";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }
    items.forEach(function (item) {
      const tr = document.createElement("tr");
      const cells = [
        { t: item.method_name, num: false },
        { t: Number(item.alpha).toFixed(1), num: true },
        { t: Number(item.lambda_value).toFixed(4), num: true },
        { t: Number(item.weighted_sum_avg).toFixed(4), num: true },
        { t: fmtNum(item.total_cost_rub, 0) + " ₽", num: true },
        { t: String(item.total_nodes), num: true },
        { t: item.is_pareto_restored ? "Да" : "—", num: false },
      ];
      cells.forEach(function (c) {
        const td = document.createElement("td");
        if (c.num) td.className = "num";
        td.textContent = c.t;
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
  }

  async function loadPresets() {
    try {
      state.presets = await apiFetch("/api/v1/presets");
      const grid = document.getElementById("preset-buttons");
      grid.textContent = "";
      state.presets.forEach(function (preset, idx) {
        const card = document.createElement("button");
        card.type = "button";
        card.className = "preset-card";
        card.setAttribute("data-code", preset.code);

        const title = document.createElement("span");
        title.className = "preset-card-title";
        title.textContent = preset.title;
        const sub = document.createElement("span");
        sub.className = "preset-card-sub";
        sub.textContent = PRESET_SHORT_DESC[preset.code] || preset.description;

        card.appendChild(title);
        card.appendChild(sub);
        card.addEventListener("click", function () {
          applyScenarioDataToForm(preset, null, preset.code);
          showToast("Загружен шаблон «" + preset.title + "»", "success");
        });
        grid.appendChild(card);
        if (idx === 0) {
          applyScenarioDataToForm(preset, null, preset.code);
        }
      });
    } catch (err) {
      showToast("Не удалось загрузить пресеты: " + err.message, "error");
    }
  }

  async function loadCatalog() {
    const provider = document.getElementById("cat-filter-provider").value;
    const region = document.getElementById("cat-filter-region").value;
    const fz152 = document.getElementById("cat-filter-fz152").checked;
    const pareto = document.getElementById("cat-filter-pareto").checked;
    const search = document.getElementById("cat-filter-search").value.trim().toLowerCase();

    const params = new URLSearchParams();
    if (provider) params.set("provider", provider);
    if (region) params.set("region", region);
    if (fz152) params.set("fz152_only", "true");
    if (pareto) params.set("only_pareto_efficient", "true");

    try {
      const data = await apiFetch("/api/v1/servers?" + params.toString());
      let items = data.items || [];
      if (!provider && !region && !fz152 && !pareto) {
        populateCatalogFilterOptions(items);
      }
      if (search) {
        items = items.filter(function (s) {
          return (s.name + " " + s.provider + " " + s.region).toLowerCase().includes(search);
        });
      }
      state.servers = items;
      renderCatalogTable(items);
    } catch (err) {
      showToast("Ошибка загрузки каталога: " + err.message, "error");
    }
  }

  function populateCatalogFilterOptions(items) {
    const provSel = document.getElementById("cat-filter-provider");
    const regSel = document.getElementById("cat-filter-region");
    if (provSel.options.length > 1) return;

    Array.from(new Set(items.map(function (s) { return s.provider; }))).sort().forEach(function (p) {
      const opt = document.createElement("option");
      opt.value = p;
      opt.textContent = p;
      provSel.appendChild(opt);
    });
    Array.from(new Set(items.map(function (s) { return s.region; }))).sort().forEach(function (r) {
      const opt = document.createElement("option");
      opt.value = r;
      opt.textContent = r;
      regSel.appendChild(opt);
    });
  }

  function renderCatalogTable(items) {
    const isAdmin = Boolean(state.user && state.user.role === "admin");
    const tbody = document.getElementById("catalog-tbody");
    tbody.textContent = "";
    document.getElementById("catalog-count").textContent = "Конфигураций: " + items.length;
    document.getElementById("catalog-empty").classList.toggle("hidden", items.length > 0);
    document.getElementById("catalog-table-wrap").classList.toggle("hidden", items.length === 0);

    items.forEach(function (srv) {
      const tr = document.createElement("tr");

      const tdCmp = document.createElement("td");
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = state.selectedServerIds.has(srv.id);
      cb.addEventListener("change", function () {
        if (cb.checked) {
          if (state.selectedServerIds.size >= 3) {
            cb.checked = false;
            showToast("Выберите не более 3 серверов для сравнения", "warning");
            return;
          }
          state.selectedServerIds.add(srv.id);
        } else {
          state.selectedServerIds.delete(srv.id);
        }
        updateCompareButton();
      });
      tdCmp.appendChild(cb);
      tr.appendChild(tdCmp);

      const cells = [
        { t: srv.provider, num: false },
        { t: srv.name, num: false },
        { t: srv.region, num: false },
        { t: srv.is_fz152_compliant ? "Да" : "—", num: false },
        { t: fmtNum(srv.monthly_cost_rub, 0), num: true },
        { t: String(srv.vcpu), num: true },
        { t: srv.ram_gb + " ГБ", num: true },
        { t: srv.nvme_gb + " ГБ", num: true },
        { t: Number(srv.sla_percent).toFixed(2) + "%", num: true },
        { t: srv.latency_ms + " мс", num: true },
        { t: srv.network_gbps + " Гбит", num: true },
        { t: srv.security_score + "/10", num: true },
      ];
      cells.forEach(function (c) {
        const td = document.createElement("td");
        if (c.num) td.className = "num";
        td.textContent = c.t;
        tr.appendChild(td);
      });

      const tdPareto = document.createElement("td");
      const tag = document.createElement("span");
      tag.className = srv.is_pareto_efficient ? "tag tag-success" : "tag tag-neutral";
      tag.textContent = srv.is_pareto_efficient ? "Парето" : "Доминир.";
      tdPareto.appendChild(tag);
      tr.appendChild(tdPareto);

      if (isAdmin) {
        const tdAct = document.createElement("td");
        const wrap = document.createElement("div");
        wrap.className = "btn-row";
        const btnEdit = document.createElement("button");
        btnEdit.type = "button";
        btnEdit.className = "btn btn-ghost btn-sm";
        btnEdit.textContent = "Изменить";
        btnEdit.addEventListener("click", function () { openServerFormForEdit(srv); });
        const btnArch = document.createElement("button");
        btnArch.type = "button";
        btnArch.className = "btn btn-danger-ghost btn-sm";
        btnArch.textContent = "Архив";
        btnArch.addEventListener("click", function () { archiveServer(srv); });
        wrap.appendChild(btnEdit);
        wrap.appendChild(btnArch);
        tdAct.appendChild(wrap);
        tr.appendChild(tdAct);
      }

      tbody.appendChild(tr);
    });
  }

  function updateCompareButton() {
    const btn = document.getElementById("btn-compare-servers");
    const count = state.selectedServerIds.size;
    btn.textContent = "Сравнить (" + count + ")";
    btn.disabled = count < 2;
  }

  function openServerComparePanel() {
    const selected = state.servers.filter(function (s) {
      return state.selectedServerIds.has(s.id);
    });
    if (selected.length < 2) return;
    const panel = document.getElementById("server-compare-panel");
    const wrap = document.getElementById("server-compare-table-wrap");
    wrap.textContent = "";

    const table = document.createElement("table");
    table.className = "clean-table compact";
    const thead = document.createElement("thead");
    const htr = document.createElement("tr");
    const th0 = document.createElement("th");
    th0.textContent = "Параметр";
    htr.appendChild(th0);
    selected.forEach(function (s) {
      const th = document.createElement("th");
      th.textContent = s.provider + " · " + s.name;
      htr.appendChild(th);
    });
    thead.appendChild(htr);
    table.appendChild(thead);

    const rows = [
      ["Регион", function (s) { return s.region; }],
      ["ФЗ-152", function (s) { return s.is_fz152_compliant ? "Да" : "Нет"; }],
      ["Цена / мес", function (s) { return fmtNum(s.monthly_cost_rub, 0) + " ₽"; }],
      ["vCPU", function (s) { return String(s.vcpu); }],
      ["RAM", function (s) { return s.ram_gb + " ГБ"; }],
      ["NVMe", function (s) { return s.nvme_gb + " ГБ"; }],
      ["SLA", function (s) { return Number(s.sla_percent).toFixed(2) + "%"; }],
      ["Задержка", function (s) { return s.latency_ms + " мс"; }],
      ["Сеть", function (s) { return s.network_gbps + " Гбит/с"; }],
      ["Безопасность", function (s) { return s.security_score + "/10"; }],
      ["Парето", function (s) { return s.is_pareto_efficient ? "Да" : "Доминируем"; }],
    ];
    const tbody = document.createElement("tbody");
    rows.forEach(function (rowDef) {
      const tr = document.createElement("tr");
      const tdName = document.createElement("td");
      tdName.textContent = rowDef[0];
      tr.appendChild(tdName);
      selected.forEach(function (s) {
        const td = document.createElement("td");
        td.textContent = rowDef[1](s);
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    wrap.appendChild(table);
    panel.classList.remove("hidden");
  }

  function openServerFormForCreate() {
    document.getElementById("admin-server-form-title").textContent = "Добавить сервер";
    document.getElementById("srv-edit-id").value = "";
    document.getElementById("admin-server-form").reset();
    document.getElementById("srv-region").value = "ru-msk";
    document.getElementById("srv-sla").value = "99.95";
    document.getElementById("srv-latency").value = "10";
    document.getElementById("srv-network").value = "10";
    document.getElementById("srv-security").value = "8";
    document.getElementById("srv-fz152").checked = true;
    document.getElementById("admin-server-form-wrap").classList.remove("hidden");
  }

  function openServerFormForEdit(srv) {
    document.getElementById("admin-server-form-title").textContent = "Редактировать: " + srv.name;
    document.getElementById("srv-edit-id").value = srv.id;
    document.getElementById("srv-provider").value = srv.provider;
    document.getElementById("srv-name").value = srv.name;
    document.getElementById("srv-region").value = srv.region;
    document.getElementById("srv-cost").value = srv.monthly_cost_rub;
    document.getElementById("srv-vcpu").value = srv.vcpu;
    document.getElementById("srv-ram").value = srv.ram_gb;
    document.getElementById("srv-nvme").value = srv.nvme_gb;
    document.getElementById("srv-sla").value = srv.sla_percent;
    document.getElementById("srv-latency").value = srv.latency_ms;
    document.getElementById("srv-network").value = srv.network_gbps;
    document.getElementById("srv-security").value = srv.security_score;
    document.getElementById("srv-fz152").checked = Boolean(srv.is_fz152_compliant);
    document.getElementById("admin-server-form-wrap").classList.remove("hidden");
  }

  async function submitServerForm(ev) {
    ev.preventDefault();
    const editId = document.getElementById("srv-edit-id").value;
    const payload = {
      provider: document.getElementById("srv-provider").value.trim(),
      name: document.getElementById("srv-name").value.trim(),
      region: document.getElementById("srv-region").value.trim(),
      is_fz152_compliant: document.getElementById("srv-fz152").checked,
      monthly_cost_rub: Number(document.getElementById("srv-cost").value),
      vcpu: Number(document.getElementById("srv-vcpu").value),
      ram_gb: Number(document.getElementById("srv-ram").value),
      nvme_gb: Number(document.getElementById("srv-nvme").value),
      sla_percent: Number(document.getElementById("srv-sla").value),
      latency_ms: Number(document.getElementById("srv-latency").value),
      network_gbps: Number(document.getElementById("srv-network").value),
      security_score: Number(document.getElementById("srv-security").value),
    };
    try {
      if (editId) {
        await apiFetch("/api/v1/servers/" + editId, { method: "PATCH", body: payload });
        showToast("Сервер обновлён · отправлено событие ServerConfigurationChanged", "success");
      } else {
        await apiFetch("/api/v1/servers", { method: "POST", body: payload });
        showToast("Сервер добавлен в каталог", "success");
      }
      document.getElementById("admin-server-form-wrap").classList.add("hidden");
      await loadCatalog();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function archiveServer(srv) {
    try {
      await apiFetch("/api/v1/servers/" + srv.id, { method: "DELETE" });
      showToast("Сервер «" + srv.name + "» архивирован", "warning");
      await loadCatalog();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function loadScenarios() {
    const listEl = document.getElementById("scenarios-list");
    const emptyEl = document.getElementById("scenarios-empty");
    listEl.textContent = "";
    if (!state.user) {
      emptyEl.classList.add("hidden");
      return;
    }
    try {
      const data = await apiFetch("/api/v1/scenarios");
      state.scenarios = data.items || [];
      emptyEl.classList.toggle("hidden", state.scenarios.length > 0);
      state.scenarios.forEach(function (sc) {
        const card = document.createElement("div");
        card.className = "scenario-card";

        const head = document.createElement("div");
        head.className = "scenario-head";
        const title = document.createElement("strong");
        title.textContent = sc.title;
        const tag = document.createElement("span");
        if (sc.is_stale) {
          tag.className = "tag tag-warn";
          tag.textContent = "Устарело (каталог изменён)";
        } else {
          tag.className = "tag tag-success";
          tag.textContent = "Актуален";
        }
        head.appendChild(title);
        head.appendChild(tag);
        card.appendChild(head);

        if (sc.description) {
          const desc = document.createElement("p");
          desc.className = "section-note";
          desc.textContent = sc.description;
          card.appendChild(desc);
        }

        if (sc.is_stale && sc.stale_reason) {
          const reason = document.createElement("div");
          reason.className = "hint-text";
          reason.textContent = "Причина: " + sc.stale_reason;
          card.appendChild(reason);
        }

        const meta = document.createElement("div");
        meta.className = "mono-muted";
        meta.textContent = sc.settings.mode + " · " + sc.settings.normalization + " · v" + sc.version_number;
        card.appendChild(meta);

        const actions = document.createElement("div");
        actions.className = "btn-row";

        const btnOpen = document.createElement("button");
        btnOpen.type = "button";
        btnOpen.className = "btn btn-secondary btn-sm";
        btnOpen.textContent = "Открыть";
        btnOpen.addEventListener("click", async function () {
          applyScenarioDataToForm(sc, sc.id, null);
          switchTab("optimize");
          if (sc.latest_run_id) {
            const run = await apiFetch("/api/v1/runs/" + sc.latest_run_id);
            state.activeRun = run;
            renderRunResult(run);
          }
        });

        const btnRecalc = document.createElement("button");
        btnRecalc.type = "button";
        btnRecalc.className = "btn btn-primary btn-sm";
        btnRecalc.textContent = "Пересчитать";
        btnRecalc.addEventListener("click", async function () {
          applyScenarioDataToForm(sc, sc.id, null);
          switchTab("optimize");
          await runOptimizationFlow();
        });

        const btnDel = document.createElement("button");
        btnDel.type = "button";
        btnDel.className = "btn btn-danger-ghost btn-sm";
        btnDel.textContent = "Удалить";
        btnDel.addEventListener("click", async function () {
          await apiFetch("/api/v1/scenarios/" + sc.id, { method: "DELETE" });
          showToast("Сценарий удалён", "warning");
          await loadScenarios();
        });

        actions.appendChild(btnOpen);
        actions.appendChild(btnRecalc);
        actions.appendChild(btnDel);
        card.appendChild(actions);
        listEl.appendChild(card);
      });
    } catch (err) {
      showToast("Ошибка загрузки сценариев: " + err.message, "error");
    }
  }

  async function loadSystemStats() {
    if (!state.user) return;
    const corr = document.getElementById("sys-corr-filter").value.trim();
    const qs = corr ? "?correlation_id=" + encodeURIComponent(corr) : "";
    try {
      const data = await apiFetch("/api/v1/system/architecture-stats" + qs);
      const grid = document.getElementById("system-kpi-grid");
      grid.textContent = "";
      const cards = [
        { label: "Outbox Published", value: String(data.outbox_published), sub: "Pending: " + data.outbox_pending },
        { label: "Redis Stream", value: String(data.stream.stream_length), sub: data.stream.stream_key },
        { label: "DLQ", value: String(data.stream.dlq_length), sub: "Pending PEL: " + data.stream.pending_count },
        {
          label: "Cache Hit Ratio",
          value: Math.round(Number(data.cache.hit_ratio || 0) * 100) + "%",
          sub: "Hits " + data.cache.hits + " / Miss " + data.cache.misses,
        },
        { label: "Avg Solver", value: fmtNum(data.avg_solve_ms, 1) + " мс", sub: "Pyomo + appsi_highs" },
      ];
      cards.forEach(function (c) {
        const div = document.createElement("div");
        div.className = "metric-cell";
        const l = document.createElement("div");
        l.className = "metric-label";
        l.textContent = c.label;
        const v = document.createElement("div");
        v.className = "metric-value";
        v.textContent = c.value;
        const s = document.createElement("div");
        s.className = "metric-sub";
        s.textContent = c.sub;
        div.appendChild(l);
        div.appendChild(v);
        div.appendChild(s);
        grid.appendChild(div);
      });

      const tbody = document.getElementById("system-events-tbody");
      tbody.textContent = "";
      (data.events || []).forEach(function (ev) {
        const tr = document.createElement("tr");
        [String(ev.seq_id), ev.event_type, ev.aggregate_type, ev.status].forEach(function (txt) {
          const td = document.createElement("td");
          td.textContent = txt;
          tr.appendChild(td);
        });

        const tdCorr = document.createElement("td");
        const corrBtn = document.createElement("button");
        corrBtn.type = "button";
        corrBtn.className = "corr-link";
        corrBtn.textContent = String(ev.correlation_id).slice(0, 12) + "…";
        corrBtn.title = ev.correlation_id;
        corrBtn.addEventListener("click", function () {
          document.getElementById("sys-corr-filter").value = ev.correlation_id;
          loadSystemStats();
        });
        tdCorr.appendChild(corrBtn);
        tr.appendChild(tdCorr);

        const tdCaus = document.createElement("td");
        tdCaus.className = "mono-muted";
        tdCaus.textContent = ev.causation_id ? String(ev.causation_id).slice(0, 12) + "…" : "—";
        tr.appendChild(tdCaus);

        const tdCreated = document.createElement("td");
        tdCreated.className = "mono-muted";
        tdCreated.textContent = ev.created_at ? new Date(ev.created_at).toLocaleTimeString("ru-RU") : "—";
        tr.appendChild(tdCreated);

        tbody.appendChild(tr);
      });
    } catch (err) {
      showToast("Ошибка загрузки телеметрии: " + err.message, "error");
    }
  }

  async function checkSession() {
    const data = await apiFetch("/api/v1/auth/session");
    state.user = data.authenticated ? data.user : null;
    updateAuthUi();
  }

  async function doLogin(email, password) {
    try {
      const data = await apiFetch("/api/v1/auth/login", {
        method: "POST",
        body: { email: email, password: password },
      });
      state.user = data.user;
      updateAuthUi();
      showToast("Вход выполнен: " + state.user.full_name, "success");
      switchTab("optimize");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function doRegister(ev) {
    ev.preventDefault();
    try {
      const data = await apiFetch("/api/v1/auth/register", {
        method: "POST",
        body: {
          full_name: document.getElementById("reg-name").value.trim(),
          email: document.getElementById("reg-email").value.trim(),
          password: document.getElementById("reg-password").value,
        },
      });
      state.user = data.user;
      updateAuthUi();
      showToast("Аккаунт создан!", "success");
      switchTab("scenarios");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function doSaveProfile(ev) {
    ev.preventDefault();
    try {
      const updated = await apiFetch("/api/v1/auth/me", {
        method: "PATCH",
        body: {
          full_name: document.getElementById("prof-name").value.trim(),
          default_normalization: document.getElementById("prof-norm").value,
          default_mode: document.getElementById("prof-mode").value,
        },
      });
      state.user = updated;
      updateAuthUi();
      showToast("Настройки сохранены", "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function doLogout() {
    try {
      await apiFetch("/api/v1/auth/logout", { method: "POST" });
    } catch (_err) {
      // clear local state anyway
    }
    state.user = null;
    state.activeScenarioId = null;
    state.activeRun = null;
    document.getElementById("results-section").classList.add("hidden");
    document.getElementById("results-empty-state").classList.remove("hidden");
    updateAuthUi();
    showToast("Вы вышли из системы", "warning");
  }

  async function triggerDownload(url, fallbackFilename) {
    try {
      const resp = await fetch(url, { credentials: "same-origin" });
      if (!resp.ok) throw new Error("Не удалось скачать файл (" + resp.status + ")");
      const blob = await resp.blob();
      const objUrl = window.URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = objUrl;
      link.download = fallbackFilename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(function () { window.URL.revokeObjectURL(objUrl); }, 1000);
      showToast("Файл " + fallbackFilename + " скачан", "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  function bindEvents() {
    document.querySelectorAll(".nav-tab").forEach(function (btn) {
      btn.addEventListener("click", function () { switchTab(btn.getAttribute("data-tab")); });
    });
    document.getElementById("btn-account-tab").addEventListener("click", function () { switchTab("profile"); });
    document.getElementById("btn-go-login").addEventListener("click", function () { switchTab("profile"); });

    document.getElementById("btn-quick-analyst").addEventListener("click", function () {
      doLogin("analyst@cloud-dss.local", "AnalystPassword123!");
    });
    document.getElementById("btn-quick-admin").addEventListener("click", function () {
      doLogin("admin@cloud-dss.local", "AdminPassword123!");
    });

    document.getElementById("hc-min-sla").addEventListener("input", function () {
      updateHcSlaHint();
      updateAccordionSummaries();
    });
    ["hc-max-cost", "hc-min-vcpu", "hc-min-ram", "hc-min-nvme", "hc-max-latency", "hc-min-network", "hc-min-security", "hc-regions", "hc-fz152", "hc-ha"].forEach(function (id) {
      document.getElementById(id).addEventListener("change", updateAccordionSummaries);
    });

    document.getElementById("opt-mode").addEventListener("change", syncModeConstraints);
    document.getElementById("opt-alpha").addEventListener("input", function (ev) {
      document.getElementById("opt-alpha-val").textContent = Number(ev.target.value).toFixed(2);
      updateAccordionSummaries();
    });

    document.getElementById("btn-save-scenario").addEventListener("click", async function () {
      try {
        const saved = await saveCurrentScenario();
        if (saved) showToast("Сценарий сохранён", "success");
      } catch (err) {
        showToast(err.message, "error");
      }
    });
    document.getElementById("btn-run-optimize").addEventListener("click", runOptimizationFlow);
    document.getElementById("btn-apply-relaxation").addEventListener("click", applyElasticRelaxationAndRecalculate);

    document.getElementById("btn-export-lp").addEventListener("click", function () {
      if (state.activeRun) {
        triggerDownload("/api/v1/runs/" + state.activeRun.id + "/export.lp", "run_" + state.activeRun.id + ".lp");
      }
    });
    document.getElementById("btn-export-json").addEventListener("click", function () {
      if (state.activeRun) {
        triggerDownload("/api/v1/runs/" + state.activeRun.id + "/export.json", "run_" + state.activeRun.id + ".json");
      }
    });

    ["cat-filter-provider", "cat-filter-region", "cat-filter-fz152", "cat-filter-pareto"].forEach(function (id) {
      document.getElementById(id).addEventListener("change", loadCatalog);
    });
    document.getElementById("cat-filter-search").addEventListener("input", loadCatalog);
    document.getElementById("btn-compare-servers").addEventListener("click", openServerComparePanel);
    document.getElementById("btn-close-compare").addEventListener("click", function () {
      document.getElementById("server-compare-panel").classList.add("hidden");
    });
    document.getElementById("btn-open-add-server").addEventListener("click", openServerFormForCreate);
    document.getElementById("btn-cancel-server-form").addEventListener("click", function () {
      document.getElementById("admin-server-form-wrap").classList.add("hidden");
    });
    document.getElementById("admin-server-form").addEventListener("submit", submitServerForm);

    document.getElementById("btn-refresh-scenarios").addEventListener("click", loadScenarios);
    document.getElementById("btn-refresh-system").addEventListener("click", loadSystemStats);

    document.getElementById("login-form").addEventListener("submit", function (ev) {
      ev.preventDefault();
      doLogin(document.getElementById("login-email").value.trim(), document.getElementById("login-password").value);
    });
    document.getElementById("btn-demo-analyst").addEventListener("click", function () {
      doLogin("analyst@cloud-dss.local", "AnalystPassword123!");
    });
    document.getElementById("btn-demo-admin").addEventListener("click", function () {
      doLogin("admin@cloud-dss.local", "AdminPassword123!");
    });
    document.getElementById("register-form").addEventListener("submit", doRegister);
    document.getElementById("profile-form").addEventListener("submit", doSaveProfile);
    document.getElementById("btn-logout").addEventListener("click", doLogout);
  }

  async function init() {
    renderGoalsList();
    bindEvents();
    await loadPresets();
    await checkSession();
  }

  document.addEventListener("DOMContentLoaded", init);
  window.CloudDssEscapeHtml = escapeHtml;
})();
