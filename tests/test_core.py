import json
import pathlib
import re
import unittest

from astrbot_plugin_opencode_go_dashboard.core import (
    PLUGIN_NAME,
    PLUGIN_VERSION,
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

USAGE_FIXTURE = {
    "usage": {
        "rolling": {
            "status": "ok",
            "percent": 37,
            "resetsAt": "2026-12-15T10:00:00.000Z",
        },
        "weekly": {
            "status": "ok",
            "percent": 19,
            "resetsAt": "2026-12-21T00:00:00.000Z",
        },
        "monthly": {
            "status": "rate-limited",
            "percent": 100,
            "resetsAt": "2026-12-23T00:00:00.000Z",
        },
    }
}

USAGE_CSV = (
    "day,user_type,user_id,user_name,provider,model,requests,input_tokens,output_tokens,"
    "cache_read_tokens,cache_write_5m_tokens,cache_write_1h_tokens,cost_micro_cents,cost_usd\r\n"
    "2026-12-14,member,user_a,ada@example.com,opencode-go,deepseek-v4.1-flash,10,1000,200,500,0,0,150000000,1.50\r\n"
    "2026-12-14,member,user_a,ada@example.com,opencode,claude-haiku-5-5,5,400,100,0,0,0,100000000,1.00\r\n"
    "2026-12-15,service_account,svcacct_1,CI Pipeline,opencode-go,gpt-6-luna,2,200,50,0,100,50,50000000,0.50\r\n"
)

ACCOUNT_FIXTURE = {
    "workspace": {"id": "org_1", "name": "Acme Inc."},
    "credential": {
        "kind": "personal_key",
        "member": {"id": "user_a", "email": "ada@example.com"},
        "key_prefix": "oc_sk_1a2b",
    },
    "effective_role": "admin",
    "permissions": "restricted",
    "scopes": ["usage:read", "budgets:read", "models:read"],
}


class CoreTest(unittest.TestCase):
    def test_usage(self):
        text = usage_text({"usage": {"rolling": {"percent": 13}}})
        self.assertIn("5 小时：已用 13%", text)
        self.assertIn("未返回", usage_text({}))

    def test_usage_reports_rate_limit_status(self):
        text = usage_text(
            {
                "usage": {
                    "weekly": {
                        "status": "rate-limited",
                        "percent": 100,
                        "resetsAt": "2026-12-01T00:00:00.000Z",
                    }
                }
            }
        )
        self.assertIn("每周：已用 100%（已限流）", text)
        self.assertIn("重置 2026-12-01T00:00:00.000Z", text)

    def test_usage_ignores_malformed_windows(self):
        text = usage_text(
            {
                "usage": {
                    "rolling": {"percent": 130},
                    "weekly": {"status": "ok"},
                    "monthly": "nope",
                }
            }
        )
        self.assertIn("未返回有效用量窗口", text)

    def test_usage_payload(self):
        payload = usage_payload(USAGE_FIXTURE)
        self.assertTrue(payload["usable"])
        self.assertEqual([w["key"] for w in payload["windows"]], ["rolling", "weekly", "monthly"])
        self.assertEqual([w["label"] for w in payload["windows"]], ["5 小时", "每周", "每月"])
        self.assertEqual(payload["windows"][0]["percent"], 37)
        self.assertEqual(payload["windows"][0]["resets_at"], "2026-12-15T10:00:00.000Z")
        self.assertFalse(payload["windows"][0]["rate_limited"])
        self.assertTrue(payload["windows"][2]["rate_limited"])
        self.assertEqual(payload["windows"][2]["status"], "rate-limited")

    def test_usage_payload_filters_invalid_windows(self):
        self.assertEqual(usage_payload({}), {"windows": [], "usable": False})
        self.assertEqual(
            usage_payload({"usage": {"rolling": {"percent": 150}, "weekly": "bad"}}),
            {"windows": [], "usable": False},
        )
        payload = usage_payload({"usage": {"rolling": {"percent": 12.345}}})
        self.assertEqual(payload["windows"][0]["percent"], 12.3)
        self.assertEqual(payload["windows"][0]["status"], "unknown")
        with self.assertRaises(ValueError):
            usage_payload([])

    def test_parse_usage_csv(self):
        rows = parse_usage_csv(USAGE_CSV)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["day"], "2026-12-14")
        self.assertEqual(rows[0]["user_type"], "member")
        self.assertEqual(rows[0]["provider"], "opencode-go")
        self.assertEqual(rows[0]["model"], "deepseek-v4.1-flash")
        self.assertEqual(rows[0]["requests"], 10)
        self.assertEqual(rows[0]["cache_read_tokens"], 500)
        self.assertEqual(rows[0]["cache_write_tokens"], 0)
        self.assertAlmostEqual(rows[0]["cost_usd"], 1.5)
        self.assertEqual(rows[2]["user_type"], "service_account")
        self.assertEqual(rows[2]["cache_read_tokens"], 0)
        self.assertEqual(rows[2]["cache_write_tokens"], 150)
        self.assertEqual(rows[2]["cache_tokens"], 150)
        self.assertAlmostEqual(rows[2]["cost_usd"], 0.5)

        # A header-only CSV is a valid empty export.
        header = USAGE_CSV.splitlines()[0] + "\r\n"
        self.assertEqual(parse_usage_csv(header), [])

        # cost_micro_cents is used when cost_usd is empty.
        micro_only = (
            "day,user_type,user_id,user_name,provider,model,requests,input_tokens,output_tokens,"
            "cache_read_tokens,cache_write_5m_tokens,cache_write_1h_tokens,cost_micro_cents,cost_usd\r\n"
            "2026-12-15,member,u_a,Ada,opencode,m,1,2,3,0,0,0,150000000,\r\n"
        )
        self.assertAlmostEqual(parse_usage_csv(micro_only)[0]["cost_usd"], 1.5)

        # Invalid bodies/rows raise instead of pretending zero usage.
        for bad in (
            "",
            "   ",
            "<html><body>gateway error</body></html>",
            "not,a,csv\n1,2,3\r\n",
            '{"error":"x"}',
        ):
            with self.assertRaises(ValueError, msg=bad[:30]):
                parse_usage_csv(bad)
        with self.assertRaises(ValueError):
            parse_usage_csv(USAGE_CSV.replace("cost_usd", "cost"))
        with self.assertRaises(ValueError):
            parse_usage_csv(USAGE_CSV + "2026-13-40,member,u,a,opencode,m,1,1,1,0,0,0,1,0.01\r\n")
        with self.assertRaises(ValueError):
            parse_usage_csv(USAGE_CSV + "2026-12-15,member,u,a,opencode,m,abc,1,1,0,0,0,0,0.01\r\n")
        for bad in ("inf", "nan"):
            with self.assertRaises(ValueError):
                parse_usage_csv(
                    USAGE_CSV + f"2026-12-15,member,u,a,opencode,m,{bad},1,1,0,0,0,0,0.01\r\n"
                )
        with self.assertRaises(ValueError):
            parse_usage_csv(USAGE_CSV + "2026-12-15,member,u,a,opencode,m,1,1,1,0,0,0,0,inf\r\n")
        with self.assertRaises(ValueError):
            parse_usage_csv(None)

    def test_summarize_usage(self):
        rows = parse_usage_csv(USAGE_CSV)
        seven = summarize_usage(rows, "7d", today="2026-12-15")
        self.assertEqual(seven["from"], "2026-12-09")
        self.assertEqual(seven["to"], "2026-12-15")
        self.assertEqual(len(seven["days"]), 7)
        self.assertEqual(seven["days"][-1]["day"], "2026-12-15")
        self.assertEqual(seven["totals"]["requests"], 17)
        self.assertEqual(seven["totals"]["input_tokens"], 1600)
        self.assertEqual(seven["totals"]["output_tokens"], 350)
        self.assertEqual(seven["totals"]["cache_read_tokens"], 500)
        self.assertEqual(seven["totals"]["cache_write_tokens"], 150)
        self.assertEqual(seven["totals"]["cache_tokens"], 650)
        self.assertAlmostEqual(seven["totals"]["cost_usd"], 3.0)
        self.assertEqual(seven["days"][-2]["requests"], 15)
        self.assertEqual(seven["days"][0]["requests"], 0)
        self.assertEqual(seven["days"][-1]["cache_read_tokens"], 0)
        self.assertEqual(seven["days"][-1]["cache_write_tokens"], 150)
        top = seven["top_models"]
        self.assertEqual(
            [m["model"] for m in top], ["deepseek-v4.1-flash", "claude-haiku-5-5", "gpt-6-luna"]
        )
        self.assertEqual(top[0]["cache_read_tokens"], 500)
        self.assertAlmostEqual(top[0]["share"], 0.5)
        self.assertEqual(top[0]["share_basis"], "cost")
        self.assertEqual(seven["other"]["count"], 0)
        month = summarize_usage(rows, "30d", today="2026-12-15")
        self.assertEqual(len(month["days"]), 30)
        with self.assertRaises(ValueError):
            summarize_usage(rows, "90d")

    def test_account_payload(self):
        acc = account_payload(ACCOUNT_FIXTURE)
        self.assertEqual(acc, {"scopes": ACCOUNT_FIXTURE["scopes"], "permissions": "restricted"})
        dumped = json.dumps(acc, ensure_ascii=False)
        self.assertNotIn("ada@example.com", dumped)
        self.assertNotIn("oc_sk_1a2b", dumped)
        self.assertNotIn("org_1", dumped)
        self.assertTrue(account_can(acc, "usage:read"))
        self.assertTrue(account_can(acc, "budgets:read"))
        self.assertFalse(account_can(acc, "budgets:write"))
        self.assertTrue(account_can({"permissions": "read", "scopes": []}, "usage:read"))
        self.assertFalse(account_can({"permissions": "restricted", "scopes": []}, "usage:read"))
        self.assertIsNone(account_can(None, "usage:read"))
        self.assertEqual(account_payload({"scopes": "bad"}), {"scopes": [], "permissions": None})

    def test_native_go_keys(self):
        config = {
            "provider_sources": [
                {
                    "id": "disabled-go",
                    "provider": "opencode",
                    "type": "opencode_go_chat_completion",
                    "provider_type": "chat_completion",
                    "key": ["disabled-key"],
                    "enable": False,
                },
                {
                    "id": "opencode-go",
                    "provider": "opencode",
                    "type": "opencode_go_chat_completion",
                    "provider_type": "chat_completion",
                    "key": ["", " key-one "],
                },
                {
                    "id": "opencode_go_embedding",
                    "provider": "opencode",
                    "type": "openai_embedding",
                    "provider_type": "embedding",
                    "embedding_api_key": " emb-key ",
                },
                {
                    "id": "opencode_go_decision",
                    "provider": "opencode",
                    "type": "system_one_decision",
                    "provider_type": "decision",
                    "key": "dec-key",
                },
                {
                    "id": "other",
                    "provider": "openai",
                    "type": "openai_chat_completion",
                    "key": ["unrelated-key"],
                },
            ],
            "provider": [
                {
                    "id": "inline-go",
                    "type": "opencode_go_chat_completion",
                    "key": ["inline-key"],
                    "model": "inline-model",
                }
            ],
        }
        self.assertEqual(
            native_go_keys(config),
            ["key-one", "inline-key", "emb-key", "dec-key", "disabled-key"],
        )
        # Env references stay raw for the caller to resolve.
        env_config = {
            "provider_sources": [
                {
                    "type": "opencode_go_chat_completion",
                    "key": ["$OPENCODE_KEY"],
                }
            ]
        }
        self.assertEqual(native_go_keys(env_config), ["$OPENCODE_KEY"])
        self.assertEqual(native_go_keys({}), [])
        self.assertEqual(native_go_keys(None), [])
        self.assertEqual(native_go_keys({"provider_sources": "bad", "provider": None}), [])

    def test_legacy_provider_state(self):
        legacy_go = {
            "id": "OpenCode Go",
            "provider": "opencode",
            "type": "iomoyu_opencode_provider_chat",
            "provider_type": "chat_completion",
            "key": [],
            "api_base": "https://opencode.ai/inference/go/openai/v1",
            "timeout": 120,
            "proxy": "",
            "oc_provider_owner": "IOmoyu/astrbot_plugin_opencode_provider",
            "oc_provider_plan": "go",
        }
        legacy_zen = {
            "id": "OpenCode Zen",
            "provider": "opencode",
            "type": "iomoyu_opencode_provider_chat",
            "provider_type": "chat_completion",
            "key": [],
            "api_base": "https://opencode.ai/inference/openai/v1",
            "timeout": 120,
            "proxy": "",
            "oc_provider_owner": "IOmoyu/astrbot_plugin_opencode_provider",
            "oc_provider_plan": "zen",
        }
        legacy_direct_row = {
            "id": "oc-provider-go-legacy",
            "provider": "opencode",
            "type": "iomoyu_opencode_provider_chat",
            "provider_type": "chat_completion",
            "model": "legacy-model",
            "api_base": "https://opencode.ai/inference/go/openai/v1",
            "oc_provider_owner": "IOmoyu/astrbot_plugin_opencode_provider",
            "oc_provider_plan": "go",
        }
        config = {
            "provider_sources": [
                legacy_go,
                legacy_zen,
                {
                    "id": "opencode-go",
                    "provider": "opencode",
                    "type": "opencode_go_chat_completion",
                    "key": ["native-key"],
                },
                {
                    "id": "my-custom",
                    "provider": "openai",
                    "type": "openai_chat_completion",
                    "key": ["user-key"],
                },
            ],
            "provider": [
                {"id": "old-go-model", "provider_source_id": "OpenCode Go", "model": "kimi-k3"},
                {"id": "old-zen-model", "provider_source_id": "OpenCode Zen", "model": "glm-5.3"},
                legacy_direct_row,
                {
                    "id": "native-model",
                    "provider_source_id": "opencode-go",
                    "model": "deepseek-v4.1-flash",
                },
                {"id": "user-model", "provider_source_id": "my-custom", "model": "custom-model"},
            ],
        }
        state = legacy_provider_state(config)
        self.assertEqual(state["sources"], [legacy_go, legacy_zen])
        self.assertEqual(
            [row["id"] for row in state["rows"]],
            ["old-go-model", "old-zen-model", "oc-provider-go-legacy"],
        )
        # A native source that happens to reuse our old display name is not ours.
        native_same_name = {
            "provider_sources": [
                {
                    "id": "OpenCode Go",
                    "provider": "opencode",
                    "type": "opencode_go_chat_completion",
                    "key": ["native-key"],
                }
            ],
            "provider": [
                {"id": "native-row", "provider_source_id": "OpenCode Go", "model": "kimi-k3"}
            ],
        }
        self.assertEqual(legacy_provider_state(native_same_name), {"sources": [], "rows": []})
        # Orphan rows still referencing our old source names are cleaned up.
        orphan = legacy_provider_state(
            {"provider": [{"id": "orphan", "provider_source_id": "OpenCode Zen", "model": "m"}]}
        )
        self.assertEqual([row["id"] for row in orphan["rows"]], ["orphan"])
        self.assertEqual(legacy_provider_state(None), {"sources": [], "rows": []})

    def test_metadata_and_user_agent_version_agree(self):
        metadata = pathlib.Path(__file__).resolve().parents[1] / "metadata.yaml"
        raw = metadata.read_text(encoding="utf-8")
        match = re.search(r'^version:\s*"?([^"\n]+)"?\s*$', raw, re.M)
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1).strip(), PLUGIN_VERSION)
        self.assertTrue(USER_AGENT.startswith("astrbot-opencode-go-dashboard/"))
        self.assertTrue(USER_AGENT.endswith("/" + PLUGIN_VERSION))
        self.assertIn(f"name: {PLUGIN_NAME}", raw)
        self.assertIn('astrbot_version: ">=4.30.5,<5"', raw)
        self.assertIn("category: utility", raw)
        self.assertIn("views:", raw)
        self.assertIn("name: usage", raw)
        self.assertIn("icon: views/usage/icon.svg", raw)
        self.assertTrue((metadata.parent / "views" / "usage" / "index.html").is_file())
        self.assertTrue((metadata.parent / "views" / "usage" / "icon.svg").is_file())

    def test_usage_forecast_rounds_daily_pace_and_projects_to_reset(self):
        from datetime import datetime, timezone

        windows = [
            {
                "key": "rolling",
                "label": "5 小时",
                "percent": 0.0,
                "status": "ok",
                "resets_at": "2026-12-23T06:00:00Z",
            },
            {
                "key": "weekly",
                "label": "每周",
                "percent": 5.0,
                "status": "ok",
                "resets_at": "2026-12-28T00:00:00Z",
            },
            {
                "key": "monthly",
                "label": "每月",
                "percent": 3.0,
                "status": "ok",
                "resets_at": "2027-01-19T13:05:09Z",
            },
        ]
        rows = [
            {"day": "2026-12-20", "cost_usd": 0.69},
            {"day": "2026-12-21", "cost_usd": 0.96},
            {"day": "2026-12-22", "cost_usd": 1.60},
        ]
        forecast = usage_forecast(
            windows, rows, now=datetime(2026, 12, 23, 0, 36, 32, tzinfo=timezone.utc)
        )
        self.assertIsNotNone(forecast)
        self.assertEqual(forecast["daily_rate"], 0.9)
        self.assertEqual(forecast["projected_percent"], 27.77)
        self.assertTrue(forecast["cost_curve"])
        self.assertEqual(forecast["actual"][0]["value"], 0.0)
        self.assertEqual(forecast["actual"][-1]["value"], 3.0)
        self.assertGreater(len(forecast["actual"]), 2)
        self.assertEqual(forecast["forecast"][0]["value"], 3.0)
        self.assertEqual(forecast["forecast"][-1]["value"], 27.77)

    def test_usage_text_supports_dashboard_normalized_windows(self):
        normalized = usage_payload(USAGE_FIXTURE)
        normalized["windows"][0]["percent"] = 5.0
        text = usage_text({"usage": normalized})
        self.assertIn("5 小时：已用 5%", text)
        self.assertIn("重置", text)


if __name__ == "__main__":
    unittest.main()
