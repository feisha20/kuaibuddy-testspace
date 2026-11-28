# TASK-005：KuaiBuddy 核心能力跨环境回归

> 本任务为长期可复用回归任务定义（替代已归档的 [TASK-001](TASK-001-基础对话回归.md)）。每次执行时创建独立 Run，不在此文件保存单次执行进度或结果；创建任务定义本身不代表已获得目标环境执行授权。

## 目标
以可验证的跨环境回归集为准绳，周期性或发版前验证 KuaiBuddy 的核心对话与缓存、上下文压缩保真、跨会话长期记忆与异常兜底、多模态产物交付与识图、个人 MCP 连接器、定时任务与触发隔离、沙箱工程与联网工具、运行态控制与积分四方对账、个人 Skill 与 AI 生图闭环能力是否稳定可用。

## 范围
- 包含：[KB-SUITE-001.md](../tests/cases/KB-SUITE-001.md) 定义的全部或指定子集 `CASE-01`～`CASE-10`（覆盖 6 大能力域、22 项标准化能力标签）。
- 排除：未获授权的生产环境写入与压测、与核心回归集无关的纯界面视觉走查（发版手工 UI 见 [KB-RELEASE-MANUAL-001.md](../tests/cases/KB-RELEASE-MANUAL-001.md)）、以及已在 `dev1.13` 取消的子代理能力。

## 参考资料
- [项目说明](../docs/project.md)
- [系统架构说明](../docs/architecture.md)
- [业务错误码全量映射](../docs/biz-codes.md)
- [模型分组路由与积分计费说明](../docs/模型分组路由与积分计费说明.md)
- [已确认经验](../docs/knowledge.md)

## 关联资产
- 执行与报告 Skill：[kb-suite-runner](../.agents/skills/kb-suite-runner/SKILL.md)
- 对话 CLI Skill：[kb-test-execution](../.agents/skills/kb-test-execution/SKILL.md)
- 观测排障 Skill：[kb-bug-analyse](../.agents/skills/kb-bug-analyse/SKILL.md)
- 测试用例（单真源）：[KB-SUITE-001.md](../tests/cases/KB-SUITE-001.md)
- 测试脚本：[run_suite.py](../.agents/skills/kb-suite-runner/scripts/run_suite.py)、[suite_helper.py](../.agents/skills/kb-suite-runner/scripts/suite_helper.py)、[render_suite_report.py](../.agents/skills/kb-suite-runner/scripts/render_suite_report.py)、[kb_e2e.js](../.agents/skills/kb-test-execution/scripts/kb_e2e.js)
- 报告数据结构样例：[kb-suite-001-report-sample.json](../tests/data/kb-suite-001-report-sample.json)

## 前置条件
- 已明确本次执行的目标环境（`test` / `preprod` / `prod`）、本次覆盖的 `CASE-xx` 子集及执行授权范围（生产环境须获明确授权）。
- 本机对应 `.env.test` / `.env.preprod` / `.env.prod` 与 `.env.observability` 已就绪，且账号状态正常、积分余额满足所选 Case 门槛（如 `CASE-08` 需 `> 10` 积分，`CASE-10` 需 `> 150` 积分）。
- 平台当前未处于运维升级窗口（`GET /service/agent/api/v1/agent/maintenance` 返回 `enabled == false`）；需要采集 `envConfig` 时 `dbx` MCP 连接可达。

## 推荐步骤
1. 使用 `suite_helper.py init-run --task-id TASK-005 --summary 核心能力跨环境回归 --run-summary <本次范围> --env <test|preprod|prod> --init-report-json` 创建独立 Run（或直接运行 `run_suite.py --env <env> --all --task-id TASK-005` 自动初始化目录），并在 `plan.md` 补齐范围与依据。
2. 按 [kb-suite-runner](../.agents/skills/kb-suite-runner/SKILL.md) 执行环境预检（`kb_e2e.js login --force --json` 刷新隔离令牌、维护窗口与余额核对、通过 Nacos 导出 `service-agent.yaml` 并经 `--nacos-yaml` 传入 `run_suite.py`）。
3. 严格按 [KB-SUITE-001.md](../tests/cases/KB-SUITE-001.md) 的固定提示词与接口契约逐项执行（`run_suite.py --parallel` 支持非排他组并发与 `CASE-08` 自动后置串行隔离），通过 Langfuse / 业务接口完成多口径取证，写入型用例在 `try ... finally` 中完成自清理并核对存量无损。
4. 实时更新 `execution.md`、整理 `result.md`（互斥统计通过／失败／阻塞／未执行，区分事实、推断与缺口，记录知识沉淀候选路径或注明无）并填充 `artifacts/report-data.json`。
5. 通过 `suite_helper.py check-and-render --data <RUN_DIR>/artifacts/report-data.json --out <RUN_DIR>/artifacts/report.html`（或合并多次局部 Run）通过三道门禁校验并输出可离线分享的 HTML 报告。

## 验收标准
- 计划内所有用例均有明确互斥状态（通过／失败／阻塞／未执行）及多口径证据，未执行不计为通过。
- `artifacts/report-data.json` 与 `artifacts/report.html` 通过 `suite_helper.py check-and-render` 门禁校验，无内部路径泄漏或凭据明文。
- 所有写副作用用例均已完成数据自清理与基线无损核对；发现新阻塞缺陷或可复用经验已按流程留痕或形成候选。

## 风险与注意事项
- 执行测试对话及生图会消耗积分并可能创建临时资产，严禁在未授权环境（尤其生产）执行破坏性操作或跳过 `finally` 清理。
- `CASE-08` 对账期间保持单一会话且拍完基线后不要重复执行 `login`，避免干扰前后余额差值。
- 严禁将任何 `.env*` 凭据、令牌原文或未经脱敏的生产数据写入 `result.md`、报告 JSON/HTML 或 Git。
