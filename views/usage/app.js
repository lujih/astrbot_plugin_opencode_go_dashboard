/* OpenCode Go quota & usage dashboard — AstrBot plugin page (target: plugin_page).
 *
 * Data: GET <plugin>/dashboard (server side owns the API key). Sections degrade
 * independently: Go quota windows, workspace/credential and the 7/30-day usage
 * export. Open with `?mock=1` for a local design preview and `?mock=error` for
 * the error state.
 */

const bridge = window.AstrBotPluginView;
const params = new URLSearchParams(window.location.search);
const MOCK_MODE = params.has("mock");
const MOCK_ERROR = params.get("mock") === "error";
const AUTO_REFRESH_MS = 60 * 1000;
const STORAGE_RANGE = "ocp.range";
const RANGE_OPTIONS = [
  ["7d", "7 天"],
  ["30d", "30 天"],
];

const STATUS_TEXT = {
  idle: "等待加载",
  ok: "额度正常",
  warn: "部分额度偏高",
  danger: "额度紧张或已限流",
  error: "加载失败",
};

const QUOTA_RULES = {
  rolling: "5 小时窗口 = 月度额度的 20%，从首次使用额度起计 5 小时",
  weekly: "每周窗口 = 月度额度的 50%，周一 00:00 UTC 重置",
  monthly: "月度额度按账单周期重置",
};

const state = {
  data: null,
  range: safeStorageGet(STORAGE_RANGE, "7d"),
  loading: false,
  pendingLoad: null,
};

if (!RANGE_OPTIONS.some(([value]) => value === state.range)) state.range = "7d";

const els = {
  title: document.getElementById("page-title"),
  sub: document.getElementById("page-sub"),
  status: document.getElementById("status-dot"),
  refresh: document.getElementById("refresh"),
  message: document.getElementById("message"),
  updated: document.getElementById("updated"),
  windows: document.getElementById("windows"),
  rangeSwitch: document.getElementById("range-switch"),
  exportBody: document.getElementById("export-body"),
  exportEmpty: document.getElementById("export-empty"),
  stats: document.getElementById("stats"),
  chart: document.getElementById("chart"),
  chartMeta: document.getElementById("chart-meta"),
  topModels: document.getElementById("top-models"),
  topMeta: document.getElementById("top-meta"),
  exportFootnote: document.getElementById("export-footnote"),
  warningsSection: document.getElementById("warnings-section"),
  warnings: document.getElementById("warnings"),
};

function safeStorageGet(key, fallback) {
  try {
    return window.localStorage.getItem(key) || fallback;
  } catch (err) {
    return fallback;
  }
}

function safeStorageSet(key, value) {
  try {
    window.localStorage.setItem(key, value);
  } catch (err) {
    /* ignore */
  }
}

/* ------------------------------------------------------------- formatting */
const numberFormatter = new Intl.NumberFormat("zh-CN");

function fmtInt(value) {
  return numberFormatter.format(Math.round(Number(value) || 0));
}

function fmtCompact(value) {
  const v = Number(value) || 0;
  if (v >= 1e9) return `${(v / 1e9).toFixed(1)}B`;
  if (v >= 1e6) return `${(v / 1e6).toFixed(v >= 1e7 ? 0 : 1)}M`;
  if (v >= 1e3) return `${(v / 1e3).toFixed(v >= 1e4 ? 0 : 1)}K`;
  return String(Math.round(v));
}


function fmtUsd(value) {
  const v = Number(value) || 0;
  if (v === 0) return "0.00";
  if (Math.abs(v) < 0.01) return v.toFixed(4);
  return v.toFixed(2);
}


function formatReset(iso, now = Date.now()) {
  if (!iso) return "";
  const target = Date.parse(iso);
  if (Number.isNaN(target)) return "";
  const diff = target - now;
  if (diff <= 0) return "即将重置";
  const minutes = Math.round(diff / 60000);
  if (minutes < 60) return `${Math.max(1, minutes)} 分钟后重置`;
  const hours = Math.round(diff / 3600000);
  if (hours < 48) return `${hours} 小时后重置`;
  return `${Math.round(diff / 86400000)} 天后重置`;
}

function formatClock(iso) {
  const date = iso ? new Date(iso) : new Date();
  const valid = !Number.isNaN(date.getTime());
  const when = valid ? date : new Date();
  return `${String(when.getHours()).padStart(2, "0")}:${String(when.getMinutes()).padStart(2, "0")}`;
}

function formatDay(day) {
  if (typeof day !== "string" || day.length < 10) return "";
  return day.slice(5);
}

function levelFor(window) {
  const pct = Number(window.percent) || 0;
  if (window.rate_limited || pct >= 90) return "danger";
  if (pct >= 70) return "warn";
  return "normal";
}

/* ------------------------------------------------------------------ utils */
function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function clear(node) {
  node.replaceChildren();
}

function setStatus(kind) {
  els.status.dataset.status = kind;
  els.status.title = STATUS_TEXT[kind] || kind;
}

function showBanner(text) {
  els.message.textContent = text;
  els.message.hidden = false;
}

function hideBanner() {
  els.message.hidden = true;
  els.message.textContent = "";
}

function showEmpty(node, text) {
  node.textContent = text;
  node.hidden = false;
}

function hideEmpty(node) {
  node.hidden = true;
  node.textContent = "";
}

function renderPills(container, options, active, onSelect) {
  clear(container);
  for (const [value, label] of options) {
    const btn = el("button", "ocp-seg-btn", label);
    btn.type = "button";
    btn.setAttribute("aria-pressed", value === active ? "true" : "false");
    btn.addEventListener("click", () => {
      if (value !== active) onSelect(value);
    });
    container.appendChild(btn);
  }
}

/* ------------------------------------------------------------- mock data */
function buildMock() {
  const rangeKey = state.range === "30d" ? "30d" : "7d";
  const dayCount = rangeKey === "30d" ? 30 : 7;
  const now = new Date();
  const days = [];
  const totals = { requests: 0, input_tokens: 0, output_tokens: 0, cache_read_tokens: 0, cache_write_tokens: 0, cache_tokens: 0, cost_usd: 0 };
  for (let i = dayCount - 1; i >= 0; i -= 1) {
    const date = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() - i));
    const day = date.toISOString().slice(0, 10);
    const wave = 0.65 + ((i * 7) % 5) / 10;
    const requests = Math.round(138 * wave);
    const input = Math.round(214000 * wave);
    const output = Math.round(26000 * wave);
    const cacheRead = Math.round(92000 * wave);
    const cacheWrite = Math.round(23000 * wave);
    const cache = cacheRead + cacheWrite;
    const cost = Number((requests * 0.0024 * wave).toFixed(4));
    const row = {
      day,
      requests,
      input_tokens: input,
      output_tokens: output,
      cache_read_tokens: cacheRead,
      cache_write_tokens: cacheWrite,
      cache_tokens: cache,
      cost_usd: cost,
    };
    days.push(row);
    totals.requests += requests;
    totals.input_tokens += input;
    totals.output_tokens += output;
    totals.cache_read_tokens += cacheRead;
    totals.cache_write_tokens += cacheWrite;
    totals.cache_tokens += cache;
    totals.cost_usd += cost;
  }
  totals.cost_usd = Number(totals.cost_usd.toFixed(4));

  const modelDefs = [
    ["deepseek-v4.1-flash", "opencode-go", 0.56],
    ["glm-5.3-flash", "opencode-go", 0.27],
    ["gpt-6-luna", "opencode-go", 0.17],
  ];
  const topModels = modelDefs.map(([model, provider, share]) => ({
    provider,
    model,
    requests: Math.round(totals.requests * share),
    input_tokens: Math.round(totals.input_tokens * share),
    output_tokens: Math.round(totals.output_tokens * share),
    cache_read_tokens: Math.round(totals.cache_read_tokens * share),
    cache_write_tokens: Math.round(totals.cache_write_tokens * share),
    cache_tokens: Math.round(totals.cache_tokens * share),
    cost_usd: Number((totals.cost_usd * share).toFixed(4)),
    share,
    share_basis: "cost",
  }));
  return {
    generated_at: new Date().toISOString(),
    range: rangeKey,
    usage: {
      usable: true,
      cached: false,
      fetched_at: new Date().toISOString(),
      windows: [
        { key: "rolling", label: "5 小时", percent: 37, status: "ok", rate_limited: false, resets_at: new Date(Date.now() + 2 * 3600e3).toISOString() },
        { key: "weekly", label: "每周", percent: 19, status: "ok", rate_limited: false, resets_at: new Date(Date.now() + 6 * 86400e3).toISOString() },
        { key: "monthly", label: "每月", percent: 82, status: "ok", rate_limited: false, resets_at: new Date(Date.now() + 8 * 86400e3).toISOString() },
      ],
    },
    usage_export: {
      available: true,
      reason: null,
      range: rangeKey,
      from: days[0].day,
      to: days[days.length - 1].day,
      days,
      totals,
      top_models: topModels,
      other: { count: 3, requests: 0, cost_usd: 0 },
      fetched_at: new Date().toISOString(),
    },

  };
}

/* ------------------------------------------------------------- rendering */

function renderUsage(usage) {
  clear(els.windows);
  const windows = Array.isArray(usage && usage.windows) ? usage.windows : [];
  if (!windows.length) {
    const reason = usage && usage.reason ? usage.reason : "未返回可用额度窗口，请到 OpenCode Console 查看。";
    els.windows.appendChild(el("p", "ocp-empty", reason));
    els.updated.textContent = "尚未更新";
    els.updated.title = "";
    return;
  }
  for (const item of windows) {
    const pct = Math.min(100, Math.max(0, Math.round(Number(item.percent) || 0)));
    const level = levelFor({ ...item, percent: pct });
    const card = el("article", "ocp-window");
    const row = el("div", "ocp-row");
    const label = el("span", "ocp-label", item.label || item.key || "额度");
    if (QUOTA_RULES[item.key]) label.title = QUOTA_RULES[item.key];
    if (item.rate_limited) label.appendChild(el("span", "ocp-badge", "已限流"));
    const reset = el("span", "ocp-reset", formatReset(item.resets_at));
    if (item.resets_at && !Number.isNaN(Date.parse(item.resets_at))) {
      reset.title = `重置时间：${new Date(item.resets_at).toLocaleString()}`;
    }
    const percent = el("span", "ocp-percent", `${pct}%`);
    row.append(label, reset, percent);
    const bar = el("div", "ocp-bar");
    bar.setAttribute("role", "progressbar");
    bar.setAttribute("aria-valuemin", "0");
    bar.setAttribute("aria-valuemax", "100");
    bar.setAttribute("aria-valuenow", String(pct));
    bar.setAttribute("aria-label", `${item.label || item.key} 已用 ${pct}%`);
    const fill = el("span", `ocp-fill${level === "warn" ? " is-warn" : level === "danger" ? " is-danger" : ""}`);
    fill.style.width = `${pct}%`;
    bar.appendChild(fill);
    card.append(row, bar);
    els.windows.appendChild(card);
  }
  els.updated.textContent = `更新于 ${formatClock(usage.fetched_at)}${usage.cached ? "（缓存）" : ""}`;
  els.updated.title = usage.fetched_at ? `服务器时间：${usage.fetched_at}` : "";
}

function renderStats(totals, rangeInfo) {
  clear(els.stats);
  const t = totals || {
    requests: 0,
    input_tokens: 0,
    output_tokens: 0,
    cache_read_tokens: 0,
    cache_write_tokens: 0,
    cost_usd: 0,
  };
  const dayCount = rangeInfo && rangeInfo.days ? rangeInfo.days.length : 0;
  const cacheRead = Number(t.cache_read_tokens) || 0;
  const cacheWrite = Number(t.cache_write_tokens) || 0;
  const defs = [
    ["请求数", fmtInt(t.requests), dayCount ? `日均 ${fmtInt(t.requests / dayCount)} 次` : ""],
    ["输入 Tokens", fmtCompact(t.input_tokens), `缓存读 ${fmtCompact(cacheRead)} · 写 ${fmtCompact(cacheWrite)}`],
    ["输出 Tokens", fmtCompact(t.output_tokens), `共 ${fmtCompact(t.input_tokens + t.output_tokens + cacheRead + cacheWrite)} tokens`],
    ["估算成本", `$${fmtUsd(t.cost_usd)}`, `${rangeInfo ? `${rangeInfo.from} ~ ${rangeInfo.to}` : ""}`],
  ];
  for (const [label, value, sub] of defs) {
    const tile = el("div", "ocp-stat");
    tile.append(el("span", "ocp-stat-label", label), el("span", "ocp-stat-value", value));
    if (sub) tile.appendChild(el("span", "ocp-stat-sub", sub));
    els.stats.appendChild(tile);
  }
}

function renderChart(exportInfo) {
  clear(els.chart);
  const days = Array.isArray(exportInfo.days) ? exportInfo.days : [];
  const totals = exportInfo.totals || {};
  const useCost = Number(totals.cost_usd) > 0;
  const metric = useCost ? "cost_usd" : "requests";
  const metricLabel = useCost ? "成本（USD）" : "请求数";
  if (!days.length) {
    els.chartMeta.textContent = `每日${metricLabel}`;
    els.chart.appendChild(el("div", "ocp-chart-empty", "该时间段暂无每日用量"));
    return;
  }
  const values = days.map((d) => Number(d[metric]) || 0);
  const max = Math.max(...values, 0);
  if (max <= 0) {
    els.chart.appendChild(el("div", "ocp-chart-empty", "该时间段暂无每日用量"));
    return;
  }
  els.chartMeta.textContent = `每日${metricLabel} · 峰值 ${useCost ? `$${fmtUsd(max)}` : fmtInt(max)}`;
  const labelEvery = Math.max(1, Math.ceil(days.length / 7));
  days.forEach((day, index) => {
    const value = values[index];
    const col = el("div", `ocp-chart-col${value <= 0 ? " is-zero" : ""}`);
    const height = value > 0 ? Math.max(3, Math.round((value / max) * 100)) : 0;
    const bar = el("div", "ocp-chart-bar");
    bar.style.height = `${height}%`;
    col.appendChild(bar);
    const detail = [
      day.day,
      `请求 ${fmtInt(day.requests)}`,
      `输入 ${fmtCompact(day.input_tokens)}`,
      `输出 ${fmtCompact(day.output_tokens)}`,
      `缓存读 ${fmtCompact(day.cache_read_tokens)} · 写 ${fmtCompact(day.cache_write_tokens)}`,
      `成本 $${fmtUsd(day.cost_usd)}`,
    ].join(" · ");
    col.title = detail;
    col.setAttribute("aria-label", detail);
    if (index % labelEvery === 0 || index === days.length - 1) {
      const label = el("span", "ocp-chart-label", formatDay(day.day));
      col.appendChild(label);
    }
    els.chart.appendChild(col);
  });
}

function renderTopModels(exportInfo) {
  clear(els.topModels);
  const models = Array.isArray(exportInfo.top_models) ? exportInfo.top_models : [];
  const totals = exportInfo.totals || {};
  const costBasis = Number(totals.cost_usd) > 0;
  els.topMeta.textContent = costBasis ? "按成本排序" : "按请求数排序";
  if (!models.length) {
    els.topModels.appendChild(el("p", "ocp-empty", "该时间段暂无模型用量。"));
    return;
  }
  models.forEach((model, index) => {
    const share = Math.max(0, Math.min(1, Number(model.share) || 0));
    const row = el("div", "ocp-top-row");
    row.appendChild(el("span", "ocp-top-rank", String(index + 1)));
    const main = el("div", "ocp-top-main");
    const nameRow = el("div", "ocp-top-name");
    nameRow.append(el("span", "ocp-top-model", model.model || "未知模型"));
    if (model.provider) nameRow.appendChild(el("span", "ocp-provider", model.provider));
    main.appendChild(nameRow);
    const bar = el("div", "ocp-top-bar");
    const fill = el("span", "ocp-top-fill");
    fill.style.width = `${Math.round(share * 100)}%`;
    bar.appendChild(fill);
    main.appendChild(bar);
    const value = el("div", "ocp-top-value");
    if (costBasis) {
      value.appendChild(el("span", "", `$${fmtUsd(model.cost_usd)}`));
      const sub = el("span", "ocp-top-sub", `${fmtInt(model.requests)} 次 · ${fmtCompact(model.input_tokens + model.output_tokens)} tok`);
      value.appendChild(sub);
    } else {
      value.appendChild(el("span", "", `${fmtInt(model.requests)} 次`));
      const sub = el("span", "ocp-top-sub", `${fmtCompact(model.input_tokens + model.output_tokens)} tok`);
      value.appendChild(sub);
    }
    row.append(main, value);
    els.topModels.appendChild(row);
  });
  const other = exportInfo.other || {};
  if (Number(other.count) > 0) {
    const text = `其他 ${other.count} 个模型：${fmtInt(other.requests)} 次 · $${fmtUsd(other.cost_usd)}`;
    els.topModels.appendChild(el("p", "ocp-top-other", text));
  }
}

function renderExport(exportInfo) {
  const info = exportInfo || {};
  if (!info.available) {
    els.exportBody.hidden = true;
    els.exportFootnote.hidden = true;
    showEmpty(els.exportEmpty, `用量导出不可用：${info.reason || "未知原因"}`);
    return;
  }
  els.exportBody.hidden = false;
  els.exportFootnote.hidden = false;
  hideEmpty(els.exportEmpty);
  renderStats(info.totals, info);
  renderChart(info);
  renderTopModels(info);
}

function renderWarnings(warnings) {
  clear(els.warnings);
  const list = Array.isArray(warnings) ? warnings.filter(Boolean) : [];
  els.warningsSection.hidden = list.length === 0;
  if (!list.length) return;
  els.warnings.appendChild(el("span", "ocp-warnings-title", "数据提示"));
  for (const item of list) els.warnings.appendChild(el("span", "ocp-warning-item", `· ${item}`));
}

function computeStatus(data) {
  if (!data) return "idle";
  let kind = "ok";
  if (!data.usage || !data.usage.usable) kind = "warn";
  const windows = (data.usage && data.usage.windows) || [];
  if (windows.some((w) => w.rate_limited || (Number(w.percent) || 0) >= 90)) kind = "danger";
  else if (windows.some((w) => (Number(w.percent) || 0) >= 70) && kind === "ok") kind = "warn";
  return kind;
}

function render(data) {
  renderUsage(data.usage);
  renderExport(data.usage_export);
  renderWarnings(data.warnings);
  setStatus(computeStatus(data));
}

/* ---------------------------------------------------------------- loading */
async function load(force) {
  if (state.loading) {
    // Remember the latest intent: a range change or refresh happened mid-flight.
    state.pendingLoad = {
      force: Boolean((state.pendingLoad && state.pendingLoad.force) || force),
    };
    return;
  }
  state.loading = true;
  els.refresh.disabled = true;
  els.refresh.textContent = "刷新中…";
  hideBanner();
  if (!state.data) {
    els.updated.textContent = "加载中…";
    setStatus("idle");
  }
  const requestRange = state.range;
  let stale = false;
  try {
    let data;
    if (MOCK_MODE) {
      await new Promise((resolve) => setTimeout(resolve, 160));
      if (MOCK_ERROR) throw new Error("模拟错误：OpenCode 返回 HTTP 429，请稍后重试");
      data = buildMock();
    } else {
      data = await bridge.apiGet("dashboard", {
        range: requestRange,
        refresh: force ? 1 : 0,
      });
    }
    if (!data || typeof data !== "object") throw new Error("返回数据格式异常");
    if (requestRange !== state.range) {
      // The user picked another range while this request was in flight; do not
      // render the old range under the new tab. Reload below instead.
      stale = true;
      state.pendingLoad = state.pendingLoad || { force: false };
    } else {
      state.data = data;
      render(data);
    }
  } catch (err) {
    if (requestRange === state.range) {
      setStatus("error");
      const detail = err && err.message ? err.message : "未知错误";
      showBanner(`额度看板加载失败：${detail}`);
    } else {
      state.pendingLoad = state.pendingLoad || { force: false };
    }
  } finally {
    state.loading = false;
    els.refresh.disabled = false;
    els.refresh.textContent = "刷新数据";
    const pending = state.pendingLoad;
    state.pendingLoad = null;
    if (pending && (pending.force || state.range !== requestRange || stale)) {
      load(pending.force);
    }
  }
}

function applyTheme(context) {
  const root = document.documentElement;
  if (context && typeof context.isDark === "boolean") {
    root.dataset.theme = context.isDark ? "dark" : "light";
  }
  const colors = (context && context.themeColors) || {};
  const mapping = {
    "--ocp-bg": colors.background,
    "--ocp-surface": colors.surface,
    "--ocp-text": colors["on-surface"],
    "--ocp-muted": colors.secondaryText,
    "--ocp-border": colors.border,
    "--ocp-primary": colors.primary,
    "--ocp-danger": colors.error,
  };
  for (const [name, value] of Object.entries(mapping)) {
    if (typeof value === "string" && value.trim()) root.style.setProperty(name, value);
  }
}

function bindSwitches() {
  const onRange = (value) => {
    state.range = value;
    safeStorageSet(STORAGE_RANGE, value);
    renderPills(els.rangeSwitch, RANGE_OPTIONS, state.range, onRange);
    load(false);
  };
  renderPills(els.rangeSwitch, RANGE_OPTIONS, state.range, onRange);
}

async function init() {
  els.refresh.addEventListener("click", () => load(true));
  bindSwitches();

  if (MOCK_MODE) {
    els.sub.textContent = "本地预览（mock 数据）· 5 小时 / 每周 / 每月额度与用量";
    applyTheme({ isDark: true });
  } else if (!bridge) {
    setStatus("error");
    showBanner("无法连接到 AstrBot 页面桥接，请从 WebUI 插件页打开此视图（本地预览请显式加 ?mock=1）。");
    return;
  } else {
    try {
      const context = await bridge.ready();
      applyTheme(context);
      if (context && context.pageTitle) {
        els.title.textContent = context.pageTitle;
        document.title = context.pageTitle;
      }
    } catch (err) {
      setStatus("error");
      showBanner("无法连接到 AstrBot 页面桥接，请从 WebUI 插件页打开此视图。");
      return;
    }
  }

  await load(false);

  window.setInterval(() => {
    if (!document.hidden && !MOCK_MODE) load(false);
  }, AUTO_REFRESH_MS);

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && !MOCK_MODE) load(false);
  });
}

init();
