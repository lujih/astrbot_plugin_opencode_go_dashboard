/* OpenCode Go quota & usage dashboard — AstrBot plugin page (target: plugin_page).
 *
 * "Quota Pulse / 极夜星图" night-theme rebuild. Pure vanilla JS + inline SVG.
 * Data: GET <plugin>/dashboard (server side owns the API key). Sections degrade
 * independently: Go quota windows (always live) and the 7/30-day usage export
 * (requires usage:read). Without export permission the chart falls back to the
 * live three-window used-% profile so there is never fabricated data.
 * Local preview: ?mock=1 (full data) or ?mock=error.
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
const METRIC_OPTIONS = [
  ["cost", "成本"],
  ["requests", "请求"],
  ["tokens", "Tokens"],
];

const STATUS_TEXT = {
  idle: "等待加载",
  ok: "额度充足",
  warn: "额度偏低",
  danger: "额度紧张或已限流",
  error: "加载失败",
};

const QUOTA_RULES = {
  rolling: "5 小时窗口 = 月度额度的 20%，从首次使用额度起计 5 小时",
  weekly: "每周窗口 = 月度额度的 50%，周一 00:00 UTC 重置",
  monthly: "月度额度按账单周期重置",
};

/* ring geometry mirrors quota_card.py: inner=5h, middle=weekly, outer=monthly */
const RING_SPECS = [
  { key: "rolling", label: "5 小时", radius: 76, width: 12, color: "#58a6ff", light: "#79c0ff" },
  { key: "weekly", label: "每周", radius: 106, width: 12, color: "#a371f7", light: "#bc8cff" },
  { key: "monthly", label: "每月", radius: 136, width: 12, color: "#3fb950", light: "#56d364" },
];
const SPEC_BY_KEY = Object.fromEntries(RING_SPECS.map((s) => [s.key, s]));
const WARN_COLOR = { main: "#d29922", light: "#e3b341" };
const DANGER_COLOR = { main: "#f85149", light: "#ff7b72" };

const state = {
  data: null,
  range: safeStorageGet(STORAGE_RANGE, "7d"),
  dailyMetric: "cost",
  loading: false,
  pendingLoad: null,
};
if (!RANGE_OPTIONS.some(([value]) => value === state.range)) state.range = "7d";

const els = {
  title: document.getElementById("page-title"),
  sub: document.getElementById("page-sub"),
  status: document.getElementById("status-dot"),
  statusText: document.getElementById("status-text"),
  refresh: document.getElementById("refresh"),
  refreshLabel: document.querySelector("#refresh span"),
  message: document.getElementById("message"),
  updated: document.getElementById("updated"),
  windows: document.getElementById("windows"),
  rangeSwitch: document.getElementById("range-switch"),
  chart: document.getElementById("chart"),
  chartTitle: document.getElementById("chart-title"),
  chartSub: document.getElementById("chart-sub"),
  chartMeta: document.getElementById("chart-meta"),
  forecastRate: document.getElementById("forecast-rate"),
  dailyChart: document.getElementById("daily-chart"),
  metricSwitch: document.getElementById("metric-switch"),
  exportBody: document.getElementById("export-body"),
  exportEmpty: document.getElementById("export-empty"),
  exportEmptyText: document.getElementById("export-empty-text"),
  stats: document.getElementById("stats"),
  topModels: document.getElementById("top-models"),
  topMeta: document.getElementById("top-meta"),
  topBasis: document.getElementById("top-basis"),
  warningsSection: document.getElementById("warnings-section"),
  warnings: document.getElementById("warnings"),
};

/* ------------------------------------------------------------- utilities */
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

const numberFormatter = new Intl.NumberFormat("zh-CN");
const intFormatter = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 });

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
  if (Math.abs(v) < 1) return v.toFixed(3);
  return v.toFixed(2);
}
function fmtPct(value) {
  const v = Math.max(0, Math.min(100, Number(value) || 0));
  return Number.isInteger(Math.round(v * 10) / 10) ? String(Math.round(v)) : v.toFixed(1);
}
function clampPct(value) {
  return Math.max(0, Math.min(100, Number(value) || 0));
}
function levelFor(window) {
  const pct = clampPct(window.percent);
  if (window.rate_limited || window.status === "rate-limited" || pct >= 90) return "danger";
  if (pct >= 70) return "warn";
  return "ok";
}
function ringPalette(spec, window) {
  const level = levelFor(window);
  if (level === "danger") return DANGER_COLOR;
  if (level === "warn") return WARN_COLOR;
  return { main: spec.color, light: spec.light };
}
function formatReset(iso, now = Date.now()) {
  if (!iso) return "重置时间未知";
  const target = Date.parse(iso);
  if (Number.isNaN(target)) return "重置时间未知";
  const diff = target - now;
  if (diff <= 0) return "即将重置";
  const totalMinutes = Math.max(1, Math.round(diff / 60000));
  if (totalMinutes < 60) return `${totalMinutes} 分钟后重置`;
  const days = Math.floor(totalMinutes / 1440);
  const rem = totalMinutes % 1440;
  const hours = Math.floor(rem / 60);
  const minutes = rem % 60;
  if (days > 0) {
    return hours > 0 ? `${days} 天 ${hours} 小时后重置` : `${days} 天后重置`;
  }
  return minutes > 0 ? `${hours} 小时 ${minutes} 分后重置` : `${hours} 小时后重置`;
}
function formatClock(iso) {
  const date = iso ? new Date(iso) : new Date();
  const valid = !Number.isNaN(date.getTime());
  const when = valid ? date : new Date();
  return when.toLocaleTimeString("zh-CN", { hour12: false });
}
function formatDay(day) {
  if (typeof day !== "string") return "";
  const [, m, d] = day.split("-");
  if (!m || !d) return day;
  return `${Number(m)}/${Number(d)}`;
}
function niceAxis(maxValue) {
  if (!(maxValue > 0)) return { top: 1, ticks: [0, 0.25, 0.5, 0.75, 1] };
  const target = maxValue * 1.16;
  const rough = target / 4;
  const mag = 10 ** Math.floor(Math.log10(rough));
  let step = mag * 10;
  for (const m of [1, 2, 2.5, 5, 10]) {
    if (m * mag >= rough) { step = m * mag; break; }
  }
  const top = Math.ceil(target / step) * step;
  const ticks = [];
  for (let v = 0; v <= top + step * 1e-6; v += step) ticks.push(v);
  return { top, ticks };
}
function shiftMonthUtc(date, months) {
  const total = date.getUTCFullYear() * 12 + date.getUTCMonth() + months;
  const year = Math.floor(total / 12);
  const month = total % 12;
  const lastDay = new Date(Date.UTC(year, month + 1, 0)).getUTCDate();
  const out = new Date(date.getTime());
  out.setUTCFullYear(year, month, Math.min(date.getUTCDate(), lastDay));
  return out;
}
/**
 * JS mirror of core.usage_forecast(), used for mock data and as a fallback.
 * Real dashboard responses now include a server-computed `forecast` that also
 * uses the full 90-day export rows.
 */
function computeForecast(windows, rows, nowMs = Date.now()) {
  const monthly = (windows || []).find((w) => w && w.key === "monthly");
  if (!monthly || !monthly.resets_at) return null;
  const reset = new Date(monthly.resets_at);
  if (Number.isNaN(reset.getTime())) return null;
  const start = shiftMonthUtc(reset, -1);
  const now = new Date(Math.max(start.getTime(), Math.min(nowMs, reset.getTime())));
  const elapsedDays = Math.max(0, (now - start) / 86400000);
  const remainingDays = Math.max(0, (reset - now) / 86400000);
  const current = Number(monthly.percent) || 0;
  const rawRate = elapsedDays > 0 ? current / elapsedDays : 0;
  const dailyRate = Math.round((rawRate + Number.EPSILON) * 10) / 10;
  const projected = current + dailyRate * remainingDays;
  const actual = [{ t: start.toISOString(), value: 0 }];
  const startDay = start.toISOString().slice(0, 10);
  const nowDay = now.toISOString().slice(0, 10);
  const byDay = new Map();
  for (const r of rows || []) {
    if (!r || typeof r.day !== "string") continue;
    const dayStr = r.day.slice(0, 10);
    const cost = Number(r.cost_usd) || 0;
    if (dayStr < startDay || dayStr > nowDay || cost <= 0) continue;
    byDay.set(dayStr, (byDay.get(dayStr) || 0) + cost);
  }
  let totalCost = 0;
  for (const v of byDay.values()) totalCost += v;
  if (totalCost > 0 && current > 0) {
    let cumulative = 0;
    for (const dayStr of [...byDay.keys()].sort()) {
      cumulative += byDay.get(dayStr);
      const [y, m, d] = dayStr.split("-").map(Number);
      const dayEnd = Date.UTC(y, m - 1, d + 1);
      const stamp = Math.min(dayEnd, now.getTime());
      if (stamp <= start.getTime()) continue;
      const value = Math.min(current, current * cumulative / totalCost);
      const iso = new Date(stamp).toISOString();
      if (actual.length && actual[actual.length - 1].t === iso) actual[actual.length - 1].value = Math.round(value * 1000) / 1000;
      else actual.push({ t: iso, value: Math.round(value * 1000) / 1000 });
    }
  }
  if (actual.length && actual[actual.length - 1].t === now.toISOString()) actual[actual.length - 1].value = current;
  else actual.push({ t: now.toISOString(), value: current });
  return {
    current_percent: current, cycle_start: start.toISOString(), reset_at: reset.toISOString(), now: now.toISOString(),
    cycle_days: (reset - start) / 86400000, elapsed_days: elapsedDays, remaining_days: remainingDays,
    raw_daily_rate: rawRate, daily_rate: dailyRate, projected_percent: Math.round(projected * 100) / 100,
    actual, forecast: [{ t: now.toISOString(), value: current }, { t: reset.toISOString(), value: Math.round(projected * 100) / 100 }],
  };
}
function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}
function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
}
function setStatus(kind) {
  const k = kind in STATUS_TEXT ? kind : "idle";
  els.status.dataset.status = k;
  els.statusText.textContent = STATUS_TEXT[k];
  els.status.title = STATUS_TEXT[k];
}
function showBanner(text) {
  els.message.textContent = text;
  els.message.hidden = false;
}
function hideBanner() {
  els.message.hidden = true;
  els.message.textContent = "";
}
function hideEmpty(node) {
  node.hidden = true;
}

/* --------------------------------------------------------------- mock */
function buildMock() {
  const rangeKey = state.range === "30d" ? "30d" : "7d";
  const dayCount = rangeKey === "30d" ? 30 : 7;
  const now = new Date();
  const days = [];
  const totals = { requests: 0, input_tokens: 0, output_tokens: 0, cache_read_tokens: 0, cache_write_tokens: 0, cache_tokens: 0, cost_usd: 0 };
  for (let i = dayCount - 1; i >= 0; i -= 1) {
    const date = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() - i));
    const day = date.toISOString().slice(0, 10);
    const wave = 0.58 + ((i * 7) % 5) / 11 + (i % 3) * 0.06;
    const requests = Math.round(138 * wave);
    const input = Math.round(214000 * wave);
    const output = Math.round(26000 * wave);
    const cacheRead = Math.round(92000 * wave);
    const cacheWrite = Math.round(23000 * wave);
    const cache = cacheRead + cacheWrite;
    const cost = Number((requests * 0.0024 * wave).toFixed(4));
    const row = { day, requests, input_tokens: input, output_tokens: output, cache_read_tokens: cacheRead, cache_write_tokens: cacheWrite, cache_tokens: cache, cost_usd: cost };
    days.push(row);
    totals.requests += requests; totals.input_tokens += input; totals.output_tokens += output;
    totals.cache_read_tokens += cacheRead; totals.cache_write_tokens += cacheWrite;
    totals.cache_tokens += cache; totals.cost_usd += cost;
  }
  totals.cost_usd = Number(totals.cost_usd.toFixed(4));
  const modelDefs = [
    ["deepseek-v4.1-flash", "opencode-go", 0.56],
    ["glm-5.3-flash", "opencode-go", 0.27],
    ["gpt-6-luna", "opencode-go", 0.11],
    ["qwen3.8-coder", "opencode-go", 0.06],
  ];
  const topModels = modelDefs.map(([model, provider, share]) => ({
    provider, model,
    requests: Math.round(totals.requests * share), input_tokens: Math.round(totals.input_tokens * share),
    output_tokens: Math.round(totals.output_tokens * share), cache_read_tokens: Math.round(totals.cache_read_tokens * share),
    cache_write_tokens: Math.round(totals.cache_write_tokens * share), cache_tokens: Math.round(totals.cache_tokens * share),
    cost_usd: Number((totals.cost_usd * share).toFixed(4)), share, share_basis: "cost",
  }));
  const windows = [
    { key: "rolling", label: "5 小时", percent: 37, status: "ok", rate_limited: false, resets_at: new Date(Date.now() + (2 * 60 + 12) * 60e3).toISOString() },
    { key: "weekly", label: "每周", percent: 24, status: "ok", rate_limited: false, resets_at: new Date(Date.now() + (4 * 86400 + 23 * 3600) * 1000).toISOString() },
    { key: "monthly", label: "每月", percent: 46, status: "ok", rate_limited: false, resets_at: new Date(Date.now() + 8.5 * 86400e3).toISOString() },
  ];
  // The forecast's actual leg needs cost rows covering the whole monthly cycle,
  // not just the selected 7/30-day export window.  Keep its own synthetic rows
  // so `?mock=1` shows a smooth cumulative curve instead of a last-minute kink.
  const monthlyReset = new Date(windows[2].resets_at);
  const cycleStart = shiftMonthUtc(monthlyReset, -1);
  const cycleRows = [];
  const firstDay = new Date(Date.UTC(cycleStart.getUTCFullYear(), cycleStart.getUTCMonth(), cycleStart.getUTCDate()));
  const lastDay = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate()));
  let cycleIndex = 0;
  for (let d = firstDay; d <= lastDay; d = new Date(d.getTime() + 86400e3)) {
    const costUsd = Math.max(0.2, 0.86 + 0.12 * Math.sin(cycleIndex * 0.9 + 0.5) + 0.05 * Math.cos(cycleIndex * 0.37));
    cycleRows.push({ day: d.toISOString().slice(0, 10), cost_usd: Number(costUsd.toFixed(4)) });
    cycleIndex += 1;
  }
  const usage = { usable: true, cached: false, fetched_at: new Date().toISOString(), windows };
  const usageExport = {
    available: true, reason: null, range: rangeKey, from: days[0].day, to: days[days.length - 1].day,
    days, totals, top_models: topModels, other: { count: 3, requests: 0, cost_usd: 0 }, fetched_at: new Date().toISOString(),
  };
  return {
    generated_at: new Date().toISOString(),
    range: rangeKey,
    usage,
    usage_export: usageExport,
    forecast: computeForecast(windows, cycleRows, now.getTime()),
    warnings: [],
  };
}

/* ---------------------------------------------------------- ring gauge */
function buildRingSvg(windows) {
  let body = "";
  RING_SPECS.forEach((spec) => {
    const item = windows.find((w) => w.key === spec.key);
    if (!item) return;
    const used = clampPct(item.percent);
    const remaining = 100 - used;
    const pal = ringPalette(spec, item);
    const circ = 2 * Math.PI * spec.radius;
    const dash = circ * remaining / 100;
    const off = circ - dash;
    body += `<g class="ocp-ring-group" data-key="${spec.key}">`
      + `<circle cx="170" cy="170" r="${spec.radius}" fill="none" stroke="#21262d" stroke-width="${spec.width}"/>`
      + `<circle class="ocp-ring-arc" cx="170" cy="170" r="${spec.radius}" fill="none" stroke="${pal.main}" stroke-width="${spec.width}" stroke-linecap="round" stroke-dasharray="${circ.toFixed(2)} ${circ.toFixed(2)}" stroke-dashoffset="${off.toFixed(2)}" transform="rotate(-90 170 170)" style="--circ:${circ.toFixed(2)};--off:${off.toFixed(2)}"/>`
      + `</g>`;
  });
  return `<svg viewBox="0 0 340 340" fill="none" aria-hidden="true">${body}</svg>`;
}

function renderUsage(usage) {
  clear(els.windows);
  const windows = Array.isArray(usage && usage.windows) ? usage.windows.filter((w) => w && typeof w === "object") : [];
  if (!windows.length) {
    const reason = usage && usage.reason ? usage.reason : "未返回可用额度窗口，请到 OpenCode Console 查看。";
    els.windows.appendChild(el("p", "ocp-empty", reason));
    els.updated.textContent = "尚未更新";
    els.updated.title = "";
    return;
  }
  const rows = el("div", "ocp-quota-rows");
  windows.forEach((item) => {
    const spec = SPEC_BY_KEY[item.key] || { key: item.key, color: "#79c0ff", light: "#79c0ff" };
    const pal = ringPalette(spec, item);
    const used = clampPct(item.percent);
    const level = levelFor(item);
    const fillColor = level === "ok" ? "#79c0ff" : pal.main;
    const row = el("div", `ocp-quota-row level-${level}`);
    const label = el("div", "ocp-quota-label");
    const specLabel = item.label || item.key || "额度窗口";
    const title = el("b", "", `${specLabel}窗口`);
    const sub = el("span", "", formatReset(item.resets_at));
    if (item.resets_at && !Number.isNaN(Date.parse(item.resets_at))) sub.title = `重置时间：${new Date(item.resets_at).toLocaleString()}`;
    if (QUOTA_RULES[item.key]) row.title = `${specLabel}：${QUOTA_RULES[item.key]}`;
    label.append(title, sub);
    const track = el("div", "ocp-quota-track");
    track.setAttribute("role", "progressbar");
    track.setAttribute("aria-label", `${specLabel}额度已用`);
    track.setAttribute("aria-valuemin", "0");
    track.setAttribute("aria-valuemax", "100");
    track.setAttribute("aria-valuenow", fmtPct(used));
    const bar = el("span");
    bar.style.width = `${used}%`;
    bar.style.background = fillColor;
    track.appendChild(bar);
    const usedBox = el("div", "ocp-quota-used", `已用 ${fmtPct(used)}%`);
    if (item.rate_limited || item.status === "rate-limited") usedBox.appendChild(el("span", "ocp-badge", "已限流"));
    row.append(label, track, usedBox);
    rows.appendChild(row);
  });
  els.windows.appendChild(rows);
  els.updated.textContent = `更新于 ${formatClock(usage.fetched_at)}${usage.cached ? "（缓存）" : ""}`;
  els.updated.title = usage.fetched_at ? `服务器时间：${usage.fetched_at}` : "";
}

/* ------------------------------------------------------- line chart core */
function niceMaxAuto(value) {
  if (!(value > 0)) return 1;
  const exp = Math.pow(10, Math.floor(Math.log10(value)));
  const f = value / exp;
  let nf;
  if (f <= 1) nf = 1;
  else if (f <= 2) nf = 2;
  else if (f <= 2.5) nf = 2.5;
  else if (f <= 5) nf = 5;
  else nf = 10;
  return nf * exp;
}

function smoothPath(points) {
  if (!points.length) return "";
  if (points.length === 1) return `M ${points[0][0].toFixed(2)} ${points[0][1].toFixed(2)}`;
  let d = `M ${points[0][0].toFixed(2)} ${points[0][1].toFixed(2)}`;
  const n = points.length;
  for (let i = 0; i < n - 1; i += 1) {
    const p0 = i > 0 ? points[i - 1] : points[i];
    const p1 = points[i];
    const p2 = points[i + 1];
    const p3 = i + 2 < n ? points[i + 2] : p2;
    const c1x = p1[0] + (p2[0] - p0[0]) / 6;
    const c1y = p1[1] + (p2[1] - p0[1]) / 6;
    const c2x = p2[0] - (p3[0] - p1[0]) / 6;
    const c2y = p2[1] - (p3[1] - p1[1]) / 6;
    d += ` C ${c1x.toFixed(2)} ${c1y.toFixed(2)} ${c2x.toFixed(2)} ${c2y.toFixed(2)} ${p2[0].toFixed(2)} ${p2[1].toFixed(2)}`;
  }
  return d;
}

/**
 * Render the shared night-glow line chart. Uses inline SVG and a hover scrub
 * cursor (reference: Lucian #096).
 */
function renderLineChart(opts) {
  const {
    labels, values, seriesName, pctMode = false, tickFmt, valueFmt,
    tipTitle, tipValue, tipSub, subtitle, meta, kicker, title,
  } = opts;
  clear(els.chart);
  els.chartKicker.textContent = kicker;
  els.chartTitle.textContent = title;
  els.chartSub.textContent = subtitle;
  els.chartMeta.textContent = meta || "";

  const n = values.length;
  if (!n) {
    const empty = el("div", "ocp-chart-empty");
    empty.append(el("b", "", "暂无数据"), el("span", "", "等待下一次采样"));
    els.chart.appendChild(empty);
    return;
  }
  const maxRaw = Math.max(...values, 0);
  let maxV;
  if (pctMode) maxV = Math.max(4, Math.ceil(maxRaw / 4) * 4);
  else maxV = niceMaxAuto(maxRaw);
  if (!(maxV > 0)) maxV = 1;

  const W = 720, H = 322;
  const padL = 72, padR = 30, padT = 30, padB = 42;
  const bottom = H - padB;
  const xAt = (i) => padL + (W - padL - padR) * (n === 1 ? 0.5 : i / (n - 1));
  const yAt = (v) => bottom - (Math.max(0, Math.min(maxV, v)) / maxV) * (bottom - padT);
  const pts = values.map((v, i) => [xAt(i), yAt(v)]);
  const lineD = smoothPath(pts);
  const areaD = `${lineD} L ${pts[n - 1][0].toFixed(2)} ${bottom} L ${pts[0][0].toFixed(2)} ${bottom} Z`;

  // GitHub Primer Dark: single accent-blue stroke, faint flat area wash.
  const defs = `<linearGradient id="ocpAreaGrad" x1="0%" y1="0%" x2="0%" y2="100%"><stop offset="0%" stop-color="#388bfd" stop-opacity=".24"/><stop offset="100%" stop-color="#388bfd" stop-opacity="0"/></linearGradient>`;

  let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" tabindex="0" aria-label="${title} 折线图" preserveAspectRatio="xMidYMid meet"><defs>${defs}</defs>`;

  // horizontal grid + y labels
  for (let i = 0; i <= 4; i += 1) {
    const tick = (maxV * i) / 4;
    const y = bottom - (i / 4) * (bottom - padT);
    svg += `<line x1="${padL}" x2="${W - padR}" y1="${y.toFixed(2)}" y2="${y.toFixed(2)}" stroke="#21262d" stroke-width="1"${i === 0 ? "" : ' stroke-dasharray="3 4"'}/>`;
    svg += `<text x="${padL - 12}" y="${(y + 4.5).toFixed(2)}" text-anchor="end" fill="#8b949e" font-size="13" font-family="ui-monospace, SFMono-Regular, Consolas, Menlo, monospace">${tickFmt(tick)}</text>`;
  }

  svg += `<path d="${areaD}" fill="url(#ocpAreaGrad)"/>`;
  svg += `<path d="${lineD}" fill="none" stroke="#58a6ff" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/>`;

  // points
  const showAllDots = n <= 14;
  pts.forEach(([x, y], i) => {
    const v = values[i];
    const isLast = i === n - 1;
    const r = showAllDots ? 5.2 : isLast ? 4.6 : 2.4;
    if (showAllDots || isLast) {
      const dotStroke = pctMode && v >= 90 ? "#f85149" : pctMode && v >= 70 ? "#d29922" : "#58a6ff";
      svg += `<circle cx="${x.toFixed(2)}" cy="${y.toFixed(2)}" r="${Math.max(3.2, r - 0.8)}" fill="#0d1117" stroke="${dotStroke}" stroke-width="2.4"/>`;
    } else {
      svg += `<circle cx="${x.toFixed(2)}" cy="${y.toFixed(2)}" r="${r}" fill="#58a6ff" fill-opacity=".5"/>`;
    }
  });

  // x labels (thin to at most 7)
  if (n <= 8) {
    labels.forEach((label, i) => {
      svg += `<text x="${xAt(i).toFixed(2)}" y="${H - 12}" text-anchor="middle" fill="#8b949e" font-size="13" font-weight="500" font-family="-apple-system, Segoe UI, Microsoft YaHei UI, sans-serif">${label}</text>`;
    });
  } else {
    const indices = new Set([0, Math.round((n - 1) * 0.25), Math.round((n - 1) * 0.5), Math.round((n - 1) * 0.75), n - 1]);
    indices.forEach((i) => {
      if (i < 0 || i >= n) return;
      svg += `<text x="${xAt(i).toFixed(2)}" y="${H - 12}" text-anchor="middle" fill="#8b949e" font-size="12" font-weight="500" font-family="-apple-system, Segoe UI, Microsoft YaHei UI, sans-serif">${labels[i]}</text>`;
    });
  }

  // value labels above points (only when uncluttered)
  if (n <= 8) {
    pts.forEach(([x, y], i) => {
      const ly = Math.max(19, y - 13);
      const anchor = i === 0 ? "start" : i === n - 1 ? "end" : "middle";
      svg += `<text x="${x.toFixed(2)}" y="${ly.toFixed(2)}" text-anchor="${anchor}" fill="#e6edf3" font-size="14" font-weight="600" font-family="ui-monospace, SFMono-Regular, Consolas, Menlo, monospace">${valueFmt(values[i], true)}</text>`;
    });
  }

  svg += `<line class="ocp-hover-line" x1="0" x2="0" y1="${padT}" y2="${bottom}" stroke="#8b949e" stroke-width="1" stroke-dasharray="3 3" opacity="0"/>`;
  svg += `<circle class="ocp-hover-dot" cx="0" cy="0" r="4" fill="#58a6ff" stroke="#0d1117" stroke-width="1.5" opacity="0"/>`;
  svg += `<rect class="ocp-ct-hit" x="0" y="0" width="${W}" height="${H}" fill="transparent"/>`;
  svg += `</svg>`;

  els.chart.innerHTML = svg;
  const svgEl = els.chart.querySelector("svg");
  const tip = el("div", "ocp-chart-tip");
  tip.setAttribute("role", "status");
  tip.setAttribute("aria-hidden", "true");
  const tipK = el("div", "tip-k");
  const tipV = el("div", "tip-v");
  const tipS = el("div", "tip-s");
  tip.append(tipK, tipV, tipS);
  els.chart.appendChild(tip);
  const hoverLine = svgEl.querySelector(".ocp-hover-line");
  const hoverDot = svgEl.querySelector(".ocp-hover-dot");
  let activeIndex = -1;

  function showAt(i) {
    if (i < 0 || i >= n) return;
    activeIndex = i;
    const [x, y] = pts[i];
    hoverLine.setAttribute("x1", x.toFixed(2));
    hoverLine.setAttribute("x2", x.toFixed(2));
    hoverLine.setAttribute("opacity", "0.55");
    hoverDot.setAttribute("cx", x.toFixed(2));
    hoverDot.setAttribute("cy", y.toFixed(2));
    hoverDot.setAttribute("opacity", "1");
    tipK.textContent = tipTitle(i);
    tipV.textContent = tipValue(i);
    tipS.textContent = tipSub(i);
    tip.classList.add("is-on");
    tip.setAttribute("aria-hidden", "false");
    const cr = els.chart.getBoundingClientRect();
    const sr = svgEl.getBoundingClientRect();
    const px = (sr.left - cr.left) + (x / W) * sr.width;
    const py = (sr.top - cr.top) + (y / H) * sr.height;
    const tw = tip.offsetWidth || 130;
    const th = tip.offsetHeight || 64;
    let left = px + 14;
    if (left + tw > cr.width - 4) left = px - tw - 14;
    if (left < 4) left = 4;
    let top = py - th - 10;
    if (top < 0) top = py + 16;
    tip.style.left = `${left}px`;
    tip.style.top = `${top}px`;
  }
  function hide() {
    activeIndex = -1;
    hoverLine.setAttribute("opacity", "0");
    hoverDot.setAttribute("opacity", "0");
    tip.classList.remove("is-on");
    tip.setAttribute("aria-hidden", "true");
  }
  function indexFromEvent(evt) {
    const sr = svgEl.getBoundingClientRect();
    if (!sr.width) return -1;
    const vx = ((evt.clientX - sr.left) / sr.width) * W;
    let best = 0, bestD = Infinity;
    pts.forEach((p, i) => {
      const d = Math.abs(p[0] - vx);
      if (d < bestD) { bestD = d; best = i; }
    });
    return best;
  }
  svgEl.addEventListener("pointermove", (evt) => showAt(indexFromEvent(evt)));
  svgEl.addEventListener("pointerdown", (evt) => showAt(indexFromEvent(evt)));
  svgEl.addEventListener("pointerleave", hide);
  svgEl.addEventListener("blur", hide);
  svgEl.addEventListener("keydown", (evt) => {
    if (evt.key !== "ArrowLeft" && evt.key !== "ArrowRight") return;
    evt.preventDefault();
    let next = activeIndex;
    if (next < 0) next = n - 1;
    else next = Math.max(0, Math.min(n - 1, next + (evt.key === "ArrowRight" ? 1 : -1)));
    showAt(next);
  });
}

/* ------------------------------------------------ charts: two data modes */
function renderQuotaFallbackChart(usage) {
  const windows = (usage && usage.windows) || [];
  const ordered = RING_SPECS.map((spec) => windows.find((w) => w.key === spec.key)).filter(Boolean);
  els.rangeSwitch.hidden = true;
  if (!ordered.length) {
    clear(els.chart);
    els.chartKicker.textContent = "QUOTA TELEMETRY";
    els.chartTitle.textContent = "额度水位";
    els.chartSub.textContent = "实时窗口数据暂不可用";
    els.chartMeta.textContent = "";
    const empty = el("div", "ocp-chart-empty");
    empty.append(el("b", "", "暂无可绘制的额度窗口"), el("span", "", "请稍后刷新或到 OpenCode Console 查看"));
    els.chart.appendChild(empty);
    return;
  }
  const labels = ordered.map((w) => `${w.label || w.key}窗口`);
  const values = ordered.map((w) => clampPct(w.percent));
  renderLineChart({
    labels, values, pctMode: true, title: "额度水位", kicker: "QUOTA TELEMETRY",
    subtitle: "当前三个窗口的已用比例 · 连线仅用于展示水位轮廓（实时）",
    meta: "实时 · 已用比例（%）",
    tickFmt: (t) => `${fmtPct(t)}%`,
    valueFmt: (v, withUnit) => `${fmtPct(v)}${withUnit ? "%" : ""}`,
    tipTitle: (i) => `${labels[i]} · 已用`,
    tipValue: (i) => `${fmtPct(values[i])}%`,
    tipSub: (i) => `剩余 ${fmtPct(100 - values[i])}% · ${formatReset(ordered[i].resets_at)}`,
  });
}

function renderTrendChart(info) {
  const days = Array.isArray(info.days) ? info.days : [];
  const totals = info.totals || {};
  els.rangeSwitch.hidden = false;
  const useCost = Number(totals.cost_usd) > 0;
  const metric = useCost ? "cost_usd" : "requests";
  if (!days.length || Math.max(...days.map((d) => Number(d[metric]) || 0)) <= 0) {
    clear(els.chart);
    els.chartKicker.textContent = "USAGE TREND";
    els.chartTitle.textContent = "用量走势";
    els.chartSub.textContent = `每日${useCost ? "估算成本" : "请求数"} · ${info.from} ~ ${info.to}`;
    els.chartMeta.textContent = "";
    const empty = el("div", "ocp-chart-empty");
    empty.append(el("b", "", "该时间段暂无每日用量"), el("span", "", "用量导出为 0，等待产生用量后再查看"));
    els.chart.appendChild(empty);
    return;
  }
  const values = days.map((d) => Number(d[metric]) || 0);
  const labels = days.map((d) => formatDay(d.day));
  const peak = Math.max(...values);
  renderLineChart({
    labels, values, title: "用量走势", kicker: "USAGE TREND",
    subtitle: `每日${useCost ? "估算成本（USD）" : "请求数"} · ${info.from} ~ ${info.to}`,
    meta: `峰值 ${useCost ? `$${fmtUsd(peak)}` : fmtInt(peak)} · 合计 ${useCost ? `$${fmtUsd(totals.cost_usd || 0)}` : fmtInt(totals.requests || 0)}`,
    tickFmt: (t) => (useCost ? `$${fmtUsd(t)}` : fmtInt(t)),
    valueFmt: (v) => (useCost ? `$${fmtUsd(v)}` : fmtInt(v)),
    tipTitle: (i) => days[i].day,
    tipValue: (i) => (useCost ? `$${fmtUsd(values[i])}` : `${fmtInt(values[i])} 次请求`),
    tipSub: (i) => `请求 ${fmtInt(days[i].requests)} · 输入 ${fmtCompact(days[i].input_tokens)} · 输出 ${fmtCompact(days[i].output_tokens)}`,
  });
}

/* ------------------------------------------- monthly pace forecast (new) */
function plainPct(value, digits = 1) {
  const v = Number(value) || 0;
  return v.toFixed(digits).replace(/\.0+$/, "").replace(/(\.\d*?)0+$/, "$1");
}

function renderForecast(forecast) {
  clear(els.chart);
  els.chartTitle.textContent = "月度额度已用 —";
  els.chartSub.textContent = "Go 用量 · 按当前速度推算至续费日";
  els.forecastRate.textContent = "—";
  els.chartMeta.textContent = "";
  const unavailable = () => {
    els.chartTitle.textContent = "月度额度";
    const empty = el("div", "ocp-chart-empty");
    empty.append(el("b", "", "暂无月度额度数据"), el("span", "", "无法计算本周期日均用量，等待下一次刷新"));
    els.chart.appendChild(empty);
  };
  if (!forecast || !Array.isArray(forecast.actual) || !Array.isArray(forecast.forecast)) { unavailable(); return; }
  const startMs = Date.parse(forecast.cycle_start);
  const resetMs = Date.parse(forecast.reset_at);
  const nowMs = Date.parse(forecast.now || new Date().toISOString());
  if (![startMs, resetMs, nowMs].every(Number.isFinite) || resetMs <= startMs) { unavailable(); return; }
  const actualRaw = forecast.actual.map((p) => ({ ms: Date.parse(p.t), val: Math.max(0, Number(p.value) || 0) }))
    .filter((p) => Number.isFinite(p.ms)).sort((a, b) => a.ms - b.ms);
  const fcRaw = forecast.forecast.map((p) => ({ ms: Date.parse(p.t), val: Math.max(0, Number(p.value) || 0) }))
    .filter((p) => Number.isFinite(p.ms)).sort((a, b) => a.ms - b.ms);
  if (!actualRaw.length || !fcRaw.length) { unavailable(); return; }

  const projected = Number(forecast.projected_percent) || 0;
  const dailyRate = Number(forecast.daily_rate) || 0;
  const current = Number(forecast.current_percent) || 0;
  const resetDate = new Date(resetMs);
  const startDate = new Date(startMs);
  const renewalLabel = `${resetDate.getFullYear()}年${resetDate.getMonth() + 1}月${resetDate.getDate()}日`;
  els.chartTitle.textContent = `月度额度已用 ${plainPct(current)}%`;
  els.chartSub.textContent = `Go 用量 · ${renewalLabel}续费 · 按当前速度，将达到 ${plainPct(projected)}%`;
  els.forecastRate.textContent = `${plainPct(dailyRate)}%/天`;
  els.chartMeta.textContent = "";

  const top = Math.max(150, Math.ceil(projected / 50) * 50);
  const ticks = [];
  for (let v = 0; v <= top + 1e-6; v += 50) ticks.push(v);
  const W = 720, H = 338, padL = 58, padR = 26, padT = 28, bottom = 268;
  const X = (ms) => padL + Math.max(0, Math.min(1, (ms - startMs) / (resetMs - startMs))) * (W - padL - padR);
  const Y = (v) => bottom - Math.max(0, Math.min(1, v / top)) * (bottom - padT);
  const actualPts = actualRaw.map((p) => ({ x: X(p.ms), y: Y(p.val), ...p }));
  const fcPts = fcRaw.map((p) => ({ x: X(p.ms), y: Y(p.val), ...p }));
  const lineD = smoothPath(actualPts.map((p) => [p.x, p.y]));
  const fcD = fcPts.map((p, i) => `${i === 0 ? "M" : "L"} ${p.x.toFixed(2)} ${p.y.toFixed(2)}`).join(" ");
  const nowX = X(nowMs);
  const lastActual = actualPts[actualPts.length - 1];
  const fcEnd = fcPts[fcPts.length - 1];
  const bandTop = bottom + 14;
  const hatchArea = `M ${nowX.toFixed(2)} ${bottom} L ${lastActual.x.toFixed(2)} ${lastActual.y.toFixed(2)} L ${fcEnd.x.toFixed(2)} ${fcEnd.y.toFixed(2)} L ${fcEnd.x.toFixed(2)} ${bottom} Z`;

  let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" tabindex="0" aria-label="月度额度实际与预测折线图" preserveAspectRatio="xMidYMid meet"><defs><pattern id="ocpFcHatch" width="10" height="10" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><line x1="0" y1="0" x2="0" y2="10" stroke="#e0ad32" stroke-opacity=".24" stroke-width="2"/></pattern></defs>`;
  for (const tick of ticks) {
    const y = Y(tick);
    if (tick === 100) svg += `<line x1="${padL - 6}" x2="${W - padR + 6}" y1="${y.toFixed(2)}" y2="${y.toFixed(2)}" stroke="#5a5a5a" stroke-width="1.4" stroke-dasharray="5 5"/>`;
    else if (tick === 0) svg += `<line x1="${padL}" x2="${W - padR}" y1="${y.toFixed(2)}" y2="${y.toFixed(2)}" stroke="#3a3a3a" stroke-width="1.2"/>`;
    else svg += `<line x1="${padL}" x2="${W - padR}" y1="${y.toFixed(2)}" y2="${y.toFixed(2)}" stroke="#303030" stroke-width="1"/>`;
    svg += `<text x="${padL - 12}" y="${(y + 4.5).toFixed(2)}" text-anchor="end" fill="#8b8b8b" font-size="16.5" font-family="-apple-system, Segoe UI, Microsoft YaHei UI, sans-serif">${Math.round(tick)}%</text>`;
  }
  svg += `<line x1="${nowX.toFixed(2)}" x2="${nowX.toFixed(2)}" y1="${padT}" y2="${bottom}" stroke="#3a3a3a" stroke-width="1.2" stroke-dasharray="3 4"/>`;
  svg += `<path d="${hatchArea}" fill="url(#ocpFcHatch)"/>`;
  svg += `<path d="${lineD}" fill="none" stroke="#4ec96b" stroke-width="3.6" stroke-linecap="round" stroke-linejoin="round"/>`;
  svg += `<circle cx="${lastActual.x.toFixed(2)}" cy="${lastActual.y.toFixed(2)}" r="8.2" fill="#262626" stroke="#4ec96b" stroke-width="3.6"/>`;
  svg += `<path d="${fcD}" fill="none" stroke="#e0ad32" stroke-width="3.6" stroke-linecap="round" stroke-linejoin="round"/>`;
  svg += `<circle cx="${fcEnd.x.toFixed(2)}" cy="${fcEnd.y.toFixed(2)}" r="8.2" fill="#262626" stroke="#e0ad32" stroke-width="3.6"/>`;
  svg += `<text x="${fcEnd.x.toFixed(2)}" y="${Math.max(padT + 6, fcEnd.y - 19).toFixed(2)}" text-anchor="end" fill="#edc75b" font-size="22" font-weight="600" font-family="-apple-system, Segoe UI, sans-serif">${plainPct(projected)}%</text>`;
  svg += `<rect x="${padL - 10}" y="${bandTop}" width="${W - padL - padR + 20}" height="35" rx="8" fill="#303030"/>`;
  const fractions = [0, 0.30, 0.62, 1];
  fractions.forEach((frac, i) => {
    let x = padL + frac * (W - padL - padR);
    let anchor = "middle";
    let when;
    if (i === 0) { x = padL + 2; anchor = "start"; when = startDate; }
    else if (i === fractions.length - 1) { x = W - padR - 2; anchor = "end"; when = resetDate; }
    else when = new Date(startMs + frac * (resetMs - startMs));
    svg += `<text x="${x.toFixed(2)}" y="${bandTop + 23}" text-anchor="${anchor}" fill="#a8a8a8" font-size="16.5" font-family="-apple-system, Segoe UI, Microsoft YaHei UI, sans-serif">${when.getMonth() + 1}月${when.getDate()}日</text>`;
  });
  svg += `<line class="ocp-fc-hv-line" x1="0" x2="0" y1="${padT}" y2="${bottom}" stroke="#9a9a9a" stroke-width="1" stroke-dasharray="3 3" opacity="0"/>`;
  svg += `<circle class="ocp-fc-hv-dot" cx="0" cy="0" r="4" fill="#4ec96b" stroke="#262626" stroke-width="1.5" opacity="0"/>`;
  svg += `<rect class="ocp-fc-hit" x="0" y="0" width="${W}" height="${H}" fill="transparent"/>`;
  svg += "</svg>";
  els.chart.innerHTML = svg;
  const svgEl = els.chart.querySelector("svg");
  const tip = el("div", "ocp-chart-tip");
  const tipK = el("div", "tip-k"); const tipV = el("div", "tip-v"); const tipS = el("div", "tip-s");
  tip.append(tipK, tipV, tipS);
  els.chart.appendChild(tip);
  const hvLine = svgEl.querySelector(".ocp-fc-hv-line");
  const hvDot = svgEl.querySelector(".ocp-fc-hv-dot");
  function interp(points, ms) {
    if (ms <= points[0].ms) return points[0].val;
    for (let i = 1; i < points.length; i += 1) {
      if (ms <= points[i].ms) {
        const a = points[i - 1], b = points[i];
        if (b.ms === a.ms) return b.val;
        return a.val + (b.val - a.val) * (ms - a.ms) / (b.ms - a.ms);
      }
    }
    return points[points.length - 1].val;
  }
  function showForecastAt(ms) {
    const clamped = Math.max(startMs, Math.min(resetMs, ms));
    const isForecast = clamped > nowMs;
    const val = isForecast ? interp(fcRaw, clamped) : interp(actualRaw, clamped);
    const x = X(clamped), y = Y(val), date = new Date(clamped);
    hvLine.setAttribute("x1", x.toFixed(2)); hvLine.setAttribute("x2", x.toFixed(2)); hvLine.setAttribute("opacity", "0.65");
    hvDot.setAttribute("cx", x.toFixed(2)); hvDot.setAttribute("cy", y.toFixed(2)); hvDot.setAttribute("fill", isForecast ? "#e0ad32" : "#4ec96b"); hvDot.setAttribute("opacity", "1");
    tipK.textContent = `${date.getMonth() + 1}/${date.getDate()} · ${isForecast ? "预测" : "实际累计"}`;
    tipV.textContent = `${plainPct(val, 2)}%`;
    tipS.textContent = isForecast ? `按 ${plainPct(dailyRate)}%/天 推算至 ${resetDate.getMonth() + 1}/${resetDate.getDate()}` : `周期已过 ${(((clamped - startMs) / 86400000)).toFixed(1)} 天`;
    tip.classList.add("is-on");
    const cr = els.chart.getBoundingClientRect();
    const sr = svgEl.getBoundingClientRect();
    const px = (sr.left - cr.left) + (x / W) * sr.width;
    const py = (sr.top - cr.top) + (y / H) * sr.height;
    const tw = tip.offsetWidth || 140, th = tip.offsetHeight || 62;
    let left = px + 14; if (left + tw > cr.width - 4) left = px - tw - 14; if (left < 4) left = 4;
    let top = py - th - 12; if (top < 0) top = py + 16;
    tip.style.left = `${left}px`; tip.style.top = `${top}px`;
  }
  function hideForecastTip() {
    hvLine.setAttribute("opacity", "0"); hvDot.setAttribute("opacity", "0"); tip.classList.remove("is-on");
  }
  svgEl.addEventListener("pointermove", (evt) => {
    const sr = svgEl.getBoundingClientRect();
    const vx = (evt.clientX - sr.left) / Math.max(1, sr.width) * W;
    const ratio = Math.max(0, Math.min(1, (vx - padL) / (W - padL - padR)));
    showForecastAt(startMs + ratio * (resetMs - startMs));
  });
  svgEl.addEventListener("pointerdown", (evt) => {
    const sr = svgEl.getBoundingClientRect();
    const ratio = Math.max(0, Math.min(1, ((evt.clientX - sr.left) / Math.max(1, sr.width) * W - padL) / (W - padL - padR)));
    showForecastAt(startMs + ratio * (resetMs - startMs));
  });
  svgEl.addEventListener("pointerleave", hideForecastTip);
  svgEl.addEventListener("blur", hideForecastTip);
}

/* ------------------------------------------ daily usage bars (new data) */
function renderDailyBars(info) {
  clear(els.dailyChart);
  const days = Array.isArray(info && info.days) ? info.days.filter((d) => d && typeof d === "object") : [];
  if (!days.length) {
    els.dailyChart.appendChild(el("div", "ocp-daily-empty", "该时间段暂无每日用量明细"));
    return;
  }
  const metric = state.dailyMetric;
  const valueOf = (d) => metric === "cost" ? Number(d.cost_usd) || 0
    : metric === "requests" ? Number(d.requests) || 0
      : (Number(d.input_tokens) || 0) + (Number(d.output_tokens) || 0) + (Number(d.cache_tokens ?? ((Number(d.cache_read_tokens) || 0) + (Number(d.cache_write_tokens) || 0))) || 0);
  const values = days.map(valueOf);
  const labels = days.map((d) => formatDay(d.day));
  const maxVal = Math.max(...values, 0);
  const { top, ticks } = niceAxis(maxVal > 0 ? maxVal : 1);
  const color = metric === "cost" ? "#4ec96b" : metric === "requests" ? "#79c0ff" : "#e0ad32";
  const valueText = (v) => metric === "cost" ? `$${fmtUsd(v)}` : metric === "requests" ? `${fmtInt(v)} 次` : `${fmtCompact(v)} tokens`;
  const axisText = (v) => metric === "cost" ? `$${Number(v.toFixed(2))}` : metric === "requests" ? fmtCompact(v) : fmtCompact(v);
  const W = 680, H = 246, padL = 58, padR = 12, padT = 22, padB = 36;
  const bottom = H - padB;
  const plotW = W - padL - padR;
  const n = days.length;
  const slot = plotW / n;
  const barW = Math.max(3, Math.min(26, slot * 0.56));
  const Y = (v) => bottom - Math.max(0, Math.min(1, v / top)) * (bottom - padT);
  let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="每日${metric === "cost" ? "成本" : metric === "requests" ? "请求" : "Tokens"}用量柱状图" preserveAspectRatio="xMidYMid meet">`;
  for (const tick of ticks) {
    const y = Y(tick);
    svg += `<line x1="${padL}" x2="${W - padR}" y1="${y.toFixed(2)}" y2="${y.toFixed(2)}" stroke="#21262d" stroke-width="1"${tick === 0 ? "" : ' stroke-dasharray="3 4"'}/>`;
    svg += `<text x="${padL - 10}" y="${(y + 4).toFixed(2)}" text-anchor="end" fill="#8b949e" font-size="12" font-family="ui-monospace, SFMono-Regular, Consolas, monospace">${axisText(tick)}</text>`;
  }
  values.forEach((v, i) => {
    const cx = padL + slot * (i + 0.5);
    const x = cx - barW / 2;
    if (v > 0) {
      const y = Y(v); const h = Math.max(2, bottom - y);
      svg += `<rect x="${x.toFixed(2)}" y="${y.toFixed(2)}" width="${barW.toFixed(2)}" height="${h.toFixed(2)}" rx="2" fill="${color}" opacity=".9"><title>${days[i].day} · ${valueText(v)}</title></rect>`;
      if (n <= 7) svg += `<text x="${cx.toFixed(2)}" y="${(y - 6).toFixed(2)}" text-anchor="middle" fill="#8b949e" font-size="11.5" font-family="ui-monospace, SFMono-Regular, Consolas, monospace">${metric === "cost" ? `$${fmtUsd(v)}` : metric === "requests" ? fmtInt(v) : fmtCompact(v)}</text>`;
    } else if (n <= 10) {
      svg += `<rect x="${x.toFixed(2)}" y="${(bottom - 2).toFixed(2)}" width="${barW.toFixed(2)}" height="2" rx="1" fill="#21262d"/>`;
    }
  });
  let labelIndices;
  if (n <= 8) labelIndices = values.map((_, i) => i);
  else labelIndices = [...new Set([0, Math.round((n - 1) * 0.25), Math.round((n - 1) * 0.5), Math.round((n - 1) * 0.75), n - 1])];
  for (const i of labelIndices) {
    const cx = padL + slot * (i + 0.5);
    svg += `<text x="${cx.toFixed(2)}" y="${H - 11}" text-anchor="middle" fill="#8b949e" font-size="12.5" font-family="-apple-system, Segoe UI, Microsoft YaHei UI, sans-serif">${labels[i]}</text>`;
  }
  svg += "</svg>";
  els.dailyChart.innerHTML = svg;
}

/* ------------------------------------------------------------ export */
function renderStats(totals, rangeInfo) {
  clear(els.stats);
  const t = totals || { requests: 0, input_tokens: 0, output_tokens: 0, cache_read_tokens: 0, cache_write_tokens: 0, cache_tokens: 0, cost_usd: 0 };
  const days = (rangeInfo && Array.isArray(rangeInfo.days)) ? rangeInfo.days : [];
  const requests = Number(t.requests) || 0;
  const input = Number(t.input_tokens) || 0;
  const output = Number(t.output_tokens) || 0;
  const cacheRead = Number(t.cache_read_tokens ?? t.cache_tokens) || 0;
  const cacheWrite = Number(t.cache_write_tokens) || 0;
  const cache = Number(t.cache_tokens ?? (cacheRead + cacheWrite)) || 0;
  const promptTokens = input + cacheRead + cacheWrite;
  const cacheHitRate = promptTokens > 0 ? cacheRead / promptTokens * 100 : null;
  const cost = Number(t.cost_usd) || 0;
  const activeDays = Math.max(1, days.filter((d) => (Number(d.requests) || 0) > 0 || (Number(d.cost_usd) || 0) > 0).length || (requests > 0 ? 1 : 0));
  const totalTokens = input + output + cacheRead + cacheWrite;
  const share = (v) => totalTokens > 0 ? `${(v / totalTokens * 100).toFixed(1)}%` : "—";
  const avgCost = cost / activeDays;
  const avgRequests = requests / activeDays;
  const defs = [
    ["请求数", fmtInt(requests), `活跃日均 ${fmtInt(avgRequests)} 次`, "#79c0ff"],
    ["输入 Tokens", fmtCompact(input), `占总 Tokens ${share(input)}`, "#79c0ff"],
    ["输出 Tokens", fmtCompact(output), `占总 Tokens ${share(output)}`, "#e0ad32"],
    ["缓存读取", fmtCompact(cacheRead), cacheHitRate === null ? "缓存命中率 —" : `缓存命中率 ${cacheHitRate.toFixed(1)}%`, "#4ec96b"],
    ["估算成本", `$${fmtUsd(cost)}`, `${fmtInt(requests)} 次请求合计`, "#4ec96b"],
    ["活跃日均成本", `$${fmtUsd(avgCost)}`, `${activeDays} 个活跃日 · ${fmtCompact(cache)} 缓存 Tokens`, "#e0ad32"],
  ];
  for (const [label, value, sub, color] of defs) {
    const tile = el("div", "ocp-stat");
    if (label === "缓存读取") tile.title = "缓存命中率 = 缓存读取 ÷（输入 + 缓存读取 + 缓存写入），输出 Tokens 不计入命中率分母";
    const labelEl = el("span", "ocp-stat-label");
    const dot = el("i");
    dot.style.background = color;
    labelEl.append(dot, document.createTextNode(label));
    const valEl = el("div", "ocp-stat-value", value);
    tile.append(labelEl, valEl);
    if (sub) tile.appendChild(el("div", "ocp-stat-sub", sub));
    els.stats.appendChild(tile);
  }
}

function renderTopModels(exportInfo) {
  clear(els.topModels);
  const models = Array.isArray(exportInfo.top_models) ? exportInfo.top_models : [];
  const totals = exportInfo.totals || {};
  const costBasis = Number(totals.cost_usd) > 0;
  els.topBasis.textContent = costBasis ? "按成本排序" : "按请求数排序";
  if (!models.length) {
    els.topModels.appendChild(el("p", "ocp-empty", "该时间段暂无模型用量。"));
    return;
  }
  models.forEach((model, index) => {
    const share = Math.max(0, Math.min(1, Number(model.share) || 0));
    const row = el("div", "ocp-top-row");
    row.appendChild(el("span", "ocp-top-rank", String(index + 1).padStart(2, "0")));
    const main = el("div", "ocp-top-main");
    const nameRow = el("div", "ocp-top-name");
    nameRow.appendChild(el("span", "ocp-top-model", model.model || "未知模型"));
    if (model.provider) nameRow.appendChild(el("span", "ocp-provider", model.provider));
    main.appendChild(nameRow);
    const bar = el("div", "ocp-top-bar");
    const fill = el("span", "ocp-top-fill");
    fill.style.width = `${Math.max(2, Math.round(share * 100))}%`;
    bar.appendChild(fill);
    main.appendChild(bar);
    const value = el("div", "ocp-top-value");
    if (costBasis) {
      value.appendChild(document.createTextNode(`$${fmtUsd(model.cost_usd)}`));
      value.appendChild(el("span", "ocp-top-sub", `${fmtInt(model.requests)} 次 · ${fmtCompact((Number(model.input_tokens) || 0) + (Number(model.output_tokens) || 0))} tok`));
    } else {
      value.appendChild(document.createTextNode(`${fmtInt(model.requests)} 次`));
      value.appendChild(el("span", "ocp-top-sub", `${fmtCompact((Number(model.input_tokens) || 0) + (Number(model.output_tokens) || 0))} tok`));
    }
    row.append(main, value);
    els.topModels.appendChild(row);
  });
  const other = exportInfo.other || {};
  if (Number(other.count) > 0) {
    els.topModels.appendChild(el("p", "ocp-top-other", `其他 ${other.count} 个模型：${fmtInt(other.requests)} 次 · $${fmtUsd(other.cost_usd)}`));
  }
}

function renderExport(exportInfo) {
  const info = exportInfo || {};
  if (!info.available) {
    els.exportBody.hidden = true;
    els.exportEmpty.hidden = false;
    els.exportEmptyText.textContent = `原因：${info.reason || "用量导出暂不可用"}`;
    els.topMeta.textContent = "";
    els.rangeSwitch.hidden = true;
    return;
  }
  els.exportBody.hidden = false;
  els.exportEmpty.hidden = true;
  els.rangeSwitch.hidden = false;
  els.topMeta.textContent = info.from && info.to ? `${info.from} ~ ${info.to} · UTC` : "";
  renderStats(info.totals, info);
  renderTopModels(info);
  renderPills(els.metricSwitch, METRIC_OPTIONS, state.dailyMetric, selectDailyMetric);
  renderDailyBars(info);
}

function renderWarnings(warnings, data) {
  clear(els.warnings);
  const exportAvailable = Boolean(data && data.usage_export && data.usage_export.available);
  const list = (Array.isArray(warnings) ? warnings : [])
    .filter(Boolean)
    .filter((w) => exportAvailable || !String(w).startsWith("用量导出："));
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
  else if (kind !== "warn" && windows.some((w) => (Number(w.percent) || 0) >= 70)) kind = "warn";
  return kind;
}

function render(data) {
  renderUsage(data.usage);
  const forecast = data.forecast || computeForecast((data.usage && data.usage.windows) || [], (data.usage_export && data.usage_export.days) || []);
  renderForecast(forecast);
  renderExport(data.usage_export);
  renderWarnings(data.warnings, data);
  setStatus(computeStatus(data));
}

/* --------------------------------------------------------------- loading */
async function load(force) {
  if (state.loading) {
    state.pendingLoad = { force: Boolean((state.pendingLoad && state.pendingLoad.force) || force) };
    return;
  }
  state.loading = true;
  els.refresh.disabled = true;
  els.refreshLabel.textContent = "刷新中…";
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
      data = await bridge.apiGet("dashboard", { range: requestRange, refresh: force ? 1 : 0 });
    }
    if (!data || typeof data !== "object") throw new Error("返回数据格式异常");
    if (requestRange !== state.range) {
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
    els.refreshLabel.textContent = "刷新数据";
    const pending = state.pendingLoad;
    state.pendingLoad = null;
    if (pending && (pending.force || state.range !== requestRange || stale)) load(pending.force);
  }
}

/* ------------------------------------------------------------- controls */
function renderPills(container, options, active, onSelect) {
  clear(container);
  for (const [value, label] of options) {
    const btn = el("button", "", label);
    btn.type = "button";
    btn.setAttribute("aria-pressed", String(value === active));
    btn.addEventListener("click", () => onSelect(value));
    container.appendChild(btn);
  }
}

function selectDailyMetric(value) {
  if (!METRIC_OPTIONS.some(([v]) => v === value) || value === state.dailyMetric) return;
  state.dailyMetric = value;
  renderPills(els.metricSwitch, METRIC_OPTIONS, state.dailyMetric, selectDailyMetric);
  if (state.data && state.data.usage_export && state.data.usage_export.available) {
    renderDailyBars(state.data.usage_export);
  }
}

function bindSwitches() {
  const onRange = (value) => {
    if (value === state.range) return;
    state.range = value;
    safeStorageSet(STORAGE_RANGE, value);
    renderPills(els.rangeSwitch, RANGE_OPTIONS, state.range, onRange);
    load(false);
  };
  renderPills(els.rangeSwitch, RANGE_OPTIONS, state.range, onRange);
}

function bindGlowCards() {
  document.querySelectorAll(".ocp-card").forEach((card) => {
    card.addEventListener("pointermove", (evt) => {
      const rect = card.getBoundingClientRect();
      card.style.setProperty("--mx", `${evt.clientX - rect.left}px`);
      card.style.setProperty("--my", `${evt.clientY - rect.top}px`);
    });
  });
}

function applyContext(context) {
  if (!context || !context.pageTitle) return;
  els.title.textContent = context.pageTitle;
  document.title = context.pageTitle;
}

async function init() {
  els.refresh.addEventListener("click", () => load(true));
  bindSwitches();
  bindGlowCards();

  if (MOCK_MODE) {
    els.sub.textContent = "本地预览（mock 数据）· OpenCode 官方暗色风格";
  } else if (!bridge) {
    setStatus("error");
    showBanner("无法连接到 AstrBot 页面桥接，请从 WebUI 插件页打开此视图（本地预览请显式加 ?mock=1）。");
    return;
  } else {
    try {
      const context = await bridge.ready();
      applyContext(context);
      if (typeof bridge.onContext === "function") bridge.onContext(applyContext);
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
