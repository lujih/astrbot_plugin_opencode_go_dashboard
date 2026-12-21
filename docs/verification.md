# 验证记录（v0.5.3 · 仅额度看板）

记录 0.5.3（AstrBot 插件文档规范适配）、0.5.2（图标重置）与 0.5.1（对 0.5.0 的全面审查与清理）的验证范围与结果。0.5.0 的更名与看板定位见
[CHANGELOG](../CHANGELOG.md)。本轮已与上游切割、重建为独立仓库并发布到 GitHub；原 PR #2 已关闭（2026-12-17）。

## 1. 变更范围

| 区域 | 本轮改动 |
|---|---|
| `core.py` | 删除未使用的 `_csv_float`；统一额度窗口标签与百分比校验（`_window_percent`）；`account_payload` 只保留 `scopes` / `permissions`；`User-Agent` 改为 `astrbot-opencode-go-dashboard/<版本>` |
| `main.py` | 类名改为 `OpenCodeGoDashboardPlugin`，日志前缀统一为 `OpenCode Go Dashboard:`；删除 `_budgets_error`；JSON / CSV 共用流式读取并执行大小上限；`_get` 显式接收固定 Key；旧数据目录清理后按需 `rmdir` |
| `views/usage/*` | 删除未使用的 CSS `.ocp-chart-max` 与 mock 中未使用的模型展示名；状态文案去掉“预算”；图表柱补 `color-mix` 回退 |
| 图标 | `views/usage/icon.svg` 改为三行额度进度；`logo.png` 由同一 SVG 导出 256×256；其余候选草稿已清理 |
| AstrBot 规范 | 视图改用 `--astrbot-color-*` 主题 tokens 与 `bridge.onContext`；存储路径改用 `get_astrbot_data_path()`；metadata 补 `social_link`/`links`；配置 hint 加 `obvious_hint`；新增 `.gitattributes` |
| `tests/*` | 删除 `_budget_rows` 与未使用的 `hot` 参数；更新账户载荷、窗口标签、缓存竞态断言；新增 JSON 响应超限与旧目录清理断言 |
| 配置 / CI | `metadata.yaml` 的 `author` 改为 lujih、`repo` 指向新仓库；`pyproject.toml` 移除无效的 ruff 排除/忽略项；CI 集成任务去掉重复的 ruff |
| 仓库 | 本地目录改为 `astrbot_plugin_opencode_go_dashboard`，旧 git 历史备份为 bundle 后重建为独立仓库（`main` 分支），不再保留上游 remote |
| 文档 | README / SECURITY / CHANGELOG / docs 与 0.5.1 实现同步 |

## 2. 本地验证（Linux 沙箱，Python 3.11.2）

工具：临时 venv（`ruff 0.17.8`、`pytest 9.2.0`、`httpx 0.29.0`）。AstrBot 4.30.5 需要
Python ≥3.12，本地未安装真实 AstrBot。

| 检查 | 结果 |
|---|---|
| `ruff check .` | 通过 |
| `ruff format --check .` | 通过（11 files） |
| `tests/test_core.py`（无需 AstrBot） | **11 passed** |
| `tests/test_host.py`（最小 `astrbot.api` 临时桩） | **17 passed** |
| `node --check views/usage/app.js` | 通过 |
| 图标渲染（256 / 32 / 16 px，深浅背景） | 通过（人工查看 PNG） |
| 解包后 metadata / views / schema / docs 校验 | 通过 |

`tests/test_host.py` 覆盖：

- `/usage` 额度窗口接口、缓存、缺 Key 提示、未认证调用者 403、上游 429 → 502；
- `/dashboard` 聚合（额度、用量导出）与权限降级（缺 `usage:read`）；
- 原生 OpenCode Go Key 自动读取、插件 `api_key` 覆盖、`$ENV` 引用解析；
- `/ocusage` 私聊输出、群聊拦截、无 Key 提示、`/ocsetup` 已移除；
- 旧版提供商来源/模型行与 `native-models.json` 清理（含旧数据目录）；仅原生配置时不误删；
- 路由所有权（热重载不误删新实例路由）、部分注册失败回滚、缓存竞态、凭据轮换重试、
  聚合 worker 线程卸载与派生缓存（含并行请求/同秒场景）、CSV / JSON 流式大小限制。

> 说明：`test_host.py` 不依赖真实 `ProviderManager`，只使用 `Star`/`filter`/`register_web_api`、
> 配置字典与 mock 上游 HTTP；CI 安装真实 AstrBot 4.30.5 后可原样运行。本轮本地用临时
> `astrbot.api` API 桩运行（`AstrBotConfig=dict`、`Star`、`filter`、`StarTools`、
> `astrbot.api.web` 响应对象），未提交到仓库。

## 3. 未在本地验证 / 后续需确认

- **真实 AstrBot 4.30.5 集成**：本地 Python 3.11 且未安装 AstrBot，未运行真实宿主加载/热重载/
  旧版配置迁移；CI 矩阵已指向 `v4.30.5` / `master`，但本轮未推送，需后续在 real host 或推送后的
  CI 上验证。
- **原生提供商配置结构**：Key 读取按 AstrBot 4.30.5 源码（`opencode_go_chat_completion`、
  `provider_sources`、OpenCode Go Embedding/System One 模板）实现；若上游结构变化会表现为提示
  找不到 Key，可在插件 `api_key` 兜底。
- **旧版迁移**：已在假宿主配置上验证；真实 AstrBot 冷启动/热重载下的 `delete_provider`/配置保存
  行为需实机确认。
- **WebUI**：本轮只做 `node --check` 与代码审查，未在真实浏览器中人工点验；建议实机打开插件页
  确认样式与交互。

## 4. 复现

```bash
cd astrbot_plugin_opencode_go_dashboard
pip install ruff pytest httpx
ruff check . && ruff format --check .
node --check views/usage/app.js
python -m pytest tests/test_core.py

# 真实 AstrBot 4.30.5 环境（Python 3.12+，AstrBot 源码与仓库父目录加入 PYTHONPATH）：
python -m pytest tests

# 本地最小 API 桩（非仓库文件）：
PYTHONPATH=<stubs>:$PWD/.. python -m pytest tests
```

## 5. 仓库与 PR 状态

- PR #2（`feat(webui): 新增 OpenCode Go 用量看板（v0.3.0）`）已于 2026-12-17 关闭并留言说明：
  AstrBot v4.30.5 已原生支持 OpenCode Go，插件转向本地仅看板改造，后续如有需要再另开 PR。
- 当前独立仓库：<https://github.com/lujih/astrbot_plugin_opencode_go_dashboard>（`main` 分支）。
  旧上游历史与 `local/dashboard-only` 分支已归档到项目内 `.bak.*/upstream-history.bundle`，
  不再作为当前仓库的 remote 或分支。
