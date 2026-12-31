# KB-POINTS-001：受管模型管理下积分消耗测试用例

- **状态**：可执行草案（基于源码核查与测试/预生产实测整理；正式产品口径待确认项已逐条标注）
- **所属模块**：KuaiBuddy 模型管理 & 积分计费（受管模型目录 / 分组路由 / 峰谷与节假日 / 两级倍率结算）
- **优先级**：P0（核心计费准出必测）
- **关联资料**：
  - 机制拆解：[模型分组路由与积分计费说明.md](../../docs/模型分组路由与积分计费说明.md)
  - 已知经验：[已确认经验.md](../../docs/已确认经验.md)（重点参考 `K-002`、`K-009`、`K-010`、`K-013`）
  - 只读 SQL 速查：[common-queries.md](../../.agents/skills/kb-db-query/references/common-queries.md)
  - 多环境执行器：[kb-test-execution](../../.agents/skills/kb-test-execution/SKILL.md)、人工发布清单：[KB-RELEASE-MANUAL-001.md](KB-RELEASE-MANUAL-001.md)

## 口径与依据说明（三类来源严格区分）

1. **源码已实现逻辑**（初版核对 `2026-12-04`，已于 `2026-12-31` 同步至 v1.16 二次发布 `beta` 基线：`base@5f3b3b99`、`service-agent@92765f95`、`web-agent@30486a81`、`ui-admin@9bb1927b`）：
   - `base`（`origin/beta@f2016d3`）：`ManagedModelCatalog.java`（`callPrice()`、`CallPrice.cost()`、`CallPrice.multiplier()`）、`ManagedModelStore.java`、`PointsCalculator.java`
   - `service-agent`（`origin/beta@319cbcb6`）：`ManagedModelRoutingService.java`、`ManagedModelMiddleware.java`、`ManagedModelCall.java`、`PointsMiddleware.java`、`PointsUsageCalculator.java`、`PointsSettlementServiceImpl.java`、`PointsAccountServiceImpl.java`、`VisionTool.java`、`FollowupSuggestions.java`
   - `web-agent`（`origin/beta@c585d77`）：`ModelCostPublication.java`、`ModelManagementService.java`、`PlatformModelAdminController.java`
   - `KstAdminUI`（`origin/beta`）：`CostManagementPage/index.jsx`、`ModelManagement/index.jsx`、`ModelManagement/GroupEditor.jsx`、`ModelManagement/PriceCell.jsx`、`ModelManagement/CompanyGroupPanel.jsx`、`ModelManagement/AgentGroupPanel.jsx`、`ModelManagement/DimensionRoutingPanel.jsx`
2. **已实测事实**：
   - `2026-11-27` TKF 环境（`kuaibuddy-tkf`）8 轮基准/闲时/分组倍率/兜底/专家解绑对账结果（详见 [模型分组路由与积分计费说明.md](../../docs/模型分组路由与积分计费说明.md#7-测试环境实证对账记录2026-11-27kuaibuddy-tkf)）。
   - `2026-11-30` 与 `2026-12-03` 共享库预生产记录对账（如 `session_model_call_usage.id = 275660` 验证 `costMultiplier=0.5 × routeMultiplier=2.0 = 1.0`；`id = 290719` 验证 `0.5 × 1.0 = 0.5`；`id = 290712` 验证 `0.4 × 1.0 = 0.4`）。
3. **待产品确认项**（不得用源码现状替代最终产品需求；执行前须先向产品/研发确认业务预期）：
   - **待确认-1（核心口径）**：当总后台「成本管理 → 模型成本 → 倍率（`tokenRateMultiplier`）」设置为小于 `1`（如 `0.4`、`0.5`）时，产品预期是否允许该成本折扣直接传导并等比降低用户扣减积分，还是成本倍率仅用于内部成本核算、对外扣分仅受「分组倍率」控制？当前源码为**两级相乘（会算入成本倍率）**。
   - **待确认-2（输入校验对齐）**：「基础后台 → 成本管理」前端当前允许倍率填写任意位正小数且按「模型名称」全局去重；而 KuaiBuddy 同步接口 `ModelCostPublication` 要求倍率最多 4 位小数且按「供应商 + 模型名称」去重。产品是否认可这两处校验策略或计划对齐？
   - **待确认-3（辅助模型倍率口径）**：`VISION`（识图）与 `FOLLOWUP`（追问）当前代码 `routeMultiplier` 固定为 `1`（不乘分组倍率）但仍乘自身模型 `costMultiplier`。需确认是否符合产品定价预期。

---

## 一、适用前提、入口路径与核心计费公式速查

### 1.1 前置开关与环境核对（测试前必查）

1. **受管模型开关**：目标环境 Nacos `service-agent.yaml` 中 `kuaibuddy.model-management.enabled` 必须为 `true`。
   - 页面同步标识：打开「快商通总后台 → KuaiBuddy → 模型管理」，标题旁绿标显示 **「分组路由已启用」**（若显示灰色「当前使用旧路由」，则不会走本用例体系，须归为旧链路场景 `MP-014` 步骤 3 对照）。
2. **元转积分系数**：先读取目标环境 Nacos `common.yaml` 的 `kuaibuddy.points.cost-to-points-coefficient`。
   - 当前 TKF、DKF、预生产、生产均配置为 **`25`**（即 `1 元 = 25 积分`），**不得直接套用代码默认值 `100`**。
3. **共享库防混淆边界（预生产 vs 生产）**：
   - 预生产与生产共用业务库 `kuaibuddy-生产 / buddy_agent`。核查预生产数据时必须同时满足：
     1. 浏览器或 CLI 访问的是预生产域名 `https://test-kuaibuddy.dingningtalk.com/`；
     2. 会话命中 `agents.env = 'test'`（如预生产默认通用智能助手 `agent_id = 462`，而非生产的 `agent_id = 54`）；
     3. `session_model_call_usage.pricing_basis IS NOT NULL`。

### 1.2 精确操作入口（核对自 `KstAdminUI` 源码）

| 端别 | 菜单路径 | 关键按钮 / 字段名称 | 说明 |
|---|---|---|---|
| **基础后台（成本源）** | `基础后台 → 资源监控 → 成本管理 → 模型成本` | 列：`模型`、`供应商`、`闲时价格(元/百万Token)`、`高峰价格(元/百万Token)`、**`倍率`**（对应 `tokenRateMultiplier`）、`法定节假日闲时`（开关）、`闲时时段`（`新增/编辑闲时时段`）；底部按钮：**`保存`** | 修改后只更新成本源；需到 KuaiBuddy 侧点「立即同步」或等周期同步才会刷新 KuaiBuddy 计费快照 |
| **总后台（模型目录）** | `KuaiBuddy → 模型管理 → 模型目录`（Tab） | 按钮：**`添加模型`**、**`立即同步`**；表格提示：`单价：元 / 百万 Token（输入 / 输出 / 缓存，已含成本倍率）`；列：`成本源状态`、`启用状态`、`模型连接`、`计费方式`（`默认价` / `同步价`）、`高峰价格`、`闲时价格`；行操作：`编辑`、`连接`、`删除` | 此处展示的「高峰价格 / 闲时价格」已乘过该模型的**成本倍率**（即 `原始单价 × costMultiplier`） |
| **总后台（模型分组）** | `KuaiBuddy → 模型管理 → 模型分组`（Tab） | 按钮：**`新增分组`**；抽屉字段：`分组名称`、`分组倍率`（`0.0001～999999.9999`，最多 4 位小数）、`添加组内模型`；按钮：**`预览路由与单价`**、`保存`；行操作：`编辑`、**`设为默认`**、`删除` | 「预览路由与单价」展示的单价为 `原始单价 × costMultiplier × groupMultiplier`（元/百万 Token） |
| **总后台（公司分组）** | `KuaiBuddy → 模型管理 → 公司分组`（Tab） | 筛选：`公司名称或 ID`、`按绑定分组筛选`；行操作：**`设置分组`**（留空即解绑回落平台默认分组） | 展示「绑定分组」与「当前生效分组」 |
| **总后台（专家分组）** | `KuaiBuddy → 模型管理 → 专家分组`（Tab） | 筛选：`专家 ID 或名称`、`按已绑分组筛选`、`类型`、`归属`、`状态`；行操作：**`设置分组`** / **`解绑`**（弹窗内选择 **`继承公司分组`**） | 保存后「下轮对话生效」 |
| **总后台（其他配置）** | `KuaiBuddy → 模型管理 → 其他配置`（Tab） | `识图候选`、`追问候选`（按钮：**`保存候选`**）；`主对话兜底`（按钮：**`保存兜底`**） | 识图候选需对应模型连接已开启 `vision` |
| **KuaiBuddy 工作台** | 前台对话页 & 左下角头像 → **`积分`** → **`积分中心`** | 对话消息下方积分消耗提示；「积分中心」余额与消费流水明细 | 测试前后均需记录当前可用余额 |

### 1.3 核心计费公式速查

依据 `ManagedModelCatalog.CallPrice`、`PointsUsageCalculator.calculate(usage, price)` 与 `PointsCalculator.calculate()`：

1. **Token 拆解**：
   $$\text{cached} = \min\big(\text{input\_tokens},\ \max(0,\ \text{input\_cached\_tokens})\big)$$
   $$\text{uncached} = \text{input\_tokens} - \text{cached}$$
2. **原始人民币成本（元，保留高精度后参与后续乘算）**：
   $$\text{cost\_yuan} = \frac{\text{uncached} \times r_{\text{input}} + \text{cached} \times r_{\text{cachedInput}} + \text{output\_tokens} \times r_{\text{output}}}{\text{unitDivisor}}$$
   - 当 `unit = PER_MILLION_TOKENS` 时，`unitDivisor = 1,000,000`；`PER_THOUSAND_TOKENS` 为 `1,000`；`PER_TOKEN` 为 `1`。
   - 时段 `period` 按 **`Asia/Shanghai`**（`BILLING_ZONE`）于每次调用发起瞬间判定：命中「法定节假日闲时」或「周内闲时窗口」为 `OFF_PEAK`，否则为 `PEAK`；闲时某项单价缺省时回落对应高峰单价，缓存单价缺省时回落同周期输入单价。
3. **两级倍率相乘（`effectiveMultiplier`）**：
   $$\text{effectiveMultiplier} = \text{costMultiplier} \times \text{routeMultiplier}$$
   - `costMultiplier`：取自 `managed_model.token_rate_multiplier`；无可用同步价（`defaultPrice = true`）时固定为 `1`。
   - `routeMultiplier`：
     - 主对话组内模型（`Role.GROUP`）：取所属分组 `group.multiplier()`；
     - 主对话公共兜底（`Role.PUBLIC_MAIN`）：**沿用原所属分组倍率**（无分组时为 `1`）；
     - 识图（`Role.VISION`）与追问（`Role.FOLLOWUP`）：**固定为 `1`**（不叠加主分组倍率）。
4. **最终扣减积分与保底**：
   $$\text{points} = \max\Big(0.01,\ \text{round}_{\text{HALF\_UP}, 2}\big(\text{cost\_yuan} \times \text{costToPointsCoefficient} \times \text{effectiveMultiplier}\big)\Big)$$
5. **零扣费边界**：
   - 收到首响应前发生供应商/网络/超时失败（`BeforeResponse`）：**零扣费**，主模型写 Redis 冷却并同轮切下一候选；
   - `input_tokens == 0 && output_tokens == 0`：跳过结算，不扣费。

---

## 二、用例总览矩阵与执行顺序（`MP-001` ～ `MP-014`）

| 编号 | 分类 | 用例名称（业务对象 + 场景） | 核心倍率 / 计费维度 | 优先级 | 建议顺序 & 依赖 |
|---|---|---|---|---|---|
| `MP-001` | A. 不同成本倍率 | 【成本倍率=1.0 基准】标准倍率高峰期对话扣减与流水对账 | `cost=1.0 × route=1.0` | P0 | 1（最先跑通基准） |
| `MP-002` | A. 不同成本倍率 | 【成本倍率<1.0 折扣】成本倍率调为 `0.5` 与 `0.4` 的折扣扣减验证 | `cost=0.5/0.4 × route=1.0` | P0 | 2（依赖 `MP-001` 环境） |
| `MP-003` | A. 不同成本倍率 | 【成本倍率>1.0 溢价】成本倍率调为 `2.5` 的放大扣减验证 | `cost=2.5 × route=1.0` | P0 | 3 |
| `MP-004` | A. 不同成本倍率 | 【成本倍率小数精度与边界】4 位小数倍率、最低 `0.01` 积分保底与非法倍率拦截 | `cost=0.3333/1.2575`、非法值 `0`/5位小数 | P1 | 4 |
| `MP-005` | A. 不同成本倍率 | 【成本倍率 × 分组倍率叠加】`0.5 × 2.0 = 1.0` 与 `1.5 × 3.0 = 4.5` 连乘验证 | `cost × route` 两级连乘 | P0 | 5 |
| `MP-006` | A. 不同成本倍率 | 【对话中改成本倍率】流式生成中途修改并同步成本倍率，验证当次快照冻结与下轮生效 | 调用发起瞬间冻结 `CallPrice` | P1 | 6 |
| `MP-007` | B. 峰谷与节假日 | 【周内闲时窗口 × 成本倍率】命中闲时按 `OFF_PEAK` 单价与成本倍率扣减及清空恢复 | `OFF_PEAK` + `cost × route` | P0 | 7 |
| `MP-008` | B. 峰谷与节假日 | 【法定节假日闲时 × 成本倍率】开启「法定节假日闲时」优先按 `OFF_PEAK` 计费 | 节假日开关优先级 + `cost × route` | P1 | 8（受日期或日历数据限制） |
| `MP-009` | C. 路由与多供应商 | 【主对话公共兜底计费】首选模型首响应前失败零扣费，切公共兜底沿用分组倍率叠加兜底成本倍率 | `PUBLIC_MAIN`：`cost_fallback × route_group` | P0 | 9（需临时无效连接或故障注入） |
| `MP-010` | C. 路由与多供应商 | 【分组绑定优先级与专家解绑回落】`专家 > 公司 > 默认分组` 倍率切换及解绑继承验证 | 多层级路由倍率与粘性 `revision` 隔离 | P0 | 10 |
| `MP-011` | C. 路由与多供应商 | 【同模型名不同供应商隔离】同 `modelName` 不同 `provider` 配置独立成本倍率且互不串台 | `(provider, modelName)` 复合键计费 | P1 | 11（含 UI 与接口边界） |
| `MP-012` | D. 辅助与默认价 | 【追问与识图辅助模型独立计费】主分组倍率 `5.0` 下验证辅助模型不乘分组倍率但乘自身成本倍率 | `FOLLOWUP`/`VISION`：`cost_aux × 1.0` | P0 | 12 |
| `MP-013` | D. 辅助与默认价 | 【缺失同步价格回落默认价】`计费方式=默认价` 时按 `0.003 元/千 Token` 计费、仅叠加分组倍率 | `defaultPrice=true`：`cost=1 × route` | P1 | 13 |
| `MP-014` | E. 账务与开关 | 【多步汇总守恒、余额耗尽拦截与旧链路对照】`DEDUCT` 与 `CONSUME` 守恒、余额 `<=0` 阻断及 `enabled=false` 回退 | 幂等对账 / `points_exhausted` / 旧链路对照 | P0 | 14（最后执行，避免耗尽账号影响前置用例） |

---

## 三、详细测试用例正文

> **通用操作约定**：
> 1. 如无特殊说明，测试公司请使用专属测试公司（避免影响他人），测试分组与默认分组请在**恢复步骤**还原原值。
> 2. 为降低多步工具调用带来的 Token 波动，纯对话基准测试建议统一使用固定短提示词：`"请严格用50字以内说明什么是企业微信标签（纯模型输出，不要调用任何工具）。"`
> 3. 禁止在本文档预填执行结果；执行时通过 `suite_helper.py init-run` 创建独立 Run 目录并填写实际数值。

---

### MP-001：【成本倍率=1.0 基准】标准倍率高峰期对话扣减与流水对账

- **优先级**：P0
- **前置条件**：
  1. 目标环境已开启 `kuaibuddy.model-management.enabled = true`，获取 Nacos `cost-to-points-coefficient`（记为 `C`，当前为 `25`）。
  2. 准备 1 个主对话测试模型 `M1`（如 `火山引擎 / deepseek-v4-1-flash-261017`），在「基础后台 → 成本管理」确认当前时段为**高峰**（不在其闲时窗口内，且「法定节假日闲时」关闭），设置高峰单价已知（例如输入 `2`、输出 `8`、缓存 `0.04` 元/百万 Token），**成本「倍率」= `1`**，点击「保存」。
  3. 在「KuaiBuddy → 模型管理 → 模型目录」点击「立即同步」，确认 `M1` 状态为 `已启用`、连接可用、计费方式为 `同步价`。
  4. 创建或编辑测试分组 `G_TEST`：**分组倍率 = `1`**，组内仅保留 `M1`，并将测试公司（或测试专家）绑定到 `G_TEST`。
  5. 记录当前测试账号「积分中心」初始余额 `B0`（确保 `B0 > 10`）。
- **测试数据**：`"请严格用50字以内说明什么是企业微信标签（纯模型输出，不要调用任何工具）。"`

| 步骤 | 类型 | 操作入口与步骤 | 输入数据 | 预期结果 | 依据 |
|---|---|---|---|---|---|
| 1 | 页面操作 | 在「模型管理 → 模型目录」查看 `M1` 的「高峰价格」列；再进入「模型分组 → 编辑 `G_TEST` → 点击预览路由与单价」 | 无 | ①「模型目录」显示高峰价格等于原始单价 × `1`（即 `2 / 8 / 0.04`）；②「预览路由与单价」显示 `M1` 顺序为 `1`，高峰单价仍为 `2 / 8 / 0.04` | `ModelManagementService.java` `catalogModel()` / `rates()` |
| 2 | 页面操作 | 登录 KuaiBuddy 工作台（与目标环境一致），新建对话发送测试提示词，等待完整输出与追问生成结束 | 测试提示词 | 助手正常回复且无报错；消息下方展示消耗积分；前往「积分中心」可见余额减少、消费明细新增本轮消耗记录 | 工作台页面行为 |
| 3 | 后台核对 | 按 `run_id` 查询 `session_model_call_usage` 与 `points_consumption_record`（使用第 4 节 SQL 1、2） | `run_id` | ① 至少存在 1 条主模型 `M1` 用量记录，`pricing_basis` 非空且 JSON 内：`period = "PEAK"`、`role = "GROUP"`、`costMultiplier = 1`、`routeMultiplier = 1`、`defaultPrice = false`；② `model_multiplier = 1.00000000`；③ 按第 1.3 节公式核算 `cost_yuan` 与 `calculated_points`，与库内字段完全一致；④ 主模型 + 追问模型所有 `DEDUCT.balance_change` 之和的绝对值等于 `CONSUME.points_deducted`，且 `B0 - B1 == CONSUME.points_deducted` | `PointsUsageCalculator.java`、`PointsSettlementServiceImpl.java` |

- **证据要求**：记录 `run_id`、`B0`/`B1`、截图（「模型目录」+「预览路由与单价」+「积分中心」明细）及 SQL 查询结果。
- **清理**：无需清理（供 `MP-002`、`MP-003` 复用）。

---

### MP-002：【成本倍率<1.0 折扣】成本倍率调为 `0.5` 与 `0.4` 的折扣扣减验证

- **优先级**：P0
- **前置条件**：承接 `MP-001`（`G_TEST` 分组倍率仍保持 `1.0`，`M1` 高峰单价为 `2 / 8 / 0.04` 元/百万 Token 且当前处于高峰时段）。
- **测试数据**：第 1 轮成本倍率 `0.5`；第 2 轮成本倍率 `0.4`；提示词同 `MP-001`。

| 步骤 | 类型 | 操作入口与步骤 | 输入数据 | 预期结果 | 依据 |
|---|---|---|---|---|---|
| 1 | 页面操作 | 进入「基础后台 → 资源监控 → 成本管理 → 模型成本」，将 `M1` 的「倍率」改为 `0.5`，点击底部「保存」 | `tokenRateMultiplier = 0.5` | 保存成功提示；刷新页面后倍率仍为 `0.5` | `CostManagementPage/index.jsx` |
| 2 | 页面操作 | 进入「KuaiBuddy → 模型管理 → 模型目录」，点击「立即同步」；打开 `G_TEST` 点击「预览路由与单价」 | 无 | ①「最近成功」时间更新为当前时间；②「模型目录」中 `M1` 高峰价格变为原始单价 × `0.5`（如 `2 / 8 / 0.04` → **`1 / 4 / 0.02`**）；③「预览路由与单价」中 `M1` 高峰单价同步显示为 **`1 / 4 / 0.02`** | `ModelCostPublication.java`、`ModelManagementService.rates()` |
| 3 | 页面操作 | 在 KuaiBuddy 工作台新建对话发送测试提示词，记录 `run_id_1` 与扣除前后余额 | 测试提示词 | 正常完成回复，积分中心发生扣减（记录实际扣减值 `P_05`） | 工作台页面行为 |
| 4 | 后台核对 | 查询 `run_id_1` 对应的 `session_model_call_usage` 与 `points_consumption_record` | `run_id_1` | ① 主模型 `pricing_basis` 中 `costMultiplier = 0.5`、`routeMultiplier = 1.0`；② `model_multiplier = 0.50000000`；③ `calculated_points = max(0.01, round_2(cost_yuan × C × 0.5))`（约为未打折基线的 50%，精确到分）；④ `DEDUCT` 流水 `balance_change = -calculated_points` | 源码已实现逻辑；**待确认-1** |
| 5 | 页面+后台 | 重复步骤 1–4，将 `M1` 成本「倍率」改为 `0.4` 并「立即同步」，新开对话生成 `run_id_2` | `tokenRateMultiplier = 0.4` | ①「模型目录」与「预览路由与单价」高峰单价变为原始单价 × `0.4`（如 **`0.8 / 3.2 / 0.016`**）；② `pricing_basis.costMultiplier = 0.4`，`model_multiplier = 0.40000000`，主模型实扣为 `round_2(cost_yuan × C × 0.4)` | 源码已实现逻辑；**待确认-1** |

- **证据要求**：分别保存 `0.5` 与 `0.4` 时的「预览路由与单价」截图、`run_id_1`/`run_id_2` 对账记录与公式手算对比表。
- **清理**：若不继续测 `MP-003`，将 `M1` 成本倍率恢复为原值并点「立即同步」。

---

### MP-003：【成本倍率>1.0 溢价】成本倍率调为 `2.5` 的放大扣减验证

- **优先级**：P0
- **前置条件**：承接 `MP-001`（`G_TEST` 分组倍率 = `1.0`，`M1` 处于高峰时段，账号余额 `> 10`）。
- **测试数据**：成本倍率 `2.5`；提示词同 `MP-001`。

| 步骤 | 类型 | 操作入口与步骤 | 输入数据 | 预期结果 | 依据 |
|---|---|---|---|---|---|
| 1 | 页面操作 | 在「基础后台 → 成本管理 → 模型成本」将 `M1` 的「倍率」改为 `2.5` 并「保存」；再到「模型管理 → 模型目录」点击「立即同步」 | `tokenRateMultiplier = 2.5` | ①「模型目录」中 `M1` 高峰价格显示为原始单价 × `2.5`（如 `2 / 8 / 0.04` → **`5 / 20 / 0.1`**）；② 编辑 `G_TEST` 点击「预览路由与单价」，高峰单价同样为 **`5 / 20 / 0.1`** | `ModelManagementService.rates()` |
| 2 | 页面操作 | 在 KuaiBuddy 工作台新建对话发送测试提示词，记录 `run_id` 与余额差值 | 测试提示词 | 正常完成回复，积分中心扣分较 `1.0` 倍率基准明显放大 | 工作台页面行为 |
| 3 | 后台核对 | 查询 `run_id` 的 `session_model_call_usage` 与 `points_consumption_record` | `run_id` | ① `pricing_basis` 中 `costMultiplier = 2.5`、`routeMultiplier = 1.0`；② `model_multiplier = 2.50000000`；③ `calculated_points = max(0.01, round_2(cost_yuan × C × 2.5))`；④ `DEDUCT` 与 `CONSUME` 扣减金额与 `calculated_points` 一致 | `PointsUsageCalculator.java` |

- **证据要求**：保存 `2.5` 倍率预览截图、`run_id` 及数据库明细。
- **清理**：将 `M1` 成本倍率恢复为 `1`（或测试前原值）并「立即同步」。

---

### MP-004：【成本倍率小数精度与边界】4 位小数倍率、最低 `0.01` 积分保底与非法倍率拦截

- **优先级**：P1
- **前置条件**：同 `MP-001`（`G_TEST` 分组倍率 = `1.0`）。
- **测试数据**：
  - 合法 4 位小数倍率：`0.3333`、`1.2575`
  - 极小单次调用提示词：`"请只回复一个字：好"`（用于观察极小消耗保底或四舍五入）
  - 非法倍率校验值：`0`、`-1`、`0.12345`（5 位小数）

| 步骤 | 类型 | 操作入口与步骤 | 输入数据 | 预期结果 | 依据 |
|---|---|---|---|---|---|
| 1 | 页面+接口校验 | 在「基础后台 → 成本管理」尝试将 `M1` 的「倍率」分别设为 `0`、`-1` 并点击「保存」 | `0`、`-1` | ① 输入框或保存校验拦截：前端过滤非数字字符并提示「`倍率必须是大于0的数字（小数位数不限）`」；② 若绕过前端直接调用 `POST /api/v1/model/publish-cost` 传 `<= 0` 倍率，同步失败且提示「`成本倍率必须大于零`」，原已生效价格快照保持不变 | `CostManagementPage/index.jsx#L615-L617`、`ModelCostPublication.java#L131-L133` |
| 2 | 跨端边界校验 | 在「基础后台 → 成本管理」将 `M1` 倍率设为 5 位小数 `0.12345` 并保存；再到「KuaiBuddy → 模型管理 → 模型目录」点击「立即同步」 | `0.12345` | ① 基础后台前端允许保存 `0.12345`；② KuaiBuddy 点击「立即同步」时后端校验拦截（`MAX_MULTIPLIER_SCALE = 4`），右上角问题图标展示「最近同步失败：`...成本倍率最多允许 4 位有效小数`」，且原有正常成本快照**不会被破坏或覆盖** | `CostManagementPage/index.jsx#L600`、`ModelCostPublication.java#L42,L80-L83,L175-L177`；**待确认-2** |
| 3 | 页面+后台 | 将 `M1` 倍率修改为合法 4 位小数 `0.3333` 保存并「立即同步」，再改测 `1.2575` 保存并「立即同步」，各跑一轮短对话 | `0.3333`、`1.2575` | ① 均能正常同步，`pricing_basis.costMultiplier` 分别准确记录 `0.3333`、`1.2575`；② `model_multiplier` 精确落库 `0.33330000` / `1.25750000`；③ 使用第 4.2 节 Python `Decimal`（`ROUND_HALF_UP`）脚本核算，实扣积分与 `max(0.01, round_2(cost_yuan × C × effectiveMultiplier))` 零误差 | `PointsCalculator.java` |
| 4 | 页面+后台 | 将 `M1` 倍率设为极小合法值 `0.0001` 并「立即同步」，发送极短提示词触发小 Token 调用 | `0.0001` + `"请只回复一个字：好"` | 当 `cost_yuan × C × 0.0001 < 0.005`（四舍五入到两位本应为 `0.00`）且 `input_tokens > 0 || output_tokens > 0` 时，单次调用仍按最低保底 **`0.01` 积分**扣减，不会扣成 `0.00` | `PointsCalculator.java#L18,L65`（`points.max(MIN_POINTS)`） |

- **证据要求**：保存 5 位小数同步失败弹窗/右上角报错截图、`0.3333` 与 `0.0001` 两笔记录的 `session_model_call_usage` 结果。
- **清理**：立即将 `M1` 倍率恢复为 `1` 并「立即同步」，确认右上角同步告警消除。

---

### MP-005：【成本倍率 × 分组倍率叠加】`0.5 × 2.0 = 1.0` 与 `1.5 × 3.0 = 4.5` 连乘验证

- **优先级**：P0
- **前置条件**：同 `MP-001`。
- **测试数据**：
  - 组合 1：成本倍率 = `0.5`，分组倍率 = `2.0`（理论生效倍率 = `1.0`）
  - 组合 2：成本倍率 = `1.5`，分组倍率 = `3.0`（理论生效倍率 = `4.5`）

| 步骤 | 类型 | 操作入口与步骤 | 输入数据 | 预期结果 | 依据 |
|---|---|---|---|---|---|
| 1 | 页面操作 | 在成本管理设 `M1` 倍率 = `0.5` 保存并「立即同步」；在「模型管理 → 模型分组」编辑 `G_TEST` 将「分组倍率」改为 `2`，点击「预览路由与单价」后保存 | `cost=0.5`、`group=2` | ①「模型目录」显示 `M1` 高峰单价为 `原始 × 0.5`；② 分组内「预览路由与单价」显示为 **`原始 × 0.5 × 2 = 原始 × 1.0`**（如 `2 / 8 / 0.04`） | `ModelManagementService.rates()` |
| 2 | 页面+后台 | 在工作台新建对话跑一轮（`run_id_1`），查库验证 | 测试提示词 | ① `pricing_basis` 中 `costMultiplier = 0.5`、`routeMultiplier = 2.0`；② `model_multiplier = 1.00000000`；③ 实扣 `calculated_points = round_2(cost_yuan × C × 1.0)`（**绝非**仅按分组倍率 `2.0` 扣分） | `ManagedModelCatalog.CallPrice.multiplier()` |
| 3 | 页面+后台 | 调整为组合 2：`M1` 成本倍率 = `1.5` 同步，且 `G_TEST` 分组倍率 = `3`，预览并保存；跑一轮对话（`run_id_2`） | `cost=1.5`、`group=3` | ①「预览路由与单价」显示单价为 `原始 × 4.5`（如 `2 / 8 / 0.04` → `9 / 36 / 0.18`）；② 库内 `costMultiplier = 1.5`、`routeMultiplier = 3.0`、`model_multiplier = 4.50000000`；③ `calculated_points = round_2(cost_yuan × C × 4.5)` | 同上 |

- **证据要求**：保存两组「预览路由与单价」截图及 `run_id_1`/`run_id_2` 对账记录。
- **清理**：将 `M1` 成本倍率与 `G_TEST` 分组倍率恢复为 `1.0` 并「立即同步」。

---

### MP-006：【对话中改成本倍率】流式生成中途修改并同步成本倍率，验证当次快照冻结与下轮生效

- **优先级**：P1
- **前置条件**：`M1` 成本倍率 = `1.0`、`G_TEST` 分组倍率 = `1.0`，已同步。
- **测试数据**：
  - 第 1 轮长输出提示词：`"请详细编写一份1500字的电商售前客服接待标准流程，分段说明（纯模型输出，不要调用工具）。"`
  - 第 2 轮短提示词：`"只回复两个字：完成"`

| 步骤 | 类型 | 操作入口与步骤 | 输入数据 | 预期结果 | 依据 |
|---|---|---|---|---|---|
| 1 | 页面操作 | 在工作台发送第 1 轮长输出提示词，观察助手开始流式输出 | 长输出提示词 | 进入流式输出状态（预计持续 5 秒以上） | `ManagedModelCall.java#L42` |
| 2 | 页面操作 | **在第 1 轮仍处于流式生成期间**，在总后台成本管理将 `M1` 成本倍率改为 `3.0` 保存，并在 KuaiBuddy 模型管理立即点击「立即同步」（确认「最近成功」时间早于第 1 轮结束时间） | `tokenRateMultiplier = 3.0` | 同步成功（同步完成时间 `T_sync` 处于第 1 轮开始后、结束前） | 同步接口逻辑 |
| 3 | 页面操作 | 等待第 1 轮完全输出结束；在同一会话接着发送第 2 轮短提示词并等待结束 | 第 2 轮短提示词 | 两轮均正常完成 | 工作台页面行为 |
| 4 | 后台核对 | 分别查询第 1 轮（`run_id_1`）与第 2 轮（`run_id_2`）主模型调用记录及 `managed_model_catalog` 同步时间 | `run_id_1`、`run_id_2` | ① 第 1 轮 `pricing_basis.startedAt < T_sync`，其冻结快照 **`costMultiplier = 1.0`**、`model_multiplier = 1.00000000`（不受中途改价影响）；② 第 2 轮 `pricing_basis.startedAt > T_sync`，生效新快照 **`costMultiplier = 3.0`**、`model_multiplier = 3.00000000` | `ManagedModelCall.java#L42`（`route.price(candidate, Instant.now())`） |

- **证据要求**：记录两轮 `pricing_basis.startedAt`、`pricing_basis.version` 与成本管理同步时间戳对比。
- **清理**：将 `M1` 成本倍率恢复为 `1.0` 并「立即同步」。

---

### MP-007：【周内闲时窗口 × 成本倍率】命中闲时按 `OFF_PEAK` 单价与成本倍率扣减及清空恢复

- **优先级**：P0
- **前置条件**：
  1. `M1` 配置明显区分的峰谷单价（例如高峰 `4 / 8 / 0.08`、闲时 `1 / 2 / 0.02` 元/百万 Token），**成本倍率 = `0.5`**（测试组合效果），`G_TEST` 分组倍率 = `2.0`（或 `1.0`，建议用 `2.0` 同步校验两级叠加）。
  2. 记录当前北京时间星期与分钟（`Asia/Shanghai`）。
- **测试数据**：同 `MP-001` 短提示词；测试窗口为当天全天 `00:00`–`23:59`（或覆盖当前分钟的窄窗口）。

| 步骤 | 类型 | 操作入口与步骤 | 输入数据 | 预期结果 | 依据 |
|---|---|---|---|---|---|
| 1 | 页面操作 | 在「基础后台 → 成本管理」点击 `M1` 的「新增/编辑闲时时段」，为**当前星期**添加涵盖当前时间的时段（如 `00:00` 至 `23:59`），保存后在「模型管理」点击「立即同步」 | 当前星期 `00:00~23:59` | ①「模型目录」中 `M1` 的「闲时价格」展示为 `闲时原价 × 0.5`（`0.5 / 1 / 0.01`）；②「预览路由与单价」中 `G_TEST` 的「闲时单价」展示为 `0.5 × 2.0 = 1 / 2 / 0.02` | `CostManagementPage/index.jsx`、`ModelManagementService.rates()` |
| 2 | 页面+后台 | 在工作台发起 1 轮对话（`run_id_offpeak`），查库验证 | 测试提示词 | ① `pricing_basis.period = "OFF_PEAK"`，`rates` 为闲时单价（`1 / 2 / 0.02`）；② `costMultiplier = 0.5`、`routeMultiplier = 2.0`、`model_multiplier = 1.00000000`；③ 按闲时单价核算的 `calculated_points` 与实扣一致 | `CostSnapshot.period()`、`2026-11-27` 实测已对齐 |
| 3 | 页面+后台 | 回到成本管理**清空** `M1` 当天当前时间段的闲时窗口，保存并「立即同步」；再发起 1 轮对话（`run_id_peak`） | 清空当日窗口 | ① `pricing_basis.period = "PEAK"`，`rates` 立即切回高峰单价（`4 / 8 / 0.08`）；② `costMultiplier = 0.5`、`routeMultiplier = 2.0` 仍照常生效；③ 若将闲时缓存单价留空但保留输入/输出闲时价，可补充验证闲时缓存价回落闲时输入价（`Cost.rates(OFF_PEAK)`） | `Cost.rates()`、`2026-11-27` 实测 |

- **证据要求**：保存闲时与高峰两笔 `run_id` 的 `pricing_basis` JSON 原文与手算对比。
- **清理**：将 `M1` 成本倍率、闲时窗口、峰谷单价及 `G_TEST` 分组倍率还原为测试前配置并「立即同步」。

---

### MP-008：【法定节假日闲时 × 成本倍率】开启「法定节假日闲时」优先按 `OFF_PEAK` 计费

- **优先级**：P1（**仅适用于线上 SaaS**；私有化部署已移除未接通的节假日闲时开关，库内 `is_holiday_off_peak_enabled` 固定为 `false`）
- **前置条件**：
  1. 确认测试当天（`Asia/Shanghai` 日期）在同步的节假日日历 `managed_model_catalog.config.holidays[当年]` 中（或由总后台同步接口注入当天为测试节假日；若非节假日且无权限造节假日数据，本用例标记 **阻塞**）。
  2. `M1` 当天不命中周内闲时窗口（确保平日该时段原本应走高峰），成本倍率 = `0.5`，`G_TEST` 分组倍率 = `1.0`。

| 步骤 | 类型 | 操作入口与步骤 | 输入数据 | 预期结果 | 依据 |
|---|---|---|---|---|---|
| 1 | 页面+后台 | **对照组**：关闭 `M1` 的「法定节假日闲时」开关，保存并「立即同步」，跑 1 轮对话（`run_id_off`） | `holidayOffPeakEnabled = false` | 虽当日在 `holidays` 中，但开关关闭，故 `pricing_basis.period = "PEAK"`，按高峰单价 × `0.5` 扣费 | `CostSnapshot.period()` |
| 2 | 页面+后台 | **实验组**：开启 `M1` 的「法定节假日闲时」开关，保存并「立即同步」（若缺当年日历，预期同步报错「`上游启用了法定节假日闲时，但缺少当年已核实的日历`」），确认同步成功后跑 1 轮对话（`run_id_on`） | `holidayOffPeakEnabled = true` | ① 即使当前不在周内闲时窗口内，因命中 `holidays` 且开关开启，优先判定 **`pricing_basis.period = "OFF_PEAK"`**；② 按闲时单价 × `0.5` 扣费 | `CostSnapshot.period()#L270-L273`、`ModelCostPublication.java#L108-L111` |

- **证据要求**：记录 `managed_model_catalog.config.holidays` 日历片段与两笔 `run_id` 的 `pricing_basis`。
- **清理**：关闭「法定节假日闲时」或恢复原开关状态，恢复测试日历与倍率并「立即同步」。

---

### MP-009：【主对话公共兜底计费】首选模型首响应前失败零扣费，切公共兜底沿用分组倍率叠加兜底成本倍率

- **优先级**：P0
- **前置条件**：
  1. 准备模型 `M_FAIL`（配置无法到达的 `baseUrl` 或错误 `apiKey` 的数据库连接，使其在收到首响应前必报错，状态 `ENABLED`）与公共兜底模型 `M_PUB`（已启用、连接正常、成本倍率设为 `0.4` 或 `2.0`，区别于 `1.0`）。
  2. 测试分组 `G_TEST`：**分组倍率 = `2.0`**，组内仅放 `M_FAIL`（不放可用备用模型）；在「模型管理 → 其他配置」将「主对话兜底」设为 `M_PUB` 并「保存兜底」。
  3. 确认测试账号无旧会话粘性（**新建会话**测试）。

| 步骤 | 类型 | 操作入口与步骤 | 输入数据 | 预期结果 | 依据 |
|---|---|---|---|---|---|
| 1 | 页面操作 | 在工作台新建对话发送测试提示词，等待回复结束，记录 `run_id` | 测试提示词 | 助手正常完成回复（实际由 `M_PUB` 响应），前端无中断报错 | `ManagedModelMiddleware.java` |
| 2 | 后台核对 | 查询 `run_id` 的 `session_model_call_usage` 与 `points_consumption_record`（并可按 `runId` 查 Langfuse 确认 `M_FAIL` 尝试次数） | `run_id` | ① **`M_FAIL` 零扣费**：库中不存在 `M_FAIL` 的计费行或 `DEDUCT` 流水；② **`M_PUB` 扣费**：`model_id = M_PUB`，`pricing_basis` 中 **`role = "PUBLIC_MAIN"`**、`groupId = null`、**`costMultiplier` = `M_PUB` 自身成本倍率**（如 `0.4`）、**`routeMultiplier = 2.0`（沿用所属分组 `G_TEST` 的倍率）**、`model_multiplier = 0.4 × 2.0 = 0.8`；③ 实扣积分按 `M_PUB` 单价 × `25` × `0.8` 计算 | `ManagedModelRoutingService.java#L76-L79`、`2026-11-27` 实测已对齐 |
| 3 | 页面+后台 | 恢复 `M_FAIL` 为正常连接并设 `M_FAIL` 成本倍率 = `1.0`（或在 `G_TEST` 加入正常组内模型 `M1` 排在首位），在同一会话发送第 2 轮对话 | 同会话第 2 轮 | `PUBLIC_MAIN` 兜底成功**不写入会话粘性 `pin`**，第 2 轮恢复优先走组内模型而非锁死在 `M_PUB` | `ManagedModelRoutingService.RouteSnapshot.succeeded()` |
| 4 | 故障注入（按需） | **流式中断分级（`#93033`，见 [K-026](../../docs/已确认经验.md#k-026模型流式中断-4062-分级收口无头定时纯思考期有界缓冲切备及-mock-故障注入验证法)）**：用 Mock SSE + TCP RST 代理分别注入「交互已吐正文后断流」与「无头/定时纯思考期空流断流」 | 模拟 RST | 交互已吐正文断流返 `4062`（不切备、不冷却、写续跑短记忆）；无头/定时纯思考期断流丢弃脏思考并无缝切备（失败调用零扣费） | `ManagedModelCall` / `RunEventPipeline` |

- **证据要求**：保存 Langfuse 切模轨迹（若有权限）、数据库 `session_model_call_usage` 与 `points_consumption_record` 记录。
- **清理**：删除或恢复 `M_FAIL` 连接、恢复「主对话兜底」与 `M_PUB` 倍率、恢复 `G_TEST`。

---

### MP-010：【分组绑定优先级与专家解绑回落】`专家 > 公司 > 默认分组` 倍率切换及解绑继承验证

- **优先级**：P0
- **前置条件**：
  1. 准备 3 个分组，仅在**倍率**或组内主模型上明显区分：
     - `G_DEFAULT`（平台默认分组）：倍率 = `1.0`
     - `G_COMP`（公司分组）：倍率 = `2.0`
     - `G_AGENT`（专家分组）：倍率 = `3.0`
  2. 准备测试模型 `M1`（成本倍率 = `0.5`）并放入以上 3 个分组（或各用不同模型便于观察）。
  3. 选定 1 个测试专家 `A_TEST`（如预生产专用的非公共测试专家，避免改动线上通用助手 `462`）。

| 步骤 | 类型 | 操作入口与步骤 | 输入数据 | 预期结果 | 依据 |
|---|---|---|---|---|---|
| 1 | 页面+后台 | **平台默认分组生效**：在「公司分组」确认测试公司绑定状态为「未绑定」（若已绑先清为空）；在「专家分组」确认 `A_TEST` 为「继承公司分组」。向 `A_TEST` 发起新会话第 1 轮（`run_1`） | 均未绑定 | `pricing_basis.groupId = G_DEFAULT`，`routeMultiplier = 1.0`，`costMultiplier = 0.5`，生效倍率 = **`0.5`** | `ManagedModelCatalog.assignment()` |
| 2 | 页面+后台 | **公司分组覆盖默认**：在「公司分组」为测试公司点击「设置分组」绑定 `G_COMP`（倍率 `2.0`）。在同会话或新会话向 `A_TEST` 发送消息（`run_2`） | 公司绑定 `G_COMP` | `pricing_basis.groupId = G_COMP`，`routeMultiplier = 2.0`，生效倍率 = **`1.0`** | `ManagedModelCatalog.assignment()` |
| 3 | 页面+后台 | **专家分组覆盖公司**：在「专家分组」为 `A_TEST` 点击「设置分组」绑定 `G_AGENT`（倍率 `3.0`）。发送下一轮消息（`run_3`） | 专家绑定 `G_AGENT` | 下轮立即生效：`pricing_basis.groupId = G_AGENT`，`routeMultiplier = 3.0`，生效倍率 = **`1.5`** | `AgentGroupPanel.jsx#L47` |
| 4 | 页面+后台 | **专家解绑回落公司（含粘性隔离）**：在「专家分组」对 `A_TEST` 点设置并选「继承公司分组」（数据库写入 `group_id = NULL` 且更新 `revision`）。在同一会话继续发送消息（`run_4`） | 专家选「继承公司分组」 | ① `pricing_basis.groupId = G_COMP`，`routeMultiplier` 回落为 **`2.0`**（生效倍率 **`1.0`**）；② 若 `G_AGENT` 与 `G_COMP` 首选模型不同，`run_4` 不会误命中解绑前 `G_AGENT` 的旧会话粘性模型（`revision` 已变为 `inherited.revision() + ":agent:" + agent.revision()`） | `ManagedModelCatalog.java#L137-L138`、`2026-11-27` 实测 |

- **证据要求**：记录 `run_1`～`run_4` 各自的 `pricing_basis.groupId`、`routeMultiplier`、`costMultiplier`、`model_multiplier`。
- **清理**：解绑 `A_TEST`、恢复测试公司原分组绑定、恢复默认分组与测试模型倍率、删除临时测试分组。

---

### MP-011：【同模型名不同供应商隔离】同 `modelName` 不同 `provider` 配置独立成本倍率且互不串台

- **优先级**：P1
- **前置条件**：
  1. 确认存在两个供应商不同但 `modelName` 相同的模型条目（例如 `供应商A / demo-model` 与 `供应商B / demo-model`），成本倍率分别设为 `0.4` 与 `0.5`。
  2. **前置依赖提示**：核查 `CostManagementPage/index.jsx#L574-L580` 当前前端校验按 `modelName` 唯一拦截（提示「`模型名称重复：...`」）。若总后台成本页面当前不支持录入同名不同供应商，则步骤 1 需通过**接口测试（带平台 HMAC 签名调用 `POST /api/v1/model/publish-cost`）**构造，或在文档记录「页面受限，走接口验证」。
- **测试数据**：`M_A = (供应商A, demo-model, costMultiplier=0.4)`，`M_B = (供应商B, demo-model, costMultiplier=0.5)`，均配置可用数据库连接并放入分组 `G_A`、`G_B`（分组倍率 `1.0`）。

| 步骤 | 类型 | 操作入口与步骤 | 输入数据 | 预期结果 | 依据 |
|---|---|---|---|---|---|
| 1 | 接口/页面 | 提交包含 `M_A`（倍率 `0.4`）与 `M_B`（倍率 `0.5`）的同步数据；再到「模型管理 → 模型目录」刷新查看 | 同名不同 `provider` | ① 同步成功（不因 `modelName` 相同被 KuaiBuddy 后端拦截；仅当 `(provider, modelName)` 完全相同时才拒绝并报「`成本列表含重复的供应商和模型名称组合`」）；②「模型目录」分两行展示 `M_A` 与 `M_B`，单价分别按 `0.4` 与 `0.5` 展示，互不覆盖 | `ModelCostPublication.java#L96-L98`、`ManagedModelCatalog.ModelRef` |
| 2 | 页面+后台 | 分别通过绑定 `G_A` 与 `G_B` 各发起 1 轮对话（`run_A`、`run_B`） | 测试提示词 | ① `run_A` 的 `pricing_basis.provider = "供应商A"`、`costMultiplier = 0.4`、`model_multiplier = 0.40000000`；② `run_B` 的 `pricing_basis.provider = "供应商B"`、`costMultiplier = 0.5`、`model_multiplier = 0.50000000`；③ `managed_model` 表两行独立存储 | `ManagedModelCatalog.java#L52-L55` |

- **证据要求**：保存「模型目录」双行截图、接口请求/响应（脱敏密钥）及 `run_A`/`run_B` 的 `pricing_basis` 对比。
- **清理**：删除测试模型与分组并恢复真实成本同步。

---

### MP-012：【追问与识图辅助模型独立计费】主分组倍率 `5.0` 下验证辅助模型不乘分组倍率但乘自身成本倍率

- **优先级**：P0
- **前置条件**：
  1. 测试分组 `G_TEST` **分组倍率设为 `5.0`**，绑定测试账号所在公司。
  2. 在「KuaiBuddy → 模型管理 → 其他配置」设置：
     - 「追问候选」= 模型 `M_FOLLOWUP`（与主对话区分开，例如 `MiniMax-M3`；先测 `costMultiplier = 1.0`，再调为 `costMultiplier = 0.5` 或 `2.0`）；
     - 「识图候选」= 模型 `M_VISION`（已开启连接 `vision = true`，先测 `costMultiplier = 1.0`，再调为 `costMultiplier = 2.0`）；
     - 点击「保存候选」。
  3. **`dev1.15` 原生多模态分流前提（见 [K-016](../../docs/已确认经验.md#k-016dev115-主对话原生多模态识图机制analyze_image-收敛定位及-langfuse-无图块排查口径)）**：`dev1.15` 起，若主对话模型本身支持原生视觉（`vision = true`），当轮上传图片会直接进入主对话多模态上下文，**不会**调用独立识图工具 `VisionTool`（无 `role = "VISION"` 记录）。因此如需单独验收 `VISION` 辅助模型计费，须将测试分组主模型临时切换为**纯文本模型（`vision = false`）**迫使系统走独立 `VisionTool` 兜底；若当前环境全为主对话原生视觉模型，则本用例重点验证 `FOLLOWUP` 独立计费并将 `VISION` 子项标为「不适用／按原生视觉主模型计费」。
  4. 准备 1 张简单清晰含文字的小图片（如工作区本地构造测试图）。
- **测试数据**：
  - 识图+对话+追问提示词：上传该图片并发送 `"请识别图片中的文字，并用30字以内总结。"`

| 步骤 | 类型 | 操作入口与步骤 | 输入数据 | 预期结果 | 依据 |
|---|---|---|---|---|---|
| 1 | 页面+后台 | 保持 `M_FOLLOWUP` 与 `M_VISION` 成本倍率 = `1.0`，在工作台上传测试图并发送提示词（`run_1`） | 上传图片 + 识图提示词 | ① 主模型（`GROUP`）：`routeMultiplier = 5.0`；② 识图调用（`VisionTool`）：`pricing_basis.role = "VISION"`、**`routeMultiplier = 1`**、`costMultiplier = 1.0`、`model_multiplier = 1.00000000`；③ 追问调用（`FollowupSuggestions`）：`pricing_basis.role = "FOLLOWUP"`、**`routeMultiplier = 1`**、`costMultiplier = 1.0`、`model_multiplier = 1.00000000` | `ManagedModelRoutingService.java#L90-L98`、`VisionTool.java#L202` |
| 2 | 页面+后台 | 将 `M_FOLLOWUP` 成本倍率改为 `0.5`、将 `M_VISION` 成本倍率改为 `2.0`，保存并「立即同步」；再次上传测试图发起新一轮对话（`run_2`） | `M_FOLLOWUP=0.5`、`M_VISION=2.0` | ① `M_VISION`：`routeMultiplier = 1`、**`costMultiplier = 2.0`**、`model_multiplier = 2.00000000`，按识图单价 × `25` × `2.0` 扣费（**不乘主分组 `5.0`**）；② `M_FOLLOWUP`：`routeMultiplier = 1`、**`costMultiplier = 0.5`**、`model_multiplier = 0.50000000`，按追问单价 × `25` × `0.5` 扣费（**不乘主分组 `5.0`**） | `ManagedModelCatalog.callPrice()`、`PointsUsageCalculator.java`；**待确认-3** |

- **证据要求**：保存 `run_1`、`run_2` 各自 3 条 `session_model_call_usage` 记录（`GROUP`、`VISION`、`FOLLOWUP`）及对应 `DEDUCT` / `CONSUME` 流水。
- **清理**：恢复 `M_FOLLOWUP`、`M_VISION` 成本倍率为原值、「其他配置」候选池与 `G_TEST` 分组倍率为原值，并清理测试上传图片。

---

### MP-013：【缺失同步价格回落默认价】`计费方式=默认价` 时按 `0.003 元/千 Token` 计费、仅叠加分组倍率

- **优先级**：P1
- **前置条件**：
  1. 构造 1 个「无可用同步价」但已启用且有可用数据库连接的测试模型 `M_NOPRICE`（例如刚通过受管接口添加但尚未包含在成本源同步列表内，使库内 `token_input_cost = NULL`、`token_output_cost = NULL`；页面「模型目录」显示 `成本源状态 = 未同步`、`计费方式 = 默认价`）。
  2. 将 `M_NOPRICE` 放入分组 `G_TEST`（先测分组倍率 `1.0`，再测分组倍率 `2.0`）。

| 步骤 | 类型 | 操作入口与步骤 | 输入数据 | 预期结果 | 依据 |
|---|---|---|---|---|---|
| 1 | 页面核对 | 在「模型目录」和「`G_TEST` → 预览路由与单价」查看 `M_NOPRICE` 价格展示 | `G_TEST` 倍率 `1.0` | ①「模型目录」标记 `默认价`，高峰与闲时单价均展示为 `3 / 3 / 3`（元/百万 Token，即 `0.003` 元/千 Token）；② `G_TEST` 倍率改为 `2.0` 后，「预览路由与单价」显示为 `6 / 6 / 6` | `ManagedModelCatalog.DEFAULT_RATES`、`ModelManagementService.rates()#L730-L732` |
| 2 | 页面+后台 | 在 `G_TEST` 倍率 = `2.0` 下发送一轮纯模型对话（`run_id`），查库验证 | 测试提示词 | ① `pricing_basis` 中：**`defaultPrice = true`**、`unit = "PER_THOUSAND_TOKENS"`、`period = "PEAK"`、`rates = {"input": 0.003, "output": 0.003, "cachedInput": 0.003}`、**`costMultiplier = 1`**、**`routeMultiplier = 2.0`**、`model_multiplier = 2.00000000`；② 实扣积分 = `max(0.01, round_2(((uncached + cached + output) × 0.003 / 1000) × C × 2.0))` | `ManagedModelCatalog.callPrice()#L109-L112` |

- **证据要求**：保存「模型目录」`默认价` 标签截图及 `run_id` 的 `pricing_basis` 与手算对照表。
- **清理**：从分组移除并删除 `M_NOPRICE`（或恢复测试环境）。

---

### MP-014：【多步汇总守恒、余额耗尽拦截与旧链路对照】`DEDUCT` 与 `CONSUME` 守恒、余额 `<=0` 阻断及 `enabled=false` 回退

- **优先级**：P0
- **前置条件**：
  1. 子场景①使用正常余额测试账号，在 `costMultiplier = 0.5`、`routeMultiplier = 2.0`（或任意非 `1` 组合）下跑多步工具调用对话。
  2. 子场景②准备 1 个可消耗至 `<= 0` 的**独立低余额测试账号**（切勿操作公共主测试账号以免阻塞他人）。
  3. 子场景③（开关对照）如无环境改 Nacos `kuaibuddy.model-management.enabled = false` 权限，可用共享库内**生产环境记录**做只读对照或标记该子步「阻塞（缺配置变更授权）」。
- **测试数据**：
  - 子场景①多步工具提示词：`"请先列出当前工作区有哪些文件，然后读取其中任意一个文件名回复我（不要修改任何文件）。"`
  - 子场景②低余额提示词：`"请简要介绍企业微信群发任务的使用方法，约300字。"`

| 步骤 | 类型 | 操作入口与步骤 | 输入数据 | 预期结果 | 依据 |
|---|---|---|---|---|---|
| 1 | 页面+后台 | **多步汇总守恒**：使用主账号发送多步工具提示词，生成 `run_multi`（包含 ≥ 2 次模型推理步 + 追问调用） | 多步工具提示词 | ① `session_model_call_usage` 内产生多条记录，各自记录对应 `pricing_basis` 与 `calculated_points`；② `points_consumption_record` 为每一次调用写入 1 条 `DEDUCT`（`balance_change = -calculated_points`、`points_deducted = 0.00`）；③ 终态仅写入 1 条 `CONSUME`（`query_id = ledger_id = run_multi`），满足 `CONSUME.cost_yuan == SUM(DEDUCT对应usage.cost_yuan)`、`CONSUME.points_deducted == SUM(-DEDUCT.balance_change)`、**`CONSUME.balance_change == 0.00`**；④ 账户前后余额差严格等于 `CONSUME.points_deducted` | `PointsSettlementServiceImpl.reconcile()`、`writeRunLedger()` |
| 2 | 页面+后台 | **余额耗尽拦截（单笔负余额后阻断下一轮）**：使用低余额账号（如余额 `0.20` 积分，单步预计耗分 `> 0.20`）发送长对话 | 低余额提示词 | ① 第 1 次模型调用允许全额扣成负余额（单笔全额落账，`DEDUCT` 正常扣减后 `balance_after <= 0`），随即 `PointsMiddleware.handleExhausted` 发出 `points_exhausted` 事件并中断 Run（跳过后续追问）；② 再次发送新消息时，`PointsMiddleware` 前置校验 `balance <= 0` **直接拦截并发送 `points_exhausted`（`pointsConsumed: 0`）**，不发起上游模型请求，不新增任何 `session_model_call_usage` 或 `DEDUCT` 扣费行 | `PointsMiddleware.java#L46-L57,L71-L73`、`PointsSettlementServiceImpl.java` |
| 3 | 后台核对 | **旧链路开关对照（`model-management.enabled = false`）**：对比关闭受管开关环境（如当前生产 Nacos `enabled: false`）的一笔对话记录 | `run_legacy` | ① `session_model_call_usage.pricing_basis` 为 **`NULL`**；② 不读取 `managed_model` / `managed_model_group`，仅按 Nacos `common.yaml` 的 `kuaibuddy.points.models.<modelId>.multiplier` 计算（追问走 `onToolUsageEnd`，`input_tokens = 0`） | `PointsUsageCalculator.calculate(usage)` |

- **证据要求**：保存多步调用流水守恒表格、低余额拦截截图/SSE/流水零扣费证明、`pricing_basis = NULL` 对照记录。
- **清理**：为低余额测试账号补回初始测试积分，恢复测试倍率与分组配置。

---

### MP-015：【模型连接单次最大输出配置与私有化计费边界】`maxCompletionTokens` 校验透传与 `bloc` 本地改价

- **优先级**：P1
- **覆盖目标**：验证 v1.16 二次发布新增的模型连接级 `maxCompletionTokens` 跨字段校验与透传生效，以及私有化部署下本地改价与正整数积分约束。
- **验收断言**：
  1. **`maxCompletionTokens` 跨字段校验**：在管理后台模型连接弹窗中填写 `maxCompletionTokens > contextWindowSize` 或非法负数/`> 10,000,000` 时被前端与后端（`ConnectionOptions.applyUpdate`）拦截；合法正整数成功保存至 `managed_model.conn_options`（键名 `max-completion-tokens`），留空保留原值、传 `0` 清空。
  2. **透传生效与录音分析隔离**：主对话请求透传 `maxCompletionTokens`（可用可控值或抓包核实）；独立通话录音分析（`AnalysisBudget`）显式置空连接级 `maxCompletionTokens`，仅受自身 `outputTokens` 控制。
  3. **私有化部署计费差异（`bloc`）**：集团管理后台 `/bloc/models` 通过本地 `save-price` 维护单价（不暴露云端 `/publish-cost`），无节假日闲时开关；默认元转积分系数为 `100`（区别于线上 SaaS Nacos 的 `25`）；基础积分与集团赠分严格校验为正整数（禁止非零小数）。

---

## 四、通用只读对账 SQL 与一键精度核算脚本

### 4.1 通用只读对账 SQL（`buddy_agent` 库，严禁查询 `conn_api_key` 等凭据）

```sql
-- 1. 查询单次 Run 每步模型调用明细及冻结计费快照（pricing_basis）
SELECT id, call_id, session_id, run_id, comp_id, user_id, model_id,
       input_tokens, input_cached_tokens, output_tokens, total_tokens,
       cost_yuan, model_multiplier, calculated_points, pricing_basis, created_at
FROM session_model_call_usage
WHERE run_id = '<run_id>'
ORDER BY created_at ASC, id ASC;

-- 2. 查询单次 Run 账务扣减与汇总流水（区分 DEDUCT 与 CONSUME）
SELECT id, ledger_id, query_id, record_type, model_id,
       input_tokens_uncached, input_tokens_cached, output_tokens,
       cost_yuan, points_deducted, balance_change, balance_after, status, created_at
FROM points_consumption_record
WHERE query_id = '<run_id>'
ORDER BY created_at ASC, id ASC;

-- 3. 查看受管模型价格、成本倍率与峰谷配置（脱敏，严禁 SELECT conn_api_key）
SELECT provider, model_name, status, is_source_present, price_unit,
       token_input_cost, token_output_cost, token_input_cache_cost, token_rate_multiplier,
       off_peak_token_input_cost, off_peak_token_output_cost, off_peak_token_input_cache_cost,
       off_peak_time_config, is_holiday_off_peak_enabled
FROM managed_model
ORDER BY provider, model_name;

-- 4. 查看分组倍率、组内顺序、绑定关系与会话命中专家环境
SELECT g.group_id, g.group_name, g.multiplier, i.sort_order, i.provider, i.model_name
FROM managed_model_group g
LEFT JOIN managed_model_group_item i ON g.group_id = i.group_id
ORDER BY g.group_name, i.sort_order;

SELECT assignment_type, target_id, group_id, revision, update_time
FROM managed_model_assignment
ORDER BY assignment_type, target_id;

SELECT s.session_id, s.comp_id, s.user_id, s.agent_id, s.model_id, a.name AS agent_name, a.env AS agent_env
FROM sessions s
LEFT JOIN agents a ON s.agent_id = a.id
WHERE s.session_id = '<session_id>';
```

### 4.2 一键精度核算脚本（标准库 `Decimal` `ROUND_HALF_UP`，无第三方依赖）

将 SQL 1 查出的字段代入下方脚本（或扩展为数组循环），即可逐位核对 `cost_yuan`、`effectiveMultiplier` 与 `calculated_points` 是否与系统完全一致：

```bash
/usr/bin/python3 - <<'PY'
from decimal import Decimal, ROUND_HALF_UP

# === 按 SQL 1 与目标环境 Nacos 填入待核对调用参数 ===
input_tokens = 50893
input_cached_tokens = 2048
output_tokens = 91

unit_divisor = Decimal("1000000")   # PER_MILLION_TOKENS=1000000; PER_THOUSAND_TOKENS=1000; PER_TOKEN=1
rate_input = Decimal("2.0")         # pricing_basis.rates.input
rate_cached = Decimal("0.04")       # pricing_basis.rates.cachedInput
rate_output = Decimal("8.0")        # pricing_basis.rates.output

cost_multiplier = Decimal("0.5")    # pricing_basis.costMultiplier（成本倍率）
route_multiplier = Decimal("2.0")   # pricing_basis.routeMultiplier（分组/路由倍率）
coefficient = Decimal("25")         # Nacos common.yaml: kuaibuddy.points.cost-to-points-coefficient

# === 与 Java ManagedModelCatalog.CallPrice + PointsCalculator 一致的精确计算 ===
cached = min(input_tokens, max(0, input_cached_tokens))
uncached = input_tokens - cached

cost_raw = (
    Decimal(uncached) * rate_input
    + Decimal(cached) * rate_cached
    + Decimal(output_tokens) * rate_output
) / unit_divisor
cost_yuan_scale6 = cost_raw.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)

effective_multiplier = (cost_multiplier * route_multiplier).quantize(Decimal("0.00000001"))
points_raw = cost_raw * coefficient * effective_multiplier
points_final = max(Decimal("0.01"), points_raw.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

print(f"uncached={uncached}, cached={cached}, output={output_tokens}")
print(f"cost_raw          = {cost_raw}")
print(f"cost_yuan(scale6) = {cost_yuan_scale6}")
print(f"effective_mult    = {effective_multiplier}")
print(f"points_raw        = {points_raw}")
print(f"calculated_points = {points_final}")
PY
```

---

## 五、执行记录规范与待产品确认清单

### 5.1 Run 初始化与四态记录约定

正式执行本用例集前，使用 [suite_helper.py](../../.agents/skills/kb-suite-runner/scripts/suite_helper.py) 在 `.runtime/requests/` 下初始化独立 Run 目录（L2 标准专项验证，不得直接把执行结果写回本用例文件）：

```bash
/usr/bin/python3 .agents/skills/kb-suite-runner/scripts/suite_helper.py init-run \
  --summary 模型管理积分消耗验证 --run-summary 预生产不同成本倍率回归 --env preprod
```

- 在该 Run 的 `plan.md`、`execution.md`、`result.md` 中完整记录目标环境、执行时间（带时区）、Git Commit、工作树状态、实际账号/分组配置修改与还原轨迹、每条用例的 **通过 / 失败 / 阻塞 / 未执行** 结论，以及脱敏后的数据库/截屏证据。
- 未获环境配置修改权限或非节假日窗口无法构造条件时，对应条目明确标为 **阻塞** 或 **未执行**，严禁计为通过。

### 5.2 待产品 / 研发确认清单（汇总）

| 编号 | 待确认问题 | 当前源码实现现状 | 关联用例 |
|---|---|---|---|
| **待确认-1** | 成本管理中的模型「倍率（`tokenRateMultiplier`）」在 `< 1`（如 `0.4`、`0.5`）或 `> 1` 时，是否应当直接乘入用户实际扣减积分？ | **会乘入**：`effectiveMultiplier = costMultiplier × routeMultiplier`，页面「模型目录」和「预览路由与单价」均已包含成本倍率 | `MP-002`、`MP-003`、`MP-005` |
| **待确认-2** | 「基础后台 → 成本管理」前端允许倍率填 5 位以上小数且按模型名唯一拦截，与 KuaiBuddy 同步接口（倍率最多 4 位小数、按供应商+模型名复合去重）存在口径差异，是否按预期保留还是对齐？ | 跨端校验边界不一致，5 位小数会在同步时被 KuaiBuddy 拦截报错 | `MP-004`、`MP-011` |
| **待确认-3** | 识图（`VISION`，仅非原生视觉主模型走 `VisionTool` 兜底时触发，见 [K-016](../../docs/已确认经验.md#k-016dev115-主对话原生多模态识图机制analyze_image-收敛定位及-langfuse-无图块排查口径)）与追问（`FOLLOWUP`）不叠加主对话分组倍率（`routeMultiplier = 1`），但仍叠加各自模型的成本倍率（`costMultiplier`），是否符合最终定价规则？ | 源码与页面提示词一致（仅主对话模型和公共主对话兜底乘分组倍率，辅助模型固定 `routeMultiplier = 1`） | `MP-012` |
