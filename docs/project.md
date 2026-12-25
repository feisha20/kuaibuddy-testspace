# KuaiBuddy 项目说明

## 测试环境与权限

| 业务环境 | 对话配置 | 业务库 DBX 连接 | 授权范围 |
|---|---|---|---|
| 测试（TKF） | `.env.test` | `kuaibuddy-tkf` | 按任务核定读写和测试数据范围 |
| 预生产 | `.env.preprod` | `kuaibuddy-生产` | 按任务核定读写、配额及清理范围 |
| 生产 | `.env.prod` | `kuaibuddy-生产` | 仅限用户本次明确授权的操作 |
| 开发（DKF） | 未登记 | `kuaibuddy-dkf` | 仅登记了查库映射，权限另核 |

环境配置与连接映射由用户确认，当前入口、角色、部署版本和权限执行前核实。已登记的[预生产入口](https://test-kuaibuddy.dingningtalk.com/)域名含 `test`，不要据域名判断环境。生产和预生产共用 MySQL 库 `buddy_agent`，单环境查询需核实记录归属。

## 观测服务与环境

| 业务环境 | Langfuse / ELK 配置组 |
|---|---|
| 测试 | `test` |
| 生产、预生产 | `prd`（共用） |

依据为用户 2026-11-05 提供的部署说明和配置备注。服务连通性与权限需现场核实。结合业务环境、runId、sessionId、时间及可用环境标识核对归属，勿凭配置组认定生产，详见[已确认经验](knowledge.md)中的 K-005、K-010。时间统一按北京时间（`+08:00`）解释，查询时按接口约定转换。

## 项目资料入口

| 要核实的内容 | 来源和适用范围 |
|---|---|
| 模块与服务依赖 | [系统架构](architecture.md)已更新至 `2026-12-24` v1.16 `beta` 八仓快照（含 `service-video`、语音 WS、DWS 钉钉、SCRM 录音分析、增量快照与原生多模态识图）。正式产品范围待确认 |
| API、SSE 与错误码 | [网关与观测](architecture.md#7-可观测性与业务错误码)、[业务错误码表](biz-codes.md)。`beta@ff4e1b89` 源码 `BizCode.java`、`AguiCustomEvent.java`，成功码 `8`，错误码表核对日期 `2026-12-25` |
| 模型分组、路由、兜底与积分 | [路由与计费说明](模型分组路由与积分计费说明.md)，依据 `dev1.13` 源码与测试实测整理，已于 `2026-12-25` 同步 v1.16 `ManagedModelStore` 去 `env` 列变更 |
| 被测系统版本 | 当前按[排障技能](../.agents/skills/kb-bug-analyse/SKILL.md)通过 PWTest MCP（项目 `KuaiBuddy`）核对目标仓库和部署版本。仓库默认分支不能证明运行版本 |
| 缺陷与测试协作 | 禅道，[本机配置](../README.md#禅道配置)。已确认常用归属：产品 `98`、项目 `819`（冲刺执行 ID 按迭代核查）；测试负责人和团队排班按具体任务确认 |

版本代码快照保留供追溯：
- **v1.16 生产发布基线（`2026-12-24` `beta` 八仓快照）**：`base@ff4e1b89`、`gateway@6f44c272`、`service-agent@09709311`（AgentScope `2026.12.17-1-kst`）、`web-agent@20ae034e`、`service-job@cdb06cde`、`service-video@8ccd815d`、`ui-kuai-buddy@af59d06c`、`ui-admin@4c2a5ea0`。
- **历史基线（`2026-11-18` `beta` 七仓快照）**：`base@6deda08`、`gateway@9972f46`、`service-agent@3b72b2b`、`service-job@134b895`、`web-agent@1dbbe01`、`ui-kuai-buddy@e9427a1`、`ui-admin@4c2a5ea`。

## 正式业务规则

尚未录入权威需求、验收标准或正式业务规则。源码观察、测试经验和[工作区设计方案](../Agent测试工作区规划设计方案.md)中的支付、退款示例均不能替代验收依据。补充时注明规则编号、内容、来源链接与版本、适用范围、确认人和核对日期。

## 数据与证据管理

[测试数据](../tests/data/)仅保存人工构造的非敏感样例。原始记录按[工作区规范](../AGENTS.md#任务与执行)留在本机 `.runtime/`。宣传视频、3D 渲染工程与含大量 `node_modules` 的非测试多媒体项目应独立存放，避免混入 `.runtime/` 造成体积与文件数膨胀；超 30 天的巨型中间日志 JSON 可由工程师人工冷归档（仅保留 `result.md` 与 `report.html`），工具不自动删除历史记录。受控归档位置与团队访问权限待团队确认。外部回写需明确目标系统和授权。
