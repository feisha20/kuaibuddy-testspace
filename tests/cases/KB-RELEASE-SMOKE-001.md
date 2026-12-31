# KB-RELEASE-SMOKE-001：KuaiBuddy 发版快速冒烟指南（10 分钟准出子集）

- **状态**：已就绪（对齐 v1.16；统一委托 [run_suite.py](../../.agents/skills/kb-suite-runner/scripts/run_suite.py) 执行，不再平行维护独立脚本副本）
- **所属支柱**：发版准出体系（与 [KB-RELEASE-PREFLIGHT-001.md](KB-RELEASE-PREFLIGHT-001.md)、[KB-SUITE-001.md](KB-SUITE-001.md)、[KB-RELEASE-MANUAL-001.md](KB-RELEASE-MANUAL-001.md) 配套）
- **优先级**：P0（每次发版或热修复前的快速自动化准出检查）
- **适用环境**：`test` / `preprod` / `bloc`（`prod` 仅在获明确授权时执行且须遵守自清理约束；`bloc` 无 Langfuse，以 DBX + ELK 核验）
- **关联资产**：[KB-SUITE-001.md](KB-SUITE-001.md)、[kb-suite-runner](../../.agents/skills/kb-suite-runner/SKILL.md)、[已确认经验.md](../../docs/已确认经验.md)

> **设计原则（单真源）**：所有核心用例提示词、多口径断言与 `try...finally` 清理逻辑统一维护在 [KB-SUITE-001.md](KB-SUITE-001.md) 及 `kb-suite-runner` 代码中。本文件仅定义「发版 10 分钟快速冒烟」的子集组合、增量中文技能边界检查及按变更面叠加的专项路由。

---

## 1. 冒烟执行三步走

### Step 0：前置只读预检
按 [KB-RELEASE-PREFLIGHT-001.md](KB-RELEASE-PREFLIGHT-001.md) 完成分支同步、Nacos 配置、受管模型目录、维护窗口与余额核对，并确认目标环境 `.env.<env>` 与 `.env.observability` 已就绪。

### Step 1：一键并发跑核心 6 Case（约 8~10 分钟）
通过 `run_suite.py` 执行覆盖核心主链路的 6 项代表用例（`--parallel` 自动将非排他用例并发执行，并将积分四方对账 `CASE-08` 后置串行隔离）：

```bash
# 将 <env> 替换为 test 或 preprod（prod 须先获明确授权）
python3 .agents/skills/kb-suite-runner/scripts/run_suite.py \
  --env <env> \
  --cases CASE-01,CASE-03,CASE-06,CASE-07,CASE-08,CASE-10 \
  --parallel \
  --nacos-yaml <导出的service-agent.yaml路径> \
  --run-summary 发版快速冒烟
```

| 子集编号 | 冒烟验证核心链路 | 重点防回退项 |
|---|---|---|
| `CASE-01` | 多轮基础对话与静态前缀 Prompt Cache | 跨轮缓存命中率 ≥ 90%、`#93803` 前缀隔离（[K-017](../../docs/已确认经验.md#k-01793803-增量快照缓存机制收益边界及-harnesssession-state--个人-mcp-抖动瓶颈)） |
| `CASE-03` | 长期记忆写入、跨会话召回、异常兜底与精准删除 | `#93803` `<account_context_snapshot>` 召回、无 `4057`/`4059` |
| `CASE-06` | 定时任务全生命周期、真实触发与会话隔离 | 周期调度创建/改频/真实触发、`#94232` 鉴权、定时会话无调度与记忆写删工具（`#93817` 个人定时只读 `memory_read`） |
| `CASE-07` | 沙箱文件/CLI 工具链、联网 `web_fetch` 与大输出卸载 | `web_search` 禁用隔离、`ToolResultEviction`、无 `4052`/`4053` |
| `CASE-08` | SSE 断连重放、并发 `4006`、真中断与四方积分对账 | `#93411` 取消真中断、余额与 `DEDUCT`/`CONSUME` 零误差闭合 |
| `CASE-10` | 文生图 + 图生图自动入库与物理删除 | `K-009` 免调 `save_image_to_library`、删后 COS 返回 `404` |

> 若发版时间充裕或涉及上下文压缩、个人 MCP、个人 Skill 底层重构，直接改用 `--all` 跑全量 `CASE-01`～`CASE-10`。

### Step 2：增量边界补检——中文名称 Skill Slash 加载（防 `#93140`，按需）
`KB-SUITE-001` 的 `CASE-09` 采用英文 slug 测试个人 Skill 生命周期；若本次发版改动了 Skill 目录解析或 Slash 触发链路，额外补跑 1 条轻量只读中文技能验证：

1. 查询当前环境可用技能列表，挑出 1 个**中文名称只读技能**（记为 `<中文技能名>`）；
2. 发起单轮只读对话：
   ```bash
   KB_ENV_FILE=.env.<env> node .agents/skills/kb-test-execution/scripts/kb_e2e.js ask \
     "/<中文技能名> 请仅用 50 字以内简短说明该技能的用途（只读，不要修改任何文件或调用外部写工具）。" \
     --out "<RUN_DIR>/artifacts/smoke_cn_skill" --json
   ```
3. **判定标准**：回复准确概括该中文技能内容；Langfuse 核验静默工具 `load_skill_through_path` 成功加载中文路径（非 `skill-<id>` 逃逸失败，见 [K-003](../../docs/已确认经验.md#k-003静默工具调用不落库且不透出-sse排查需查-langfuseelk)）。

---

## 2. 按本次发版变更面叠加专项

快速冒烟仅兜底主链路；若本次迭代触及以下模块，按表叠加对应持久专项集：

| 本次发版涉及改动 | 叠加执行的专项用例集 |
|---|---|
| 网关路由、鉴权、IDOR、SSRF、内嵌免登、`workspaceScope`、沙箱并发隔离 | [KB-SECURITY-001.md](KB-SECURITY-001.md) |
| 实时语音 WS、1h 音频分片转写、超限视频转码或视频创作 | [KB-MEDIA-001.md](KB-MEDIA-001.md) |
| SCRM 录音分析、钉钉工作台 DWS（补权/门控）、小红书聚光、千锤编排/无人值守、XXL-Job | [KB-INTEGRATION-001.md](KB-INTEGRATION-001.md) |
| 私有化独立部署、商业授权、集团与公司双管理后台 | [KB-PRIVATE-001.md](KB-PRIVATE-001.md) |
| Prompt Cache 机制 / 长期记忆全接口 / 模型分组计费、`maxCompletionTokens` 与流式断流 | [KB-CACHE-001.md](KB-CACHE-001.md) / [KB-MEMORY-001.md](KB-MEMORY-001.md) / [KB-POINTS-001.md](KB-POINTS-001.md) |
| 前端工作台 UI、交互与发版人工终验 | [KB-RELEASE-MANUAL-001.md](KB-RELEASE-MANUAL-001.md) |

---

## 3. 准出门禁与收尾

- 所有执行项在 `suite_helper.py check-and-render` 门禁校验通过，产出脱敏 `report.html`，无凭据或内部路径泄漏；
- 核心 6 Case（及按需叠加项）无 `失败` 与未说明原因的 `阻塞`；
- 所有写副作用（临时记忆、定时任务、生图附件、沙箱文件）均已自清理并核验基线无损。
