# Changelog

All notable changes to this plugin are documented here.

## [0.9.0] - 2026-12-23

**Official-style dark dashboard, chat PNG reports & usage analytics.**

### Added

- **OpenCode-style dark WebUI**: neutral charcoal surfaces with official-style horizontal quota
  meters (used %, remaining %, detailed reset countdown) replacing the previous ring gauge and
  duplicated status chips. The layout, typography and action buttons follow the official usage page.
- **Month-end quota projection** (`usage_forecast` in `core.py`, exposed as top-level `forecast`):
  computes the daily pace from elapsed days in the current monthly cycle, rounds it to `0.1%/day`
  and projects to `monthly.resets_at`. WebUI shows a green actual leg, a yellow dashed forecast,
  a hatched forecast area, `100%` monthly-limit line and `0/50/100/150%` scale, with hover/touch
  readout. The actual leg uses daily cost shares from the full cached export when available.
- **Daily usage analytics**: six KPI tiles (requests, input/output/cache tokens, estimated cost,
  active-day average cost), cache hit rate
  `cache_read / (input + cache_read + cache_write)`, and an interactive daily bar chart switchable
  between cost, requests and tokens.
- **Chat PNG quota reports** (`quota_card.py` + `quota_card_template.html`):
  - `/查询额度` with aliases `/查询用量` and `/ocusage`; open to all users in private and group chat.
  - Immediate acknowledgement before the slower aggregation/render, then a mobile-first
    `900×1540` logical-px (@2x) PNG.
  - Official-style progress meters, monthly projection chart, daily estimated-cost bars, token
    composition bar, cache hit rate, KPIs and top model.
  - Local Playwright Chromium screenshot of self-contained HTML/CSS/SVG (no remote t2i or CDN).
    Falls back to `usage_text()` if rendering fails or no usable window exists; normalized-window
    fallback is supported alongside the raw usage payload.
- Public demo assets under `assets/` generated from mock/synthetic data.

### Changed

- `metadata.yaml` version `0.5.3` → `0.9.0`; description and README updated.
- `/查询额度` yields the acknowledgement only when a key is configured. Rendering errors are
  logged by exception type without exposing credentials.
- `README.md` documents forecast/ cache-hit formulas, command permissions, privacy boundaries and
  the `usage:read` degradation path.

### Tests

- Added core tests for forecast rounding/projection and normalized-window text fallback.
- Added host tests for immediate hint → image ordering, group access, renderer failure fallback,
  renderer `None` fallback and missing-key behavior.
- Updated the expected plugin version in the metadata/User-Agent consistency test.

## [0.5.3] - 2026-12-21

AstrBot 插件文档规范适配（metadata / 配置 / 视图 Bridge / 存储 / 发布）。

### Changed

- 视图改用宿主注入的 `--astrbot-color-*` 主题 CSS tokens，删除手动的 `themeColors` 映射；
  通过 `bridge.onContext` 响应标题与语言变化，深浅色切换由宿主维护的 `data-theme` 自动生效。
- 旧数据目录读取改用文档推荐的 `astrbot.api.util.get_astrbot_data_path()`，不再依赖
  `StarTools.get_data_dir()`，也不会因读取路径而创建目录。
- `metadata.yaml` 补充 `social_link` 与 `links`（homepage / issues / documentation）；
  `_conf_schema.json` 的 `api_key` hint 设为 `obvious_hint`。
- 新增 `.gitattributes`：从 GitHub 源码归档中排除 `.github/`、`tests/`、`conftest.py`、
  `pyproject.toml` 等仅开发用文件。
- 版本号提升到 `0.5.3`。

## [0.5.2] - 2026-12-21

### Changed

- **图标重置**：`views/usage/icon.svg` 改为「三行额度进度」图形（三条不同长度的进度条，
  对应 5 小时 / 每周 / 每月窗口）；`logo.png` 由同一 SVG 导出 256×256，插件卡与视图图标保持一致。
- 版本号提升到 `0.5.2`。

## [0.5.1] - 2026-12-21

全面审查与清理（无新增功能）。

### Changed

- 与上游仓库切割：本地目录与 GitHub 仓库统一为 `astrbot_plugin_opencode_go_dashboard`，
  `metadata.yaml` 的 `author` 改为 lujih、`repo` 指向新仓库，git 历史重建为独立仓库。
- 插件类名 `OpenCodeProviderPlugin` → `OpenCodeGoDashboardPlugin`，日志前缀统一为
  `OpenCode Go Dashboard:`，`User-Agent` 改为 `astrbot-opencode-go-dashboard/<版本>`。
- `/ocusage` 与看板共用同一套额度窗口标签（5 小时 / 每周 / 每月）与百分比校验。
- `account_payload` 只保留权限判定所需的 `scopes` / `permissions`；工作区、凭证类型、角色等
  字段不再提取，进一步缩小隐私面。
- 额度窗口请求显式传入固定凭据（`_get(url, key)`），消除「先比较再读取当前 Key」的竞态。
- JSON 响应改为流式读取并执行 4 MB 上限，与 CSV 的 16 MB 上限共用同一实现。
- `metadata.yaml` 移除指向上游仓库的 `repo` 字段：插件已改名，避免 AstrBot 从上旧仓库检查更新。
- `pyproject.toml` 移除无效的 ruff 排除/忽略项；CI 集成任务不再重复执行 ruff。

### Removed

- 未使用代码：`_budgets_error`、`_csv_float`、测试中的 `_budget_rows`、`_make_plugin` 的
  `hot` 参数、CSS `.ocp-chart-max`，以及 mock 数据中未使用的模型展示名。
- 旧数据目录清理：删除旧状态文件后，若旧插件数据目录为空则一并移除
  （`get_data_dir()` 可能创建目录）。

### Tests

- 11 core + 17 host = 28 项通过；新增 JSON 响应超限与旧数据目录清理断言，更新账户载荷、额度窗口标签与缓存竞态断言。

## [0.5.0] - 2026-12-21

### Changed

- **确定仅看板定位并更名**：插件名 `astrbot_plugin_opencode_provider` → `astrbot_plugin_opencode_go_dashboard`，
  展示名「OpenCode Go 额度看板」；Web API 前缀与插件数据目录随之变化，`metadata` 描述重写为仅看板说明。
- **README 重写**：以"仅额度看板 + AstrBot 4.30.5 原生提供商"为主线，删除提供商管理/模型同步/Zen 相关步骤，
  补充改名后的安装、Key 读取顺序、旧版升级与数据目录说明。
- **旧数据目录兼容**：`initialize` 清理旧版状态文件时同时检查新旧插件数据目录
  （`astrbot_plugin_opencode_provider` 与 `astrbot_plugin_opencode_go_dashboard`），避免改名后遗留旧文件。
- 插件源码目录仍为上游仓库名 `astrbot_plugin_opencode_provider`，但插件 ID、Web API 路由和数据目录使用新名称。

### Tests

- 现有 11 core + 17 host 测试随 `PLUGIN_NAME` 常量自动覆盖新名称；新增新旧数据目录状态文件清理测试；metadata 校验确认版本/名称一致。

## [0.4.2] - 2026-12-21

### Changed

- **看板移除账户信息条**：不再显示工作区名称、Key 类型/服务账号名与角色三个标签。
  `GET /dashboard` 不再返回 `account` 字段；`/api/v2/me` 仅在服务端用于判断 `usage:read` 等权限提示，
  账户详情不进入响应、页面或日志。`metadata` 描述同步精简，版本升至 `0.4.2`。

### Tests

- 看板测试改为断言响应不含 `account`，并保留"响应不含 Key 所有者邮箱/Key 前缀"的检查。

## [0.4.1] - 2026-12-21

### Changed

- **看板移除「模型月额度」与「预算」区块**：WebUI 只保留额度窗口、用量概览（7/30 天统计、每日趋势、
  Top 模型）、工作区信息、数据提示与页脚；计划切换（Go / Go Plus / Go Teams）与预算进度不再显示。
- 后端 `GET /dashboard` 不再请求 Go 模型目录、预算策略或成员列表，也不再返回 `models` / `budgets` 字段；
  删除对应的缓存、快照与聚合代码（`go_models_payload`、`budgets_payload`、`members_payload`、
  `native_go_models`、`budget_next_boundary` 等）及 `console/api/v2/members`、
  `console/api/v2/budget-policies`、`inference/go/v1/models` 常量。
- 保留额度窗口（`/usage`、`/dashboard` 的 `usage`）、用量概览（`usage_export`）、工作区信息（`account`）、
  `/ocusage` 命令、原生 OpenCode Go Key 自动读取与旧版提供商清理。
- 配置、权限、缓存与降级说明同步精简（README / SECURITY / docs）；版本升至 `0.4.1`。

### Tests

- `tests/test_core.py` 精简为 11 项（移除模型元数据/成员/预算/边界测试）。
- `tests/test_host.py` 精简为 16 项（移除模型月额度与预算相关用例；看板断言不再包含 `models` / `budgets`）。
- 视图 DOM 冒烟覆盖 mock、错误态、无桥接报错与范围切换竞态。

## [0.4.0] - 2026-12-17

**转型为仅额度看板（breaking）**：配合 AstrBot 4.30.5 原生自带 OpenCode Go 提供商，移除插件自带的
Go/Zen 提供商与模型同步，放弃 Zen，仅保留额度看板与 `/ocusage`。原 0.3.0 开发分支（PR #2）已撤销，
其看板增强与评审修复一并并入本版本（未发布过 0.3.0）。WebUI 页面资源本轮暂未改动。

### Added

- **WebUI 额度看板**（独立插件页面 `views/usage/`：`index.html` / `app.js` / `style.css` / `icon.svg`，
  由 `metadata.yaml` 的 `views` 声明）：5 小时 / 每周 / 每月额度窗口（百分比、重置倒计时、`已限流` 标记、
  状态点）、近 7/30 天用量与成本（每日趋势图、Top 模型）、模型月额度与数据策略标签、预算规则与已用、
  工作区信息；支持范围/计划切换、手动刷新、60 秒自动刷新、明暗主题、响应式与本地 `?mock=1` 预览。
- 插件 Web API：`GET /astrbot_plugin_opencode_provider/usage`（额度窗口）与
  `GET /astrbot_plugin_opencode_provider/dashboard`（看板聚合）；保持 Dashboard `plugin` 作用域保护，
  并额外校验调用者身份；不向前端返回 API Key、原始 CSV 或上游原始响应。
- **原生 OpenCode Go Key 自动读取**（`core.native_go_keys`）：插件 `api_key` 留空时，按顺序读取 AstrBot
  原生 `provider_sources`/`provider` 中 `type: opencode_go_chat_completion` 的 `key`（列表/字符串），
  再兜底 OpenCode Go Embedding（`embedding_api_key`）与 System One（`key`）模板；支持 `$ENV` / `${ENV}`。
  插件 `api_key` 作为可选覆盖。
- **原生模型列表联动**（`core.native_go_models`）：模型月额度区块改为读取 AstrBot 原生 OpenCode Go 来源下的
  模型行（`provider_source_id`/`type` 关联），增删/启停模型即时反映。
- **旧版迁移**（`core.legacy_provider_state` + `_cleanup_legacy`）：首次加载时自动删除旧版（此前带提供商管理的版本，含 0.3.0/0.4.x 本地预发布包）
  插件创建的 `iomoyu_opencode_provider_chat` 来源/模型行（带 `oc_provider_owner` 标记，或引用实际旧来源的
  行/无对应来源的旧 ID 孤行）以及旧状态文件 `native-models.json`；不触碰原生/用户自建来源。
- 看板数据与健壮性：用量汇总、预算已用聚合、派生缓存（快照绑定、worker 线程卸载、凭据固定重试）。
- 文档：`docs/opencode-usage-apis.md`（接口/权限/预算口径/边界）、`docs/verification.md`（本地验证记录）。

### Changed

- **要求 AstrBot `>=4.30.5,<5`**（`metadata.yaml`）；分类改为 `utility`，展示名改为「OpenCode Go 额度看板」。
- 配置项精简为可选的 `api_key` 覆盖；移除 `enable_go`、`enable_zen`、`go_models`、`zen_models`、
  `allow_free_models`、`sync_on_startup`。`/ocusage` 保留（私聊管理员）。
- 启动流程：不再注册适配器、不发起目录请求、不写状态文件；`initialize` 只做一次本地旧版清理。

### Removed

- OpenCode **Go / Zen** 提供商适配器 `iomoyu_opencode_provider_chat`、模型同步与白名单逻辑、
  `native-models.json` 状态文件、`/ocsetup` 命令。
- **OpenCode Zen 支持**（AstrBot 4.30.5 原生仅支持 Go；看板与 `/ocusage` 仅面向 Go 额度）。

### Fixed（并入的看板评审修复）

- `api_get()` 兼容 JSON 数组响应（`/console/api/v2/budget-policies` 返回数组）；`api_get_csv` 流式读取并
  执行 16 MB 上限；`parse_usage_csv` 校验必需表头与行数据，空响应/HTML/坏行标记为导出不可用。
- 缓存按请求代次 + Key 校验写入；模型目录只缓存公开元数据并与当前模型行合并；预算过期/未知受众/成员缺失/
  无导出等场景分别给出准确原因，过期规则不参与超预算徽标与状态点；过期时间戳按时刻、裸日期按 UTC 当日。
- 前端（保留在 `views/usage/`，本轮未再修改）：缺页面桥接且未显式 `?mock=1` 时报错；请求中切换范围/刷新
  排队且不渲染过期响应；缓存读/写分别标注；目录缺失/元数据缺失模型显示未知（`—`/目录未找到）。
- 路由生命周期：仅注销属于当前实例的 Web API 路由；部分注册失败回滚并恢复旧 handler。

### Tests

- `tests/test_core.py`：16 项，无需 AstrBot（含新增 `native_go_keys`/`native_go_models`/`legacy_provider_state`，
  以及 CSV/汇总/模型元数据/账户/成员/预算/边界测试）。
- `tests/test_host.py`：18 项，使用最小化 AstrBot 插件 API 假环境与 mock 上游 HTTP（看板接口、Key 发现/覆盖/
  `$ENV`、`/ocusage`、旧版清理、缓存竞态、凭据轮换、快照缓存、CSV 限制、路由回滚等）；需 AstrBot 可导入
  （CI AstrBot 4.30.5/master，或本地最小桩）。
- CI 集成矩阵更新为 AstrBot `v4.30.5` / `master`。

## [0.2.0] - 2026-12-10

审计修复版本。行为变更：Go 的 `x-opencode-session` 改为加盐哈希，升级后每个会话的标识会变化一次（仅影响 OpenCode 侧路由/缓存优化，不影响计费）。

### Security

- **P0-1** 会话标识改用 `HMAC-SHA256(每次安装随机 salt, 会话 ID)`，salt 保存在
  `native-models.json` 的 `_meta.salt`；避免可枚举会话 ID 被反查或跨安装关联。
- **P0-2** 目录/用量请求不跟随重定向并限制响应体大小，避免 API Key 被重定向到非预期
  主机；代理行为恢复为继承 AstrBot 原生设置（环境变量与供应商级代理），不再引入插件
  级 `proxy` 配置或 `trust_env=False`。
- **P0-3** 新增状态码映射（401/403/404/429/超时/连接失败）与脱敏日志，错误信息不再
  只有异常类名，也不会包含上游响应体。
- **P0-4** `/ocsetup`、`/ocusage` 在群聊中只提示改用私聊，不输出账户信息。

### Fixed

- **P1-1** 白名单全部无效时中止同步并保留原配置，不再删除该计划下所有模型；
  部分无效时忽略无效项并提示。
- **P1-2** 启动不再同步阻塞：先用本地缓存恢复模型目录，再后台刷新；首次安装才做一次
  ≤8 秒的目录请求，失败时降级为明确提示而不是拖慢启动。
- **P1-3** 同步过程逐行容错：单个模型创建/迁移/删除/加载失败不再中断整批，状态中
  汇总失败数量与首个原因。
- **P1-4** `terminate()` 使用 `try/finally` 保证适配器与全局注册表一定被清理，清理
  失败后重新加载不会再报 "already registered"。
- **P1-5** 删除供应商抽为独立方法并注明锁顺序（禁止在持有 `manager.resource_lock`
  时调用），避免 `asyncio.Lock` 重入死锁。
- **P1-6** 状态文件写入失败会在 `/ocsetup` 状态中提示"重启后原生模型选择可能丢失"。

### Added

- `allow_free_models`、`sync_on_startup` 配置项。
- `compat.py`：集中探测 AstrBot 私有 provider API，缺失时给出明确的不兼容提示。
- `/ocusage` 展示官方 `status` 字段（`rate-limited` 显示"已限流"）。
- CI（`ruff` + 单元测试 + AstrBot 4.30.4/master 集成测试）、`.gitignore`、
  `SECURITY.md`、12 个安全回归用例。
- `metadata.yaml` 补充 `repo` 字段。

### Fixed (review feedback)

- 热重载/重启时从 `native-models.json` 恢复供应商与模型配置：冷启动只恢复配置交给
  ProviderManager 加载（避免实例翻倍），热重载按需 `reload`；`sync_on_startup=False`
  与后台目录请求失败时不再出现"重启后 0 个模型"。
- `compat.py` 补充 `inst_map`、`providers_config`、`provider_sources_config`、
  `acm.default_conf.save_config` 检查；`/ocsetup` 与 `_sync()` 入口统一拦截不兼容环境，
  避免绕过检查后抛 `AttributeError`。
- 禁用计划（如 `enable_zen=False`）的旧白名单不再触发状态告警。
- README/CHANGELOG 明确 Zen（免费仅官方客户端 → 排除）与 Go（免费/Contributor 对外部
  客户端可用 → 保留）的免费模型策略，并加回归测试锁定。

### Changed

- `requirements.txt` 对齐宿主要求：`httpx>=0.28,<1`（AstrBot 4.30.4 要求
  `httpx[socks]>=0.28.1`）。
- 版本号提升到 `0.2.0`；`USER_AGENT` 与 `metadata.yaml` 版本一致性由测试保证。

## [0.1.1] - 2026-12-08

- 初始发布：原生 Go/Zen 供应商、模型目录导入、逐会话 `x-opencode-session`、
  `/ocsetup`、`/ocusage`。
