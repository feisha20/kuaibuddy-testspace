# KuaiBuddy 常用只读排查 SQL 速查表

> 适用目标：`dbx` MCP（连接示例：`kuaibuddy-生产`、`kuaibuddy-tkf`；默认业务库：`buddy_agent`）。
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

```sql
-- 4a. 模型价目与连接配置概况（隐藏凭据明文）
SELECT
  env,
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
  (conn_api_key IS NOT NULL AND conn_api_key <> '') AS has_api_key
FROM managed_model
WHERE env = '<env>'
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
  ON g.env = i.env AND g.group_id = i.group_id
WHERE g.env = '<env>'
ORDER BY g.group_name ASC, i.sort_order ASC
LIMIT 200;

-- 4c. 公司/专家分组绑定与环境目录元数据
SELECT env, assignment_type, target_id, group_id, revision
FROM managed_model_assignment
WHERE env = '<env>'
LIMIT 200;

SELECT env, config
FROM managed_model_catalog
WHERE env = '<env>'
LIMIT 10;
```

## 5. 共享库专家环境归属核对

用途：在生产与预生产共用 `buddy_agent` 库时，确认指定专家在 `agents` 表中的 `env` 归属（需更多列时先调 `dbx_describe_table` 检查 `agents` 表结构）。

```sql
SELECT id, name, env
FROM agents
WHERE id = '<agent_id>'
LIMIT 20;
```
