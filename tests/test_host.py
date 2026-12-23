"""Plugin tests with a fake AstrBot context and mocked upstream HTTP.

The plugin is dashboard-only (no ProviderManager internals), so the tests use
AstrBot's public plugin API (Star/filter/register_web_api) with an in-memory
config dict.  They run in the CI AstrBot 4.30.5 environment and can also be run
locally against minimal API shims.
"""

import asyncio
import copy
import json
import os
import pathlib
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import astrbot_plugin_opencode_go_dashboard.main as plugin_main
from astrbot_plugin_opencode_go_dashboard.core import (
    CONSOLE_ME,
    LEGACY_ADAPTER,
    LEGACY_OWNER,
    PLUGIN_NAME,
    USAGE,
)
from astrbot_plugin_opencode_go_dashboard.main import (
    NO_KEY_MESSAGE,
    OpenCodeGoDashboardPlugin,
    OpenCodeHTTPError,
)
from astrbot_plugin_opencode_go_dashboard.tests.test_core import (
    ACCOUNT_FIXTURE,
    USAGE_FIXTURE,
)


class FakeConfig(dict):
    """AstrBotConfig-like dict that counts save_config() calls."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.saved = 0

    def save_config(self):
        self.saved += 1


astrbot_config = FakeConfig({"provider": [], "provider_sources": []})


class FakeManager:
    """Minimal provider manager: config reference + delete_provider()."""

    def __init__(self, config):
        self.acm = SimpleNamespace(default_conf=config)
        self.providers_config = config.setdefault("provider", [])
        self.provider_sources_config = config.setdefault("provider_sources", [])
        self.deleted = []

    async def delete_provider(self, provider_id=None, provider_source_id=None):
        self.deleted.append(provider_id)
        rows = self.acm.default_conf.get("provider", [])
        rows[:] = [row for row in rows if row.get("id") != provider_id]


def _make_manager():
    return FakeManager(astrbot_config)


def _make_context(manager=None):
    config = manager.acm.default_conf if manager is not None else astrbot_config
    context = SimpleNamespace(get_config=lambda: config, registered_web_apis=[])

    def register(route, handler, methods, desc):
        for idx, api in enumerate(context.registered_web_apis):
            if api[0] == route and api[2] == methods:
                context.registered_web_apis[idx] = (route, handler, methods, desc)
                return
        context.registered_web_apis.append((route, handler, methods, desc))

    context.register_web_api = register
    if manager is not None:
        context.provider_manager = manager
    return context


def _make_plugin(manager, conf):
    context = _make_context(manager)
    stats = {"routes": context.registered_web_apis}
    return OpenCodeGoDashboardPlugin(context, conf), context, stats


BASE_CONF = {"api_key": "mock-not-a-real-token"}


class _FakeEvent:
    def __init__(self, group_id=""):
        self._group_id = group_id

    def get_group_id(self):
        return self._group_id

    def plain_result(self, text):
        return text

    def image_result(self, image):
        return ("image", image)


class HostTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._providers_backup = list(astrbot_config["provider"])
        self._sources_backup = list(astrbot_config["provider_sources"])

    def tearDown(self):
        astrbot_config["provider"][:] = self._providers_backup
        astrbot_config["provider_sources"][:] = self._sources_backup

    def _reset(self):
        astrbot_config["provider"][:] = []
        astrbot_config["provider_sources"][:] = []

    async def test_usage_page_api(self):
        manager = _make_manager()
        self._reset()
        conf = dict(BASE_CONF)
        plugin, _, stats = _make_plugin(manager, conf)

        self.assertEqual(len(stats["routes"]), 2)
        route, handler, methods, _desc = stats["routes"][0]
        self.assertEqual(route, f"/{PLUGIN_NAME}/usage")
        self.assertEqual(methods, ["GET"])
        self.assertEqual(handler.__self__, plugin)
        dash_route, dash_handler, dash_methods, _dash_desc = stats["routes"][1]
        self.assertEqual(dash_route, f"/{PLUGIN_NAME}/dashboard")
        self.assertEqual(dash_methods, ["GET"])
        self.assertEqual(dash_handler.__self__, plugin)

        calls = []

        async def usage_get(url, key=None):
            calls.append(url)
            return USAGE_FIXTURE

        plugin._get = usage_get
        plugin._usage_cache = None
        request = SimpleNamespace(query={}, username="admin")
        with patch.object(plugin_main, "request", request):
            response = await plugin.page_usage()
            self.assertEqual(response.status_code, 200)
            body = json.loads(response.body)
            self.assertTrue(body["usable"])
            self.assertEqual([w["key"] for w in body["windows"]], ["rolling", "weekly", "monthly"])
            self.assertEqual(body["windows"][0]["label"], "5 小时")
            self.assertEqual(body["windows"][0]["percent"], 37)
            self.assertTrue(body["windows"][2]["rate_limited"])
            self.assertFalse(body["cached"])
            self.assertTrue(body["fetched_at"].endswith("Z"))
            self.assertEqual(calls, [USAGE])
            self.assertNotIn("mock-not-a-real-token", response.body.decode("utf-8"))

            # Second call within the TTL is served from cache.
            cached = await plugin.page_usage()
            cached_body = json.loads(cached.body)
            self.assertTrue(cached_body["cached"])
            self.assertEqual(len(calls), 1)

            # Missing key and upstream errors produce friendly JSON errors.
            no_key = OpenCodeGoDashboardPlugin(
                SimpleNamespace(provider_manager=manager), dict(conf, api_key="")
            )
            missing = await no_key.page_usage()
            self.assertEqual(missing.status_code, 400)
            self.assertIn("API Key", json.loads(missing.body)["message"])

            async def upstream_down(url, key=None):
                raise OpenCodeHTTPError(429)

            plugin._get = upstream_down
            plugin._usage_cache = None
            failed = await plugin.page_usage()
            self.assertEqual(failed.status_code, 502)
            self.assertIn("请求过于频繁", json.loads(failed.body)["message"])

            # An unauthenticated caller is rejected before any upstream call.
            anonymous = SimpleNamespace(query={}, username="")
            with patch.object(plugin_main, "request", anonymous):
                denied = await plugin.page_usage()
            self.assertEqual(denied.status_code, 403)
            self.assertIn("未授权", json.loads(denied.body)["message"])
        await plugin.terminate()
        self.assertEqual(stats["routes"], [])

    @staticmethod
    def _usage_csv_for_today() -> str:
        today = datetime.now(timezone.utc).date()
        yday = (today - timedelta(days=1)).isoformat()
        tday = today.isoformat()
        header = (
            "day,user_type,user_id,user_name,provider,model,requests,input_tokens,"
            "output_tokens,cache_read_tokens,cache_write_5m_tokens,"
            "cache_write_1h_tokens,cost_micro_cents,cost_usd"
        )
        rows = [
            f"{yday},member,user_a,Ada,opencode-go,deepseek-v4.1-flash,10,1000,200,500,0,0,150000000,1.50",
            f"{tday},member,user_a,Ada,opencode,claude-haiku-5-5,5,400,100,0,0,0,100000000,1.00",
            f"{tday},service_account,svc1,CI,opencode-go,gpt-6-luna,2,200,50,0,0,0,50000000,0.50",
        ]
        return "\r\n".join([header, *rows]) + "\r\n"

    async def test_dashboard_api(self):
        manager = _make_manager()
        self._reset()
        conf = dict(BASE_CONF)
        plugin, _, stats = _make_plugin(manager, conf)
        self.assertEqual(
            [r[0] for r in stats["routes"]],
            [
                f"/{PLUGIN_NAME}/usage",
                f"/{PLUGIN_NAME}/dashboard",
            ],
        )

        account = copy.deepcopy(ACCOUNT_FIXTURE)
        account["scopes"] = ["usage:read"]
        api_calls: list[str] = []
        csv_calls: list[str] = []
        usage_calls: list[str] = []

        async def fake_api_get(url, key=None):
            api_calls.append(url)
            if url == CONSOLE_ME:
                return account
            raise AssertionError(f"unexpected api_get url: {url}")

        async def fake_csv(url, key):
            csv_calls.append(url)
            return self._usage_csv_for_today()

        async def usage_get(url, key=None):
            usage_calls.append(url)
            return USAGE_FIXTURE

        plugin._get = usage_get
        plugin._usage_cache = None
        query: dict = {}
        request = SimpleNamespace(query=query, username="admin")
        with (
            patch.object(plugin_main, "api_get", fake_api_get),
            patch.object(plugin_main, "api_get_csv", fake_csv),
            patch.object(plugin_main, "request", request),
        ):
            response = await plugin.page_dashboard()
            self.assertEqual(response.status_code, 200)
            body = json.loads(response.body)

            self.assertEqual(body["range"], "7d")
            self.assertEqual(
                [w["key"] for w in body["usage"]["windows"]], ["rolling", "weekly", "monthly"]
            )
            # Account details stay server-side: never returned to the browser.
            self.assertNotIn("account", body)
            self.assertNotIn("Acme Inc.", response.body.decode("utf-8"))
            self.assertNotIn("ada@example.com", response.body.decode("utf-8"))
            self.assertNotIn("oc_sk_1a2b", response.body.decode("utf-8"))
            # The trimmed dashboard no longer ships model/budget sections.
            self.assertNotIn("models", body)
            self.assertNotIn("budgets", body)

            export = body["usage_export"]
            self.assertTrue(export["available"])
            self.assertEqual(export["totals"]["requests"], 17)
            self.assertAlmostEqual(export["totals"]["cost_usd"], 3.0)
            self.assertEqual(export["totals"]["cache_read_tokens"], 500)
            self.assertEqual(export["totals"]["cache_write_tokens"], 0)
            self.assertEqual(len(export["days"]), 7)
            self.assertEqual(export["top_models"][0]["model"], "deepseek-v4.1-flash")
            self.assertAlmostEqual(export["top_models"][0]["share"], 0.5)
            self.assertIn("range=90d", csv_calls[0])
            self.assertEqual(body["warnings"], [])

            # Second call: everything served from caches.
            before = (len(api_calls), len(csv_calls), len(usage_calls))
            again = json.loads((await plugin.page_dashboard()).body)
            self.assertEqual((len(api_calls), len(csv_calls), len(usage_calls)), before)
            self.assertTrue(again["usage"]["cached"])

            # Range switch reuses the cached 90d export; refresh=1 bypasses caches.
            query["range"] = "30d"
            thirty = json.loads((await plugin.page_dashboard()).body)
            self.assertEqual(thirty["usage_export"]["range"], "30d")
            self.assertEqual(len(thirty["usage_export"]["days"]), 30)
            self.assertEqual(len(csv_calls), before[1])

            query["refresh"] = "1"
            await plugin.page_dashboard()
            self.assertGreater(len(api_calls), before[0])
            self.assertGreater(len(csv_calls), before[1])
            self.assertGreater(len(usage_calls), before[2])
            await plugin.terminate()
            self.assertEqual(stats["routes"], [])

    async def test_dashboard_degrades_without_read_scopes(self):
        manager = _make_manager()
        self._reset()
        conf = dict(BASE_CONF)
        plugin, _, stats = _make_plugin(manager, conf)

        account = copy.deepcopy(ACCOUNT_FIXTURE)
        account["scopes"] = []
        account["permissions"] = "restricted"
        api_calls: list[str] = []

        async def fake_api_get(url, key=None):
            api_calls.append(url)
            if url == CONSOLE_ME:
                return account
            raise AssertionError(f"should not request {url}")

        async def usage_get(url, key=None):
            return USAGE_FIXTURE

        plugin._get = usage_get
        plugin._usage_cache = None
        with (
            patch.object(plugin_main, "api_get", fake_api_get),
            patch.object(plugin_main, "api_get_csv", side_effect=AssertionError("no export")),
            patch.object(plugin_main, "request", SimpleNamespace(query={}, username="admin")),
        ):
            body = json.loads((await plugin.page_dashboard()).body)
        self.assertTrue(body["usage"]["usable"])
        self.assertFalse(body["usage_export"]["available"])
        self.assertIn("usage:read", body["usage_export"]["reason"])
        self.assertNotIn("budgets", body)
        self.assertEqual(api_calls, [CONSOLE_ME])
        self.assertTrue(any("usage:read" in w for w in body["warnings"]))
        await plugin.terminate()
        self.assertEqual(stats["routes"], [])

    async def test_dashboard_requires_api_key(self):
        manager = _make_manager()
        self._reset()
        plugin, _, stats = _make_plugin(manager, dict(BASE_CONF, api_key=""))
        self.assertEqual(
            [r[0] for r in stats["routes"]], [f"/{PLUGIN_NAME}/usage", f"/{PLUGIN_NAME}/dashboard"]
        )
        with patch.object(plugin_main, "request", SimpleNamespace(query={}, username="admin")):
            response = await plugin.page_dashboard()
            self.assertEqual(response.status_code, 400)
            self.assertIn("API Key", json.loads(response.body)["message"])
            usage_response = await plugin.page_usage()
            self.assertEqual(usage_response.status_code, 400)
        with patch.object(plugin_main, "request", SimpleNamespace(query={}, username="")):
            denied = await plugin.page_dashboard()
            self.assertEqual(denied.status_code, 403)
            self.assertIn("未授权", json.loads(denied.body)["message"])
        await plugin.terminate()
        self.assertEqual(stats["routes"], [])

    async def test_dashboard_route_ownership_on_hot_reload(self):
        manager = _make_manager()
        self._reset()
        conf = dict(BASE_CONF)
        plugin_a, context, stats = _make_plugin(manager, conf)
        # Simulate hot reload: the replacement instance registers first.
        plugin_b = OpenCodeGoDashboardPlugin(context, conf)
        self.assertEqual(len(stats["routes"]), 2)
        self.assertTrue(all(api[1].__self__ is plugin_b for api in stats["routes"]))

        # Terminating the old instance must not remove the replacement's routes.
        await plugin_a.terminate()
        self.assertEqual(len(stats["routes"]), 2)
        self.assertTrue(all(api[1].__self__ is plugin_b for api in stats["routes"]))
        await plugin_b.terminate()
        self.assertEqual(stats["routes"], [])

    async def test_register_usage_page_rolls_back_partial_failure(self):
        manager = _make_manager()
        self._reset()
        conf = dict(BASE_CONF)

        context = _make_context(manager)
        context.registered_web_apis = []
        calls: list[str] = []

        def register(route, handler, methods, desc):
            calls.append(route)
            if len(calls) == 1:
                context.registered_web_apis.append((route, handler, methods, desc))
            else:
                raise RuntimeError("boom")

        context.register_web_api = register
        OpenCodeGoDashboardPlugin(context, conf)
        self.assertEqual(calls, [f"/{PLUGIN_NAME}/usage", f"/{PLUGIN_NAME}/dashboard"])
        self.assertEqual(context.registered_web_apis, [])

        # When a hot reload fails halfway, handlers replaced by this attempt are
        # rolled back and the previous instance's handlers are restored.
        old_handler = lambda: None  # noqa: E731
        old_entry = (f"/{PLUGIN_NAME}/usage", old_handler, ["GET"], "old")
        context = _make_context(manager)
        context.registered_web_apis = [old_entry]
        calls = []

        def register_restore(route, handler, methods, desc):
            calls.append(route)
            if len(calls) == 2:
                raise RuntimeError("boom")
            for idx, api in enumerate(context.registered_web_apis):
                if api[0] == route and api[2] == methods:
                    context.registered_web_apis[idx] = (route, handler, methods, desc)
                    return
            context.registered_web_apis.append((route, handler, methods, desc))

        context.register_web_api = register_restore
        OpenCodeGoDashboardPlugin(context, conf)
        self.assertEqual(context.registered_web_apis, [old_entry])

    async def test_dashboard_cache_races(self):
        manager = _make_manager()
        self._reset()
        plugin, _, _ = _make_plugin(manager, dict(BASE_CONF))
        plugin._account_cache = None
        plugin._account_gen = 0

        # A key rotated mid-fetch must not publish the old access snapshot under
        # the new key.
        gate = asyncio.Event()

        async def slow_get(url, key=None):
            await gate.wait()
            return copy.deepcopy(ACCOUNT_FIXTURE)

        with patch.object(plugin_main, "api_get", slow_get):
            task = asyncio.create_task(plugin._account_cached(force=True))
            await asyncio.sleep(0.01)
            plugin.config["api_key"] = "rotated-token"
            gate.set()
            await task
        self.assertIsNone(plugin._account_cache)

        # Overlapping requests: an older response completing last must not
        # overwrite the newer snapshot.
        plugin.config["api_key"] = BASE_CONF["api_key"]
        plugin._account_cache = None
        plugin._account_gen = 0
        gate2 = asyncio.Event()
        started = 0
        newer = copy.deepcopy(ACCOUNT_FIXTURE)
        newer["scopes"] = ["usage:read"]
        older = copy.deepcopy(ACCOUNT_FIXTURE)
        older["scopes"] = []

        async def racing_get(url, key=None):
            nonlocal started
            started += 1
            if started == 1:
                await gate2.wait()
                return older
            return newer

        with patch.object(plugin_main, "api_get", racing_get):
            first = asyncio.create_task(plugin._account_cached(force=True))
            await asyncio.sleep(0.01)
            second = asyncio.create_task(plugin._account_cached(force=True))
            for _ in range(50):
                if plugin._account_cache is not None:
                    break
                await asyncio.sleep(0.01)
            gate2.set()
            await asyncio.gather(first, second)
        self.assertIsNotNone(plugin._account_cache)
        self.assertEqual(plugin._account_cache[2]["scopes"], ["usage:read"])
        await plugin.terminate()

    async def test_api_get_csv_streams_and_limits(self):
        class FakeStreamResponse:
            def __init__(self, status=200, chunks=(), headers=None):
                self.status_code = status
                self.headers = headers or {}
                self._chunks = chunks

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def aiter_bytes(self):
                for chunk in self._chunks:
                    yield chunk

        class FakeAsyncClient:
            def __init__(self, response):
                self._response = response

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            def stream(self, method, url, headers=None):
                return self._response

        def client_for(response):
            return lambda **kwargs: FakeAsyncClient(response)

        with patch.object(
            plugin_main.httpx,
            "AsyncClient",
            client_for(FakeStreamResponse(chunks=[b"day,user_type\r\n", b"2026-12-15,member\r\n"])),
        ):
            text = await plugin_main.api_get_csv("https://opencode.ai/export", "k")
        self.assertEqual(text, "day,user_type\r\n2026-12-15,member\r\n")

        with (
            patch.object(plugin_main, "MAX_CSV_BYTES", 10),
            patch.object(
                plugin_main.httpx,
                "AsyncClient",
                client_for(FakeStreamResponse(chunks=[b"123456", b"789012"])),
            ),
            self.assertRaises(ValueError) as raised,
        ):
            await plugin_main.api_get_csv("https://opencode.ai/export", "k")
        self.assertIn("过大", str(raised.exception))

        with (
            patch.object(plugin_main, "MAX_CSV_BYTES", 10),
            patch.object(
                plugin_main.httpx,
                "AsyncClient",
                client_for(FakeStreamResponse(chunks=[], headers={"Content-Length": "11"})),
            ),
            self.assertRaises(ValueError),
        ):
            await plugin_main.api_get_csv("https://opencode.ai/export", "k")

        with (
            patch.object(
                plugin_main.httpx,
                "AsyncClient",
                client_for(FakeStreamResponse(status=429, headers={"Retry-After": "7"})),
            ),
            self.assertRaises(OpenCodeHTTPError) as failed,
        ):
            await plugin_main.api_get_csv("https://opencode.ai/export", "k")
        self.assertEqual(failed.exception.status, 429)
        self.assertEqual(failed.exception.retry_after, "7")

    async def test_dashboard_pins_credential_across_key_rotation(self):
        manager = _make_manager()
        self._reset()
        conf = dict(BASE_CONF)
        plugin, _, stats = _make_plugin(manager, conf)

        account_a = copy.deepcopy(ACCOUNT_FIXTURE)
        account_a["scopes"] = ["usage:read"]
        account_b = copy.deepcopy(account_a)
        account_b["permissions"] = "all"
        today = datetime.now(timezone.utc).date()
        yday = max(today - timedelta(days=1), today.replace(day=1)).isoformat()
        tday = today.isoformat()
        header = (
            "day,user_type,user_id,user_name,provider,model,requests,input_tokens,"
            "output_tokens,cache_read_tokens,cache_write_5m_tokens,"
            "cache_write_1h_tokens,cost_micro_cents,cost_usd"
        )

        def csv_for(key):
            if key == "key-b":
                rows = [f"{tday},member,user_b,Bee,opencode,model-b,3,300,60,0,0,0,750000000,7.50"]
            else:
                rows = [
                    f"{yday},member,user_a,Ada,opencode-go,model-a,10,1000,200,0,0,0,150000000,1.50"
                ]
            return "\r\n".join([header, *rows]) + "\r\n"

        gate = asyncio.Event()
        export_started = asyncio.Event()
        keys_seen: list[str] = []

        async def fake_api_get(url, key):
            keys_seen.append(key)
            if url == CONSOLE_ME:
                return account_b if key == "key-b" else account_a
            raise AssertionError(f"unexpected api_get {url}")

        async def fake_csv(url, key):
            if key == "key-a":
                export_started.set()
                await gate.wait()
            return csv_for(key)

        async def usage_get(url, key=None):
            return USAGE_FIXTURE

        plugin.config["api_key"] = "key-a"
        plugin._get = usage_get
        plugin._usage_cache = None
        request = SimpleNamespace(query={}, username="admin")
        with (
            patch.object(plugin_main, "api_get", fake_api_get),
            patch.object(plugin_main, "api_get_csv", fake_csv),
            patch.object(plugin_main, "request", request),
        ):
            task = asyncio.create_task(plugin.page_dashboard())
            await asyncio.wait_for(export_started.wait(), timeout=2)
            # Rotate the credential while the first export is in flight.
            plugin.config["api_key"] = "key-b"
            gate.set()
            response = await asyncio.wait_for(task, timeout=3)

        self.assertEqual(response.status_code, 200)
        body = json.loads(response.body)
        decoded = response.body.decode("utf-8")
        # The response must describe credential B only, never a mix of A's rows.
        self.assertNotIn("account", body)
        self.assertAlmostEqual(body["usage_export"]["totals"]["cost_usd"], 7.5)
        self.assertEqual(body["usage_export"]["totals"]["requests"], 3)
        self.assertNotIn("model-a", decoded)
        self.assertIn("key-a", keys_seen)
        self.assertIn("key-b", keys_seen)
        # Only the new credential's snapshot remains cached.
        self.assertEqual(plugin._account_cache[1], "key-b")
        self.assertEqual(plugin._export_cache[1], "key-b")
        await plugin.terminate()
        self.assertEqual(stats["routes"], [])

    async def test_dashboard_offloads_and_caches_aggregation(self):
        manager = _make_manager()
        self._reset()
        conf = dict(BASE_CONF)
        plugin, _, stats = _make_plugin(manager, conf)
        account = copy.deepcopy(ACCOUNT_FIXTURE)
        account["scopes"] = ["usage:read"]

        async def fake_api_get(url, key=None):
            if url == CONSOLE_ME:
                return account
            raise AssertionError(f"unexpected api_get {url}")

        async def fake_csv(url, key):
            return self._usage_csv_for_today()

        async def usage_get(url, key=None):
            return USAGE_FIXTURE

        plugin._get = usage_get
        plugin._usage_cache = None
        original_summary = plugin_main.summarize_usage
        calls = {"summary": 0}

        def slow_summary(*args, **kwargs):
            calls["summary"] += 1
            time.sleep(0.15)
            return original_summary(*args, **kwargs)

        ticks = 0
        stop = False

        async def ticker():
            nonlocal ticks
            while not stop:
                ticks += 1
                await asyncio.sleep(0.01)

        query: dict = {}
        request = SimpleNamespace(query=query, username="admin")
        with (
            patch.object(plugin_main, "api_get", fake_api_get),
            patch.object(plugin_main, "api_get_csv", fake_csv),
            patch.object(plugin_main, "request", request),
            patch.object(plugin_main, "summarize_usage", slow_summary),
        ):
            ticker_task = asyncio.create_task(ticker())
            first = json.loads((await plugin.page_dashboard()).body)
            stop = True
            await ticker_task
            self.assertTrue(first["usage_export"]["available"])
            self.assertEqual(calls["summary"], 1)
            # The sleep inside the aggregation ran in a worker thread: the event
            # loop kept servicing this ticker instead of blocking.
            self.assertGreater(ticks, 3)

            # Cached upstream snapshots + derived aggregates: no recomputation.
            second = json.loads((await plugin.page_dashboard()).body)
            self.assertEqual(calls["summary"], 1)
            self.assertTrue(second["usage"]["cached"])

            # Manual refresh bypasses the derived caches too.
            query["refresh"] = "1"
            await plugin.page_dashboard()
            self.assertEqual(calls["summary"], 2)
        await plugin.terminate()
        self.assertEqual(stats["routes"], [])

    async def test_dashboard_summary_cache_bound_to_credential_and_snapshot(self):
        manager = _make_manager()
        self._reset()
        plugin, _, _ = _make_plugin(manager, dict(BASE_CONF))
        today = datetime.now(timezone.utc).date()
        yday = max(today - timedelta(days=1), today.replace(day=1)).isoformat()
        tday = today.isoformat()
        header = (
            "day,user_type,user_id,user_name,provider,model,requests,input_tokens,"
            "output_tokens,cache_read_tokens,cache_write_5m_tokens,"
            "cache_write_1h_tokens,cost_micro_cents,cost_usd"
        )

        def csv_for(key):
            if key == "key-b":
                rows = [f"{tday},member,user_b,Bee,opencode,model-b,3,300,60,0,0,0,750000000,7.50"]
            else:
                rows = [
                    f"{yday},member,user_a,Ada,opencode-go,model-a,10,1000,200,0,0,0,2500000000,25.00"
                ]
            return "\r\n".join([header, *rows]) + "\r\n"

        async def fake_csv(url, key):
            return csv_for(key)

        original_summary = plugin_main.summarize_usage
        gate = threading.Event()
        calls = {"n": 0}

        def gated_summary(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                gate.wait(timeout=3)
            return original_summary(*args, **kwargs)

        plugin._export_cache = None
        plugin._summary_cache = {}
        plugin.config["api_key"] = "key-a"
        request = SimpleNamespace(query={}, username="admin")
        with (
            patch.object(plugin_main, "api_get_csv", fake_csv),
            patch.object(plugin_main, "summarize_usage", gated_summary),
            patch.object(plugin_main, "request", request),
            patch.object(plugin_main, "_utc_now_iso", lambda: "2026-12-15T10:00:00Z"),
        ):
            rows_a, fetched_a, snap_a = await plugin._export_rows_cached(force=True, key="key-a")
            # Workspace A's summary worker starts (blocked) while A is current.
            stale_task = asyncio.create_task(
                plugin._usage_summary_cached(rows_a, "7d", key="key-a", snapshot=snap_a)
            )
            for _ in range(100):
                if calls["n"] == 1:
                    break
                await asyncio.sleep(0.01)
            # Rotate to B and fetch a new export in the same wall-clock second.
            plugin.config["api_key"] = "key-b"
            rows_b, fetched_b, snap_b = await plugin._export_rows_cached(force=True, key="key-b")
            self.assertEqual(fetched_a, fetched_b)
            self.assertNotEqual(snap_a, snap_b)
            # Let A's superseded worker finish; it must not repopulate the cache.
            gate.set()
            stale = await asyncio.wait_for(stale_task, timeout=3)
            self.assertAlmostEqual(stale["totals"]["cost_usd"], 25.0)
            self.assertEqual(plugin._summary_cache, {})
            # B's aggregate is bound to B's key + snapshot, never A's.
            sum_b = await plugin._usage_summary_cached(rows_b, "7d", key="key-b", snapshot=snap_b)
            self.assertAlmostEqual(sum_b["totals"]["cost_usd"], 7.5)
            self.assertEqual(sum_b["totals"]["requests"], 3)
            self.assertEqual(sum_b["top_models"][0]["model"], "model-b")
            # Cached reuse for the current key+snapshot.
            sum_b_again = await plugin._usage_summary_cached(
                rows_b, "7d", key="key-b", snapshot=snap_b
            )
            self.assertIs(sum_b_again, sum_b)
            self.assertEqual(calls["n"], 2)
            self.assertEqual(
                list(plugin._summary_cache), [("key-b", snap_b, "7d", today.isoformat())]
            )
        await plugin.terminate()

    async def test_api_get_accepts_json_arrays(self):
        class FakeStreamResponse:
            def __init__(self, payload):
                self.status_code = 200
                self.headers = {}
                self._payload = payload

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def aiter_bytes(self):
                yield json.dumps(self._payload).encode()

        class FakeClient:
            payload = [{"id": "policy_1", "rules": []}]

            def __init__(self, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            def stream(self, method, url, headers=None):
                return FakeStreamResponse(self.payload)

        with patch.object(plugin_main.httpx, "AsyncClient", FakeClient):
            payload = await plugin_main.api_get(
                "https://opencode.ai/console/api/v2/example-endpoint", "k"
            )
        self.assertEqual(payload, [{"id": "policy_1", "rules": []}])

        FakeClient.payload = {"ok": True}
        with patch.object(plugin_main.httpx, "AsyncClient", FakeClient):
            payload = await plugin_main.api_get("https://opencode.ai/console/api/v2/me", "k")
        self.assertEqual(payload, {"ok": True})

        # Oversized JSON bodies are rejected while streaming.
        class HugeStreamResponse(FakeStreamResponse):
            async def aiter_bytes(self):
                yield b"123456"
                yield b"789012"

        class HugeClient(FakeClient):
            def stream(self, method, url, headers=None):
                return HugeStreamResponse({})

        with (
            patch.object(plugin_main, "MAX_RESPONSE_BYTES", 10),
            patch.object(plugin_main.httpx, "AsyncClient", HugeClient),
            self.assertRaises(ValueError) as raised,
        ):
            await plugin_main.api_get("https://opencode.ai/console/api/v2/me", "k")
        self.assertIn("过大", str(raised.exception))

    async def test_native_go_key_discovery_and_override(self):
        manager = _make_manager()
        self._reset()
        astrbot_config["provider_sources"][:] = [
            {
                "id": "opencode-go",
                "provider": "opencode",
                "type": "opencode_go_chat_completion",
                "provider_type": "chat_completion",
                "key": ["", "native-key"],
            }
        ]
        conf = dict(BASE_CONF, api_key="")
        plugin, _, _ = _make_plugin(manager, conf)
        keys_seen: list[str | None] = []

        async def fake_api_get(url, key=None):
            keys_seen.append(key)
            return USAGE_FIXTURE

        with (
            patch.object(plugin_main, "api_get", fake_api_get),
            patch.object(plugin_main, "request", SimpleNamespace(query={}, username="admin")),
        ):
            response = await plugin.page_usage()
            self.assertEqual(response.status_code, 200)
            self.assertEqual(keys_seen, ["native-key"])
            # Plugin config api_key overrides the native provider key.
            plugin.config["api_key"] = "plugin-key"
            plugin._usage_cache = None
            response = await plugin.page_usage()
            self.assertEqual(response.status_code, 200)
            self.assertEqual(keys_seen[-1], "plugin-key")
            # Empty override falls back to the native key again.
            plugin.config["api_key"] = ""
            plugin._usage_cache = None
            with patch.dict(os.environ, {"OCP_TEST_KEY": "env-key"}):
                astrbot_config["provider_sources"][0]["key"] = ["$OCP_TEST_KEY"]
                plugin._usage_cache = None
                response = await plugin.page_usage()
                self.assertEqual(response.status_code, 200)
                self.assertEqual(keys_seen[-1], "env-key")
        await plugin.terminate()

    async def test_usage_command_hint_image_group_and_fallback(self):
        manager = _make_manager()
        self._reset()
        plugin, _, _ = _make_plugin(manager, dict(BASE_CONF))
        build_calls: list[tuple[str, bool, str | None]] = []
        render_calls: list[tuple[object, object, object]] = []
        render_state = {"mode": "image", "path": "mock-card.png"}

        windows = [
            {
                "key": "rolling",
                "label": "5 小时",
                "percent": 37.0,
                "status": "ok",
                "resets_at": "2026-12-15T10:00:00Z",
            },
            {
                "key": "weekly",
                "label": "每周",
                "percent": 19.0,
                "status": "ok",
                "resets_at": "2026-12-21T00:00:00Z",
            },
            {
                "key": "monthly",
                "label": "每月",
                "percent": 100.0,
                "status": "rate-limited",
                "resets_at": "2026-12-23T00:00:00Z",
            },
        ]
        forecast = {"projected_percent": 28.0}
        export = {"available": True, "days": [{"day": "2026-12-22", "cost_usd": 1.5}]}

        async def fake_build(range_key, force, key):
            build_calls.append((range_key, force, key))
            return {
                "range": range_key,
                "usage": {"usable": True, "windows": windows},
                "forecast": forecast,
                "usage_export": export,
                "warnings": [],
            }

        async def fake_render(win, output_dir, *, forecast=None, export_info=None):
            render_calls.append((win, forecast, export_info))
            if render_state["mode"] == "error":
                raise RuntimeError("renderer unavailable")
            return render_state["path"] if render_state["mode"] == "image" else None

        with (
            patch.object(plugin, "_build_dashboard", fake_build),
            patch.object(plugin_main, "render_quota_card", fake_render),
        ):
            # Private chat: immediate acknowledgement is yielded before slow work.
            replies = [reply async for reply in plugin.usage(_FakeEvent(""))]
            self.assertEqual(replies, ["主人稍等！马上给你查喵~", ("image", "mock-card.png")])
            self.assertEqual(build_calls, [("7d", False, "mock-not-a-real-token")])
            self.assertEqual(render_calls[-1], (windows, forecast, export))

            # Group chat is allowed for every user; no admin/private guard.
            build_calls.clear()
            replies = [reply async for reply in plugin.usage(_FakeEvent("123456"))]
            self.assertEqual(replies, ["主人稍等！马上给你查喵~", ("image", "mock-card.png")])
            self.assertEqual(len(build_calls), 1)

            # Renderer failure falls back to useful normalized-window text.
            render_state["mode"] = "error"
            replies = [reply async for reply in plugin.usage(_FakeEvent("123456"))]
            self.assertEqual(replies[0], "主人稍等！马上给你查喵~")
            self.assertEqual(len(replies), 2)
            self.assertIn("5 小时：已用 37%", replies[1])
            self.assertIn("每月：已用 100%（已限流）", replies[1])

            # Renderer returning None uses the same text fallback.
            render_state["mode"] = "none"
            replies = [reply async for reply in plugin.usage(_FakeEvent(""))]
            self.assertEqual(len(replies), 2)
            self.assertIn("每周：已用 19%", replies[1])

            # Missing key -> helpful message only, no "please wait" hint, no lookup.
            build_calls.clear()
            no_key = _make_plugin(manager, {"api_key": ""})[0]
            no_key._build_dashboard = fake_build
            replies = [reply async for reply in no_key.usage(_FakeEvent(""))]
            self.assertEqual(replies, [NO_KEY_MESSAGE])
            self.assertIn("OpenCode Go", replies[0])
            self.assertIn("api_key", replies[0])
            self.assertEqual(build_calls, [])
        self.assertFalse(hasattr(plugin, "setup"))  # /ocsetup removed

    async def test_legacy_cleanup_removes_old_provider_rows(self):
        manager = _make_manager()
        self._reset()
        legacy_source = {
            "id": "OpenCode Go",
            "provider": "opencode",
            "type": LEGACY_ADAPTER,
            "provider_type": "chat_completion",
            "key": [],
            "api_base": "https://opencode.ai/inference/go/openai/v1",
            "oc_provider_owner": LEGACY_OWNER,
            "oc_provider_plan": "go",
        }
        native_source = {
            "id": "opencode-go",
            "provider": "opencode",
            "type": "opencode_go_chat_completion",
            "provider_type": "chat_completion",
            "key": ["native-key"],
            "api_base": "https://opencode.ai/inference/go/openai/v1",
        }
        astrbot_config["provider_sources"][:] = [legacy_source, native_source]
        astrbot_config["provider"][:] = [
            {"id": "old-row", "provider_source_id": "OpenCode Go", "model": "kimi-k3"},
            {
                "id": "native-row",
                "provider_source_id": "opencode-go",
                "model": "deepseek-v4.1-flash",
                "enable": True,
            },
        ]
        plugin, _, _ = _make_plugin(manager, dict(BASE_CONF))
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = pathlib.Path(tmp) / "plugin_data" / "astrbot_plugin_opencode_go_dashboard"
            data_dir.mkdir(parents=True)
            state_file = data_dir / "native-models.json"
            state_file.write_text("{}", encoding="utf-8")
            with patch.object(plugin_main, "get_astrbot_data_path", return_value=tmp):
                await plugin.initialize()
            self.assertFalse(state_file.exists())
        self.assertEqual([s["id"] for s in astrbot_config["provider_sources"]], ["opencode-go"])
        self.assertEqual([r["id"] for r in astrbot_config["provider"]], ["native-row"])
        self.assertEqual(manager.deleted, ["old-row"])
        self.assertGreaterEqual(astrbot_config.saved, 1)

    async def test_legacy_cleanup_covers_old_and_new_data_dirs(self):
        manager = _make_manager()
        self._reset()
        plugin, _, _ = _make_plugin(manager, dict(BASE_CONF))
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)

            def data_dir(name):
                path = root / "plugin_data" / name
                path.mkdir(parents=True, exist_ok=True)
                return path

            state_files = [
                data_dir("astrbot_plugin_opencode_provider") / "native-models.json",
                data_dir("astrbot_plugin_opencode_go_dashboard") / "native-models.json",
            ]
            for state in state_files:
                state.write_text("{}", encoding="utf-8")
            with patch.object(plugin_main, "get_astrbot_data_path", return_value=tmp):
                await plugin.initialize()
            self.assertEqual([state.exists() for state in state_files], [False, False])
            # The empty legacy directory is removed; the current one is kept.
            self.assertFalse((root / "plugin_data" / "astrbot_plugin_opencode_provider").exists())
            self.assertTrue(
                (root / "plugin_data" / "astrbot_plugin_opencode_go_dashboard").exists()
            )

    async def test_legacy_cleanup_noop_for_native_config(self):
        manager = _make_manager()
        self._reset()
        astrbot_config["provider_sources"][:] = [
            {
                "id": "opencode-go",
                "provider": "opencode",
                "type": "opencode_go_chat_completion",
                "key": ["native-key"],
            }
        ]
        astrbot_config["provider"][:] = [
            {"id": "native-row", "provider_source_id": "opencode-go", "model": "kimi-k3"}
        ]
        plugin, _, _ = _make_plugin(manager, dict(BASE_CONF))
        before_saved = astrbot_config.saved
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(plugin_main, "get_astrbot_data_path", return_value=tmp),
        ):
            await plugin.initialize()
        self.assertEqual(manager.deleted, [])
        self.assertEqual(len(astrbot_config["provider_sources"]), 1)
        self.assertEqual(len(astrbot_config["provider"]), 1)
        self.assertEqual(astrbot_config.saved, before_saved)


if __name__ == "__main__":
    unittest.main()
