---
name: kb-bug-analyse
description: 在 KuaiBuddy 测试工作区根据 runId、会话或禅道 Bug，以 DBX、Langfuse、ELK 与 pwtest MCP 源码证据极速定位工具调用及运行异常。
---

# KuaiBuddy 运行与问题极速分析

用于核查授权环境中某次运行的工具调用、模型、异常及时间线，也可分析禅道 Bug。先读取工作区 [AGENTS.md](../../../AGENTS.md)、[README.md](../../../README.md) 和 [docs/project.md](../../../docs/project.md)，按本次任务确认环境、账号权限、数据范围和外部操作授权。本技能是从本机技能脱敏适配的项目副本，不包含凭据及浏览器登录态。

## 配置与边界

- Python 使用 `python3` 和标准库。三个脚本只在 CLI 解析参数后加载工作区根目录 `.env.observability`（由 `.gitignore` 忽略），已有进程环境变量优先，变量名见 [config.example.env](config.example.env)。导入模块、查看 `--help` 和离线测试均不加载该文件。代码调用方按授权显式加载配置后，仍可用 `LANGFUSE_CONFIG[env]` 或 `ES_CONFIG[env]` 取对应组的配置。不得打印配置、密钥或 Authorization，也不从其他项目复制凭据或登录态。
- 用户于 2026-11-05 说明：KuaiBuddy 生产与预生产共用 Langfuse trace 和 ELK 观测信息。该说明不代表两种业务环境相同，也不自动授权访问生产数据；运行归属需结合业务环境、runId、sessionId、时间及可用环境标识核实。
- 观测配置映射：生产环境和预生产环境均使用 `--env prd`（读取 `KB_LANGFUSE_PRD_*`、`KB_ELK_PRD_*`）；独立测试环境使用 `--env test`（读取对应 `*_TEST_*`）。`prd` 配置组不得用于越权查询生产业务数据，也不能擅自跨环境扫描；`dev` 映射需另行核实。
- 产物输出到当前 Run 的 `artifacts/` 或 `logs/`，探索草稿放 `.runtime/scratch/`；日志、会话、提示词可能含敏感数据，访问和归档遵循工作区规则。不要输出到 Downloads 或提交 Git。
- **时间统一用北京时间（强制）**：DBX `buddy_agent` 为 `+08:00`，而 Langfuse（`startTime` / `endTime`）与 ELK（`@timestamp`）原始输出为 UTC（`Z`）。调用脚本传 `--time-from` / `--time-to` 前须注意将北京时间减 8 小时转为 `Z`（或按接口要求传 `+08:00`）；**整理结论及向用户回复排查日志、报错时间点与时间线时，必须统一换算为北京时间（`+08:00`）展示**，禁止只直接给出未换算的 UTC 时间。
- 禅道 Bug 通过项目内 `zentao-qa` 技能只读查询。禅道评论不属于此副本的能力；发送消息或回填须有明确授权和受支持的工具，不得自行调用个人技能的评论脚本。
- 源码只读查询统一通过 `pwtest` MCP 完成，不依赖本机 clone 代码仓，也不在仓库记录个人本地路径或凭据；其中 `sync_project_code_repo` 仅触发服务端只读 `git fetch`（内置 60 秒冷却防抖，不修改远端代码）。

## 四步极速排障漏斗（先窄后宽，先轻后重）

排查优先级：**DBX 1 秒定界 → Langfuse 先 `summary` 后按需 `io` → ELK 两步精准定位 → `pwtest` MCP 跨分支源码与 Nacos 核查**。

### Step 1：DBX 1 秒定界与分流（可用 `dbx` MCP 时优先首跳）

先用 [kb-db-query](../kb-db-query/SKILL.md) 与 [常用只读排查 SQL 速查表](../kb-db-query/references/common-queries.md) 第 6 节做一跳只读查询，1~2 秒拿到 4 项关键边界：
1. **终态与精确时间窗**：查 `points_consumption_round`（`query_id = runId`），拿 `execution_status` 与精确到秒的 `run_started_at ~ run_updated_at`，后续 Langfuse/ELK 直接缩窄到该时间窗。
2. **共享库环境归属**：查 `agents.env`（配合 `K-010`），确认是生产还是预生产；若 `sessions.source = 1`（定时任务），直接查 `scheduled_task_execution.error_msg`。
3. **同会话全轮次防查错**：按 `session_id` 汇总 `session_short_term_memory`，确认出错的是用户给的 `runId` 还是同会话其他轮次。
4. **纯计费/路由配置类问题直接闭环**：对账 `session_model_call_usage`、`points_consumption_record` 与 `dbx_nacos_get_config`，无需拉 Langfuse。

> **必须继续查 Langfuse 的三大 DB 盲区**（即使 `execution_status = SUCCEEDED` 也不能跳过）：
> 1. 核查静默工具（[K-003](../../../docs/knowledge.md#k-003静默工具调用不落库且不透出-sse排查需查-langfuseelk)）：`load_skill_through_path`、`qianchui_get_mcp_token`、`qianchui_load_diagnosis_card`、`ping` 不落 `session_short_term_memory`。
> 2. 工具中途报错后自愈、模型思考幻觉或 Prompt Cache 命中率断崖下跌（需看每步 Token 与相邻轮次 `io` 前缀差异）。
> 3. 发版重启中断或 0 Token 空响应等残缺记录。

### Step 2：Langfuse 先 `summary` 后按需 `io`

- **已知环境跳过 `runid_probe.py`**：已通过用户描述或 Step 1 确认环境后，直接运行 `langfuse_fetch.py --format summary`，一次翻页拿到每步模型、缓存命中率、工具序列（含静默工具）和错误摘要（仅几 KB）。`runid_probe.py` 仅在未知环境落点时使用。
- **区分历史排查与实时等待**：**排查历史异常或中断 Run 禁止传 `--wait-root-end`**（无根 `endTime` 会白等轮询超时）；仅刚跑完自动化测试、后端还在异步收口时才加 `--wait-root-end 15`。
- **按需拉 `io`**：只有 `summary` 锁定了异常步或需比对输入/工具参数时，才在确认权限与脱敏边界后追加 `--include-io --format all` 落盘。

### Step 3：ELK 两步精准定位（告别多轮盲搜）

利用后端日志机制，最多 2 次查询即可定位异常现场：

1. **第 1 步（单轮骨架，勿加 `--level ERROR`）**：用 Step 1/2 拿到的窄时间窗搜 `--keywords <runId> --tag run`。
   - `RunDiagnostics`（`observe 阶段失败`）打在 **`WARN`** 级别；只查 `ERROR` 会漏掉所有阶段失败！
   - 从终端摘要直接获取：卡住或失败的 `stage`（`MODEL_HTTP` / `TOOLS` / `VIDEO_*` / `RUN_ABORT`）、耗时 `elapsedMs`、宿主机 **`host`** 及执行线程 **`boundedElastic-xxxx`**。
2. **第 2 步（同主机窄窗抓框架/中间件底层异常）**：将时间窗缩到故障点 **±5~10 秒**，锁定第 1 步拿到的 `host` 执行：
   `--host <host> --level WARN,ERROR --exclude "Runtime capabilities returned 404" "AGENTS.md not found" --tag warn`
   - 依据 `service-agent` `logback-spring.xml`，`io.agentscope.*` 等非 `cn.kst` 包只输出 `WARN`/`ERROR` 且**不带 `runId`**，且ES 中的 `logger` 会被 `%logger{36}` 缩写为 `i.a.*` / `c.k.k.*`（`elk_search.py --logger` 已自动展开缩写模式）。
   - 用第 1 步的 `boundedElastic-xxxx` 线程号在同 `host` 窄窗结果中对齐，即可一次拿到真实底层异常。

> **ELK 排障两条必知规则**：
> - **`safeStack` 脱敏特性**：`RunDiagnostics.safeStack` 会剥离异常原始 message，仅保留 `异常类名 + [bizCode/httpStatus/sandboxCode] + 堆栈行号`；看到此类堆栈直接拿**类名 + 行号**查源码，不要在 ELK 盲搜错误文案。原始异常文案看 `[RunLifecycle] run 失败`（`ERROR`）或中间件日志。
> - **跨服务 `--index` 映射**：默认查 `service-agent`（如 `kst-logs-kuaibuddy_service_agent-*` / `tkuaibuddy_service_agent-*`）；网关鉴权查 `web-agent`/`gateway`、文件库/Skill 导入/积分接口查 `web-agent`、空闲沙箱回收/定时任务调度查 `service-job`。注意预生产日志采集边界见 [K-010](../../../docs/knowledge.md#k-010生产与预生产共用-langfuse--mysql-时的四维归属核验方法与跨环境扫描假象)。

### Step 4：三维代码与配置核查（`pwtest` MCP 跨分支源码 + Nacos + Skill 脚本库）

1. **Java / 前端源码核查（统一调用 `pwtest` MCP）**：
   - **项目与仓库标识**：KuaiBuddy 项目 `project_id` 为 `proj_1785327098642_6cd2ij`（不确定或权限变更时先调 `list_code_projects` / `list_project_code_repos` 核实）。已绑定 8 个子仓（`repo` 传仓库 `code`）：`base`、`gateway`、`service-agent`、`web-agent`、`service-job`、`service-video`、`ui-kuai-buddy`、`ui-admin`（默认分支均为 `master`）。
   - **防分支/同步滞后（先定版本再查码）**：
     - 先按 ELK 启动包路径（如 `v1_YYYYMMDDHHMM`）、发版记录或堆栈行号核对实际运行版本，并用 `list_project_code_repos` / `list_code_refs`（`ref_type: "branches"` 或 `"tags"`）确认目标分支/Tag 名称与 `lastSyncedAt`。
     - **`ref` 传裸引用名**（如 `master`、`beta`、`dev1.16`、Tag 名或 Commit SHA），**不要**加 `origin/` 前缀。
     - 若目标仓库 `lastSyncedAt` 早于近期发版或故障时间，先调用 `sync_project_code_repo(project_id, repo)` 触发服务端只读 `git fetch`（内置 60 秒防抖冷却），再检索代码。
   - **常用只读排查工具链**：
     - **关键字 / 正则定位**：`search_code`（支持 `ref`、`file_glob`、`path_prefix`、`is_regex`、`context_lines` 0~5、`limit` 1~100）；找文件路径用 `list_code_tree`（`recursive: true` + `glob` 如 `*Service*`）。
     - **按堆栈行号精读**：`read_code_file`（传 `ref`、`file_path`、`start_line`/`end_line`，单次最多 500 行 / 48 KB）。
     - **查近期变更与跨环境差异**：`list_code_commits`（查分支或指定 `file_path` 提交历史）、`compare_code_refs`（比对 `base_ref` 与 `head_ref`，如 `master` vs `beta`/迭代分支，建议先 `include_patch: false` 看文件列表再按 `file_path` 拉 Patch）、`read_code_commit`（看单次提交 Diff）、`blame_code_file`（追查报错行引入提交，单次最多 150 行）。
   - **边界与降级**：若 `pwtest` MCP 未连接、缺少「项目源码」权限或目标分支未同步，明确记入证据缺口，不猜测源码实现；仅在用户明确提供本地源码路径时才回退本地只读排查。
2. **高频故障 → 核心源码直达表**：
   - 错误码 / 静默工具 / 事件枚举 → 先看 [业务错误码全量映射](../../../docs/biz-codes.md) 与 [系统架构说明](../../../docs/architecture.md)，源码 `base` `BizCode.java`、`ToolName.java`、`AguiCustomEvent.java`
   - Run 生命周期 / 取消 / 超时 / `safeStack` → `service-agent` `RunLifecycle.java`、`RunDiagnostics.java`、`InterruptMiddleware.java`
   - 模型路由 / 冷却切模 / 空响应重试 → `ManagedModelRoutingService`、`ManagedModelMiddleware`、`ModelSelector.java`、`ModelOutputMiddleware.java`（机制见 [模型分组路由与积分计费说明](../../../docs/模型分组路由与积分计费说明.md)）
   - Prompt 组装 / 缓存失效 / 上下文裁剪 → `AgentFactory.java`、`SkillRepository.java`
   - 沙箱 `4052`/`4053` 超时熔断 → `ToolkitFactory.java`、`EnvInjectingK8sSandbox.java`、`SandboxKeeper.java`（定位步骤见 [K-011](../../../docs/knowledge.md#k-011沙箱-execute-缺省-60s-交换超时叠加-legacy-协议触发-4053-熔断的定位方法)）
   - 积分结算与冻结快照 → `PointsSettlementServiceImpl.java`
   - 视频生成 / 处理（`VIDEO_*` 阶段）→ 检索 `service-video` 仓（先用 `list_code_tree` 或 `search_code` 定位入口类）
3. **非 Git 代码源**：
   - **运行期配置与开关**：用 `dbx_nacos_get_config` 读取对应环境 Nacos（`common.yaml` / `service-agent.yaml`），不以源码默认值替代线上配置。
   - **Skill 沙箱脚本源码（`.mjs` / `.py`）**：存在 MySQL `agent_skills` + `agent_skill_resources`，用 SQL 速查表第 7 节直接读出线上版本。
   - **AgentScope 框架层（`io.agentscope.*`）**：用 `pwtest` MCP `read_code_file` 查看 `service-agent` 仓 `pom.xml` 的 `agentscope.version`；若源码仓与本机均无对应框架源码，在证据缺口中明确标出边界，不猜测内部实现。

### Step 5：结论分级与知识沉淀

- 结论必须区分**已证实事实**、**分析推断**与**证据缺口**，记录真实标识、查询条件、北京时间（`+08:00`）时间线与证据路径；未验证的猜测不得写成已确认根因。
- 结束分析后按 [知识积累流程](../../../docs/knowledge-workflow.md) 检索已有资产并整理候选，区分一次性现象、可复用经验和待验证推断。

## 脚本入口

从仓库根目录调用脚本，`<当前Run>` 替换为当前运行目录（生产/预生产共用的观测配置为 `--env prd`，测试环境为 `--env test`）：

```bash
# 1) 已知环境极速摘要（推荐首用；历史异常不加 --wait-root-end，仅刚触发的异步收口加 --wait-root-end 15）
python3 .agents/skills/kb-bug-analyse/scripts/langfuse_fetch.py --env prd --run-id <runId> --include-usage --format summary

# 2) 按需落盘完整 trace（含 io 须确认权限与脱敏要求）
python3 .agents/skills/kb-bug-analyse/scripts/langfuse_fetch.py --env prd --run-id <runId> --include-io --format all --output-dir <当前Run>/artifacts

# 3) ELK 第 1 步：单轮骨架（写 elk_run.md / elk_run.json，终端直接输出关键摘要与 host）
python3 .agents/skills/kb-bug-analyse/scripts/elk_search.py --env prd --keywords <runId> --time-from <开始时间> --time-to <结束时间> --tag run --format json --output-dir <当前Run>/logs

# 4) ELK 第 2 步：同主机 ±5~10s 窄窗抓 WARN/ERROR（写 elk_warn.md）
python3 .agents/skills/kb-bug-analyse/scripts/elk_search.py --env prd --host <host> --level WARN,ERROR --exclude "Runtime capabilities returned 404" "AGENTS.md not found" --time-from <开始时间> --time-to <结束时间> --tag warn --output-dir <当前Run>/logs

# 5) 未知环境落点时探测
python3 .agents/skills/kb-bug-analyse/scripts/runid_probe.py --env prd --run-id <runId>
```

- `langfuse_fetch.py` 使用 `/api/public/v2/observations` 游标分页并区分主运行与旁路：支持 `--fields`、`--include-usage`、`--include-io`、`--format md|json|summary|all` 与 `--wait-root-end <秒>`。
- 用 `--run-id` 时，第一步按 runId 和指定时间窗筛选，第二步按命中的 traceId 补全链路。调用前确认有权读取整条链路，补全可能包含时间窗之外或未标记 runId 的记录。日志及 Markdown 分列两次计数。摘要 JSON 的 `queryScope.matchedObservationCount` 是初筛记录数，`traceObservationCount` 是补全后记录数，使用量和错误统计按补全后的记录计算。单条 trace 摘要也保留相同字段。仅查时间窗内的 session 记录时使用 `--session-id`。
- `runid_probe.py` 只查询指定的 `--env` 观测组。退出码 `0` 表示命中，`1` 表示该范围内查询成功且没有记录，`2` 表示查询失败或参数、配置无效。失败时无法判断有无记录。任何一种结果均不能代表其他组的情况。
- 终端时间线、Markdown 按北京时间（`+08:00`）展示。原始 JSON 记录和 API 查询参数保留接口时区。
- `elk_search.py` 支持 `--keywords`、`--exclude`、`--host`（多主机逗号分隔）、`--level`（多级别逗号分隔如 `WARN,ERROR`）、`--logger`（自动兼容 Logback `%logger{36}` 缩写如 `io.agentscope` -> `i.a.*`）、`--index` 覆盖索引、`--tag` 分文件输出（`elk_<tag>.md`/`.json`）与 `--summary-lines` 终端堆栈降噪摘要；缺少配置时直接报错，不自动回退其他环境。

本技能不自动发送对话、执行产品测试或写入禅道。任何测试执行、生产数据访问和外部写入均按用户授权及工作区规范进行。
