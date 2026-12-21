"""Pure helpers for the OpenCode Go usage dashboard plugin.

Dashboard-only plugin: there is no provider-adapter or model-sync code here.
This module deliberately imports only the standard library so the data
helpers can be unit-tested without AstrBot: usage-window normalization, Console
usage export parsing and aggregation, reading the native AstrBot OpenCode Go
provider configuration, and recognizing the provider rows written by older
versions of this plugin for one-time cleanup.
"""

from __future__ import annotations

import csv
import io
import math
import re
from collections.abc import Mapping
from datetime import date, datetime, timedelta, timezone

PLUGIN_NAME = "astrbot_plugin_opencode_go_dashboard"
PLUGIN_VERSION = "0.5.3"
USER_AGENT = f"astrbot-opencode-go-dashboard/{PLUGIN_VERSION}"

#: Upstream endpoints used by the dashboard and /ocusage.
USAGE = "https://opencode.ai/inference/go/v1/usage"
CONSOLE_ME = "https://opencode.ai/console/api/v2/me"
CONSOLE_USAGE_EXPORT = "https://opencode.ai/console/api/v2/usage/export"

#: AstrBot 4.30.5 native OpenCode Go provider source identifiers.
NATIVE_GO_CHAT_TYPE = "opencode_go_chat_completion"
NATIVE_OPENCODE_PROVIDER = "opencode"

#: Plugin package names used before the dashboard-only rename; their data
#: directories may still hold the old provider-sync state file.
LEGACY_PLUGIN_NAMES = ("astrbot_plugin_opencode_provider",)

#: Markers written by provider-sync versions of this plugin (including the
#: unreleased local 0.3.0/0.4.x packages).  Kept only to recognise and clean
#: up the sources/model rows those versions created; this plugin no longer
#: registers a provider adapter.
LEGACY_OWNER = "IOmoyu/astrbot_plugin_opencode_provider"
LEGACY_ADAPTER = "iomoyu_opencode_provider_chat"
LEGACY_BASES = {
    "go": "https://opencode.ai/inference/go/openai/v1",
    "zen": "https://opencode.ai/inference/openai/v1",
}
LEGACY_SOURCE_IDS = {"go": "OpenCode Go", "zen": "OpenCode Zen"}

#: Ranges supported by the Console usage export endpoint (UTC days incl. today).
USAGE_RANGE_DAYS = {"7d": 7, "30d": 30}
#: Columns the usage export CSV must provide (cache-write columns are optional).
USAGE_CSV_REQUIRED = (
    "day",
    "user_type",
    "user_id",
    "provider",
    "model",
    "requests",
    "input_tokens",
    "output_tokens",
    "cost_usd",
)

#: Window order/labels used by the WebUI quota dashboard.
USAGE_WINDOWS = (
    ("rolling", "5 小时"),
    ("weekly", "每周"),
    ("monthly", "每月"),
)


def _config_rows(value) -> list[Mapping]:
    """Return list entries that are mapping rows (tolerant of missing/bad data)."""
    if not isinstance(value, list):
        return []
    return [row for row in value if isinstance(row, Mapping)]


def _key_values(row: Mapping) -> list[str]:
    """Extract non-empty API key strings from one provider/source row.

    Covers the native layouts: chat/decision rows use ``key`` (string or list),
    the embedding template uses ``embedding_api_key``.
    """
    values: list[str] = []
    raw = row.get("key")
    if isinstance(raw, str):
        values.append(raw)
    elif isinstance(raw, list):
        values.extend(item for item in raw if isinstance(item, str))
    embedding = row.get("embedding_api_key")
    if isinstance(embedding, str):
        values.append(embedding)
    return [value.strip() for value in values if value.strip()]


def native_go_keys(config) -> list[str]:
    """Candidate OpenCode Go API keys found in AstrBot's provider config.

    Priority: native ``opencode_go_chat_completion`` sources, native chat
    provider rows (inline/legacy layout), then the ``OpenCode Go Embedding`` and
    ``OpenCode Go System One`` templates (``provider == "opencode"`` with
    provider_type embedding/decision).  Enabled rows are preferred over disabled
    ones.  Values are returned as stored so the caller can resolve ``$ENV``
    references; duplicates are removed in order.
    """
    if not isinstance(config, Mapping):
        return []
    sources = _config_rows(config.get("provider_sources"))
    providers = _config_rows(config.get("provider"))
    ordered: list[Mapping] = []
    ordered.extend(source for source in sources if source.get("type") == NATIVE_GO_CHAT_TYPE)
    ordered.extend(row for row in providers if row.get("type") == NATIVE_GO_CHAT_TYPE)
    for rows in (sources, providers):
        for row in rows:
            if row.get("provider") != NATIVE_OPENCODE_PROVIDER:
                continue
            if row.get("provider_type") in ("embedding", "decision"):
                ordered.append(row)
    enabled = [row for row in ordered if bool(row.get("enable", True))]
    disabled = [row for row in ordered if not bool(row.get("enable", True))]
    seen: set[str] = set()
    keys: list[str] = []
    for row in [*enabled, *disabled]:
        for value in _key_values(row):
            if value not in seen:
                seen.add(value)
                keys.append(value)
    return keys


def _legacy_source_owned(source) -> bool:
    return (
        isinstance(source, Mapping)
        and source.get("type") == LEGACY_ADAPTER
        and source.get("oc_provider_owner") == LEGACY_OWNER
        and source.get("oc_provider_plan") in LEGACY_BASES
        and source.get("id") == LEGACY_SOURCE_IDS[source["oc_provider_plan"]]
        and source.get("api_base") == LEGACY_BASES[source["oc_provider_plan"]]
    )


def _legacy_row_owned(row) -> bool:
    return (
        isinstance(row, Mapping)
        and row.get("type") == LEGACY_ADAPTER
        and row.get("oc_provider_owner") == LEGACY_OWNER
        and row.get("oc_provider_plan") in LEGACY_BASES
        and row.get("api_base") == LEGACY_BASES[row["oc_provider_plan"]]
        and isinstance(row.get("model"), str)
    )


def legacy_provider_state(config) -> dict:
    """Identify provider rows created by provider-sync (pre-dashboard-only) versions.

    Returns ``{"sources": [...], "rows": [...]}``.  Only entries marked as ours
    by ``legacy_source_owned``/``legacy_row_owned`` (or model rows referencing an
    actual legacy source, or orphan rows still referencing our old source IDs
    when no such source exists any more) are included, so user-created or
    native OpenCode Go provider entries are left untouched.
    """
    if not isinstance(config, Mapping):
        return {"sources": [], "rows": []}
    sources = _config_rows(config.get("provider_sources"))
    providers = _config_rows(config.get("provider"))
    legacy_sources = [source for source in sources if _legacy_source_owned(source)]
    existing_ids = {source.get("id") for source in sources if isinstance(source.get("id"), str)}
    target_ids = {
        source.get("id") for source in legacy_sources if isinstance(source.get("id"), str)
    }
    target_ids |= set(LEGACY_SOURCE_IDS.values()) - existing_ids
    legacy_rows = [
        row
        for row in providers
        if _legacy_row_owned(row) or row.get("provider_source_id") in target_ids
    ]
    return {"sources": legacy_sources, "rows": legacy_rows}


def usage_text(data):
    u = data.get("usage") if isinstance(data, Mapping) else None
    if not isinstance(u, Mapping):
        return "未返回用量窗口，请在 OpenCode Console 查看。"
    rows = []
    for name, label in USAGE_WINDOWS:
        value = u.get(name)
        pct = _window_percent(value)
        if pct is None:
            continue
        status = "（已限流）" if value.get("status") == "rate-limited" else ""
        reset = value.get("resetsAt")
        suffix = f" · 重置 {reset}" if isinstance(reset, str) else ""
        rows.append(f"{label}：已用 {pct:.0f}%{status}{suffix}")
    return "\n".join(rows) or "未返回有效用量窗口。"


def _window_percent(value) -> float | None:
    """Validated 0-100 percentage of one usage window, or None."""
    if not isinstance(value, Mapping):
        return None
    pct = value.get("percent")
    if isinstance(pct, bool) or not isinstance(pct, (int, float)):
        return None
    if not 0 <= pct <= 100:
        return None
    return float(pct)


def usage_payload(data):
    """Normalize the OpenCode Go usage response for the WebUI dashboard.

    Returns ``{"windows": [...], "usable": bool}`` where each window carries
    ``key``, ``label``, ``percent``, ``status``, ``rate_limited`` and
    ``resets_at``.  Only the documented percentage windows are exposed; model
    level remaining-call estimates are not part of the public usage API.
    """
    if not isinstance(data, Mapping):
        raise ValueError("额度数据格式异常")
    usage = data.get("usage")
    windows = []
    if isinstance(usage, Mapping):
        for key, label in USAGE_WINDOWS:
            value = usage.get(key)
            pct = _window_percent(value)
            if pct is None:
                continue
            status = value.get("status")
            reset = value.get("resetsAt")
            windows.append(
                {
                    "key": key,
                    "label": label,
                    "percent": round(pct, 1),
                    "status": status if isinstance(status, str) else "unknown",
                    "rate_limited": status == "rate-limited",
                    "resets_at": reset if isinstance(reset, str) else None,
                }
            )
    return {"windows": windows, "usable": bool(windows)}


# --------------------------------------------------------------------------
# WebUI dashboard helpers (pure, host independent)
# --------------------------------------------------------------------------

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _utc_date(value=None) -> date:
    if value is None:
        return datetime.now(timezone.utc).date()
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).date() if value.tzinfo else value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        return date.fromisoformat(value[:10])
    raise ValueError("日期格式异常")


def _empty_totals() -> dict:
    return {
        "requests": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "cache_tokens": 0,
        "cost_usd": 0.0,
    }


def _csv_int(row: Mapping, key: str) -> int:
    try:
        value = float(row.get(key, "") or 0)
    except (TypeError, ValueError):
        return 0
    return int(value) if math.isfinite(value) else 0


def _required_int(row: Mapping, key: str, line_no: int) -> int:
    raw = row.get(key, "")
    if raw == "":
        raise ValueError(f"用量导出格式异常：第 {line_no} 行缺少 {key}")
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"用量导出格式异常：第 {line_no} 行 {key} 无效") from exc
    if not math.isfinite(value):
        raise ValueError(f"用量导出格式异常：第 {line_no} 行 {key} 无效")
    return int(value)


def parse_usage_csv(text) -> list[dict]:
    """Parse and validate the CSV returned by ``GET /console/api/v2/usage/export``.

    Empty bodies, non-CSV/HTML pages, missing required columns and malformed
    data rows raise ``ValueError`` so the dashboard marks the export unavailable
    instead of silently reporting zero usage.  A header-only CSV is a valid
    empty export.
    """
    if not isinstance(text, str):
        raise ValueError("unexpected usage export")
    body = text.lstrip("\ufeff")
    if not body.strip():
        raise ValueError("用量导出格式异常：响应为空")
    reader = csv.DictReader(io.StringIO(body))
    if not reader.fieldnames:
        raise ValueError("用量导出格式异常：缺少表头")
    field_names = {str(name).strip() for name in reader.fieldnames if name is not None}
    missing = [column for column in USAGE_CSV_REQUIRED if column not in field_names]
    if missing:
        raise ValueError("用量导出格式异常：缺少列 " + "、".join(missing))
    rows: list[dict] = []
    for line_no, raw in enumerate(reader, start=2):
        if not isinstance(raw, dict):
            continue
        norm = {
            str(k).strip(): (v.strip() if isinstance(v, str) else "")
            for k, v in raw.items()
            if k is not None
        }
        if not any(norm.values()):
            continue
        day = norm.get("day", "")
        if not _DATE_RE.fullmatch(day):
            raise ValueError(f"用量导出格式异常：第 {line_no} 行 day 无效")
        try:
            date.fromisoformat(day)
        except ValueError as exc:
            raise ValueError(f"用量导出格式异常：第 {line_no} 行 day 无效") from exc
        requests = _required_int(norm, "requests", line_no)
        input_tokens = _required_int(norm, "input_tokens", line_no)
        output_tokens = _required_int(norm, "output_tokens", line_no)
        cost_text = norm.get("cost_usd", "")
        micro_text = norm.get("cost_micro_cents", "")
        if cost_text == "" and micro_text == "":
            raise ValueError(f"用量导出格式异常：第 {line_no} 行缺少成本")
        cost = 0.0
        if cost_text != "":
            try:
                cost = float(cost_text)
            except ValueError as exc:
                raise ValueError(f"用量导出格式异常：第 {line_no} 行 cost_usd 无效") from exc
            if not math.isfinite(cost):
                raise ValueError(f"用量导出格式异常：第 {line_no} 行 cost_usd 无效")
        if cost == 0 and micro_text != "":
            try:
                micro = float(micro_text)
            except ValueError as exc:
                raise ValueError(
                    f"用量导出格式异常：第 {line_no} 行 cost_micro_cents 无效"
                ) from exc
            if not math.isfinite(micro):
                raise ValueError(f"用量导出格式异常：第 {line_no} 行 cost_micro_cents 无效")
            cost = int(micro) / 100_000_000
        read_tokens = _csv_int(norm, "cache_read_tokens")
        write_tokens = _csv_int(norm, "cache_write_5m_tokens") + _csv_int(
            norm, "cache_write_1h_tokens"
        )
        rows.append(
            {
                "day": day,
                "user_type": norm.get("user_type", ""),
                "user_id": norm.get("user_id", ""),
                "user_name": norm.get("user_name", ""),
                "provider": norm.get("provider", ""),
                "model": norm.get("model", ""),
                "requests": requests,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cache_read_tokens": read_tokens,
                "cache_write_tokens": write_tokens,
                "cache_tokens": read_tokens + write_tokens,
                "cost_usd": cost,
            }
        )
    return rows


def summarize_usage(rows, range_key="7d", today=None) -> dict:
    """Aggregate usage rows into daily series, totals and top models."""
    if range_key not in USAGE_RANGE_DAYS:
        raise ValueError("统计范围无效")
    if not isinstance(rows, list):
        raise ValueError("用量数据格式异常")
    end = _utc_date(today)
    start = end - timedelta(days=USAGE_RANGE_DAYS[range_key] - 1)
    start_str, end_str = start.isoformat(), end.isoformat()

    daily: dict[str, dict] = {}
    for offset in range(USAGE_RANGE_DAYS[range_key]):
        day = (start + timedelta(days=offset)).isoformat()
        daily[day] = {"day": day, **_empty_totals()}
    totals = _empty_totals()
    models: dict[tuple[str, str], dict] = {}

    for row in rows:
        if not isinstance(row, Mapping):
            continue
        day = row.get("day")
        if not isinstance(day, str) or not (start_str <= day <= end_str):
            continue
        bucket = daily.get(day)
        if bucket is None:
            continue
        try:
            cost = float(row.get("cost_usd") or 0.0)
            req = int(row.get("requests") or 0)
            inp = int(row.get("input_tokens") or 0)
            out = int(row.get("output_tokens") or 0)
            cache_read = int(row.get("cache_read_tokens") or 0)
            cache_write = int(row.get("cache_write_tokens") or 0)
            cache = int(row.get("cache_tokens") or (cache_read + cache_write))
        except (TypeError, ValueError):
            continue
        for target in (bucket, totals):
            target["requests"] += req
            target["input_tokens"] += inp
            target["output_tokens"] += out
            target["cache_read_tokens"] += cache_read
            target["cache_write_tokens"] += cache_write
            target["cache_tokens"] += cache
            target["cost_usd"] += cost
        key = (str(row.get("provider") or ""), str(row.get("model") or ""))
        model = models.get(key)
        if model is None:
            model = {"provider": key[0], "model": key[1], **_empty_totals()}
            models[key] = model
        model["requests"] += req
        model["input_tokens"] += inp
        model["output_tokens"] += out
        model["cache_read_tokens"] += cache_read
        model["cache_write_tokens"] += cache_write
        model["cache_tokens"] += cache
        model["cost_usd"] += cost

    for item in [totals, *daily.values(), *models.values()]:
        item["cost_usd"] = round(item["cost_usd"], 6)

    total_cost = totals["cost_usd"]
    total_requests = totals["requests"]
    ranked = sorted(
        models.values(),
        key=lambda m: (-m["cost_usd"], -m["requests"], m["model"]),
    )
    top = ranked[:8]
    for model in top:
        if total_cost > 0:
            model["share"] = round(model["cost_usd"] / total_cost, 4)
            model["share_basis"] = "cost"
        elif total_requests > 0:
            model["share"] = round(model["requests"] / total_requests, 4)
            model["share_basis"] = "requests"
        else:
            model["share"] = 0.0
            model["share_basis"] = "requests"
    rest = ranked[len(top) :]
    other = {
        "count": len(rest),
        "requests": sum(m["requests"] for m in rest),
        "cost_usd": round(sum(m["cost_usd"] for m in rest), 6),
    }
    return {
        "range": range_key,
        "from": start_str,
        "to": end_str,
        "days": [
            daily[(start + timedelta(days=i)).isoformat()]
            for i in range(USAGE_RANGE_DAYS[range_key])
        ],
        "totals": totals,
        "top_models": top,
        "other": other,
    }


def account_payload(data) -> dict:
    """Extract the access fields of ``GET /console/api/v2/me``.

    Only the resolved scopes and permission preset leave this function; the
    workspace, credential kind, key owner and role are intentionally dropped
    because the dashboard neither displays nor needs them.
    """
    if not isinstance(data, Mapping):
        raise ValueError("账户数据格式异常")
    scopes = data.get("scopes")
    permissions = data.get("permissions")
    return {
        "scopes": [s for s in scopes if isinstance(s, str)] if isinstance(scopes, list) else [],
        "permissions": permissions if isinstance(permissions, str) else None,
    }


def account_can(account, scope: str):
    """Best-effort scope check from ``/api/v2/me``; None means unknown."""
    if not isinstance(account, Mapping):
        return None
    scopes = account.get("scopes")
    if isinstance(scopes, list) and scope in scopes:
        return True
    permissions = account.get("permissions")
    if permissions in ("all", "read"):
        return True
    if isinstance(scopes, list) and scopes:
        return False
    if permissions == "restricted":
        return False
    return None
