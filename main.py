"""AstrBot plugin: OpenCode Go quota dashboard (dashboard-only, AstrBot 4.30.5+).

Model provider sourcing is handled by AstrBot's native OpenCode Go provider
(``opencode_go_chat_completion``).  This plugin only exposes the WebUI quota
dashboard (``/usage`` and ``/dashboard`` plugin Web APIs) and the ``/ocusage``
command.  It reuses the plugin's optional ``api_key`` override or, when that
is empty, the API key of the native OpenCode Go provider configured in AstrBot.
Legacy provider sources/model rows created by older provider-sync versions are
removed once during ``initialize``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import secrets
import time
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path

import httpx
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star
from astrbot.api.util import get_astrbot_data_path

from .compat import (
    WEB_API_AVAILABLE,
    error_response,
    json_response,
    request,
    unregister_web_apis,
)
from .core import (
    CONSOLE_ME,
    CONSOLE_USAGE_EXPORT,
    LEGACY_PLUGIN_NAMES,
    PLUGIN_NAME,
    USAGE,
    USAGE_RANGE_DAYS,
    USER_AGENT,
    account_can,
    account_payload,
    legacy_provider_state,
    native_go_keys,
    parse_usage_csv,
    summarize_usage,
    usage_forecast,
    usage_payload,
    usage_text,
)
from .quota_card import render_quota_card

#: Timeout for upstream API requests.
REQUEST_TIMEOUT = 20.0
#: Refuse to parse absurdly large upstream responses.
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
#: Cache lifetime for the WebUI usage dashboard endpoint (seconds).
USAGE_CACHE_SECONDS = 30.0
#: Cache lifetimes for the other dashboard sections.
ACCOUNT_CACHE_SECONDS = 300.0
EXPORT_CACHE_SECONDS = 300.0
#: Cached usage summaries are capped to avoid unbounded growth.
SUMMARY_CACHE_MAX = 8
#: Refuse absurdly large usage-export CSV files.
MAX_CSV_BYTES = 16 * 1024 * 1024
#: Plugin Web API routes registered by this plugin.
WEB_ROUTES = (
    f"/{PLUGIN_NAME}/usage",
    f"/{PLUGIN_NAME}/dashboard",
)
#: Shown when neither the plugin override nor the native Go provider has a key.
NO_KEY_MESSAGE = (
    "未找到 OpenCode Go API Key：请先在 AstrBot「模型提供商」中配置 OpenCode Go 来源，"
    "或在插件配置填写 api_key"
)


def _resolve_key_reference(value: str) -> str:
    """Resolve AstrBot's ``$ENV`` / ``${ENV}`` provider key references."""
    if not value.startswith("$"):
        return value
    name = value[1:]
    if name.startswith("{") and name.endswith("}"):
        name = name[1:-1]
    if not name:
        return ""
    return os.environ.get(name, "").strip()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


async def _get_stream_bytes(
    url: str,
    key: str,
    *,
    accept: str,
    limit: int,
    too_large: str,
) -> bytes:
    """GET ``url`` with one credential, streaming and enforcing a size cap.

    Redirects are refused and the body is read incrementally so an oversized or
    malicious response is rejected before it can exhaust AstrBot's memory.
    """
    headers = {
        "Authorization": "Bearer " + key,
        "User-Agent": USER_AGENT,
        "Accept": accept,
    }
    async with (
        httpx.AsyncClient(
            timeout=REQUEST_TIMEOUT,
            follow_redirects=False,
        ) as client,
        client.stream("GET", url, headers=headers) as response,
    ):
        if response.status_code != 200:
            raise OpenCodeHTTPError(
                response.status_code,
                retry_after=response.headers.get("Retry-After"),
            )
        declared = response.headers.get("Content-Length")
        if declared and declared.strip().isdigit() and int(declared) > limit:
            raise ValueError(too_large)
        chunks: list[bytes] = []
        total = 0
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total > limit:
                raise ValueError(too_large)
            chunks.append(chunk)
    return b"".join(chunks)


async def api_get_csv(url: str, key: str) -> str:
    """Stream a CSV document (Console usage export) with a hard size limit."""
    raw = await _get_stream_bytes(
        url,
        key,
        accept="text/csv",
        limit=MAX_CSV_BYTES,
        too_large="用量导出文件过大，已拒绝解析",
    )
    return raw.decode("utf-8", errors="replace")


class OpenCodeHTTPError(RuntimeError):
    """Upstream returned a non-200 status; carries the status code only."""

    def __init__(self, status: int, *, retry_after: str | None = None):
        self.status = status
        self.retry_after = retry_after
        super().__init__(f"OpenCode HTTP {status}")


def _redact(text: str, key: str) -> str:
    """Best-effort redaction so a key can never reach a log line."""
    if key and key in text:
        return text.replace(key, "***")
    return text


def _friendly_error(exc: BaseException) -> str:
    """Translate technical failures into actionable, secret-free messages."""
    if isinstance(exc, OpenCodeHTTPError):
        retry_after = (exc.retry_after or "").strip()
        if exc.status == 429 and retry_after.isdigit():
            return f"请求过于频繁，请 {retry_after} 秒后重试"
        return {
            401: "API Key 无效或已吊销，请检查 AstrBot 原生 OpenCode Go 提供商或插件配置中的 Key",
            403: "当前账户无权使用该计划，请检查订阅或 Key 权限",
            404: "OpenCode 接口不存在，插件可能已过期，请检查更新",
            429: "请求过于频繁，请稍后再试",
        }.get(exc.status, f"OpenCode 返回 HTTP {exc.status}，请稍后重试")
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return "请求 opencode.ai 超时，请检查网络或代理设置"
    if isinstance(exc, httpx.ConnectError):
        return "无法连接 opencode.ai，请检查网络、DNS 或代理设置"
    if isinstance(exc, httpx.HTTPError):
        return f"网络请求失败（{type(exc).__name__}）"
    if isinstance(exc, ValueError):
        return str(exc) or "OpenCode 返回的数据格式异常"
    return f"操作失败（{type(exc).__name__}）"


def _export_error(exc: BaseException) -> str:
    if isinstance(exc, OpenCodeHTTPError):
        mapping = {
            400: "导出参数无效",
            401: "API Key 无效或已吊销，请检查 AstrBot 原生 OpenCode Go 提供商或插件配置中的 Key",
            403: "当前 Key 没有用量导出权限（需 Usage › Read，且为所有者/管理员或服务账号）",
            429: "Console API 请求过于频繁，请稍后重试",
            503: "Console 日汇总尚未就绪，请稍后重试",
        }
        if exc.status in mapping:
            return mapping[exc.status]
    return _friendly_error(exc)


async def api_get(url: str, key: str):
    """GET a JSON document from the fixed OpenCode origin.

    Proxy behaviour is inherited from AstrBot (process environment variables and
    provider/model-level overrides); the auxiliary request only pins the origin,
    refuses redirects and caps the response size, so the API key cannot be
    redirected to an unexpected host.
    """
    raw = await _get_stream_bytes(
        url,
        key,
        accept="application/json",
        limit=MAX_RESPONSE_BYTES,
        too_large="opencode.ai 响应体过大，已拒绝解析",
    )
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise ValueError("opencode.ai 返回的不是 JSON，可能被网关或代理拦截") from exc


class OpenCodeGoDashboardPlugin(Star):
    """Dashboard-only plugin; no provider adapter or model sync is registered."""

    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self._usage_cache: tuple[float, str, dict] | None = None
        self._account_cache: tuple[float, str, dict] | None = None
        self._export_cache: tuple[float, str, list, str, str] | None = None
        # Derived aggregates are keyed by upstream snapshot metadata so polling
        # does not repeat CPU-heavy work on the event loop.
        self._summary_cache: dict[tuple[str, str, str, str], dict] = {}
        # Per-cache fetch generations: overlapping/key-changed fetches may only
        # publish results that are still current.
        self._usage_gen = 0
        self._account_gen = 0
        self._export_gen = 0
        self._register_web_apis(context)

    # ------------------------------------------------------------------ config
    @property
    def _api_key(self) -> str:
        """Plugin override first, else the native OpenCode Go provider's key."""
        explicit = str(self.config.get("api_key") or "").strip()
        if explicit:
            return explicit
        return self._native_api_key()

    def _native_api_key(self) -> str:
        for raw in native_go_keys(self._host_config()):
            key = _resolve_key_reference(raw)
            if key:
                return key
        return ""

    def _host_config(self):
        """AstrBot's default configuration (native provider sources/models)."""
        getter = getattr(self.context, "get_config", None)
        if callable(getter):
            try:
                conf = getter()
            except Exception:  # noqa: BLE001 - fall through to manager config
                conf = None
            if conf is not None and callable(getattr(conf, "get", None)):
                return conf
        manager = getattr(self.context, "provider_manager", None)
        acm = getattr(manager, "acm", None)
        conf = getattr(acm, "default_conf", None)
        if conf is not None and callable(getattr(conf, "get", None)):
            return conf
        return {}

    # -------------------------------------------------------------- lifecycle
    def _legacy_state_paths(self) -> list[tuple[str, Path]]:
        """Old provider-sync state files (current and pre-rename data dirs)."""
        try:
            root = Path(get_astrbot_data_path()) / "plugin_data"
        except Exception:  # noqa: BLE001 - minimal host without the documented API
            return []
        paths = []
        seen = set()
        for name in (PLUGIN_NAME, *LEGACY_PLUGIN_NAMES):
            path = root / name / "native-models.json"
            if str(path) not in seen:
                seen.add(str(path))
                paths.append((name, path))
        return paths

    async def _cleanup_legacy(self) -> None:
        """Remove provider rows created by older provider-sync versions.

        Provider management now lives in AstrBot 4.30.5's native OpenCode Go
        provider; the old adapter type is no longer registered.  Native and
        user-created provider rows are never touched.  Best-effort: failures are
        logged and never block plugin loading.
        """
        host = self._host_config()
        removed_state = 0
        for name, state_path in self._legacy_state_paths():
            try:
                if state_path.exists():
                    state_path.unlink()
                    removed_state += 1
            except OSError as exc:
                logger.warning(
                    "OpenCode Go Dashboard: could not remove legacy state file (%s)",
                    type(exc).__name__,
                )
                continue
            if name != PLUGIN_NAME:
                # Drop the legacy directory when the old plugin left nothing else.
                with contextlib.suppress(OSError):
                    state_path.parent.rmdir()
        plan = legacy_provider_state(host)
        sources = plan["sources"]
        rows = plan["rows"]
        if not sources and not rows:
            if removed_state:
                logger.info("OpenCode Go Dashboard: removed %d legacy state file(s)", removed_state)
            return
        manager = getattr(self.context, "provider_manager", None)
        delete_provider = getattr(manager, "delete_provider", None)
        row_ids = {row.get("id") for row in rows if isinstance(row.get("id"), str)}
        for provider_id in sorted(row_ids):
            if callable(delete_provider):
                try:
                    await delete_provider(provider_id=provider_id)
                except Exception as exc:  # noqa: BLE001 - best-effort cleanup
                    logger.warning(
                        "OpenCode Go Dashboard: could not delete legacy provider %s (%s)",
                        provider_id,
                        type(exc).__name__,
                    )
        changed = False
        provider_rows = host.get("provider")
        if isinstance(provider_rows, list) and row_ids:
            before = len(provider_rows)
            provider_rows[:] = [
                row
                for row in provider_rows
                if not (isinstance(row, Mapping) and row.get("id") in row_ids)
            ]
            changed = changed or len(provider_rows) != before
        source_rows = host.get("provider_sources")
        legacy_source_keys = {
            (source.get("id"), source.get("api_base"))
            for source in sources
            if isinstance(source, Mapping)
        }
        if isinstance(source_rows, list) and legacy_source_keys:
            before = len(source_rows)
            source_rows[:] = [
                source
                for source in source_rows
                if not (
                    isinstance(source, Mapping)
                    and (source.get("id"), source.get("api_base")) in legacy_source_keys
                )
            ]
            changed = changed or len(source_rows) != before
        if changed:
            if isinstance(provider_rows, list) and manager is not None:
                with contextlib.suppress(Exception):
                    manager.providers_config = provider_rows
            if isinstance(source_rows, list) and manager is not None:
                with contextlib.suppress(Exception):
                    manager.provider_sources_config = source_rows
            save_config = getattr(host, "save_config", None)
            if callable(save_config):
                try:
                    save_config()
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "OpenCode Go Dashboard: could not save config after legacy cleanup (%s)",
                        type(exc).__name__,
                    )
        logger.info(
            "OpenCode Go Dashboard: removed legacy provider rows (%d model row(s), %d source(s))%s",
            len(row_ids),
            len(sources),
            f" and {removed_state} legacy state file(s)" if removed_state else "",
        )

    async def initialize(self):
        try:
            await self._cleanup_legacy()
        except Exception as exc:  # noqa: BLE001 - cleanup must not block load
            logger.warning(
                "OpenCode Go Dashboard: legacy cleanup failed (%s)",
                type(exc).__name__,
            )

    def _register_web_apis(self, context) -> None:
        """Expose the quota dashboard through AstrBot's plugin Web API."""
        register = getattr(context, "register_web_api", None)
        if not WEB_API_AVAILABLE or not callable(register):
            return
        apis = getattr(context, "registered_web_apis", None)
        previous = (
            [api for api in apis if isinstance(api, tuple) and api and api[0] in WEB_ROUTES]
            if isinstance(apis, list)
            else []
        )
        try:
            register(WEB_ROUTES[0], self.page_usage, ["GET"], "OpenCode Go usage windows")
            register(
                WEB_ROUTES[1],
                self.page_dashboard,
                ["GET"],
                "OpenCode Go dashboard data",
            )
        except Exception as exc:  # noqa: BLE001 - the page is optional
            logger.warning(
                "OpenCode Go Dashboard: could not register usage page API (%s)",
                type(exc).__name__,
            )
            # Roll back this attempt and restore handlers replaced on hot reload.
            unregister_web_apis(context, WEB_ROUTES, owner=self)
            if isinstance(apis, list) and previous:
                existing = {api[0] for api in apis if isinstance(api, tuple) and api}
                apis.extend(api for api in previous if api[0] not in existing)

    def _query(self, name: str, default: str = "") -> str:
        try:
            value = request.query.get(name, default)
        except Exception:  # noqa: BLE001 - outside a request context
            return default
        return value if isinstance(value, str) else default

    def _bump_generation(self, attr: str) -> int:
        value = getattr(self, attr, 0) + 1
        setattr(self, attr, value)
        return value

    def _caller(self) -> str:
        """Authenticated AstrBot caller (dashboard user or ``api_key:<id>``).

        AstrBot's plugin extension router already requires a dashboard session
        or a ``plugin``-scoped API key; keeping a non-empty caller check here
        ensures workspace data is never served if the handler is mounted without
        that guard.
        """
        try:
            username = request.username
        except Exception:  # noqa: BLE001 - outside a request context
            return ""
        return username.strip() if isinstance(username, str) else ""

    def _require_caller(self):
        if not self._caller():
            return error_response(
                "未授权：仅 AstrBot Dashboard 登录用户或具备 plugin 权限的 API Key 可访问",
                status_code=403,
            )
        return None

    async def _usage_windows_cached(self, *, force: bool = False, key: str | None = None) -> dict:
        pinned = self._api_key if key is None else key
        now = time.monotonic()
        cache = self._usage_cache
        if (
            not force
            and cache is not None
            and cache[1] == pinned
            and now - cache[0] < USAGE_CACHE_SECONDS
        ):
            payload = dict(cache[2])
            payload["cached"] = True
            return payload
        gen = self._bump_generation("_usage_gen")
        raw = await self._get(USAGE, pinned)
        windows = usage_payload(raw)
        payload = {
            **windows,
            "fetched_at": _utc_now_iso(),
            "cache_seconds": int(USAGE_CACHE_SECONDS),
            "cached": False,
        }
        if gen == self._usage_gen and pinned == self._api_key:
            self._usage_cache = (time.monotonic(), pinned, payload)
        return payload

    async def _account_cached(self, *, force: bool = False, key: str | None = None) -> dict:
        pinned = self._api_key if key is None else key
        now = time.monotonic()
        cache = self._account_cache
        if (
            not force
            and cache is not None
            and cache[1] == pinned
            and now - cache[0] < ACCOUNT_CACHE_SECONDS
        ):
            return cache[2]
        gen = self._bump_generation("_account_gen")
        data = account_payload(await api_get(CONSOLE_ME, pinned))
        if gen == self._account_gen and pinned == self._api_key:
            self._account_cache = (time.monotonic(), pinned, data)
        return data

    async def _get(self, url, key: str | None = None):
        """GET ``url`` with the pinned credential, or the current one."""
        return await api_get(url, self._api_key if key is None else key)

    async def _export_rows_cached(
        self, *, force: bool = False, key: str | None = None
    ) -> tuple[list, str, str]:
        pinned = self._api_key if key is None else key
        now = time.monotonic()
        cache = self._export_cache
        if (
            not force
            and cache is not None
            and cache[1] == pinned
            and now - cache[0] < EXPORT_CACHE_SECONDS
        ):
            return cache[2], cache[3], cache[4]
        gen = self._bump_generation("_export_gen")
        text = await api_get_csv(f"{CONSOLE_USAGE_EXPORT}?range=90d", pinned)
        rows = await asyncio.to_thread(parse_usage_csv, text)
        fetched_at = _utc_now_iso()
        snapshot = secrets.token_hex(8)
        if gen == self._export_gen and pinned == self._api_key:
            self._export_cache = (time.monotonic(), pinned, rows, fetched_at, snapshot)
            self._summary_cache = {}
        return rows, fetched_at, snapshot

    async def _usage_summary_cached(
        self,
        rows: list,
        range_key: str,
        *,
        key: str,
        snapshot: str,
        force: bool = False,
    ) -> dict:
        """Aggregate export rows off the event loop and reuse the result.

        Cache entries are bound to the pinned credential and the unique export
        snapshot (not the second-resolution ``fetched_at``), so same-second
        fetches from different workspaces can never share an aggregate.  A
        superseded worker returns its own result but never repopulates the
        cache.
        """
        today = datetime.now(timezone.utc).date().isoformat()
        cache_key = (key, snapshot, range_key, today)
        if not force:
            cached = self._summary_cache.get(cache_key)
            if cached is not None:
                return cached
        summary = await asyncio.to_thread(summarize_usage, rows, range_key)
        export_cache = self._export_cache
        still_current = (
            key == self._api_key
            and export_cache is not None
            and export_cache[1] == key
            and export_cache[4] == snapshot
        )
        if still_current:
            if len(self._summary_cache) >= SUMMARY_CACHE_MAX:
                self._summary_cache.clear()
            self._summary_cache[cache_key] = summary
        return summary

    async def page_usage(self):
        """Return normalized quota windows for the WebUI dashboard.

        Only percentages, status and reset timestamps leave this endpoint; the
        API key and raw upstream body are never returned.
        """
        if not WEB_API_AVAILABLE:
            return None
        denied = self._require_caller()
        if denied is not None:
            return denied
        key = self._api_key
        if not key:
            return error_response(NO_KEY_MESSAGE)
        for _ in range(2):
            try:
                payload = await self._usage_windows_cached(key=key)
            except Exception as exc:  # noqa: BLE001 - surface a friendly error
                if self._api_key != key:
                    key = self._api_key
                    if not key:
                        return error_response(
                            "API Key 在请求期间被修改或清除，请刷新后重试", status_code=409
                        )
                    continue
                logger.debug(
                    "OpenCode Go Dashboard: usage query failed: %s",
                    _redact(str(exc), key),
                )
                return error_response("用量查询失败：" + _friendly_error(exc), status_code=502)
            if self._api_key == key:
                return json_response(payload)
            key = self._api_key
            if not key:
                return error_response(
                    "API Key 在请求期间被修改或清除，请刷新后重试", status_code=409
                )
        return error_response("API Key 在请求期间发生变化，请刷新后重试", status_code=409)

    async def _build_dashboard(self, range_key: str, force: bool, key: str) -> dict:
        """Build one dashboard snapshot using only the pinned credential."""
        warnings: list[str] = []

        # 1) Go quota windows (required for the primary cards).
        try:
            usage = await self._usage_windows_cached(force=force, key=key)
        except Exception as exc:  # noqa: BLE001
            logger.debug("OpenCode Go Dashboard: usage query failed: %s", _redact(str(exc), key))
            usage = {"windows": [], "usable": False, "reason": _friendly_error(exc)}
            warnings.append("额度窗口：" + usage["reason"])

        # 2) Access scopes (permission hints only; never displayed).
        try:
            account = {
                **await self._account_cached(force=force, key=key),
                "available": True,
                "reason": None,
            }
        except Exception as exc:  # noqa: BLE001
            # Account details are only used for scope hints, never displayed.
            account = {"available": False, "reason": _friendly_error(exc)}

        # 3) Workspace usage export (admin / service-account keys only).
        rows = None
        export_snapshot = None
        export = {
            "available": False,
            "range": range_key,
            "from": None,
            "to": None,
            "days": [],
            "totals": None,
            "top_models": [],
            "other": {"count": 0, "requests": 0, "cost_usd": 0.0},
            "fetched_at": None,
            "reason": None,
        }
        can_export = account_can(account, "usage:read") if account.get("available") else None
        if can_export is False:
            export["reason"] = (
                "当前 Key 没有 usage:read 权限（需 Read only / Full access，或 Custom 勾选 Usage: Read）"
            )
            warnings.append("用量导出：" + export["reason"])
        else:
            try:
                rows, exported_at, export_snapshot = await self._export_rows_cached(
                    force=force, key=key
                )
                summary = await self._usage_summary_cached(
                    rows,
                    range_key,
                    key=key,
                    snapshot=export_snapshot,
                    force=force,
                )
                export = {**summary, "available": True, "fetched_at": exported_at, "reason": None}
            except Exception as exc:  # noqa: BLE001
                export["reason"] = _export_error(exc)
                warnings.append("用量导出：" + export["reason"])

        # 4) Pace-based month-end projection.  Uses the full cached 90-day
        # export rows (when available) to shape the actual leg; works from
        # quota windows alone when export permission is missing.
        try:
            forecast = usage_forecast(usage.get("windows"), rows)
        except Exception as exc:  # noqa: BLE001 - projection must not break the dashboard
            logger.debug("OpenCode Go Dashboard: forecast failed: %s", type(exc).__name__)
            forecast = None

        return {
            "generated_at": _utc_now_iso(),
            "range": range_key,
            "usage": usage,
            "usage_export": export,
            "forecast": forecast,
            "warnings": warnings,
        }

    async def page_dashboard(self):
        """Aggregate OpenCode Go quota windows and workspace usage."""
        if not WEB_API_AVAILABLE:
            return None
        denied = self._require_caller()
        if denied is not None:
            return denied
        key = self._api_key
        if not key:
            return error_response(NO_KEY_MESSAGE)
        range_key = self._query("range", "7d")
        if range_key not in USAGE_RANGE_DAYS:
            range_key = "7d"
        force = self._query("refresh", "0").lower() in ("1", "true", "yes")
        # Pin one credential for the entire aggregation: if the key changes
        # while fetching, discard that snapshot and retry once with the new key
        # (never combine two workspaces in one response).
        for _ in range(2):
            payload = await self._build_dashboard(range_key, force, key)
            if self._api_key == key:
                return json_response(payload)
            key = self._api_key
            if not key:
                return error_response(
                    "API Key 在请求期间被修改或清除，请刷新后重试", status_code=409
                )
        return error_response("API Key 在请求期间发生变化，请刷新后重试", status_code=409)

    # ---------------------------------------------------------------- commands
    @filter.command("查询额度", alias={"ocusage", "查询用量"})
    async def usage(self, event: AstrMessageEvent):
        key = self._api_key
        if not key:
            yield event.plain_result(NO_KEY_MESSAGE)
            return
        # 立即返回提示，让等待查询/渲染的用户先看到反馈；随后再执行耗时的数据聚合与出图。
        yield event.plain_result("主人稍等！马上给你查喵~")
        try:
            # Reuse the cached aggregation so the picture can include pace-based
            # forecasting and (when the key allows it) real 7-day usage export.
            payload = await self._build_dashboard("7d", False, key)
            usage_data = payload.get("usage") or {}
            windows = usage_data.get("windows") or []
            image = None
            if windows:
                try:
                    output_dir = (
                        Path(get_astrbot_data_path()) / "plugin_data" / PLUGIN_NAME / "cards"
                    )
                    image = await render_quota_card(
                        windows,
                        output_dir,
                        forecast=payload.get("forecast"),
                        export_info=payload.get("usage_export"),
                    )
                except Exception as exc:  # noqa: BLE001 - 出图失败回退文本
                    logger.warning(
                        "OpenCode Go Dashboard: quota card render failed (%s)",
                        type(exc).__name__,
                    )
            if image:
                yield event.image_result(image)
                return
            output = usage_text({"usage": usage_data})
        except Exception as exc:  # noqa: BLE001
            output = "用量查询失败：" + _friendly_error(exc)
        yield event.plain_result(output)

    # -------------------------------------------------------------- teardown
    async def terminate(self):
        unregister_web_apis(self.context, WEB_ROUTES, owner=self)
