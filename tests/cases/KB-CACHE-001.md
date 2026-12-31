# KB-CACHE-001：Prompt Cache 缓存命中率专项回归测试用例（适配 `#93803` 增量快照）

- 状态：已更新并经预生产实测验证（`2026-12-15`）
- 关联变更：`service-agent` 提交 `b5a0a8ea`（`fix: 将账号连接器状态与长期记忆索引移出系统提示词改用增量快照(#93803)`）
- 适用环境：`preprod` / `test` / `prod`（执行前须确认目标环境已部署 `#93803` 及之后版本，生产环境须单独授权）
- 关联文档：[已确认经验 K-013 / K-014 / K-017](../../docs/已确认经验.md)、[通用回归集 KB-SUITE-001](KB-SUITE-001.md)

---

## 1. 测试目标与设计原理

### 1.1 架构机制（第一性原理）
1. **静态系统提示词隔离**：`AgentFactory` 与 `AgentWorkspaceAssembler` 将 `role=system` 收敛为静态规则，不再拼接动态的「长期记忆索引」条目与「个人连接器使用状态」。
2. **`<account_context_snapshot>` 增量快照注入**：`AccountContextSnapshotMiddleware`（`order=27`，`ON_REASONING`）将 `## 长期记忆索引` 与 `个人连接器使用状态` 封装为合成用户消息 `<account_context_snapshot>...</account_context_snapshot>`（`MsgRole.USER`、`synthetic=true`、`exclude_from_model_input=true`），按以下规律工作：
   - **就近插在最新真实用户消息前**：确保之前所有轮次的 KV Prefix 保持只读追加；
   - **SHA-256 哈希去重**：状态不变时不重复注入；
   - **跨轮变更“尾部增量保前缀”**：账号记忆或连接器状态变更时，在当前轮用户消息前增量追加新快照，而不改写 `messages[0]` 及历史轮次；
   - **同轮写入延迟生效**：本轮内调用 `memory_save` 时不重算当前轮装配期 `memoryIndex`，保住轮内 Step 2+ 前缀缓存，下一轮再增量注入；
   - **压缩隔离与丢失自愈**：标记 `exclude_from_model_input=true` 并配 `SUMMARY_RULE`；若被压缩清掉（`lost=true`），下轮自动重注。

### 1.2 前置条件与观测口径
- **可观测数据源**：Langfuse（`preprod`/`prod` 用 `prd`，`test` 用 `test`），通过 `.env.observability` + `.agents/skills/kb-bug-analyse/scripts/local_config.py` 读取，查询 `/api/public/v2/observations` 时传 `fields=core,usage,io,model,time`。
- **缓存命中率口径**：
  - `total_in = input + input_cached_tokens`
  - `hit_rate = input_cached_tokens / total_in × 100%`
- **报文与快照解析口径**：
  - `GENERATION.input` 可能为 JSON 字符串 `{"messages": [...], "tools": [...]}`，需先反序列化；正文位于 `messages[i].parts[].content`（兼容 `content`）。
  - 因 `role=system` 的规则文案本身提及 `<account_context_snapshot>` 标签名，统计注入快照条数时**必须过滤 `role != "system"`**。

---

## 2. 回归测试用例清单

### CACHE-NEW-01：静态系统提示词隔离与未变更零冗余快照（多轮纯对话稳态）
- **优先级**：P0
- **测试目的**：验证 `messages[0]`（`role=system`）彻底不含动态记忆与连接器状态且跨轮 100% 一致；状态不变时仅第 1 轮注入 1 条快照，第 2、3 轮不重复插入。
- **执行步骤**（同会话串行，轮间间隔 < 1 分钟）：
  1. Turn 1（新建会话）：`"请用约800字介绍一下企业微信私域运营的核心流程（纯模型输出，不要调用任何工具或skill）。"`
  2. Turn 2（复用 `threadId`）：`"基于上面的内容，再补充3条落地时的常见避坑建议，约300字（纯模型输出，不要调用任何工具或skill）。"`
  3. Turn 3（复用 `threadId`）：`"把上面所有内容提炼成一张5行的要点清单（纯模型输出，不要调用任何工具或skill）。"`
- **通过标准**：
  - Turn 1~3 的 `messages[0]` 与 `tools` 100% 字节一致，且 `system` 不含 `## 长期记忆索引` 与连接器 `#ID`；
  - `role != "system"` 的 `<account_context_snapshot>` 数量在 Turn 1/2/3 **恒为 `1`**；
  - Turn 2 与 Turn 3 前缀与上一轮完全重合（0 字符提前分叉）；
  - **Turn 2 命中率 ≥ 90%**、**Turn 3 命中率 ≥ 93%**。

---

### CACHE-NEW-02：跨轮长期记忆变更“增量快照保前缀”与后续幂等去重
- **优先级**：P0
- **前置与清理**：执行前通过 `GET /web/agent/api/v1/memory/list` 记录基线，必须在 `try ... finally` 中调用 `POST /web/agent/api/v1/memory/delete` 清理测试记忆并核对基线完全恢复。
- **测试目的**：验证 Turn 1 与 Turn 2 之间发生账号长期记忆新增时，系统是否不改写 `messages[0]` 与 Turn 1 历史，仅在 Turn 2 用户消息前增量追加第 2 条快照从而保住前缀缓存；同时核查 `tools` 列表稳定性（警惕个人 MCP 瞬态掉工具击穿 `tools` 缓存）。
- **执行步骤**（同会话串行）：
  1. Turn 1（新建会话）：`"请用约600字概括私域客户分层运营的三个核心阶段（纯模型输出，不要调用任何工具或skill）。"`
  2. 轮间变更：调用 `POST /web/agent/api/v1/memory/save` 写入 1 条临时记忆（`memoryType: "feedback"`，带唯一标记 `KB-CACHE-NEW02-<TAG>`）。
  3. Turn 2（复用 `threadId`）：`"基于以上分层阶段，再补充一条售后跟进标准；如果看到了我的临时测试标记请一并按原样提及一下（纯模型输出，不要调用任何工具或skill）。"`
  4. Turn 3（复用 `threadId`，不再改记忆）：`"把上面补充的售后跟进标准浓缩成一句话（纯模型输出，不要调用任何工具或skill）。"`
  5. `finally`：删除临时记忆并回读核对基线无损。
- **通过标准**：
  - Turn 1~3 的 `messages[0]` 与 `tools` 100% 一致（若 `tools` 数量抖动需定位个人 MCP 初始化稳定性问题，参见 `K-017`）；
  - Turn 2 出现第 2 条 `<account_context_snapshot>`（紧邻 Turn 2 用户消息前且含测试标记），Turn 1 历史前缀保持不变；
  - **Turn 2 命中率 ≥ 85%**；Turn 3 快照数仍为 `2` 且 **命中率 ≥ 90%**。

---

### CACHE-NEW-03：同账号跨会话静态前缀复用与 `session_state` 拦截定位
- **优先级**：P0
- **测试目的**：在 `CACHE-NEW-01` 完成后 1 分钟内新开会话，检验冷启动首步可复用的静态前缀范围（同时监控 `harness:session-state` 等动态字段是否仍残留在 `role=system` 中阻断后续 `tools` 复用）。
- **执行步骤**：
  - 在 `CACHE-NEW-01` 完成后 1 分钟内，不传 `--session` 新开会话发送：
    `"用100字说明企业微信客户标签的作用（纯模型输出，不要调用任何工具或skill）。"`
- **通过标准与诊断口径**：
  - `2026-12-30` 测试环境 `#93585`（AgentScope `2026.12.28-2-kst`，已合入 v1.16 二次发布 `beta`）已将 `AgentStateStore session id` 移出 `role=system`，交互式新会话 Turn 1 首步实测命中率达 **`99.07%`**，新基线按 **≥ 75%** 验收（覆盖 `System Prompt + Tools Schema` 主体）；
  - 若旧版本或定时任务独立 `system` 中仍包含动态 `session_state` 导致首步命中率停留在 `~2%–12%`，须对照 `messages[0]` 文本差异定位。

---

### CACHE-NEW-04：单轮多步工具循环的轮内缓存累加与无冗余快照
- **优先级**：P1
- **测试目的**：验证单轮触发多步工具调用时，快照仅在首步注入 1 次，后续推理步不重复插快照且 `input_cached_tokens` 严格单调递增。
- **执行步骤**：
  - 新建会话发送：`"请依次调用 memory_read 查看全部长期记忆，再调用 list_schedules 查看定时任务列表，最后用3句话汇总结果。"`
- **通过标准**：
  - 同一 `runId` 下存在 `>= 2` 个 `GENERATION`；
  - 所有 `GENERATION` 中 `role != "system"` 的快照数量恒为 **`1`**，`messages[0]` 全程不变；
  - `input_cached_tokens` 严格单调递增，Step 2 及后续步骤命中率稳定在 **85%～99%**。

---

### CACHE-NEW-05：同轮 `memory_save` 写入的轮内保缓存与跨轮增量生效
- **优先级**：P1
- **前置与清理**：`try ... finally` 删除本轮创建的测试记忆并复核基线恢复。
- **测试目的**：验证 Agent 在 Turn 1 内部调用 `memory_save` 写入新记忆时，同轮 Step 2 不重算快照从而保住轮内缓存；到 Turn 2 重新装配时再增量追加第 2 条快照并保住 Turn 1 历史前缀。
- **执行步骤**：
  1. Turn 1（新建会话）：`"请先用约200字介绍多轮对话记忆的作用，然后调用 memory_save 记住一条测试偏好（memory_type 选 feedback）：标记为 KB-CACHE-NEW05-<TAG>，内容为“测试同轮写入保缓存”。保存成功后汇报记忆 ID。"`
  2. Turn 2（复用 `threadId`）：`"确认一下刚才保存的测试标记名称是什么，只需简短回答，不要调用任何工具。"`
  3. `finally`：删除新增测试记忆并核对基线无损。
- **通过标准**：
  - Turn 1 Step 1、Step 2 快照数恒为 `1`，**Step 2 命中率 ≥ 85%**；
  - Turn 2 新增第 2 条快照（含新记忆标记），`messages[0]` 与 Turn 1 历史前缀不变，**Turn 2 命中率 ≥ 85%**。

---

### CACHE-NEW-06（扩展）：上下文压缩后快照排除与丢失自愈缓存重建
- **优先级**：P2（大上下文专项，可结合 `KB-SUITE-001` `CASE-02` 联动观测）
- **测试目的**：验证触发 `compaction.trigger-tokens`（预生产 `400,000`）压缩后，`exclude_from_model_input` / `SUMMARY_RULE` 防止旧快照污染摘要，摘要以 `__compaction_summary__` 持久化（`#94303`）且后续追问不再触发重复压缩；动态尾部上限与冷启动/跨模型历史思考块裁剪（`#94407`）不引起额外重压与计费膨胀。若历史快照被压缩移除（`lost=true`），压缩后首轮自动重注且次轮重建前缀缓存（命中率 **≥ 80%**）。

---

## 3. 一键核验脚本（Langfuse 命中率 + 消息前缀 Diff + 快照审计）

将需要检查的 `runId` 列表填入脚本即可统计每步命中率、快照分布，以及校验相邻两轮的 `system`、`tools` 与 `messages` 前缀是否发生非预期偏移：

```bash
python3 - <<'PY'
import base64, json, os, sys, urllib.parse, urllib.request
sys.path.insert(0, '.agents/skills/kb-bug-analyse/scripts')
import local_config

local_config.load_local_config()
LF_ENV = 'PRD'  # 测试环境改为 TEST
host = os.environ[f'KB_LANGFUSE_{LF_ENV}_URL'].rstrip('/')
pub = os.environ[f'KB_LANGFUSE_{LF_ENV}_PUBLIC_KEY']
sec = os.environ[f'KB_LANGFUSE_{LF_ENV}_SECRET_KEY']
auth = base64.b64encode(f'{pub}:{sec}'.encode()).decode()

# 替换为实测 runId 列表
RUNS = [
    ('R1', '<RUN_ID_1>'),
    ('R2', '<RUN_ID_2>'),
    ('R3', '<RUN_ID_3>'),
]

def msg_text(m):
    if isinstance(m.get('parts'), list):
        return '\n'.join(str(p.get('content') or '') for p in m['parts'] if isinstance(p, dict))
    return str(m.get('content') or '')

def parse_in(raw):
    if isinstance(raw, str):
        raw = json.loads(raw)
    return (raw.get('messages') or [], raw.get('tools') or []) if isinstance(raw, dict) else (raw, [])

opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
parsed_first = {}
for label, rid in RUNS:
    flt = json.dumps([{'type': 'stringObject', 'column': 'metadata', 'key': 'run_id', 'operator': '=', 'value': rid}])
    url = f'{host}/api/public/v2/observations?fields=core,usage,io,model&filter={urllib.parse.quote(flt)}'
    req = urllib.request.Request(url, headers={'Authorization': f'Basic {auth}'})
    with opener.open(req, timeout=15) as resp:
        obs = json.loads(resp.read().decode()).get('data', [])
    gens = sorted([o for o in obs if o.get('type') == 'GENERATION'], key=lambda x: x.get('startTime', ''))
    for idx, g in enumerate(gens, 1):
        u = g.get('usageDetails') or g.get('usage') or {}
        inp, cached = int(u.get('input', 0) or 0), int(u.get('input_cached_tokens', 0) or 0)
        tot = inp + cached
        rate = (cached / tot * 100) if tot else 0.0
        msgs, tools = parse_in(g.get('input'))
        snaps = [i for i, m in enumerate(msgs) if m.get('role') != 'system' and '<account_context_snapshot>' in msg_text(m)]
        print(f'{label} Step{idx} ({g.get("model")}): input={inp} cached={cached} total={tot} hit={rate:.2f}% tools={len(tools)} snaps={snaps}')
        if idx == 1:
            parsed_first[label] = (msgs, tools)

keys = [k for k, _ in RUNS if k in parsed_first]
for a, b in zip(keys, keys[1:]):
    ma, ta = parsed_first[a]
    mb, tb = parsed_first[b]
    sa = '\n'.join(msg_text(m) for m in ma if m.get('role') == 'system')
    sb = '\n'.join(msg_text(m) for m in mb if m.get('role') == 'system')
    common = 0
    for x, y in zip(ma, mb):
        if (x.get('role'), x.get('name'), msg_text(x)) != (y.get('role'), y.get('name'), msg_text(y)):
            break
        common += 1
    print(f'[Diff {a}->{b}] sys_equal={sa == sb} tools_equal={ta == tb} ({len(ta)}->{len(tb)}) common_msgs={common}/{len(ma)}')
PY
```
