# OpenCode Go 额度看板 · astrbot_plugin_opencode_go_dashboard

[![Works with OpenCode](assets/works-with-opencode.png)](https://opencode.ai/)

仓库：<https://github.com/lujih/astrbot_plugin_opencode_go_dashboard>

在 AstrBot 的 WebUI 与聊天中查看 **OpenCode Go** 的 5 小时 / 每周 / 每月额度、月度用量预测与近 7/30 天实测用量。

本插件是**仅看板插件**：模型接入由 **AstrBot 4.30.5+ 自带的原生 OpenCode Go 模型提供商**负责，插件不注册任何提供商适配器、不导入或同步模型、不代理推理请求。它只复用你已在 AstrBot 中配置的 OpenCode Go Key 来读额度数据。

## 界面预览

> 以下截图使用 `?mock=1` 的 mock 数据或合成演示数据，不对应任何真实账户。

<img src="assets/dashboard-demo.png" alt="WebUI 官方暗色风额度看板：额度进度条、月度预测、实测用量与每日用量柱状图" width="860" />

<img src="assets/quota-card-demo.png" alt="聊天中的竖版额度渲染图：官方风进度条、预测折线、每日成本柱状图、Token 结构与缓存命中率" width="360" />

## 三步上手

> 环境要求：AstrBot `>=4.30.5,<5`（原生 OpenCode Go 提供商已内置；`httpx>=0.28,<1` 自动安装）与有效的 OpenCode Console API Key。

1. **配置原生提供商**：AstrBot WebUI →「模型提供商」→ 添加 **OpenCode Go** 来源并填写 API Key（可选同时添加 OpenCode Go Embedding / System One）。
2. **安装插件**：在插件页上传或安装本插件，无需在插件里重复填 Key。
3. **打开看板**：WebUI → 插件 → 打开 **OpenCode Go 额度看板** 详情页，点击视图 **「OpenCode Go 额度」**（也可从侧栏扩展功能进入）。

> 如果暂时不想配置原生提供商、只看额度：可在插件配置的 `api_key` 单独填入 Go API Key 作为覆盖。但它不会让 AstrBot 获得 Go 模型推理能力（那需要原生提供商）。

## 核心特性

- **官方暗色风 WebUI**：采用中性碳灰视觉、官方同款横向额度进度条、绿色实际线与黄色预测线、斜线阴影预测区、`0% / 50% / 100% / 150%` 刻度与 `月度上限` 虚线。
- **额度窗口**：5 小时 / 每周 / 每月已用百分比、重置倒计时、`已限流` 标记；进度条颜色在接近上限时变为琥珀 / 红色。额度卡只保留一套进度展示，避免重复信息。
- **月度用量预测**：按当前周期已用速度估算月底用量，并绘成「实际累计 + 预测」折线；悬停 / 触摸可看逐点百分比。
- **实测用量与图表**：获得 `usage:read` 后，展示请求数、输入 / 输出 Tokens、缓存读取、估算成本、活跃日均成本、缓存命中率、Top 模型以及可切换 **成本 / 请求 / Tokens** 的每日柱状图。
- **聊天出图**：发送 `/查询额度` 即先收到一条快捷提示，再收到一张适合手机阅读的竖版 PNG 额度卡片；渲染失败自动回退纯文本。
- **自动复用原生 Key**：`api_key` 留空时自动读取 AstrBot 原生 OpenCode Go 配置中的 Key（见下），无需维护第二份 Key。
- **轻量安全**：只直连 `https://opencode.ai` HTTPS 接口，不跟随重定向、限制响应体大小；API Key 不会出现在日志、Web API 响应、渲染图或页面里；看板不展示账户 / 工作区 / 角色信息。

## 聊天指令：查询额度出图

| 指令 | 说明 |
| :--- | :--- |
| `/查询额度` | 主指令；先回复「主人稍等！马上给你查喵~」，随后返回额度渲染图 |
| `/查询用量` | 等价别名 |
| `/ocusage` | 等价别名，兼容旧版用法 |

- **所有用户均可使用，群聊与私聊均可触发**，不要求管理员权限。
- 快捷提示只在检测到可用 Key 后发送；未配置 Key 时直接返回配置提示。出图失败 / 无可绘制额度窗口时回退 `usage_text()` 纯文本。
- 图片输出为竖版 `900×1540 CSS px @2x`（`1800×3080` PNG），在手机上自动缩放后仍保持清晰的大字号。
- 出图使用本地 Playwright Chromium 渲染纯 HTML/CSS/SVG 模板，不调用远程文字转图片服务、不依赖外部字体或 CDN。渲染结果暂时保存在插件数据目录的 `cards/` 下，自动保留最近 8 张。
- 渲染图仅包含：官方进度条（已用 / 剩余 / 重置倒计时）、月度预测折线、近 7 日实测用量（每日估算成本柱状图、Token 结构、缓存命中率、请求数 / 成本 / Tokens 与 Top 模型名称）。**不包含** API Key、账户、工作区、角色、对话内容或终端用户标识。

### 月度预测口径

- 月度周期起点 = `monthly.resets_at` 往前推一个自然月（例如 2027-01-19 → 2026-12-19），周期长度按实际天数计算。
- 已过天数 = 周期起点到当前时间；日均速率 = `当前月度已用% ÷ 已过天数`，按四舍五入保留 **1 位小数**（`%/天`）。
- 月底预计 = `当前已用% + 四舍五入后的日均速率 × 剩余天数`。
- 示例（合成数据）：已用 23%，已过约 14.08 天，原始日均 1.633%/天 → 取 **1.6%/天**；到续费日预计 **50.1%**。
- 实际段：官方导出只提供每日 `cost_usd`，未提供历史每日额度%。插件把当前月度已用%按每日成本占本周期总成本的比例，分摊为实际累计曲线。该曲线是成本分摊估算，不是官方逐日额度快照；无导出权限时仅使用「周期开始 → 今天」两点。
- 缓存命中率 = `cache_read_tokens ÷ (input_tokens + cache_read_tokens + cache_write_tokens)`；输出 Tokens 不计入分母。

## 配置说明

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `api_key` | string | `""` | 可选。OpenCode Console API Key 覆盖；留空时自动使用 AstrBot「模型提供商」中原生 OpenCode Go 配置的 Key |

**Key 读取顺序**（`api_key` 为空时）：

1. AstrBot 配置中 `provider_sources` 里 `type: opencode_go_chat_completion` 的来源，读取其 `key` 列表/字符串；
2. `provider` 中 `type: opencode_go_chat_completion` 的内联来源行（如有）；
3. OpenCode Go Embedding 模板（`provider: opencode` 且 `provider_type: embedding`，读取 `embedding_api_key`）；
4. OpenCode Go System One 模板（`provider: opencode` 且 `provider_type: decision`，读取 `key`）。

按上述顺序取第一个非空 Key（优先启用中的来源/行），支持 AstrBot 的 `$ENV` / `${ENV}` 环境变量引用。都找不到时，页面与 `/查询额度` 会提示「未找到 OpenCode Go API Key」。

> 插件目录、插件 ID、Web API 前缀与数据目录统一为 `astrbot_plugin_opencode_go_dashboard`。

## WebUI 额度看板

AstrBot 4.30+ 的插件可视化视图规范下，插件自带一个独立页面：

1. WebUI → **插件** → 打开 **OpenCode Go 额度看板** 详情页；
2. 点击视图 **「OpenCode Go 额度」**（也可从侧栏扩展功能进入）。

页面内容：

| 区块 | 展示内容 | 数据来源 / 权限 |
|---|---|---|
| **额度窗口** | 5 小时 / 每周 / 每月横向进度条、详细重置倒计时、`已限流` / 接近上限变色；右上更新时间与缓存提示 | `GET /inference/go/v1/usage`（Go Key 即可） |
| **月度预测** | 标题 `月度额度已用 X%`、预计月底百分比、实际（绿）与预测（黄）折线、斜线预测区、100% 月度上限、日均速率；可悬停 / 触摸读数 | 由额度窗口计算；每日成本曲线使用用量导出（若可用） |
| **用量概览** | 近 7 / 30 天请求数、输入 / 输出 Tokens、缓存读取与缓存命中率、估算成本、活跃日均成本；每日成本 / 请求 / Tokens 柱状图；Top 模型（成本或请求占比，含供应商） | `GET /console/api/v2/usage/export?range=90d`，需要 `usage:read` 且为所有者 / 管理员或服务账号；普通成员 Key 会 403 |

说明：

- 所有请求经插件 Web API（`GET /api/v1/plugins/extensions/astrbot_plugin_opencode_go_dashboard/dashboard`）在服务端完成，
  **API Key、原始 CSV 与上游原始响应不会下发到浏览器**。接口由 AstrBot 的 `plugin` 作用域保护：仅已登录
  Dashboard 的用户，或管理员创建的、带 `plugin` 权限的 AstrBot API Key 可调用；AstrBot 4.30 的 Dashboard 为
  单管理员账号（无按用户角色），所有已登录用户均视为管理员。看板不返回或展示工作区名称、Key 类型/角色、
  Key 所有者邮箱、Key 前缀或工作区 ID；如把 Dashboard/API Key 共享给他人，请自行限制访问。
  插件禁用/卸载时仅注销属于本实例的 Web API 路由（热重载不会误删新实例路由）；注册失败会回滚并恢复旧 handler。
- 缓存：额度窗口 30 秒、用量导出 5 分钟；点「刷新数据」会绕过缓存重新拉取。页面每 60 秒自动刷新。
  Console API 全局限速 300 次/分钟，缓存可避免触发。
- **聚合与性能**：用量汇总在 worker 线程中计算（不阻塞 AstrBot 事件循环），并按「凭据 + 导出快照 + 范围 + UTC 日期」
  缓存；手动刷新绕过。被更新快照取代的旧 worker 不会回填缓存。
- **凭据固定**：一次看板请求从头到尾固定使用同一个 API Key。若请求期间 Key 被修改/清除，旧快照会被丢弃并
  用新 Key 重试一次（再次变化则返回 409），不会把两个工作区的数据拼在一起。
- **权限降级**：没有 `usage:read` 时，额度窗口与月度预测仍可用；用量概览显示「用量明细未解锁」并解释原因，
  不会用假数据填充。额度窗口也支持 `?mock=1` / `?mock=error` 本地预览。
- **不展示**：单模型"预计可调用次数"、账户余额/充值/发票、订阅计划等级、工作区/Key/角色信息——这些不在公开 API 中
  或已按隐私最小化移除（Console 可见）。
- 未找到 Key 或上游报错时，页面会显示对应提示（复用 `/查询额度` 的错误映射）。
- 用量导出响应会校验表头与行数据：空响应、HTML/JSON 错误页、缺列或坏行会标记为不可用（而不是显示 0 用量）；
  导出请求流式读取并限制 16 MB。
- 接口字段与权限的完整对照见 [docs/opencode-usage-apis.md](docs/opencode-usage-apis.md)。

## 从旧版本升级

- 旧版插件（带提供商管理的版本，含 0.1.x / 0.2.x 及 0.3.x / 0.4.x 本地预发布包）会注册自制适配器
  `iomoyu_opencode_provider_chat`，并创建 `OpenCode Go` / `OpenCode Zen` 来源与模型行。新版 **不再注册该适配器**，
  插件首次加载（`initialize`）时会自动删除带插件标记（`oc_provider_owner` / 旧适配器类型）的旧来源与模型行，
  并删除旧状态文件 `data/plugin_data/astrbot_plugin_opencode_provider/native-models.json`（以及新目录下的同名文件）；
  **不会**删除原生 OpenCode Go 或用户自建来源行。
- 清理后请在 AstrBot「模型提供商」中配置原生 **OpenCode Go** 来源，并重新添加/选择要使用的模型。OpenCode Zen 接入不再支持。
- 若自动清理失败（日志出现 `legacy cleanup failed` 或 `could not delete legacy provider`），可手动删除
  「模型提供商」里的旧 `OpenCode Go` / `OpenCode Zen` 来源后重启。
- `astrbot_version` 要求 `>=4.30.5,<5`：AstrBot 4.30.4 及以下不会加载新版，可继续使用旧版插件。
- 旧版 `/ocsetup` 命令已移除；`/ocusage` 保留为 `/查询额度` 的别名。
- 插件改名后 AstrBot 会把它视为新插件：请先禁用/卸载旧版，再安装本版；旧数据目录会在首次加载时清理。

## 安全与隐私

- **请求出口唯一**：插件所有网络请求只发往 `https://opencode.ai`（HTTPS），不跟随重定向并限制响应体大小；
  插件不代理或转发模型推理请求。聊天卡片由本地模板渲染，不向第三方图片服务发送任何数据。
- **API Key**：来自插件配置的 `api_key`（可选）或 AstrBot 配置中的原生 OpenCode Go 来源；WebUI 的 `secret`
  只是**遮罩显示**，磁盘上是明文（AstrBot 配置机制）。建议使用可随时吊销的专用 Key。
- **日志/响应/图片**：插件不会记录 API Key；错误信息只包含状态码与固定提示，不包含上游响应体；Web API 与渲染图只包含
  聚合数字与模型元数据，不含 Key、原始 CSV、账户身份或对话内容。
- **群聊指令**：`/查询额度` 对所有用户开放且群聊可用，返回的是聚合额度 / 用量图；如不希望群内看到用量数据，可
  在 AstrBot 中禁用该命令或移除相关插件，或仅保留 WebUI 查看。
- **请求鉴权**：`/usage` 与 `/dashboard` 由 AstrBot 的 `plugin` 作用域保护，handler 还会拒绝没有 AstrBot
  调用者身份的请求。AstrBot 4.30 Dashboard 为单管理员账号，已登录用户视为管理员；共享 Dashboard/API Key
  时请自行控制访问。
- **数据范围**：不保存模型列表、会话标识或 salt；看板只缓存上游响应与派生聚合数据（内存），不在磁盘保存
  提示词、消息内容或 Key。聊天 PNG 卡片为本地渲染临时产物，自动保留最近 8 张。

## 合规与使用边界

- OpenCode Go 官方文档说明该服务**面向 OpenCode 及产生类似请求的编码 Agent**，并对流量做滥用监控；
  模型调用由 AstrBot 原生 OpenCode Go 提供商发起，本插件不再参与推理请求。
- 本插件是第三方开源项目，不属于 OpenCode 官方"已验证客户端"；额度与计费以 OpenCode 官方为准。
- 页面中的 OpenCode 名称、官方风配色仅用于展示你的额度数据与兼容性说明。

## 故障排查

| 现象 | 可能原因 | 处理 |
| :--- | :--- | :--- |
| 看板提示"未找到 OpenCode Go API Key" | 原生模型提供商里没有 OpenCode Go 来源/Key，插件 `api_key` 也为空 | 在「模型提供商」添加 OpenCode Go 并填 Key，或在插件配置填 `api_key` |
| `API Key 无效或已吊销` | Key 错误、被吊销或无 Console 权限 | 在 OpenCode Console 重新创建 Key，并更新原生来源或插件 `api_key` |
| `当前账户无权使用该计划` | 没有有效 Go 订阅或 Key 权限不足 | 检查订阅；用量概览需要所有者/管理员个人 Key 或相应权限的 service account Key |
| `请求过于频繁` | 上游限流（5 小时窗口或 Console API 限速） | 等待窗口重置或稍后重试，`/查询额度` 查看 |
| `接口不存在` | 上游 API 变更 | 更新插件 |
| `无法连接 opencode.ai` | 网络/DNS/代理问题 | 检查出网，或检查 AstrBot 全局代理 |
| 看板显示"额度加载失败" | Key 无效、上游限流/超时或未配置 Key | 按提示处理；`/查询额度` 可交叉验证 |
| 用量概览显示"不可用" | Key 缺 `usage:read`，或是普通成员 Key；导出响应异常/超限 | 在 Console 使用所有者/管理员个人 Key 或 service account Key，或 Custom 勾选对应权限；查看页面原因 |
| `/查询额度` 返回纯文本 | 本地渲染依赖不可用（Playwright/Chromium）或没有可用额度窗口 | 仅影响图片，数据仍会以纯文本返回；检查 AstrBot 环境中的 Playwright 后重载插件 |
| 页面提示无法连接页面桥接 | 直接打开视图或非 AstrBot 环境；未显式加 `?mock=1` | 从插件详情页打开；本地预览请用 `index.html?mock=1` |
| 升级后日志出现旧 provider 错误 | 旧插件创建的来源/模型未清理干净 | 重新加载插件触发自动清理，或手动删除「模型提供商」里的旧 `OpenCode Go`/`OpenCode Zen` 来源后重启 |
| 插件页看不到额度视图 | AstrBot < 4.30.5 或插件未重载 | 升级 AstrBot 到 4.30.5+，重载插件后从插件详情页打开 |
| 无法安装/更新插件 | AstrBot 版本低于 4.30.5 | 先升级 AstrBot；旧版 AstrBot 请继续使用旧版插件 |

## 开发与测试

```bash
pip install ruff pytest
ruff check . && ruff format --check .
node --check views/usage/app.js               # 视图脚本语法
python -m pytest tests/test_core.py          # 无需 AstrBot，Python 3.10+
```

`tests/test_host.py` 使用最小化的 AstrBot 插件 API 假环境（`Star`、`filter`、`register_web_api`、配置字典）与
mock 上游 HTTP；在完整的 **Python 3.12+ / AstrBot 4.30.5** 环境（CI）中可随 `python -m pytest tests` 直接运行，
也可用最小 `astrbot.api` 桩在本地验证逻辑（需要 `httpx`）。CI 已配置 AstrBot `v4.30.5` / `master` 两个版本的集成矩阵。

前端视图在 `views/usage/`（`index.html` + `app.js` + `style.css` + `icon.svg`），不依赖构建工具或 CDN；
聊天卡片模板在 `quota_card_template.html`，由 `quota_card.py` 填充并截图。本地预览：在 `views/usage/` 下运行
`python3 -m http.server`，再访问 `index.html?mock=1`（`?mock=error` 预览错误态）。

## 参考文档

项目内文档：

- [OpenCode 用量与额度接口参考](docs/opencode-usage-apis.md)：看板依赖的接口、字段、权限与边界
- [验证记录](docs/verification.md)：本地验证范围与已知边界
- [CHANGELOG](CHANGELOG.md) · [SECURITY](SECURITY.md)
- [AstrBot 插件开发指南](https://docs.astrbot.app/dev/star/plugin-new.html)：metadata、配置、视图与发布规范

OpenCode 官方文档：

- [OpenCode Go 文档](https://opencode.ai/docs/console/go/)
- [OpenCode Inference API](https://opencode.ai/docs/console/api/inference)
- [Usage export API](https://opencode.ai/docs/console/api/usage-export/)
- [Management API（`/me`、权限）](https://opencode.ai/docs/console/api/management/)
- [AstrBot 插件开发文档](https://docs.astrbot.app/dev/star/plugin-new.html)

## 许可与声明

- 本插件为第三方开源项目，与 OpenCode、AstrBot 官方无关，源码基于 [AGPL-3.0](LICENSE) 协议开源。
- 本项目以 AGPL-3.0 发布，现由 lujih 独立维护。早期代码源自
  [IOmoyu/astrbot_plugin_opencode_provider](https://github.com/IOmoyu/astrbot_plugin_opencode_provider)，
  现已与上游分道扬镳，不再跟踪其更新。
- 插件图标由 [OpenCode 官方标志](https://github.com/anomalyco/opencode/blob/dev/services/site/public/brand/files/opencode-logo-light.png) 与 [AstrBot 标志](https://github.com/AstrBotDevs/AstrBot/blob/master/docs/public/logo.png) 组合而成，仅用于标示兼容性。OpenCode 标志及顶部兼容性徽章归 Anomaly 所有，使用遵循 [OpenCode Brand Guidelines](https://opencode.ai/brand)，不包含在本插件源码许可范围内。
- 界面设计参考 OpenCode 官方用量页的暗色视觉语言；聊天额度卡片与 WebUI 均为本项目独立实现，不代表 OpenCode 官方产品。
