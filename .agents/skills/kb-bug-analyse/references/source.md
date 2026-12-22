# 业务源码与配置核查

1. **Java / 前端源码核查（调用 `pwtest` MCP）**：
   - **项目与仓库标识**：KuaiBuddy 项目 `project_id` 为 `proj_1785327098642_6cd2ij`（不确定或权限变更时先调 `list_code_projects` / `list_project_code_repos` 核实）。已绑定 8 个子仓（`repo` 传仓库 `code`）：`base`、`gateway`、`service-agent`、`web-agent`、`service-job`、`service-video`、`ui-kuai-buddy`、`ui-admin`（默认分支均为 `master`）。
   - **防分支/同步滞后（先定版本再查码）**：
     - 先按 ELK 启动包路径（如 `v1_YYYYMMDDHHMM`）、发版记录或堆栈行号核对实际运行版本，并用 `list_project_code_repos` / `list_code_refs`（`ref_type: "branches"` 或 `"tags"`）确认目标分支/Tag 名称与 `lastSyncedAt`。
     - **`ref` 传裸引用名**（如 `master`、`beta`、`dev1.16`、Tag 名或 Commit SHA），**不要**加 `origin/` 前缀。
     - 若目标仓库 `lastSyncedAt` 早于近期发版或故障时间，先调用 `sync_project_code_repo(project_id, repo)` 触发服务端 `git fetch`，不修改远端代码（内置 60 秒防抖冷却），再检索代码。
   - **常用只读排查工具链**：
     - **关键字 / 正则定位**：`search_code`（支持 `ref`、`file_glob`、`path_prefix`、`is_regex`、`context_lines` 0~5、`limit` 1~100）；找文件路径用 `list_code_tree`（`recursive: true` + `glob` 如 `*Service*`）。
     - **按堆栈行号精读**：`read_code_file`（传 `ref`、`file_path`、`start_line`/`end_line`，单次最多 500 行 / 48 KB）。
     - **查近期变更与跨环境差异**：`list_code_commits`（查分支或指定 `file_path` 提交历史）、`compare_code_refs`（比对 `base_ref` 与 `head_ref`，如 `master` vs `beta`/迭代分支，建议先 `include_patch: false` 看文件列表再按 `file_path` 拉 Patch）、`read_code_commit`（看单次提交 Diff）、`blame_code_file`（追查报错行引入提交，单次最多 150 行）。
   - **边界与降级**：若 `pwtest` MCP 未连接、缺少「项目源码」权限或目标分支未同步，明确记入证据缺口，不猜测源码实现；仅在用户明确提供本地源码路径时才回退本地只读排查。
2. **高频故障 → 核心源码直达表**：
   - 错误码 / 静默工具 / 事件枚举 → 先看 [业务错误码全量映射](../../../../docs/biz-codes.md) 与 [系统架构说明](../../../../docs/architecture.md)，源码 `base` `BizCode.java`、`ToolName.java`、`AguiCustomEvent.java`
   - Run 生命周期 / 取消 / 超时 / `safeStack` → `service-agent` `RunLifecycle.java`、`RunDiagnostics.java`、`InterruptMiddleware.java`
   - 模型路由 / 冷却切模 / 空响应重试 → `ManagedModelRoutingService`、`ManagedModelMiddleware`、`ModelSelector.java`、`ModelOutputMiddleware.java`（机制见 [模型分组路由与积分计费说明](../../../../docs/模型分组路由与积分计费说明.md)）
   - Prompt 组装 / 缓存失效 / 上下文裁剪 → `AgentFactory.java`、`SkillRepository.java`
   - 沙箱 `4052`/`4053` 超时熔断 → `ToolkitFactory.java`、`EnvInjectingK8sSandbox.java`、`SandboxKeeper.java`（定位步骤见 [K-011](../../../../docs/knowledge.md#k-011沙箱-execute-缺省-60s-交换超时叠加-legacy-协议触发-4053-熔断的定位方法)）
   - 积分结算与冻结快照 → `PointsSettlementServiceImpl.java`
   - 视频生成 / 处理（`VIDEO_*` 阶段）→ 检索 `service-video` 仓（先用 `list_code_tree` 或 `search_code` 定位入口类）
3. **非 Git 代码源**：
   - **运行期配置与开关**：用 `dbx_nacos_get_config` 读取对应环境 Nacos（`common.yaml` / `service-agent.yaml`），不以源码默认值替代线上配置。
   - **Skill 沙箱脚本源码（`.mjs` / `.py`）**：存在 MySQL `agent_skills` + `agent_skill_resources`，用 [SQL 速查表](../../kb-db-query/references/common-queries.md)第 7 节直接读出线上版本。
   - **AgentScope 框架层（`io.agentscope.*`）**：用 `pwtest` MCP `read_code_file` 查看 `service-agent` 仓 `pom.xml` 的 `agentscope.version`；若源码仓与本机均无对应框架源码，在证据缺口中明确标出边界，不猜测内部实现。
