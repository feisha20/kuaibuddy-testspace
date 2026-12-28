---
name: kb-suite-runner
description: 在 KuaiBuddy 测试、预生产、生产或私有化部署环境执行 KB-SUITE-001 回归测试集（单用例、局部组合或全量回归），联动 Langfuse/API/Nacos 采集多口径证据，并将结果校验渲染或合并为可离线分享的标准化 HTML 回归报告时使用。
---

# KuaiBuddy KB-SUITE-001 回归执行与报告生成

## 先区分预览、报告和实测

- **仅预览**时，只看 [KB-SUITE-001](../../../tests/cases/KB-SUITE-001.md) 的指定用例和下方离线命令。跳过登录、配置采集和 Run 初始化。说明所选用例、阻塞项、执行顺序与潜在副作用，业务状态为未执行。
- **仅校验或合并已有报告**时，直接看步骤 5 的校验命令和步骤 6 的交付要求，不重跑用例。
- **执行回归**时，从步骤 1 核实环境、范围和授权，再按需查对应的执行和取证说明。

```bash
# 只预览预生产单例，多个编号用逗号分隔
python3 -B .agents/skills/kb-suite-runner/scripts/run_suite.py --env preprod --cases CASE-03 --dry-run

# 仅当请求全量预览时使用
python3 -B .agents/skills/kb-suite-runner/scripts/run_suite.py --env preprod --all --parallel --dry-run
```

> **单真源约定**：[KB-SUITE-001.md](../../../tests/cases/KB-SUITE-001.md)（3.1、3.2 与第 4 节）是能力域、能力标签与用例清单的**唯一事实源**；[render_suite_report.py](scripts/render_suite_report.py) 校验和渲染时会自动解析该 Markdown 并注入 HTML 模板。目录变更会自动反映到报告。新增自动化用例还要在 `run_suite.py` 的 `CASE_RUNNERS` 中登记实现并核对并发安全。预览会列出目录未实现项 `unimplementedCases` 和已登记但未列入目录的 `unlistedRunners`。若选中尚未实现的项，执行器在登录前中止，改用 `--cases` 明确选择已实现子集。

## 复用工作区资产（优先复用，不重复实现）

| 资产 | 用途 | 路径 |
|---|---|---|
| 测试集定义 | 用例目录、固定提示词、接口契约与双/四方验收标准（单真源） | [KB-SUITE-001.md](../../../tests/cases/KB-SUITE-001.md) |
| 参数化执行引擎 | 跨环境统一调度 `CASE-01`～`CASE-10`、并行隔离 `CASE-08` 与配置注入 | [run_suite.py](scripts/run_suite.py) |
| 固定报告模板 | 含能力图谱、环境配置 6 格、AI 总结与用例抽屉的数据驱动单文件 HTML | [kb-suite-001-report.html](assets/kb-suite-001-report.html) |
| 报告校验与渲染器 | Markdown 真源解析、JSON Schema 校验、多 Run 合并与双槽安全注入 | [render_suite_report.py](scripts/render_suite_report.py) |
| 报告数据样例 | `kb-suite-001-report.v1` 四态结构参考（非实测结果） | [kb-suite-001-report-sample.json](../../../tests/data/kb-suite-001-report-sample.json) |
| 多环境对话 CLI 与模板 | `kb_e2e.js` 登录/对话/回读与 `plan/execution/result` 模板 | [kb-test-execution](../kb-test-execution/SKILL.md) |
| 观测脚本 | `langfuse_fetch.py`、`local_config.py`（v2 observations 直连拉取） | [kb-bug-analyse](../kb-bug-analyse/SKILL.md) |
| 已确认经验与错误码 | 按所选用例检索知识条目，按需查业务码和环境映射 | [已确认经验.md](../../../docs/已确认经验.md) / [业务错误码表.md](../../../docs/业务错误码表.md) / [项目说明.md](../../../docs/项目说明.md) |

## 多环境配置与授权映射

执行前必须明确目标环境。目标环境、授权范围或账号角色不明确时，先确认再连接，禁止凭猜测连线或跨环境混用凭据。

| 目标环境 | 对话 CLI (`KB_ENV_FILE`) | Langfuse (`langfuseEnv`) | Nacos 连接 (DBX) | 业务库 (DBX) | 授权要求 |
|---|---|---|---|---|---|
| `test`（测试） | `.env.test` | `test` | `nacos-kuaibuddy-tkf` | `kuaibuddy-tkf` | 按任务确认测试数据与读写范围 |
| `preprod`（预生产） | `.env.preprod` | `prd`（与生产共用，须按 `runId`/`threadId` 过滤） | `nacos-kuaibuddy-预生产` | `kuaibuddy-生产`（共用库，须核实归属） | 按任务确认读写、配额及清理范围 |
| `prod`（生产） | `.env.prod` | `prd` | `nacos-kuaibuddy-生产` | `kuaibuddy-生产` | **必须获用户明确授权后方可连线与执行** |
| `bloc`（私有化部署） | `.env.bloc` | `bloc`（服务端默认关闭 Langfuse，依赖 Langfuse 轨迹断言的用例会受限） | 暂未在 DBX 登记（缺省标 `未采集`） | `kuaibuddy-168168` | 按任务确认测试数据与读写清理范围 |

## 端到端执行流程

### 步骤 1：范围确认与环境预检

1. 明确目标环境（`test` / `preprod` / `prod` / `bloc`）、本次执行的 Case 子集（支持单用例、局部组合或全量回归），以及是否复用长期 `TASK_ID`（默认单次请求不分配 `TASK_ID`）。执行前先读取 [KB-SUITE-001.md](../../../tests/cases/KB-SUITE-001.md) 中对应 `CASE-xx` 小节，确认最新提示词、前置门槛与验收口径。
2. 执行器默认在初始化后统一登录。仅手工执行时自行刷新对应环境的隔离令牌缓存（禁止打印令牌原文）：
   ```bash
   KB_ENV_FILE=<ENV_FILE> node .agents/skills/kb-test-execution/scripts/kb_e2e.js login --force --json
   ```
   登录默认按环境与身份隔离保存在 `.runtime/cache/kuaibuddy/token-<env>-<hash>.json`（可通过返回的 `tokenPath` 或 `kb_e2e.js token-path` 获取，也可直接用 `kb_e2e.js api` 调用站内接口）。预检后，普通接口和对话均使用 `--cache-only`，流式与上传请求核对同一份已验证缓存。`--skip-login` 只跳过刷新，仍核验站点、公司、账号和有效期。回归期间不得覆盖默认缓存路径或自动重登。
3. **前置门禁与配置采集**：
   - 检查运维窗口 `GET /service/agent/api/v1/agent/maintenance`（须 `enabled == false`）与积分余额 `POST /web/agent/api/v1/points/account`（`CASE-08` 需 `> 10` 积分，`CASE-10` 需 `> 150` 积分）。
   - **环境配置采集（DBX MCP）**：通过 `dbx` 服务调用 `dbx_nacos_get_config`（在 DeepSeek Harness 中经 `call_mcp_tool` 传 `ServerName="dbx"`, `ToolName="dbx_nacos_get_config"`）只读读取 `data_id="service-agent.yaml"`、`group="DEFAULT_GROUP"`（`connection_name`：`test` 用 `nacos-kuaibuddy-tkf`，`preprod` 用 `nacos-kuaibuddy-预生产`，`prod` 仅在获授权后用 `nacos-kuaibuddy-生产`），提取 `envConfig` 六项展示字段与 `CASE-02` 压缩阈值。
   - **DBX 断连处理**：若预检阶段 `dbx` 返回 `disconnected` / 不可达，先明确提示用户检查当前会话的 DBX MCP 连接状态，必要时等待用户重连后再继续；如确认继续无 DBX 执行，则未知项统一标 `"未采集"`（可按 `events.json`/Langfuse 补充实测模型或触发点，禁止编造），待后续 DBX 恢复后通过 `check-and-render` 回补重渲染。
   - 前置条件或网络依赖不满足的用例直接标记为 `blocked`，不强行猜跑，继续可执行用例。

### 步骤 2：初始化独立 Run 目录

统一使用本技能脚本初始化（严禁覆盖历史目录）。**周期回归或发版全量/局部回归推荐传 `--task-id KB-SUITE-001`（续接历史目录可传 `TASK-005`）**：

```bash
# 周期／发版回归（归档至 .runtime/tasks/KB-SUITE-001-核心能力跨环境回归/）
python3 .agents/skills/kb-suite-runner/scripts/suite_helper.py init-run \
  --task-id KB-SUITE-001 \
  --summary "核心能力跨环境回归" \
  --run-summary "<本次环境与范围，如：预生产全量回归>" \
  --env <test|preprod|prod|bloc> \
  --init-report-json

# 临时单次专项回归（不带 --task-id，归档至 .runtime/requests/）
python3 .agents/skills/kb-suite-runner/scripts/suite_helper.py init-run \
  --summary "<对象模块+验证目标，如：预生产核心能力局部回归>" \
  --run-summary "<本次具体范围>" \
  --env <test|preprod|prod|bloc> \
  --init-report-json
```

脚本会自动创建 `.runtime/tasks/...` 或 `.runtime/requests/...` 目录、`logs/ screenshots/ artifacts/`、预填 `plan.md / execution.md / result.md` 中的时间、当前 `gitCommit` 与 `worktreeDirty`，并在 `artifacts/report-data.json` 生成初始骨架。随后补全 `plan.md` 中的范围、依据与清理边界。

如已初始化，执行时传 `--run-dir "<RUN_DIR>"` 和相同的 `--env`、`--task-id`（单次请求省略任务编号）。执行器校验 `.run-init.json`、未改动的执行记录和结果、空证据目录及原始报告骨架，启动时排他创建 `.suite-started`。已启动、预检阻塞、历史手工创建或已有证据的目录都不能再次启动。重试须新建 Run，保留旧报告。省略 `--run-dir` 时由执行器自动初始化，无需提前创建。

### 步骤 3：使用统一执行器（`run_suite.py`）或按用例规范多口径取证

推荐优先通过参数化执行器 [run_suite.py](scripts/run_suite.py) 调度单用例、局部组合或全量 10 项回归（内置三道门禁渲染与 `try ... finally` 自清理）：

```bash
# 自动创建独立 Run。并行模式下 CASE-03/05/06/09 逐项串行，CASE-08 独占收尾。prod 须另获授权并加 --confirm-prod
python3 .agents/skills/kb-suite-runner/scripts/run_suite.py \
  --env preprod --all --parallel --task-id KB-SUITE-001 \
  --nacos-yaml .runtime/scratch/service-agent-preprod.yaml
```

执行前须取得维护接口的成功响应及布尔值 `enabled=false`。预检失败时记录阻塞，不调度业务用例。`run_suite.py` 返回 `0` 表示所选用例通过、清理已核实或无需清理且报告校验成功；`1` 表示报告门禁失败；`2` 表示参数、目录、预检或渲染异常；`3` 表示报告校验成功但有失败、阻塞、漏测或清理未核实。`--dry-run` 仅表示预览结果。任何退出码都不代替正式发版审批。

若手工/定制执行单项用例，仍须严格遵守 [KB-SUITE-001.md](../../../tests/cases/KB-SUITE-001.md) 中的**固定输入提示词**与 [用例执行速查与避坑指南](references/case-execution-guide.md)：

- **禁止修改固定契约**：各用例的 Exact Prompt、边界规格（如特定样本格式或最小生图规格）及参数格式以 [KB-SUITE-001.md](../../../tests/cases/KB-SUITE-001.md) 为准，不得随意改写。
- **静默工具必须查 Langfuse**：`load_skill_through_path` 等静默工具不透出 SSE（参见 `K-003` / `K-008`），须通过 `langfuse_fetch.py` 复用逻辑（`ProxyHandler({})` 直连、`fields=core,basic,usage,model,time`）在根 Span 带 `endTime` 收口后统计全部 `GENERATION` 与 `TOOL`。
- **强自清理边界**：涉及写副作用的用例（如长期记忆、个人 MCP、定时任务、沙箱临时文件、运行态取消、个人 Skill、AI 生图等）必须在 `try ... finally` 中清理临时测试资产，并复核测试前既有基线数据完全无损。定时任务须核对完整分页基线、当轮成功创建回执中的唯一 ID 和新任务回读。创建异常、已有 ID 或归属不明时禁止修改、暂停或删除，记录可能残留。
- **实时落盘动作**：每次真实执行、时间窗（统一使用北京时间 `+08:00`）与脱敏证据路径实时记录到 `<RUN_DIR>/execution.md`，不预填成功。

### 步骤 4：整理 `result.md` 与 `artifacts/report-data.json`

1. 在 `<RUN_DIR>/result.md` 中严格按「通过 / 失败 / 阻塞 / 未执行」四种互斥状态统计结果（未执行不得记为通过），分清**已证实事实**、**待验证推断**与**证据缺口**，并按 [知识积累流程](../../../docs/知识积累流程.md) 链接候选文件或注明「无」。
2. 按 [报告数据结构与外发规范](references/report-schema-and-style.md) 更新 `<RUN_DIR>/artifacts/report-data.json`：
   - 仅写入本次**实际处理过（含阻塞/失败）的用例**，模板自动补齐未执行项并计为 `not_run`；`isPlaceholderDemo` 必须为 `false`。
   - `envConfig` 固定填写 6 项配置格，不使用 `extraItems` 撑高左卡。
   - `aiSummary` 面向外部分享，只写精炼结论、核心指标/问题与资源汇总，**严禁**出现本地工作区文件名、文档名、脚本名、知识编号（`K-008` 等）、`.runtime/` 路径或任何账号令牌。

### 步骤 5：三道门禁校验与 HTML 报告渲染／合并

**禁止手改模板 HTML 注入数据**，一律通过 `suite_helper.py check-and-render` 执行 Schema、外发脱敏、凭据与状态一致性检查并生成离线 HTML：

```bash
# 仅门禁检查（不写 HTML）
python3 .agents/skills/kb-suite-runner/scripts/suite_helper.py check-and-render \
  --data "<RUN_DIR>/artifacts/report-data.json" --check-only

# 校验并生成单次独立 HTML 报告（可按需同时导出 A4 正式报告 PDF 与钉钉 2x 长图 PNG）
python3 .agents/skills/kb-suite-runner/scripts/suite_helper.py check-and-render \
  --data "<RUN_DIR>/artifacts/report-data.json" \
  --out "<RUN_DIR>/artifacts/report.html" \
  --a4-pdf "<RUN_DIR>/artifacts/report-a4.pdf" \
  --dingtalk-png "<RUN_DIR>/artifacts/report-dingtalk.png"

# run_suite.py 也支持 --export-a4 / --export-dingtalk / --export-deliverables 快捷开关

# 同环境、同测试集版本、同数据类型才能合并。每例记录来源 Run，后传入的同 ID 结果覆盖前者
python3 .agents/skills/kb-suite-runner/scripts/suite_helper.py check-and-render \
  --data "<RUN_A>/artifacts/report-data.json" \
  --data "<RUN_B>/artifacts/report-data.json" \
  --out "<RUN_DIR>/artifacts/merged-report.html"

# 同一版本的实测数据按环境分栏，各自统计
python3 .agents/skills/kb-suite-runner/scripts/suite_helper.py check-and-render --compare-envs \
  --data "<TEST_RUN>/artifacts/report-data.json" \
  --data "<PREPROD_RUN>/artifacts/report-data.json" \
  --out "<RUN_DIR>/artifacts/comparison.html"
```

### 步骤 6：交付结果与安全红线

- 向用户汇报：`TASK_ID`、`RUN_ID`、目标环境、通过/失败/阻塞/未执行计数、数据清理实况、知识候选状态，以及 `result.md`、`report-data.json`、`report.html`（及按需生成的 `report-a4.pdf`、`report-dingtalk.png`）的可点击链接（落盘 Markdown 内一律用工作区相对路径；向用户回复时按宿主环境适配：支持 `file://` 的客户端用 `file://` 绝对路径并附 HTML Artifact 预览，DSH 等宿主用工作区相对路径）；回复中涉及执行时间或日志时间点统一使用北京时间（`+08:00`）。
- 安全红线：不在对话、脚本、日志或报告中输出凭据/Token/未经脱敏的生产客户信息；不擅自启动浏览器进行 UI 操作；不自动提交或推送 Git。
