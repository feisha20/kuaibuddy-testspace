# KB-RELEASE-PREFLIGHT-001：KuaiBuddy 发版前环境配置与依赖只读预检清单

- **状态**：已就绪（基于 v1.16 发版暴露的配置漂移、分支滞后与依赖故障经验沉淀）
- **所属模块**：跨环境发版准出前置门禁（在执行 `KB-SUITE-001` 与 `KB-RELEASE-SMOKE-001` 之前运行）
- **优先级**：P0（发版回归前必查，耗时 1～2 分钟，避免无效消耗积分与误报排障）
- **适用环境**：测试（`test`）、预生产（`preprod`）、生产（`prod`，须获明确只读授权）、私有化部署（`bloc`，当前 DBX 暂缺 Nacos 连接且服务端关闭 Langfuse，对应项按实际边界标注）
- **关联资产**：[项目说明.md](../../docs/项目说明.md)、[K-010](../../docs/已确认经验.md#k-010生产与预生产共用-langfuse--mysql-时的四维归属核验方法与跨环境扫描假象)、[K-015](../../docs/已确认经验.md#k-015生产环境变更须先更新预生产再更新生产防止双环境版本倒挂与不一致)、[common-queries.md](../../.agents/skills/kb-db-query/references/common-queries.md)

---

## 1. 预检定位（为什么先查它）

v1.16 回归与发版过程中，大量阻塞并非新需求代码缺陷，而是**配置漂移、分支同步差或外部依赖失效**（例如测试 XXL-Job Cookie 失效导致 `CASE-06` 全挂、外部测试 MCP 不可达报 `8009`、`dws.crypto.secret-key` 双环境不一致、预生产专家提示词漏工具名、预生产/测试修复分支不同步等）。发版前按本清单做一次纯只读预检，可在跑自动化回归前提前排雷。

---

## 2. 六大只读核查项

### 检查 1：服务部署版本与分支同步一致性（防 `K-015` 倒挂与分支遗漏）
- **核查动作**：
  1. 通过 PWTest MCP 核对 8 仓（`base`、`gateway`、`service-agent`、`web-agent`、`service-job`、`service-video`、`ui-kuai-buddy`、`ui-admin`）目标发布分支（`beta` / `dev1.xx`）关键修复提交是否全部合入；
  2. 核对预生产与生产变更顺序满足 **先预生产、后生产**（`K-015`），无预生产旧版本/旧 Skill 倒挂；
  3. 确认本次发版关联的关键修复（如 `#94188` 沙箱续期、`#94232` XXL-Job 重登、`#94236` 语音 WS、`#94255` 音频核验，及二次发布 `#94303`/`#94407` 压缩持久化与思考块裁剪、`#94325` 并发沙箱锁、`#93033` 断流分级、`#93817` 个人定时只读记忆、`#94471`/`#94505`/`#94506` DWS 与沙箱 DNS、`maxCompletionTokens`、小红书聚光、`workspaceScope` 与 `bloc` 合并）在测试与预生产分支均已对齐，未遗漏回合并。
- **阻塞门槛**：存在关键 P0/P1 修复未合入 `beta` 或双环境版本倒挂 → 标为阻塞并先对齐分支。

### 检查 2：关键 Nacos 配置与跨环境一致性（严禁输出密文）
- **核查动作**（通过 DBX Nacos 只读工具核对，只比对键存在性、脱敏摘要或长度/哈希，**禁止打印任何密钥、密码、Token 明文**）：
  1. `service-agent.yaml`：
     - `kuaibuddy.model-management.enabled` 开关状态；
     - 压缩阈值 `compaction.trigger-tokens` / `trigger-messages` 与 `read-file.max-chars`；
     - 沙箱地址、音色/提问开关等与生产对照无异常漂移；
  2. `common.yaml`：
     - `kuaibuddy.points.cost-to-points-coefficient` 积分换算系数已确认；
     - 当前启用的文/图生图模型（如 `gemini-3-pro-image`、`gpt-image-26-sunburst`）均存在对应计费配置，避免静默漏配或走默认价；
  3. `web-agent.yaml`：
     - 实时语音参数 `voice.asr.max-frame-size`（如 `16KB`）、`voice.asr.idle-timeout`（如 `PT15S`）；
     - `dws.crypto.secret-key` 等加密密钥在共用库环境（如预生产与生产）保持一致，防止跨环境解密失败；
     - 小红书聚光动态授权端点配置、多云对象存储（COS/OSS）配置，以及私有化部署模式与商业授权同步状态（`bloc`）；
  4. `sys_config`（业务库）：核实目标环境配置行齐全（例如 `env='test'` / `env='prod'` 无缺失）；
  5. **沙箱 DNS 基线（防 `#94506`）**：核查目标环境沙箱容器 `/etc/resolv.conf` 未配置丢包海外 DNS（`8.8.8.8` / `1.1.1.1`），见 [K-028](../../docs/已确认经验.md#k-028沙箱海外-dns88881111致-go-clidws高概率超时的排查与基线核验法)。

### 检查 3：受管模型目录、分组与价目完整性（对齐最新无 `env` 列结构）
- **核查动作**（按 [common-queries.md](../../.agents/skills/kb-db-query/references/common-queries.md) 第 4 节只读查询，**禁查明文 `conn_api_key`**）：
  1. `managed_model_catalog`（`id = 1`）：确认 `defaultGroup`、`fallbacks.main`、`routing.followupKeys`（及按需 `routing.visionKeys`）指向的模型均在 `managed_model` 中为 `ENABLED` 且 `has_api_key = 1`；
  2. 检查主力分组首选模型的已知风险（如 `k3.2-flash` 的 `32,000` 输出上限，参见 `K-018`），并核对 `conn_options` 中 `max-completion-tokens` 配置合理性（`<= context-window-size`）；
  3. 检查 `managed_model` 中启用模型的高峰/闲时价目（私有化核对本地单价）与倍率已同步，无意外缺价回退默认价。

### 检查 4：专家与 Skill 配置漂移核对
- **核查动作**（DBX 只读查询 `agents`、`agent_skills`）：
  1. 对比预生产与生产高频内置专家（通用智能助手、千锤话术进化专家、AI 视频创作专家等）的 `updated_at` 与关键工具说明是否一致（例如 AI 视频创作专家是否已包含 `normalize_video_composition_input` 提示词）；
  2. 对比全局/专家内置 Skill（含 `scrm-recording-analysis`、千锤优化技能等）版本包与 `updated_at`，排除旧包覆盖或滞后。

### 检查 5：外部依赖与核心入口连通性探活
- **一键自动化预检**：可先执行 `python3 tests/scripts/kb_doctor.py --env <test|preprod> --check-mcp`（生产须获明确授权并加 `--confirm-prod`），自动完成本机配置防误配检查、维护窗口、积分余额门槛、记忆基线、Langfuse/ELK 与测试外部 MCP 连通性只读探活，再人工补核 XXL-Job 日志。
- **核查动作**：
  1. **运维维护窗口**：`GET /service/agent/api/v1/agent/maintenance` 明确返回 `code = 8` 且 `data.enabled === false`；
  2. **登录态与积分余额**：`kb_e2e.js login --force --json` 刷新目标环境隔离缓存成功；含生图的完整 `KB-SUITE-001` 回归要求测试账号余额 `> 150` 积分（纯核心回归 `> 20` 积分）；
  3. **可观测性链路**：Langfuse 对应配置组（`test` / `prd`）与 ELK 连通正常，测试/预生产近期无 OTel 导出批量报错；
  4. **测试外部 MCP 端点**：若本次包含 `CASE-05`，先确认默认测试 MCP 端点（如 `https://api.sondahub.com/mcp`）公网可达，不可达时提前更换等价端点或标记外部依赖阻塞（避免把环境断网误判为产品缺陷）；
  5. **定时任务调度器**：如近期未执行过定时任务，可留意 `service-job` ELK 是否存在 XXL-Job 未登录告警（`XxlSsoException: not login`）。

### 检查 6：测试账号基线快照记录
- **核查动作**：
  1. 记录目标测试账号执行前的积分余额（`balance`、`todayConsumed`）、长期记忆条数（须 `< 100`）、存量定时任务 ID 与状态、存量个人 MCP 与个人 Skill 列表；若存量个人 MCP 指向已不可达外部端点，提前标明或停用以防 `CASE-01` 掉工具击穿缓存（见 `K-017` 第 3 条）；
  2. 预留用于回滚与无损核验的基线快照，确保回归结束后 100% 清理干净。

---

## 3. 预检输出记录格式

在正式发版回归 Run 的 `plan.md` 或 `execution.md` 开头附简明核对表：

| 预检项 | 状态（通过 / 风险 / 阻塞） | 脱敏实测依据 | 处理动作 |
|---|---|---|---|
| 1. 仓库版本与分支同步 | | | |
| 2. Nacos 关键配置一致性 | | | |
| 3. 受管模型目录与价目 | | | |
| 4. 专家与 Skill 对齐 | | | |
| 5. 维护窗口/余额/观测/MCP 探活 | | | |
| 6. 测试账号基线快照 | | | |
