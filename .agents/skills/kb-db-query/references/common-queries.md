# KuaiBuddy 常用只读排查 SQL 速查表

> 适用目标：`dbx` MCP（连接示例：`kuaibuddy-生产`、`kuaibuddy-tkf`、`kuaibuddy-168168`；默认业务库：`buddy_agent`）。
> 安全边界：严禁查询并回传明文凭据（如 `managed_model.conn_api_key`）、未脱敏手机号/密钥或未经授权的全表裸扫描；涉及 `production` / `preprod` 共用 `buddy_agent` 库时，必须先确认环境过滤条件或 `run_id` / `session_id` / `agent` 环境归属，再出聚合结论。

## 执行前四条铁律

1. **列名先核对后使用**：除本表已核实的表与字段外，涉及业务新表/新字段必须先调 `dbx_describe_table` 确认，禁止凭记忆猜测列名。
2. **共享库严防跨环境混淆**：生产与预生产共用 MySQL `buddy_agent` 时，不要按未限定的全局时间窗直接代表单一环境；须结合已知 `run_id`、`session_id` 或四维环境核验缩小范围。
3. **时间窗统一换算**：用户说“昨天”等相对日期按北京时间（`+08:00`）理解，使用 `[YYYY-MM-DD 00:00:00, 次日 00:00:00)` 半开区间，并通过 `dbx_execute_query` 核对当前库字段实际存储时区。
4. **明细限行 + 零分母保护**：明细查询固定带明确 `WHERE` 与 `LIMIT`；分母计算统一使用 `NULLIF(..., 0)`，遇到总输入为 0 直接标为「无法计算」。

---

## 1. 单次 Run 模型调用用量与冻结计费快照

用途：核对某次 `run_id` 下各次模型调用（含 `FOLLOWUP` 等子调用）的 Token、缓存命中、费率与冻结 `pricing_basis` 快照。

```sql
SELECT
  id,
  call_id,
  session_id,
  model_id,
  input_tokens,
  input_cached_tokens,
  output_tokens,
  cost_yuan,
  model_multiplier,
  calculated_points,
  pricing_basis,
  created_at
FROM session_model_call_usage
WHERE run_id = '<run_id>'
ORDER BY created_at ASC, id ASC
LIMIT 100;
```

## 2. 用户对话 Prompt Cache 命中率按模型与时间窗统计

用途：按北京时间时间窗筛选交互式用户对话（`sessions.source = 0`），统计各模型的请求数、输入 Token、缓存命中 Token 与缓存命中率。

> 口径说明：`input_cached_tokens` 是 `input_tokens` 的子集，命中率使用 `SUM(u.input_cached_tokens) / NULLIF(SUM(u.input_tokens), 0)`。

```sql
SELECT
  u.model_id,
  COUNT(*) AS call_count,
  SUM(u.input_tokens) AS total_input_tokens,
  SUM(u.input_cached_tokens) AS total_cached_tokens,
  ROUND(
    SUM(u.input_cached_tokens) * 100.0 / NULLIF(SUM(u.input_tokens), 0),
    2
  ) AS cache_hit_rate_pct,
  SUM(u.output_tokens) AS total_output_tokens
FROM session_model_call_usage u
INNER JOIN sessions s
  ON u.session_id = s.session_id
WHERE s.source = 0
  AND u.created_at >= '<start_time>'
  AND u.created_at < '<end_time>'
GROUP BY u.model_id
ORDER BY total_input_tokens DESC
LIMIT 50;
```

## 3. 积分流水明细与 `DEDUCT` / `CONSUME` 对账

用途：核对单次 Run（`query_id = '<run_id>'`）是否存在并发重复入账或单步 `DEDUCT` 与整轮 `CONSUME` 口径偏差。

```sql
-- 3a. 明细流水（DEDUCT 单步即时扣减 vs CONSUME 整轮汇总结算）
SELECT
  id,
  record_type,
  model_id,
  input_tokens_uncached,
  input_tokens_cached,
  output_tokens,
  cost_yuan,
  points_deducted,
  balance_change,
  balance_after,
  status,
  created_at
FROM points_consumption_record
WHERE query_id = '<run_id>'
ORDER BY created_at ASC, id ASC
LIMIT 100;

-- 3b. 按流水类型汇总核对净变动是否闭合
SELECT
  record_type,
  COUNT(*) AS row_count,
  SUM(COALESCE(points_deducted, 0)) AS sum_points_deducted,
  SUM(COALESCE(balance_change, 0)) AS sum_balance_change
FROM points_consumption_record
WHERE query_id = '<run_id>'
GROUP BY record_type;
```

## 4. 受管模型目录、价目倍率与分组路由配置核对（含脱敏）

用途：排查受管模型目录启用后的主/备/视觉/追问模型价格、峰谷配置、分组倍率与绑定修订号。**禁止查询明文 `conn_api_key`，仅检查是否已配置。**

> **表结构提醒（`2026-12-31` 核对 `base@5f3b3b99`）**：受管模型 5 张表已移除 `env` 列（`managed_model_catalog` 固定单行 `id = 1`）。查询不熟悉或老版本环境前，先用 `dbx_describe_table` 核实列名。

```sql
-- 4a. 模型价目与连接配置概况（隐藏凭据明文）
SELECT
  provider,
  model_name,
  status,
  is_source_present,
  price_unit,
  token_input_cost,
  token_output_cost,
  token_input_cache_cost,
  token_rate_multiplier,
  off_peak_token_input_cost,
  off_peak_token_output_cost,
  off_peak_token_input_cache_cost,
  off_peak_time_config,
  is_holiday_off_peak_enabled,
  conn_alias,
  conn_base_url,
  conn_request_model_name,
  conn_vision,
  conn_options,
  (conn_api_key IS NOT NULL AND conn_api_key <> '') AS has_api_key
FROM managed_model
ORDER BY provider ASC, model_name ASC
LIMIT 100;

-- 4b. 分组倍率与候选排序
SELECT
  g.group_id,
  g.group_name,
  g.multiplier,
  i.sort_order,
  i.provider,
  i.model_name
FROM managed_model_group g
LEFT JOIN managed_model_group_item i
  ON g.group_id = i.group_id
ORDER BY g.group_name ASC, i.sort_order ASC
LIMIT 200;

-- 4c. 公司/专家分组绑定与目录元数据
SELECT assignment_type, target_id, group_id, revision
FROM managed_model_assignment
LIMIT 200;

SELECT id, config
FROM managed_model_catalog
WHERE id = 1
LIMIT 10;
```

> **私有化部署（`bloc`）扩展提示**：独立库 `kuaibuddy-168168`（`buddy_agent`）另含集团管理员表 `bloc_admin`（只读查询**严禁读取密码哈希字段**）与审计日志表 `bloc_log`（可按 `action` / `target_comp_id` / `operation_id` 检索，核对 `GIFT_POINTS` 与模型写操作记录）。

## 5. 共享库专家环境归属核对

用途：在生产与预生产共用 `buddy_agent` 库时，确认指定专家在 `agents` 表中的 `env` 归属（需更多列时先调 `dbx_describe_table` 检查 `agents` 表结构）。

```sql
SELECT id, name, env
FROM agents
WHERE id = '<agent_id>'
LIMIT 20;
```

## 6. 单次 Run / 会话一跳定界快筛（排障首跳）

用途：排查运行异常时先花 1 秒锁定精确时间窗、运行终态、`agents.env` 归属及同会话真正出错的轮次（避免查错 `runId` 或盲扫几小时日志）。

> 口径提示：`sessions.status`（`0=active, 1=interrupted, 2=paused, 3=archived, 4=deleted, 5=failed`）、`sessions.source`（`0=用户对话, 1=定时任务`）；使用 `LEFT JOIN` 兼容默认助手（`sessions.agent_id IS NULL`）。

```sql
-- 6a. 按 run_id 查单轮终态、精确时间窗、会话状态与专家环境归属
SELECT
  r.query_id AS run_id,
  r.session_id,
  r.comp_id,
  r.user_id,
  r.execution_status,
  r.work_status,
  r.model_billing_pending,
  r.created_at AS run_started_at,
  r.updated_at AS run_updated_at,
  s.agent_id,
  a.name AS agent_name,
  a.env AS agent_env,
  s.model_id AS session_model_id,
  s.source AS session_source,
  s.status AS session_status,
  s.interrupted_at
FROM points_consumption_round r
LEFT JOIN sessions s
  ON r.session_id = s.session_id
LEFT JOIN agents a
  ON s.agent_id = a.id
WHERE r.query_id = '<run_id>'
LIMIT 20;
```

```sql
-- 6b-1. 按 session_id 汇总同会话全部轮次，定位真正报错的 run_id（防给错轮次）
SELECT
  m.run_id,
  MAX(r.execution_status) AS execution_status,
  MIN(m.created_at) AS first_msg_at,
  MAX(m.created_at) AS last_msg_at,
  COUNT(*) AS msg_rows,
  COUNT(m.tool_name) AS tool_rows,
  SUM(
    CASE
      WHEN m.tool_result IS NOT NULL AND (
        m.tool_result LIKE 'Error:%'
        OR m.tool_result LIKE '%Exit code: 1%'
        OR m.tool_result LIKE '%Exception%'
      ) THEN 1
      ELSE 0
    END
  ) AS suspected_tool_errors
FROM session_short_term_memory m
LEFT JOIN points_consumption_round r
  ON m.run_id = r.query_id
WHERE m.session_id = '<session_id>'
GROUP BY m.run_id
ORDER BY first_msg_at ASC
LIMIT 50;

-- 6b-2. 查看指定 run_id 已落库非静默工具序列与返回前缀（静默工具不落此表，须查 Langfuse）
SELECT
  id,
  role,
  tool_name,
  LEFT(tool_args, 200) AS tool_args_preview,
  CHAR_LENGTH(tool_result) AS tool_result_len,
  LEFT(tool_result, 300) AS tool_result_preview,
  created_at
FROM session_short_term_memory
WHERE run_id = '<run_id>'
  AND tool_name IS NOT NULL
ORDER BY id ASC
LIMIT 100;
```

```sql
-- 6c. 定时任务执行失败直查（当 sessions.source = 1 时优先查看 error_msg）
SELECT
  id,
  task_id,
  trigger_time,
  start_time,
  end_time,
  status,
  error_msg,
  thread_id
FROM scheduled_task_execution
WHERE thread_id = '<session_id>'
ORDER BY id DESC
LIMIT 20;
```

## 7. 线上 Skill 元数据与沙箱脚本源码只读核查

用途：排查沙箱内 `.mjs` / `.py` Skill 脚本报错时，直接从库中只读查看线上实际生效的脚本内容（非 Java Git 仓代码）。

```sql
-- 7a. 按 Skill 名称定位线上启用/已删记录（env 区分环境，scope: 0=全局 1=专家 2=公司 3=个人）
SELECT
  id,
  env,
  name,
  scope,
  agent_id,
  comp_id,
  user_id,
  status,
  deleted,
  marketplace_version,
  updated_at
FROM agent_skills
WHERE name = '<skill_name>'
ORDER BY updated_at DESC
LIMIT 20;

-- 7b. 列出 Skill 挂载的资源文件清单；INLINE 类型可直接读取 resource_content，COS 类型查看 object_key
SELECT
  id,
  resource_path,
  storage_type,
  object_key,
  byte_size,
  updated_at
FROM agent_skill_resources
WHERE id = <skill_id>
ORDER BY resource_path ASC
LIMIT 100;

SELECT
  id,
  resource_path,
  storage_type,
  resource_content
FROM agent_skill_resources
WHERE id = <skill_id>
  AND resource_path = '<resource_path>'
LIMIT 5;
```
