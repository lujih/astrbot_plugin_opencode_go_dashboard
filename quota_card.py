"""Render an official-OpenCode-style quota card as a mobile-friendly 900×1320 PNG.

Neutral charcoal canvas (#1b1b1b), #262626 cards, light-blue horizontal quota
meters (official 用量-page layout), green actual line + yellow forecast line with
diagonal hatch, 0–150% monthly-limit scale and the official date band. A compact
measured-usage panel uses the newly unlocked export data. Brand paths, data-source
footers and duplicate status labels are intentionally omitted.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import math
import os
from datetime import datetime, timezone
from pathlib import Path
from string import Template

CARD_WIDTH = 900
CARD_HEIGHT = 1540

_RING_SPECS = (
    ("rolling", "5 小时", 86, 12, "#58a6ff", "#79c0ff"),
    ("weekly", "每周", 112, 12, "#a371f7", "#bc8cff"),
    ("monthly", "每月", 138, 12, "#3fb950", "#56d364"),
)


def _clamp(value: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, value))


def _used(item: dict) -> float:
    try:
        return _clamp(float(item.get("percent", 0)))
    except (TypeError, ValueError):
        return 0.0


def _fmt_num(value: float) -> str:
    if abs(value - round(value)) < 1e-9:
        return str(int(round(value)))
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _fmt_pct(value: float, digits: int = 1) -> str:
    if abs(value - round(value)) < 1e-9:
        return str(int(round(value)))
    return f"{value:.{digits}f}".rstrip("0").rstrip(".")


def _fmt_int(value: float) -> str:
    return f"{int(round(float(value or 0))):,}"


def _fmt_compact(value: float) -> str:
    v = float(value or 0)
    if abs(v) >= 1e9:
        return f"{v / 1e9:.1f}B"
    if abs(v) >= 1e6:
        return f"{v / 1e6:.1f}M"
    if abs(v) >= 1e3:
        return f"{v / 1e3:.1f}K"
    return _fmt_int(v)


def _level(item: dict) -> str:
    pct = _used(item)
    if bool(item.get("rate_limited")) or item.get("status") == "rate-limited" or pct >= 90:
        return "danger"
    if pct >= 70:
        return "warn"
    return "ok"


def _level_color(item: dict, default: str) -> str:
    level = _level(item)
    if level == "danger":
        return "#f85149"
    if level == "warn":
        return "#d29922"
    return default


def _parse_iso(value: str | None) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _format_reset(iso: str | None, now: datetime) -> str:
    target = _parse_iso(iso)
    if target is None:
        return "重置时间未知"
    diff = (target - now).total_seconds()
    if diff <= 0:
        return "即将重置"
    total_minutes = max(1, int(round(diff / 60)))
    if total_minutes < 60:
        return f"{total_minutes} 分钟后重置"
    days, rem = divmod(total_minutes, 1440)
    hours, minutes = divmod(rem, 60)
    if days > 0:
        if hours > 0:
            return f"{days} 天 {hours} 小时后重置"
        return f"{days} 天后重置"
    if minutes > 0:
        return f"{hours} 小时 {minutes} 分后重置"
    return f"{hours} 小时后重置"


def _stars() -> str:
    # retained for API compatibility with older template placeholders
    return ""


def _build_rings(windows: list[dict]) -> str:
    by_key = {str(w.get("key")): w for w in windows if isinstance(w, dict)}
    parts: list[str] = []
    for key, _label, radius, width, color, _light in _RING_SPECS:
        item = by_key.get(key)
        if item is None:
            continue
        used = _used(item)
        remaining = 100.0 - used
        circ = 2 * math.pi * radius
        dash = circ * remaining / 100.0
        stroke = _level_color(item, color)
        parts.append(
            f'<circle cx="170" cy="170" r="{radius}" fill="none" stroke="#21262d" stroke-width="{width}"/>'
        )
        parts.append(
            f'<circle cx="170" cy="170" r="{radius}" fill="none" stroke="{stroke}" '
            f'stroke-width="{width}" stroke-linecap="round" '
            f'stroke-dasharray="{circ:.2f} {circ:.2f}" stroke-dashoffset="{circ - dash:.2f}" '
            f'transform="rotate(-90 170 170)"/>'
        )
    return "".join(parts)


def _legend_rows(windows: list[dict], now: datetime) -> str:
    """OpenCode-style horizontal quota meters: label+reset | progress track | used %."""
    by_key = {str(w.get("key")): w for w in windows if isinstance(w, dict)}
    rows: list[str] = []
    for key, label, _radius, _width, _color, _light in _RING_SPECS:
        item = by_key.get(key)
        if item is None:
            continue
        used = _used(item)
        fill = _level_color(item, "#79c0ff")
        limited = bool(item.get("rate_limited")) or item.get("status") == "rate-limited"
        chip = '<span class="limited-chip">已限流</span>' if limited else ""
        rows.append(
            '<div class="quota-row">'
            f'<div class="quota-label"><b>{html.escape(label)}窗口</b>'
            f"<span>{html.escape(_format_reset(item.get('resets_at'), now))}</span></div>"
            f'<div class="quota-track" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="{_fmt_pct(used)}">'
            f'<span style="width:{used:.2f}%;background:{fill}"></span></div>'
            f'<div class="quota-used">已用 {_fmt_pct(used)}%{chip}</div>'
            "</div>"
        )
    return "".join(rows)


def _nice_axis(max_value: float) -> tuple[float, list[float]]:
    if not (max_value > 0):
        return 1.0, [0.0, 0.25, 0.5, 0.75, 1.0]
    target = max_value * 1.16
    rough = target / 4.0
    magnitude = 10 ** math.floor(math.log10(rough))
    step = magnitude * 10
    for mult in (1, 2, 2.5, 5, 10):
        cand = mult * magnitude
        if cand >= rough:
            step = cand
            break
    top = math.ceil(target / step) * step
    ticks = []
    val = 0.0
    while val <= top + step * 1e-6:
        ticks.append(val)
        val += step
    return top, ticks


def _smooth_path(points: list[tuple[float, float]]) -> str:
    if not points:
        return ""
    if len(points) == 1:
        return f"M {points[0][0]:.2f} {points[0][1]:.2f}"
    d = [f"M {points[0][0]:.2f} {points[0][1]:.2f}"]
    n = len(points)
    for i in range(n - 1):
        p0 = points[i - 1] if i > 0 else points[i]
        p1 = points[i]
        p2 = points[i + 1]
        p3 = points[i + 2] if i + 2 < n else p2
        c1x = p1[0] + (p2[0] - p0[0]) / 6.0
        c1y = p1[1] + (p2[1] - p0[1]) / 6.0
        c2x = p2[0] - (p3[0] - p1[0]) / 6.0
        c2y = p2[1] - (p3[1] - p1[1]) / 6.0
        d.append(f"C {c1x:.2f} {c1y:.2f} {c2x:.2f} {c2y:.2f} {p2[0]:.2f} {p2[1]:.2f}")
    return " ".join(d)


def _build_forecast_chart(forecast: dict | None) -> str:
    """Official OpenCode-style monthly projection chart.

    Green actual leg -> today; yellow forecast leg -> reset date; diagonal-hatched
    forecast area; 0 / 50 / 100 / 150% scale with a dashed monthly-limit line and
    a rounded dark X-axis band.
    """
    if not isinstance(forecast, dict):
        return ""
    start = _parse_iso(str(forecast.get("cycle_start") or ""))
    reset = _parse_iso(str(forecast.get("reset_at") or ""))
    if start is None or reset is None or reset <= start:
        return ""
    actual_pts_src: list[tuple[datetime, float]] = []
    for p in forecast.get("actual") or []:
        if not isinstance(p, dict):
            continue
        t = _parse_iso(str(p.get("t") or ""))
        try:
            v = max(0.0, float(p.get("value", 0)))
        except (TypeError, ValueError):
            continue
        if t is not None:
            actual_pts_src.append((t, v))
    fc_pts_src: list[tuple[datetime, float]] = []
    for p in forecast.get("forecast") or []:
        if not isinstance(p, dict):
            continue
        t = _parse_iso(str(p.get("t") or ""))
        try:
            v = max(0.0, float(p.get("value", 0)))
        except (TypeError, ValueError):
            continue
        if t is not None:
            fc_pts_src.append((t, v))
    if not actual_pts_src or not fc_pts_src:
        return ""
    actual_pts_src.sort()
    fc_pts_src.sort()
    projected = max(v for _, v in fc_pts_src)
    top = max(150.0, math.ceil(projected / 50.0) * 50.0)
    ticks = [float(v) for v in range(0, int(top) + 1, 50)]

    W, H = 816, 344
    pad_l, pad_r, pad_t, bottom = 78, 42, 30, 284
    t0 = start.timestamp()
    span = max(1.0, reset.timestamp() - t0)

    def X(t: datetime) -> float:
        return pad_l + (max(0.0, min(span, t.timestamp() - t0)) / span) * (W - pad_l - pad_r)

    def Y(v: float) -> float:
        return bottom - (max(0.0, min(top, v)) / top) * (bottom - pad_t)

    actual = [(X(t), Y(v)) for t, v in actual_pts_src]
    fc = [(X(t), Y(v)) for t, v in fc_pts_src]
    line_d = _smooth_path(actual)
    fc_d = " ".join(f"{'M' if i == 0 else 'L'} {x:.2f} {y:.2f}" for i, (x, y) in enumerate(fc))
    now_t = _parse_iso(str(forecast.get("now") or "")) or actual_pts_src[-1][0]
    now_x = X(now_t)
    last_actual = actual[-1]
    fy = fc[-1][1]
    hatch_area = f"M {now_x:.2f} {bottom:.2f} L {now_x:.2f} {last_actual[1]:.2f} L {fc[-1][0]:.2f} {fy:.2f} L {fc[-1][0]:.2f} {bottom:.2f} Z"

    parts: list[str] = [
        f'<svg class="forecast-svg" viewBox="0 0 {W} {H}" preserveAspectRatio="xMidYMid meet" role="img" aria-label="月度额度实际与预测折线图">',
        "<defs>",
        '<pattern id="fcHatch" width="11" height="11" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">'
        '<line x1="0" y1="0" x2="0" y2="11" stroke="#d6a637" stroke-opacity=".22" stroke-width="2.2"/></pattern>',
        "</defs>",
    ]
    # horizontal guides + Y-axis labels
    for tick in ticks:
        y = Y(tick)
        if tick == 100:
            parts.append(
                f'<line x1="{pad_l - 8}" x2="{W - pad_r + 8}" y1="{y:.2f}" y2="{y:.2f}" stroke="#5a5a5a" stroke-width="1.7" stroke-dasharray="6 6"/>'
            )
        elif tick == 0:
            parts.append(
                f'<line x1="{pad_l}" x2="{W - pad_r}" y1="{y:.2f}" y2="{y:.2f}" stroke="#3a3a3a" stroke-width="1.4"/>'
            )
        else:
            parts.append(
                f'<line x1="{pad_l}" x2="{W - pad_r}" y1="{y:.2f}" y2="{y:.2f}" stroke="#303030" stroke-width="1.2"/>'
            )
        parts.append(
            f'<text x="{pad_l - 16}" y="{y + 6:.2f}" text-anchor="end" fill="#8b8b8b" font-size="20" '
            f'font-family="-apple-system, Segoe UI, Microsoft YaHei UI, sans-serif">{int(tick)}%</text>'
        )
    # vertical today guide
    parts.append(
        f'<line x1="{now_x:.2f}" x2="{now_x:.2f}" y1="{pad_t}" y2="{bottom}" stroke="#3a3a3a" stroke-width="1.4" stroke-dasharray="3 5"/>'
    )
    # forecast hatched area
    parts.append(f'<path d="{hatch_area}" fill="url(#fcHatch)"/>')
    # actual green line + today marker
    parts.append(
        f'<path d="{line_d}" fill="none" stroke="#4ec96b" stroke-width="4" stroke-linecap="round" stroke-linejoin="round"/>'
    )
    lx, ly = last_actual
    parts.append(
        f'<circle cx="{lx:.2f}" cy="{ly:.2f}" r="9.5" fill="#262626" stroke="#4ec96b" stroke-width="4"/>'
    )
    # forecast yellow line + endpoint ring
    parts.append(
        f'<path d="{fc_d}" fill="none" stroke="#e0ad32" stroke-width="4" stroke-linecap="round" stroke-linejoin="round"/>'
    )
    fx, fy = fc[-1]
    parts.append(
        f'<circle cx="{fx:.2f}" cy="{fy:.2f}" r="9.5" fill="#262626" stroke="#e0ad32" stroke-width="4"/>'
    )
    # endpoint value label (like official "29%")
    parts.append(
        f'<text x="{fx:.2f}" y="{max(pad_t + 8, fy - 21):.2f}" text-anchor="end" fill="#edc75b" font-size="25" font-weight="600" '
        f'font-family="-apple-system, Segoe UI, sans-serif">{_fmt_pct(projected)}%</text>'
    )
    # X-axis rounded dark band + four evenly spaced date ticks
    band_top = bottom + 16
    parts.append(
        f'<rect x="{pad_l - 12}" y="{band_top}" width="{W - pad_l - pad_r + 24}" height="38" rx="9" fill="#303030"/>'
    )
    local_start = start.astimezone()
    local_reset = reset.astimezone()
    fractions = [0.0, 0.30, 0.62, 1.0]
    for i, frac in enumerate(fractions):
        mx = pad_l + frac * (W - pad_l - pad_r)
        if i == 0:
            when = local_start
        elif i == len(fractions) - 1:
            when = local_reset
        else:
            when = datetime.fromtimestamp(t0 + frac * span, tz=timezone.utc).astimezone()
        label = f"{when.month}月{when.day}日"
        anchor = "start" if i == 0 else "end" if i == len(fractions) - 1 else "middle"
        tx = mx
        if i == 0:
            tx = pad_l + 2
        elif i == len(fractions) - 1:
            tx = W - pad_r - 2
        parts.append(
            f'<text x="{tx:.2f}" y="{band_top + 26}" text-anchor="{anchor}" fill="#a8a8a8" font-size="19" '
            f'font-family="-apple-system, Segoe UI, Microsoft YaHei UI, sans-serif">{label}</text>'
        )
    parts.append("</svg>")
    return "".join(parts)


def _forecast_summary(forecast: dict | None) -> dict:
    if not isinstance(forecast, dict):
        return {
            "current": "—",
            "projected": "—",
            "daily_rate": "—",
            "desc": "月度预测暂不可用",
            "reset_label": "",
            "has": False,
        }
    try:
        projected = float(forecast.get("projected_percent", 0))
        daily = float(forecast.get("daily_rate", 0))
        current = float(forecast.get("current_percent", 0))
    except (TypeError, ValueError):
        return {
            "current": "—",
            "projected": "—",
            "daily_rate": "—",
            "desc": "月度预测暂不可用",
            "reset_label": "",
            "has": False,
        }
    reset = _parse_iso(str(forecast.get("reset_at") or ""))
    if reset:
        local = reset.astimezone()
        reset_label = f"{local.year}年{local.month}月{local.day}日"
    else:
        reset_label = "月底"
    renewal = f"{reset_label}续费" if reset else reset_label
    return {
        "current": _fmt_pct(current),
        "projected": _fmt_pct(projected),
        "daily_rate": _fmt_pct(daily),
        "desc": f"Go 用量 · {renewal} · 按当前速度，将达到 {_fmt_pct(projected)}%",
        "reset_label": reset_label,
        "has": True,
    }


def _build_daily_cost_bars(export_info: dict) -> str:
    """Daily estimated-cost bars (official green), matching WebUI's usage trend."""
    days = [
        d
        for d in (export_info.get("days") or [])
        if isinstance(d, dict) and isinstance(d.get("day"), str)
    ]
    if not days:
        return ""
    vals: list[float] = []
    for d in days:
        try:
            v = max(0.0, float(d.get("cost_usd") or 0))
        except (TypeError, ValueError):
            v = 0.0
        vals.append(v)
    max_val = max(vals) if vals else 0.0
    top, ticks = _nice_axis(max_val if max_val > 0 else 1.0)
    W, H = 768, 218
    pad_l, pad_r, pad_t, pad_b = 64, 12, 30, 40
    bottom = H - pad_b
    plot_w = W - pad_l - pad_r
    n = len(days)
    slot = plot_w / n
    bar_w = max(8.0, min(38.0, slot * 0.44))

    def Y(v):
        return bottom - max(0.0, min(1.0, v / top)) * (bottom - pad_t)

    def axis_money(v: float) -> str:
        if abs(v) < 1e-9:
            return "$0"
        txt = f"{v:.2f}".rstrip("0").rstrip(".")
        return f"${txt}"

    parts = [
        f'<svg class="daily-svg" viewBox="0 0 {W} {H}" preserveAspectRatio="xMidYMid meet" role="img" aria-label="每日估算成本柱状图">'
    ]
    for tick in ticks:
        y = Y(tick)
        dash = "" if tick == 0 else ' stroke-dasharray="3 6"'
        stroke = "#454545" if tick == 0 else "#333333"
        parts.append(
            f'<line x1="{pad_l}" x2="{W - pad_r}" y1="{y:.2f}" y2="{y:.2f}" stroke="{stroke}" stroke-width="1.6"{dash}/>'
        )
        parts.append(
            f'<text x="{pad_l - 13}" y="{y + 6.5:.2f}" text-anchor="end" fill="#929292" font-size="18" '
            f'font-family="-apple-system, Segoe UI, Microsoft YaHei UI, sans-serif">{axis_money(tick)}</text>'
        )
    for i, (d, v) in enumerate(zip(days, vals, strict=False)):
        cx = pad_l + slot * (i + 0.5)
        x = cx - bar_w / 2
        label = d["day"][5:].replace("-", "/")
        if v > 0:
            y = Y(v)
            h = max(3.0, bottom - y)
            value_label = f"${v:.2f}" if v >= 0.01 else f"${v:.4f}".rstrip("0")
            parts.append(
                f'<rect x="{x:.2f}" y="{y:.2f}" width="{bar_w:.2f}" height="{h:.2f}" rx="3.5" fill="#4ec96b" opacity=".94"/>'
            )
            parts.append(
                f'<text x="{cx:.2f}" y="{y - 8:.2f}" text-anchor="middle" fill="#c8c8c8" font-size="18" font-weight="500" '
                f'font-family="-apple-system, Segoe UI, Microsoft YaHei UI, sans-serif">{value_label}</text>'
            )
        else:
            parts.append(
                f'<rect x="{x:.2f}" y="{bottom - 2:.2f}" width="{bar_w:.2f}" height="2" rx="1" fill="#444444"/>'
            )
        parts.append(
            f'<text x="{cx:.2f}" y="{H - 10}" text-anchor="middle" fill="#a8a8a8" font-size="19" '
            f'font-family="-apple-system, Segoe UI, Microsoft YaHei UI, sans-serif">{label}</text>'
        )
    parts.append("</svg>")
    return "".join(parts)


def _build_recent_panel(export_info: dict | None) -> str:
    """Use the newly unlocked usage-export: token composition + KPI strip."""
    if not isinstance(export_info, dict) or not export_info.get("available"):
        return ""
    totals = export_info.get("totals") or {}
    if not isinstance(totals, dict):
        return ""
    requests = float(totals.get("requests") or 0)
    inp = float(totals.get("input_tokens") or 0)
    out = float(totals.get("output_tokens") or 0)
    cache = float(totals.get("cache_tokens") or 0)
    cache_read = float(totals.get("cache_read_tokens") or cache)
    cache_write = float(totals.get("cache_write_tokens") or 0)
    cost = float(totals.get("cost_usd") or 0)
    prompt_tokens = inp + cache_read + cache_write
    cache_hit_rate = (cache_read / prompt_tokens * 100.0) if prompt_tokens > 0 else None
    active_days = 0
    for d in export_info.get("days") or []:
        if isinstance(d, dict) and (
            float(d.get("requests") or 0) > 0 or float(d.get("cost_usd") or 0) > 0
        ):
            active_days += 1
    avg_cost = cost / active_days if active_days > 0 else 0.0
    total_tokens = inp + out + cache
    denom = total_tokens if total_tokens > 0 else 1.0
    segments = [
        ("缓存读取", cache_read, "#4ec96b"),
        ("输入", inp, "#79c0ff"),
        ("输出", out, "#e0ad32"),
    ]
    bars = "".join(
        f'<span style="width:{max(0.0, v / denom * 100):.3f}%;background:{color}" title="{html.escape(name)}"></span>'
        for name, v, color in segments
        if v > 0
    )
    legend = "".join(
        f'<span><i style="background:{color}"></i>{html.escape(name)} <b>{_fmt_compact(v)}</b></span>'
        for name, v, color in segments
    )
    hit_text = f"{cache_hit_rate:.1f}%" if cache_hit_rate is not None else "—"
    legend += (
        '<span class="token-hit" title="缓存命中率 = 缓存读取 ÷（输入 + 缓存读取 + 缓存写入）">'
        f"缓存命中率 <b>{hit_text}</b></span>"
    )
    days = [d for d in (export_info.get("days") or []) if isinstance(d, dict)]
    active = [d for d in days if float(d.get("cost_usd") or 0) > 0]
    top_models = export_info.get("top_models") or []
    top_name = ""
    if top_models and isinstance(top_models[0], dict):
        top_name = str(top_models[0].get("model") or "")
    range_label = ""
    if export_info.get("from") and export_info.get("to"):
        range_label = f"{export_info['from'][5:].replace('-', '/')} – {export_info['to'][5:].replace('-', '/')}"
    stats = [
        ("请求数", _fmt_int(requests)),
        ("估算成本", f"${cost:.2f}"),
        ("活跃日均成本", f"${avg_cost:.2f}"),
        ("总 Tokens", _fmt_compact(total_tokens)),
    ]
    stat_html = "".join(
        f'<div class="recent-stat"><span>{html.escape(label)}</span><b>{html.escape(value)}</b></div>'
        for label, value in stats
    )
    foot = f"Top 模型 <b>{html.escape(top_name)}</b>" if top_name else "Top 模型暂无"
    daily_chart = _build_daily_cost_bars(export_info)
    daily_html = ""
    if daily_chart:
        daily_html = (
            '<div class="daily-head"><h3>每日用量走势</h3><span>估算成本 · USD</span></div>'
            f'<div class="daily-chart">{daily_chart}</div>'
        )
    return (
        '<section class="panel recent-panel">'
        f'<div class="recent-head"><h2>近 7 日实测用量</h2><span>{html.escape(range_label)}'
        + (f" · {len(active)} 个活跃日" if active_days else "")
        + "</span></div>"
        f'<div class="recent-stats">{stat_html}</div>'
        + daily_html
        + f'<div class="token-bar" role="img" aria-label="Token 结构">{bars}</div>'
        f'<div class="token-legend">{legend}</div>'
        f'<div class="recent-foot">{foot}</div>'
        "</section>"
    )


def build_card_html(
    windows: list[dict],
    *,
    forecast: dict | None = None,
    export_info: dict | None = None,
    now: datetime | None = None,
) -> str:
    now = now or datetime.now(timezone.utc)
    windows = [w for w in (windows or []) if isinstance(w, dict)]
    limited = any(bool(w.get("rate_limited")) for w in windows)
    max_used = max((_used(w) for w in windows), default=0.0)
    if limited or max_used >= 90:
        status_key, status_text = "danger", "已限流" if limited else "额度紧张"
    elif max_used >= 70:
        status_key, status_text = "warn", "额度偏低"
    else:
        status_key, status_text = "ok", "额度充足"
    stamp = now.astimezone().strftime("%Y-%m-%d %H:%M")
    summary = _forecast_summary(forecast)
    renewal_text = (
        f"{summary['reset_label']}续费"
        if summary["has"] and forecast and forecast.get("reset_at")
        else "月度额度"
    )
    chart = _build_forecast_chart(forecast)
    recent = _build_recent_panel(export_info)
    if chart:
        forecast_body = f'<div class="forecast-chart">{chart}</div>'
    else:
        forecast_body = '<div class="forecast-empty">暂无月度额度数据，无法预测本月用量。</div>'
    return _TEMPLATE.substitute(
        quota_rows=_legend_rows(windows, now),
        status_key=status_key,
        status_text=status_text,
        stamp=html.escape(stamp),
        renewal=html.escape(renewal_text),
        fc_current=html.escape(summary["current"]),
        fc_projected=html.escape(summary["projected"]),
        fc_rate=html.escape(summary["daily_rate"]),
        fc_desc=html.escape(summary["desc"]),
        fc_body=forecast_body,
        fc_has="" if summary["has"] else "fc-disabled",
        recent_panel=recent,
    )


def _sync_screenshot(html_text: str, out_path: str) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True, args=["--hide-scrollbars", "--force-color-profile=srgb"]
        )
        try:
            page = browser.new_page(
                viewport={"width": CARD_WIDTH, "height": CARD_HEIGHT},
                device_scale_factor=2,
            )
            page.set_content(html_text, wait_until="load", timeout=20000)
            page.wait_for_timeout(250)
            page.screenshot(path=out_path, full_page=False, type="png")
        finally:
            browser.close()


async def render_quota_card(
    windows: list[dict],
    out_dir: str | os.PathLike[str],
    *,
    forecast: dict | None = None,
    export_info: dict | None = None,
    now: datetime | None = None,
) -> str | None:
    """Render a portrait PNG card; returns its path, or None if rendering failed."""
    try:
        if forecast is None and windows:
            try:
                from .core import usage_forecast
            except ImportError:  # pragma: no cover - direct module import in tooling
                usage_forecast = None  # type: ignore[assignment]
            if usage_forecast is not None:
                try:
                    forecast = usage_forecast(windows, None, now=now)
                except Exception:
                    forecast = None
        html_text = build_card_html(windows, forecast=forecast, export_info=export_info, now=now)
        target_dir = Path(out_dir)
        target_dir.mkdir(parents=True, exist_ok=True)
        name = f"quota_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.png"
        out_path = target_dir / name
        await asyncio.to_thread(_sync_screenshot, html_text, str(out_path))
        if not out_path.is_file() or out_path.stat().st_size == 0:
            return None
        cards = sorted(
            target_dir.glob("quota_*.png"), key=lambda p: p.stat().st_mtime, reverse=True
        )
        for old in cards[8:]:
            with contextlib.suppress(OSError):
                old.unlink()
        return str(out_path)
    except Exception:
        return None


_TEMPLATE = Template(
    (Path(__file__).with_name("quota_card_template.html")).read_text(encoding="utf-8")
)
