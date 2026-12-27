---
name: kb-prod-review
description: 生产环境指定日期周期新建对话质量巡检与 Badcase 分析。当用户要求拉取或分析生产某天/某周期新建会话质量、整理有证据的线上 Badcase 清单时使用（依赖生产只读授权与本机全局 kuaibuddy-staff）。
---

# KuaiBuddy 生产周期对话质量分析

通过本机全局 `kuaibuddy-staff` 只读获取指定北京时间（`+08:00`）日期范围内生产新建会话及消息，整理有证据的 Badcase 与待核实问题。

## 前置条件与边界

- **授权与工具**：须获得用户本次明确的生产只读查询授权；本机已配置有效生产 Staff Key 且全局 `kuaibuddy-staff` 技能可用。
- **环境隔离**：生产与预生产共用业务库，若涉及千锤等内部专家会话统计，须按 [K-010](../../../docs/knowledge.md#k-010生产与预生产共用-langfuse--mysql-时的四维归属核验方法与跨环境扫描假象) 与 [K-013](../../../docs/knowledge.md#k-013kuaibuddy-staff-会话级-token-口径sessionsmodel_id-初始归因边界与千锤双环境-agentid-隔离) 限定生产归属（如生产千锤 `agentId = 247`）。
- **判定边界**：正式业务规则缺失时只核查可观察异常（报错、工具失败、空回复、明显上下文断裂等），不臆断业务准确性；创建日期筛选不覆盖此前创建但当天续聊的会话；不据只读消息断言后台根因或生产可复现。

## 执行与交付步骤

1. 按 [工作区规范](../../../AGENTS.md#任务与执行) 建立独立 Run（单次巡检用 `suite_helper.py init-run --env prod --summary ...` 归入 `.runtime/requests/`），记录日期范围、时区（`+08:00`）、Git 提交号与工作树状态。
2. 按创建日期完整分页拉取会话列表，再逐会话完整分页拉取消息明细，**先脱敏落盘到当前 Run 的 `logs/` 或 `artifacts/`，再做分析**。
3. 逐会话核对用户目标、assistant 回复与工具证据，记录 `sessionId`、消息标识与 `runId`。
4. 在 `result.md` 中区分已证实事实、待验证推断与缺失证据，按「通过 / 失败 / 阻塞 / 未执行」汇总；如需输出离线 HTML Badcase 报告，遵循 [HTML 报告规范](../../../docs/html-report-standard.md) 使用 [通用报告渲染器](../../../templates/report-base/README.md)（`reportType: "质量分析"`）。
5. 不自动创建禅道缺陷，不启动浏览器，不提交或推送 Git。
