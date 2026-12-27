---
name: kb-bug-analyse
description: 根据 KuaiBuddy 的 runId、traceId、会话或禅道 Bug，定位失败原因、工具调用、模型异常和时间线。单纯查库或统计用 kb-db-query。
---

# KuaiBuddy 运行排障

先明确现象、标识、业务环境、账号权限和数据范围。沿用已加载的[工作区规则](../../../AGENTS.md)，只打开下列命中步骤的资料。先判断现有证据能回答什么，避免无关查询。

## 定位目标

- 只有禅道 Bug 编号时，用[项目禅道技能](../zentao-qa/SKILL.md)只读获取问题和关联标识。此技能不发对话、不执行产品测试、不评论或回填禅道，不调用个人评论脚本。
- 标识映射查[知识条目](../../../docs/knowledge.md#按场景查阅) K-005。生产与预生产共用业务库和 `prd` 观测组，按 K-010 交叉核对环境、运行、会话与时间。测试观测组为 `test`，`dev` 映射另核。映射不明再查[观测服务与环境](../../../docs/project.md#观测服务与环境)。配置组不能证明业务归属，禁止擅自跨环境扫描。
- 仅在授权范围内读取数据。DBX 业务时间按北京时间核对，Langfuse 和 ELK 的 UTC 时间按接口转换。终端、报告和回复统一展示北京时间（`+08:00`），原始 JSON 保留接口时区。

## 按证据选择下一步

1. **锁定轮次。** 已获授权且 DBX 可用时，优先用 [kb-db-query](../kb-db-query/SKILL.md)，读取 [SQL 速查表](../kb-db-query/references/common-queries.md)的执行约束和第 6 节对应查询。按 `query_id = runId` 查终态、起止时间与 `agents.env`，按会话核实出错轮次。定时任务再核对 `scheduled_task_execution.error_msg`。纯计费或路由问题可用模型用量、积分流水与 Nacos 配置完成核对。
2. **核实模型与工具。** 静默工具（K-003）、工具报错后自愈、模型幻觉、缓存骤降、重启中断或零 Token 空响应，即使数据库显示成功也须核对 [Langfuse](references/langfuse.md)。先取 `--include-usage --format summary`，需要核对输入或参数时再按授权取明细。按 runId 补全可能超出原时间窗，调用前核实整条链路的读取权限。历史异常不等待根节点结束。
3. **定位失败阶段或底层异常。** 需要服务日志时读 [ELK 查询](references/elk.md)。先按 runId 和窄时间窗定位，保留 WARN，再按主机、线程和故障时间关联。
4. **解释实现或版本差异。** 需要核对代码、配置或线上 Skill 时读[源码与配置](references/source.md)。先确认运行版本，业务源码统一用 PWTest MCP，仅用户明确提供本地路径时可回退到本地只读核查。缺少权限、版本或观测时标明证据缺口，不推定根因。

## 记录与交付

三个观测脚本从仓库根目录用 `python3` 运行，按需加载本项目 `.env.observability`，进程环境变量优先，字段见根目录[配置总模板](../../../.env.example)。禁止输出凭据或借用其他项目登录态。

快查留在 `.runtime/scratch/`，深度排障把原始证据放入当前 Run 的 `logs/` 或 `artifacts/`。记录实际标识、查询范围、时间线和证据路径，交付脱敏结论，区分已证实事实、推断与缺口。按[知识积累流程](../../../docs/knowledge-workflow.md)核对候选，不自动写入共享资产。
