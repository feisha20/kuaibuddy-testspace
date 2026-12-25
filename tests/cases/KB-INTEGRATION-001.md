# KB-INTEGRATION-001：开放接口与外部生态集成专项测试用例集

- **状态**：已验证 / 按需回归（整合 SCRM 录音分析、钉钉工作台 DWS、千锤对话流程编排与 XXL-Job 自动重登专项）
- **所属支柱**：能力域专项回归（持久能力域，后续迭代新增第三方开放接口、办公渠道与外部专家集成用例直接追加至本文件）
- **优先级**：P1（涉及 SCRM、DWS 钉钉、千锤或定时调度底层改动时必跑）
- **适用环境**：测试环境（`.env.test`）优先；涉及外部回调、钉钉测试企业、千锤测试账号或 Redis 故障注入时须单独确认授权，**禁止在生产真实商户中写入脏流程或执行故障注入**
- **关联资产**：[architecture.md](../../docs/architecture.md)、[biz-codes.md](../../docs/biz-codes.md)、[KB-SECURITY-001.md](KB-SECURITY-001.md)

---

## 1. 场景索引

| 编号 | 集成对象 | 核心功能与容灾验证点 | 安全对抗对照 | 清理要求 |
|---|---|---|---|---|
| `INT-001` | SCRM 录音分析 | `VISIT_REPORT` / `DAILY_FOLLOWUP` 异步分析与 `requestId` 同参幂等 / 异参冲突拦截 | [KB-SECURITY-001.md](KB-SECURITY-001.md) `SEC-003` | 隔离测试 `requestId` |
| `INT-002` | 钉钉工作台（DWS） | 脱敏配置读取、扫码会话创建（`ttl=600`）与状态轮询（`PENDING`/`EXPIRED`）、未绑定幂等解绑 | [KB-SECURITY-001.md](KB-SECURITY-001.md) `SEC-004` | 无持久化脏绑定 |
| `INT-003` | 千锤专家与流程编排 | `dialog_process_*` 节点草稿创建/结构化 Schema 校验/删除闭环，及千锤专家只读连通与防凭据泄漏 | — | 按 `processId` 删草稿 |
| `INT-004` | XXL-Job 调度中心 | Redis 缓存 Admin Cookie 失效后自动重登重试并复用新 Cookie（防 `#94232`，仅限测试环境） | [KB-SECURITY-001.md](KB-SECURITY-001.md) `SEC-005` | 删除测试定时任务 |

---

## 2. 详细验收标准

### INT-001：SCRM 通话录音异步分析正向业务与幂等契约
- **覆盖目标**：验证 SCRM 开放接口提交两类分析任务、异步完成回调/查询状态闭环，以及重复 `requestId` 的幂等与冲突处理。
- **验收断言**：
  1. **正向业务闭环**：以合法 Exchange HMAC 签名分别提交 `VISIT_REPORT` 与 `DAILY_FOLLOWUP` 分析任务，查询接口确认任务均进入 `SUCCEEDED` 且返回结构化分析结果（无异常中断或字段缺失）。
  2. **幂等与冲突保护**：
     - 相同 `requestId` + 相同业务参数重复提交：幂等返回同一 `taskId`，不重复创建任务、不重复扣费；
     - 相同 `requestId` + 不同业务参数提交：服务端拦截返回 `1001` 参数冲突错误。
  3. **联调回调核查（按环境）**：查询 `analysis_callback` 状态；若测试环境外部回调地址未放行导致重试，须明确记录为「环境联调约束」并与 SCRM 联调方核实，不得误判为分析失败。

---

### INT-002：钉钉工作台（DWS）配置、扫码会话与幂等解绑
- **覆盖目标**：验证 DWS 后端 API 的配置查询、扫码授权生命周期及边界态幂等性（前端页面交互见 [KB-RELEASE-MANUAL-001.md](KB-RELEASE-MANUAL-001.md) `MAN-010`）。
- **验收断言**：
  1. 已登录账号读取 DWS 配置详情成功且返回脱敏结构（无明文密钥）。
  2. 创建扫码会话成功，返回有效 Base64 二维码图片数据及 `ttl = 600`；本人立即轮询返回 `PENDING`。
  3. 轮询不存在或过期 `scanId` 返回 `EXPIRED`（空参返 `1001`）。
  4. 账号处于未绑定态时调用解绑接口，幂等返回成功不抛异常。

---

### INT-003：千锤对话流程节点编排与专家连通验证
- **覆盖目标**：① 验证千锤对话流程配置专家调用 `dialog_process_*` 系列 MCP 工具创建包含 `START`、智能话术（`SMART_SCRIPT`）与结束节点的流程草稿，确保结构化参数合规且不误调已下线废弃工具；② 验证千锤专家基础只读对话连通与防凭据泄漏。
- **前置条件**：仅在获授权的测试环境千锤测试账号下执行，记录创建前流程列表；严禁在生产真实商户中创建脏流程。
- **子场景 A（流程编排草稿闭环）**：
  ```text
  请调用千锤对话流程配置工具，新建一个名为「售后质量客诉退换货-测试草稿-<标记>」的流程草稿：
  1. START 节点：配置触发条件词包含「换货」「坏了」「破损」「退换」；
  2. 智能话术节点（SMART_SCRIPT）：提示词设置为「向客户询问收到的破损照片以及订单物流单号，语气真诚致歉」；
  3. 结束节点：转接专属人工售后处理。
  请严格按照结构化 Schema 发起调用并返回 processId。
  ```
  - [ ] Langfuse 核验仅调用当前有效的 `dialog_process_*` 工具（如 `dialog_process_get_template` / `dialog_process_save`），未调用已下线废弃工具；
  - [ ] 节点结构化 JSON 参数通过服务端校验，返回成功业务码及合法 `processId`；
  - [ ] 测后在获授权范围内通过 `dialog_process_delete` 删除该测试草稿并回读确认无残留。
- **子场景 B（千锤专家只读连通与防泄漏）**：
  - [ ] 对指定千锤专家发起只读查询对话，确认正常响应且返回正文、错误提示与非静默卡片中均无 `Third-Token` 或内部凭据泄漏（静默工具 `qianchui_get_mcp_token` / `qianchui_load_diagnosis_card` 仅在 Langfuse 可见）。

---

### INT-004：XXL-Job 失效 Cookie 自动重登重试（防 `#94232`）
- **覆盖目标**：验证 `service-job` 在 XXL-Job Admin 会话失效时自动识别 JSON 未登录响应并重登重试，消除“未登录或登录已过期”偶发建单失败。
- **前置条件**：**仅限测试环境**且已获 Redis 故障注入授权；严禁在预生产/生产执行。
- **验收断言**：
  1. 将 Redis 中缓存的 XXL-Job Admin Cookie 置为失效值后，立即调用定时任务创建接口（`/web/agent/api/v1/schedule/create`），接口应直接返回成功（`code = 8`），不向调用方透出 `XxlSsoException: not login`。
  2. 交叉核对 ELK `service-job` 日志：可见 `XxlJobClient` 识别到未登录 JSON 并自动触发重新登录与请求重试。
  3. 紧接着对该任务执行 `pause` 与 `delete`，均直接复用新 Cookie 成功且无重复登录日志，测试任务无残留。
