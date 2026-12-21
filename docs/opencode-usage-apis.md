# OpenCode 用量与额度接口参考

本文档整理本插件 WebUI 额度看板所依赖的 OpenCode 官方接口、字段、权限与边界，供维护者对照官方文档排障或扩展功能。

- 调研基准：OpenCode 官方文档（Console / Go / Usage export / Management / Inference）、公开 Console API 索引与 OpenAPI（`/console/api/v2`、`/console/api/v2/openapi.json`），以及实测（2026-12）。
- 官方文档与线上行为可能变化；若接口返回结构变化，以官方文档与实测为准，并更新本文件与 `core.py` 解析逻辑。
- 本插件（0.5.x）为**仅额度看板**：模型接入由 AstrBot 4.30.5+ 原生 OpenCode Go 提供商（`opencode_go_chat_completion`）负责；插件不再同步模型目录、不再管理提供商，也不再支持 Zen。看板使用的 Key 为插件 `api_key` 覆盖或从原生 OpenCode Go 配置自动读取。

## 1. 接口总览

| 接口 | 用途 | 认证 / 权限 | 本插件使用情况 |
|---|---|---|---|
| `GET https://opencode.ai/inference/go/v1/usage` | Go 额度窗口（5h / 每周 / 每月） | Go Key（个人或 service account；Go Teams 任意成员 Key） | ✅ 额度窗口（30 s 缓存） |
| `GET https://opencode.ai/console/api/v2/usage/export` | 工作区用量 CSV（按天/成员/模型/成本） | `usage:read`；所有者/管理员个人 Key 或 service account Key | ✅ 用量概览（5 min 缓存，固定 `range=90d`） |
| `GET https://opencode.ai/console/api/v2/me` | 工作区、Key 类型、角色、scopes | 任意有效 Key | ✅ 仅服务端权限判定（5 min 缓存；不展示账户信息） |
| `/console/api/v2`、`/console/api/v2/llms.txt`、`/console/api/v2/openapi.json` | 端点索引 / Agent 参考 / OpenAPI 3.1 | 公开 | 排障参考 |

所有接口均为 HTTPS、固定域名 `opencode.ai`；插件请求不跟随重定向并限制响应体大小。

## 2. Go 额度窗口

`GET https://opencode.ai/inference/go/v1/usage`（Bearer Go Key）

```json
{
  "usage": {
    "rolling": { "status": "ok", "percent": 37, "resetsAt": "2026-12-15T19:05:00.000Z" },
    "weekly":  { "status": "ok", "percent": 19, "resetsAt": "2026-12-21T00:00:00.000Z" },
    "monthly": { "status": "ok", "percent": 82, "resetsAt": "2026-12-23T00:00:00.000Z" }
  }
}
```

| 字段 | 含义 |
|---|---|
| `rolling` | 5 小时窗口，上限为月度额度的 20%；从首次使用额度起计 5 小时 |
| `weekly` | 每周窗口，上限为月度额度的 50%；周一 00:00 UTC 重置 |
| `monthly` | 月度窗口，按账单周期重置 |
| `status` | `ok` 或 `rate-limited` |
| `percent` | 已用百分比（0–100） |
| `resetsAt` | ISO 8601 重置时间；5 小时窗口未开始时为"当前时间 + 5 小时" |

- 错误：`401` Key 无效；`403` 不被 Go 订阅覆盖（`EntitlementError`：`OpenCode Go subscription required.`）。
- 官方规则：付费模型共享一个 allowance（Go Teams 每成员独立）；切换模型共用同一额度；达到上限后可继续使用免费模型，或开启 "Use balance" 走余额。
- 看板展示 5 小时 / 每周 / 每月百分比、重置倒计时、`已限流` 标记，并在标题 tooltip 中注明上述窗口规则。

## 3. 用量导出 CSV

`GET https://opencode.ai/console/api/v2/usage/export?range=7d|30d|90d[&user_id=...]`

- 认证：`Authorization: Bearer oc_sk_...`；需要 `usage:read`（Read only / Full access 预设自带；Custom 需勾选 `Usage: Read`；Models only 无）。
- 仅**所有者/管理员个人 Key** 或 **service account Key** 可读；普通成员 Key 返回 `403`。
- `range`：`7d` / `30d` / `90d`；按 UTC 整日计，**包含今天**；无用量日期无行；每日汇总可能滞后约 1 分钟；最多 90 天。
- `user_id`（可选）：按成员 ID（`user_...`）或 service account ID（`svcacct_...`）过滤；本插件不传，聚合整个工作区。
- 响应：`text/csv; charset=utf-8`、`Content-Disposition: attachment`、`Cache-Control: private, no-store`，最新日期在前；格式异常/未就绪分别返回 `400`/`503`，限流 `429`（`Retry-After`）。

列：

| 列 | 含义 |
|---|---|
| `day` | UTC 日期 `YYYY-MM-DD` |
| `user_type` / `user_id` / `user_name` | `member` 或 `service_account` 及显示名 |
| `provider` / `model` | 供应该请求的 provider 与模型 ID |
| `requests` | 请求数 |
| `input_tokens` / `output_tokens` | 输入/输出 token |
| `cache_read_tokens` / `cache_write_5m_tokens` / `cache_write_1h_tokens` | 缓存读写 token |
| `cost_micro_cents` / `cost_usd` | 成本（1 USD = 100,000,000 micro-cents；`cost_usd` 十进制字符串） |

- 范围包括工作区所有成员的模型请求；免费模型、成员自带 Claude Code/Codex 订阅的请求以 `$0` 计入；不含 web search 等托管服务。
- 本插件固定请求 `range=90d` 并缓存 5 分钟：一次性支撑 7/30 天概览（服务端按 UTC 日切片，补零成每日序列、Top 模型、其他汇总）。响应流式读取，CSV 上限 16 MB（超限立即中止）；空响应、HTML/JSON 错误页、缺必需列或坏行会标记为导出不可用，不会被当作 0 用量。`cache_read_tokens` 与 `cache_write_*` 在看板中分别汇总展示。

## 4. 工作区、凭证与权限

`GET https://opencode.ai/console/api/v2/me`（任意有效 Key）

- `workspace {id, name}`、`credential {kind: service_key|personal_key|session, service_account?, member?, key_id, key_prefix, expires_at}`、`effective_role`、`permissions`（`all` / `read` / `restricted`）、`scopes`（由预设与勾选解析出的完整列表）、`links`。
- `account_payload` 只提取 `scopes` 与 `permissions` 预设用于**服务端权限判定**；workspace、凭证类型、角色等信息直接丢弃，不返回浏览器，页面也不展示。插件从不返回或展示 Key 所有者邮箱、Key 前缀、workspace ID。
- 插件用 `scopes` 判定 `usage:read`：缺少时**直接跳过**用量导出请求并展示原因，而不是发请求后再报 403；`/me` 不可用时退化为按请求结果处理。

Key 权限预设（官方说明）：

| 预设 | 能力 |
|---|---|
| `Models only` | 只能列模型和调用模型；无 `usage:read` |
| `Read only` | 可读所有资源（含用量），但不能调用模型 |
| `Full access` | 成员/服务账号全部能力 |
| `Custom` | 按资源勾选；用量看板需 `Usage: Read` |

- `Models only` 的 Key 仍可读额度窗口（Go usage），因此看板主要区块可用，只隐藏用量概览。看板自动读取原生 OpenCode Go 来源的 Key 时同样遵循这些权限；若 Key 权限不足，只需在插件 `api_key` 填入权限更完整的 Key（或使用带相应 scope 的 service account Key 配置原生来源）。

## 5. 每次请求的用量/额度元数据（非查询接口）

推理响应（OpenAI/Anthropic `usage` 或 Gemini `usageMetadata`）会带：

```json
"usage": {
  "prompt_tokens": 1200, "completion_tokens": 300, "cost": 0.00412,
  "opencode": {
    "billing_source": "balance",
    "list_cost": 0.00412,
    "allowance": 0.00412,
    "tokens": {"input": 1200, "output": 300, "reasoning": 120, "cache_read": 8000, "cache_write_5m": 0, "cache_write_1h": 0}
  }
}
```

- `opencode.allowance`（Go 专用）：该次请求计入 Go 月度额度的美元金额；`billing_source`：`free` / `balance` / `go` / `go-plus` / `byok`；`list_cost`：按标价（含倍率/阶梯）；`estimated`：BYOK 估算标记；`tokens`：计费 token 拆分。
- 推理请求由 AstrBot 原生 OpenCode Go 提供商发起；本插件不再代理或转发推理请求，也不读取原始响应 `usage`，因此看板不依赖该字段；用于额度时以 `/inference/go/v1/usage` 为准。

## 6. 发现入口

| URL | 内容 |
|---|---|
| `https://opencode.ai/console/api/v2` | Console API 端点索引（含 access / conditional_access） |
| `https://opencode.ai/console/api/v2/llms.txt` | Agent 参考：端点、scope、错误码 |
| `https://opencode.ai/console/api/v2/openapi.json` | OpenAPI 3.1（`x-required-access`） |

## 7. 没有公开 API 的看板元素

| Console 元素 | 说明 |
|---|---|
| 单模型"预计可调用次数" | Console Go 页基于典型用量估算，仅 UI；无接口。看板不伪造次数 |
| 余额 / 信用额度 / 自动充值 / 发票 | 仅 Console `Settings › Billing` 与 Activity 卡片；无公开读取 API |
| 订阅计划等级（Go / Go Plus / Go Teams） | `/usage` 与 `/me` 均不返回；看板不推断 |
| 模型月额度 / 预算已用 | 需额外接口与权限（`/inference/go/v1/models`、`/budget-policies`、`/members`）；当前看板不展示这些区块（0.4.1 起移除） |
| 预测 / forecast | Console UI 计算，无接口 |
| "最常用模型" | 无专用接口；由用量导出聚合（本插件 Top 模型） |

## 8. 与插件实现的映射

- **Key 来源**：`core.native_go_keys(config)` 从 AstrBot 配置提取候选 Key：原生 `opencode_go_chat_completion` 来源的 `key` → 同类型内联 `provider` 行的 `key` → `provider: opencode` 且 `provider_type: embedding` 的 `embedding_api_key` → `provider_type: decision` 的 `key`；优先启用中的行，支持 `$ENV` / `${ENV}`。插件配置 `api_key` 非空时优先使用它。找不到 Key 时看板与 `/ocusage` 给出提示。
- **旧版迁移**：`core.legacy_provider_state(config)` 识别旧版 `iomoyu_opencode_provider_chat` 来源/模型行；`initialize` 中自动清理并删除旧 `native-models.json`。

| 看板区块 | 接口 | 缓存 | 失败/降级 |
|---|---|---|---|
| 额度窗口 | `/inference/go/v1/usage` | 30 s | 401/403/超时 → 显示原因；页面其它区块照常 |
| 用量概览 | `/usage/export?range=90d` | 5 min | 缺 `usage:read` 跳过；403/429/503 → 原因 |
| 权限判定 | `/api/v2/me` | 5 min | 失败 → 按未知权限尝试请求并降级（不展示账户信息） |

- `?range=7d|30d` 只影响概览聚合范围（数据仍来自同一份 90 天导出缓存）；`?refresh=1` 绕过缓存。
- Console API 全局限速 300 次/分钟/账号，缓存避免多人刷新打满；手动刷新为单次显式绕过。
- 各区块缓存（额度/工作区/导出）按请求代次与 Key 校验后写入：Key 轮换或并发请求乱序完成时不会把旧工作区数据写进缓存。
- 一次看板聚合固定使用同一个凭据：请求期间 Key 变化时丢弃旧快照并用新 Key 重试一次（再变返回 409），避免工作区 A 的数据配工作区 B 的账户。
- `parse_usage_csv`、`summarize_usage` 在 worker 线程执行。每次成功获取导出都会生成唯一快照标识；用量汇总按 `(凭据, 导出快照, range, UTC 日期)` 缓存，最多保留 8 条（满时清空），写入新导出快照时整体失效，`refresh=1` 绕过派生缓存。
- 被新快照取代的旧 worker（轮换/并发乱序）仍可把自身快照的结果返回给发起它的请求，但不会写入派生缓存（写入前校验凭据与导出快照仍是当前值）。
- 看板接口由 AstrBot `plugin` 作用域保护（Dashboard 登录或带 `plugin` 权限的 API Key）；handler 还会拒绝没有调用者身份的请求。AstrBot 4.30 Dashboard 为单管理员账号，无按用户角色，因此已登录用户均视为管理员。
- 前端只有显式 `?mock=1` 才使用 mock 数据；缺少页面桥接时报错。请求进行中切换范围/刷新会排队，过期范围的响应不会渲染到新标签下。
- 本插件（0.5.x）不注册任何提供商适配器、不执行模型目录同步、不提供 `/ocsetup`；`/ocusage` 仍使用同一套 Key 读取与错误映射。

## 9. 官方文档链接

- Go（额度、估算、限制、模型、Usage、Privacy）：<https://opencode.ai/docs/console/go/>
- Inference API（认证、端点、Cost/`opencode.allowance`）：<https://opencode.ai/docs/console/api/inference/>
- Usage export API：<https://opencode.ai/docs/console/api/usage-export/>
- Management API（`/api/v2/me`、权限、错误格式）：<https://opencode.ai/docs/console/api/management/>
- Console API 概览：<https://opencode.ai/docs/console/api/>
- Billing（余额/充值/发票，仅 UI）：<https://opencode.ai/docs/console/billing/>
- 更新日志：<https://opencode.ai/console/changelog/activity>、<https://opencode.ai/console/changelog/subscription-usage>
