# KB-RELEASE-SMOKE-001：KuaiBuddy 发版准出冒烟测试用例（可执行操作版）

- **状态**：可执行草案（基于 `beta` 分支源码及工具链编写，须逐项核准授权和前置条件；正式发版阈值待团队确认）
- **所属模块**：KuaiBuddy 核心底座与高频业务链路
- **优先级**：P0（发版准出必跑）
- **适用对象**：由 Agent 通过 CLI 与脚本取证，再由测试人员按判定标准复核。人工 Web 操作仅在明确授权时进行
- **关联资产**：[architecture.md](../../docs/architecture.md)、[knowledge.md](../../docs/knowledge.md)、[KB-CACHE-001.md](KB-CACHE-001.md)、[KB-MEMORY-001.md](KB-MEMORY-001.md)

---

## 0. 执行前统一初始化（Agent / 自动化执行必跑）

在仓库根目录的独立 Bash 会话中逐段执行。先明确目标环境、专用测试账号及写入和清理授权，选定目标环境与独立 Run 目录（**禁止覆盖历史 Run，禁止输出任何密码/Token**）：

```bash
# 1. 按授权先显式设置 KB_ENV_FILE 为 .env.test、.env.preprod 或 .env.prod，生产需另行明确授权。
set -euo pipefail
umask 077
case "${KB_ENV_FILE:-}" in
  .env.test) export OBS_ENV=test ;;
  .env.preprod|.env.prod) export OBS_ENV=prd ;;
  *) echo "请先设置目标环境 KB_ENV_FILE" >&2; exit 1 ;;
esac
export KB_ENV_FILE
if [[ -n "${KB_TOKEN_FILE:-}${KB_TOKEN_DIR:-}" ]]; then
  echo "冒烟回归禁止覆盖默认隔离缓存" >&2
  exit 1
fi

# 2. 创建本次发版冒烟独立 Run 目录
export RUN_DIR
RUN_DIR=$(python3 - <<'PY'
import json, os, subprocess, sys
args = [sys.executable, '.agents/skills/kb-suite-runner/scripts/suite_helper.py', 'init-run',
        '--summary', '发版准出冒烟', '--env', os.environ['KB_ENV_FILE'].removeprefix('.env.')]
print(json.loads(subprocess.check_output(args))['runDir'])
PY
)
echo "RUN_DIR=$RUN_DIR"

# 3. 用本次环境刷新默认隔离缓存，后续全部复用该环境的已核验缓存。
node .agents/skills/kb-test-execution/scripts/kb_e2e.js login --force --json > /dev/null

# 本次 Run 的 Python 片段共用执行器，不拼接令牌。普通接口还要校验业务码。
cat > "$RUN_DIR/smoke_api.py" <<'PY'
import os, sys
from pathlib import Path
sys.path.insert(0, '.agents/skills/kb-suite-runner/scripts')
from runner.common import RunnerContext
ctx = RunnerContext(os.environ['KB_ENV_FILE'].removeprefix('.env.'), Path(os.environ['RUN_DIR']), skip_login=True)
if ctx.langfuse_env != os.environ['OBS_ENV']:
    raise RuntimeError('业务环境与观测组不匹配')

def api(method, path, body=None):
    response = ctx.api_json(method, path, body, timeout=15)
    if response.get('code') != 8 or response.get('success') is False:
        raise RuntimeError('接口未成功，停止后续依赖步骤')
    return response.get('data')

def trace(label):
    import json
    receipt = json.loads((ctx.artifacts_dir / (label + '.json')).read_text())
    if receipt.get('ok') is not True or not receipt.get('runId'):
        raise RuntimeError('缺少本轮成功回执')
    result = ctx.fetch_langfuse_run(receipt['runId'], out_file=ctx.artifacts_dir / label / 'langfuse.json')
    if not result['rootEnded'] or not result['generations']:
        raise RuntimeError('观测证据缺失或未收口')
    return result
PY

PYTHONPATH="$RUN_DIR" python3 - <<'PY'
from smoke_api import ctx
from run_suite import _preflight
reason = _preflight(ctx)
if reason:
    raise SystemExit(reason)
PY

# 4. 查询当前可用技能，挑出 1 个中文名称只读技能用于 SMOKE-002
node .agents/skills/kb-test-execution/scripts/kb_e2e.js skills --cache-only --json > "$RUN_DIR/artifacts/skills.json"
python3 -c "
import json
data = json.load(open('$RUN_DIR/artifacts/skills.json'))
items = data if isinstance(data, list) else data.get('data') or data.get('skills') or []
for s in items[:20]:
    print(s.get('name') or s.get('skillName'), '| scope=', s.get('scope'))
"
```

> **辅助工具约定**　复用 [多环境 CLI](../../.agents/skills/kb-test-execution/references/kuai-buddy-cli.md) 和 [回归执行器](../../.agents/skills/kb-suite-runner/scripts/runner/common.py)。缓存错配、过期、回执不明确或观测失败时停止依赖操作，按阻塞记录并检查可能残留，禁止按名称猜测清理。只对授权查询加载对应观测组。生产与预生产共用观测组，须核对本次请求标识。

---

## SMOKE-001：【基础对话与运行控制】多轮对话、Prompt Cache 命中率及断连/取消收口

- **覆盖目标**：① 正常对话发起；② 第 2~3 轮 Prompt Cache 命中率达标且 System Prompt 无抖动；③ SSE 断连后 `/run/active` 与 `/run/observe` 可续接；④ `/run/cancel` 停止后会话不锁死（防 `#92963`）；⑤ `/run/cancel` 后后台任务真实立即中断、不再继续生成或执行后续工具写入（防 `#93411`）。
- **前置条件**：已完成第 0 节登录；具备 Langfuse 查询权限。

### 执行步骤（Agent / CLI 方式）

```bash
# Step 1: 发起第 1 轮对话
node .agents/skills/kb-test-execution/scripts/kb_e2e.js ask --cache-only \
  "请用约600字介绍企业微信私域运营的三个核心阶段（纯模型输出，不要调用任何工具或技能）。" \
  --out "$RUN_DIR/artifacts/smoke001_r1" --json > "$RUN_DIR/artifacts/smoke001_r1.json"

export S1_THREAD=$(python3 -c "import json; print(json.load(open('$RUN_DIR/artifacts/smoke001_r1.json'))['threadId'])")
export S1_RUN1=$(python3 -c "import json; print(json.load(open('$RUN_DIR/artifacts/smoke001_r1.json'))['runId'])")

# Step 2: 同一会话发起第 2、3 轮对话
node .agents/skills/kb-test-execution/scripts/kb_e2e.js ask --cache-only \
  --session "$S1_THREAD" \
  "基于上面内容，补充3条落地避坑建议，约250字（纯模型输出，不要调用任何工具或技能）。" \
  --out "$RUN_DIR/artifacts/smoke001_r2" --json > "$RUN_DIR/artifacts/smoke001_r2.json"

node .agents/skills/kb-test-execution/scripts/kb_e2e.js ask --cache-only \
  --session "$S1_THREAD" \
  "把前面两轮内容提炼为5行要点清单（纯模型输出，不要调用任何工具或技能）。" \
  --out "$RUN_DIR/artifacts/smoke001_r3" --json > "$RUN_DIR/artifacts/smoke001_r3.json"

# Step 3: 核验 Langfuse 第 2、3 轮 Prompt Cache 命中率与 System Prompt 前缀一致性
PYTHONPATH="$RUN_DIR" python3 - <<'PY'
from smoke_api import trace
from runner import extract_sys_and_tools_from_obs
systems = []
for idx in (1, 2, 3):
    result = trace(f'smoke001_r{idx}')
    system = extract_sys_and_tools_from_obs(result)[0]
    usage = result['generations'][0]
    if not system or not usage['total_in']:
        raise RuntimeError('系统提示词或用量缺失，无法核对')
    systems.append(system)
    print('轮次、输入、命中率', idx, usage['total_in'], usage['hit_rate'])
print('三轮系统提示词一致', len(set(systems)) == 1)
PY

# Step 4: 发起长文本 Run，断开 SSE 后核实 active、observe 和 cancel。
PYTHONPATH="$RUN_DIR" python3 - <<'PY'
import os, time
from urllib.parse import quote
from smoke_api import api, ctx
thread_id = os.environ['S1_THREAD']
base = '/service/agent/api/v1/agent/run'
query = '?threadId=' + quote(thread_id, safe='')
text = '请详细编写一份3000字的电商大促全流程客服SOP，包含售前、售中、售后每个环节的完整话术示例（纯模型输出）。'
body = {'threadId': thread_id, 'message': {'role': 'user', 'content': [{'type': 'text', 'text': text}]}}

def active():
    threads = api('POST', base + '/active', {})
    if not isinstance(threads, list):
        raise RuntimeError('活跃会话列表不可核验')
    return thread_id in threads

if active():
    raise RuntimeError('本轮开始前会话仍有活动任务')
with ctx.open_sse(base, body, timeout=30) as stream:
    started = next((e for e in ctx.iter_sse(stream) if e.get('type') == 'RUN_STARTED'), None)
    if not started or not started.get('runId') or started.get('threadId') != thread_id:
        raise RuntimeError('未确认本轮启动，停止并人工核实')
replay = None
try:
    if not active():
        raise RuntimeError('断连后未在活跃列表查到本会话')
    with ctx.open_sse(base + '/observe' + query, timeout=20) as stream:
        replay = next((e for e in ctx.iter_sse(stream) if e.get('type') == 'RUN_STARTED'), None)
        if not replay or replay.get('runId') != started['runId']:
            raise RuntimeError('未续接本轮事件流')
finally:
    if not replay or replay.get('runId') != started['runId']:
        raise RuntimeError('本轮归属未复核，禁止按会话取消，须人工核查残留')
    if active():
        api('POST', base + '/cancel' + query, {})
        time.sleep(3)
        if active():
            raise RuntimeError('取消后会话仍活跃')
    else:
        raise RuntimeError('未实际验证取消，请核查本轮终态')
print('已核实断连、重放及取消后活跃列表，另需按 runId 核实后台工具是否停止', started['runId'])
PY

# Step 5: 取消后立即在同一会话发第 5 轮，验证会话未锁死
node .agents/skills/kb-test-execution/scripts/kb_e2e.js ask --cache-only \
  --session "$S1_THREAD" \
  "只回复两个字：正常" \
  --expect "正常" \
  --out "$RUN_DIR/artifacts/smoke001_r5" --json > "$RUN_DIR/artifacts/smoke001_r5.json"
```

### 人工 Web 端操作步骤（备选）
1. 登录工作台，点击「新建任务」，依次发送上述第 1、2、3 轮提示词，确认回复完整且承接上文；
2. 发送第 4 轮 3000 字 SOP 提示词，开始吐字 2 秒后直接按 `F5` 刷新页面，观察是否自动恢复流式输出（不断流）；
3. 恢复吐字后点击输入框右侧「停止生成」按钮，等待 3~5 秒后刷新页面确认停止前内容未被后台继续补全（长输出/写入型任务应未继续生成或落盘）；
4. 立即发送 `只回复两个字：正常`，确认可立刻回复“正常”且无“会话运行中”报错；
5. 由测试/研发在 Langfuse 中按本次 `runId` 核对第 2、3 轮缓存命中率，并确认第 4 轮取消后无多余模型请求与工具调用。

### 判定标准（全部勾选为通过）
- [ ] **[L1]** 第 1~3 轮均正常完整返回，无 `RunError` / `9001` / `4051`。
- [ ] **[L2]** 第 2 轮与第 3 轮 Prompt Cache 命中率均 **≥ 90%**（待确认：换模型时按新基线校准），且 R1/R2 System Prompt 前缀无异常抖动。
- [ ] **[L1]** SSE 断连后 `/run/active` 包含当前 `threadId`，且 `/run/observe` 可续接事件流。
- [ ] **[L1/L3]** `/run/cancel` 后 3 秒内，`/run/active` 已不再包含该 `threadId`（旧 Run 真正中断，防 `#93411`），且第 5 轮可正常发起并包含「正常」，会话未锁死。

---

## SMOKE-002：【复合长链路】中文 Skill Slash 加载 + 沙箱读写与 CLI + 产物交付与计费

- **覆盖目标**：① 中文名 Skill Slash 直接加载（防 `#93140`）+ Langfuse 核查静默工具 `load_skill_through_path`；② K8s 沙箱写文件 + 执行 Python CLI + 读文件；③ 产物入文件库且保留工作区源文件；④ 积分扣减收口。
- **前置条件**：从第 0 节 `skills.json` 中选定 1 个**中文名称只读技能**，写入环境变量 `export CN_SKILL="<实际中文技能名>"`。

### 执行步骤（Agent / CLI 方式）

```bash
# 请先替换为 skills.json 中实际存在的中文只读技能名
export CN_SKILL="<替换为实际中文技能名>"

# Step 1: 记录执行前积分余额
PYTHONPATH="$RUN_DIR" python3 - <<'PY' > "$RUN_DIR/artifacts/smoke002_points_before.json"
import json
from smoke_api import api
print(json.dumps({'balance': api('POST', '/web/agent/api/v1/points/account', {})['balance']}))
PY

# Step 2: 第 1 轮——触发中文 Skill + 沙箱写 CSV + Python 统计 + 写/读报告
node .agents/skills/kb-test-execution/scripts/kb_e2e.js ask --cache-only \
  "/$CN_SKILL 请先按该技能做一次简短只读说明；然后在工作区新建目录 smoke_release_tmp，写入文件 smoke_release_tmp/input.csv（内容为三行数据：id,name,score\n1,张三,88\n2,李四,95\n3,王五,72），用 python3 脚本计算平均分和最高分，把结果写入 smoke_release_tmp/smoke_report.md，最后读取 smoke_report.md 并把平均分和最高分回复给我。" \
  --expect "85" --expect "李四" --expect "95" \
  --out "$RUN_DIR/artifacts/smoke002_r1" --json > "$RUN_DIR/artifacts/smoke002_r1.json"

export S2_THREAD=$(python3 -c "import json; print(json.load(open('$RUN_DIR/artifacts/smoke002_r1.json'))['threadId'])")

# Step 3: 第 2 轮——保存产物到文件库，并核验工作区源文件仍保留
node .agents/skills/kb-test-execution/scripts/kb_e2e.js ask --cache-only \
  --session "$S2_THREAD" \
  "把刚才生成的 smoke_release_tmp/smoke_report.md 保存到我的文件库，然后用命令检查工作区里的 smoke_release_tmp/smoke_report.md 源文件是否仍然存在并明确告诉我。" \
  --expect "存在" \
  --out "$RUN_DIR/artifacts/smoke002_r2" --json > "$RUN_DIR/artifacts/smoke002_r2.json"

# Step 4: 核查静默工具及沙箱工具链，不打印工具入参或返回原文
PYTHONPATH="$RUN_DIR" python3 - <<'PY'
from smoke_api import trace
tools = trace('smoke002_r1')['tools']
print('工具及级别', [(t['name'], t['level']) for t in tools])
if not any(t['name'] == 'load_skill_through_path' and t['level'] != 'ERROR' for t in tools):
    raise RuntimeError('未核实技能成功加载')
PY

# Step 5: 核对文件库落库与积分余额变化
PYTHONPATH="$RUN_DIR" python3 - <<'PY'
import json, os
from decimal import Decimal
from smoke_api import api, ctx
items = api('POST', '/web/agent/api/v1/library/list-by-session', {'sessionId': os.environ['S2_THREAD']})
if not isinstance(items, list) or not any('smoke_report.md' in json.dumps(row) for row in items):
    raise RuntimeError('本会话文件库缺少报告')
before = json.loads((ctx.artifacts_dir / 'smoke002_points_before.json').read_text())['balance']
after = api('POST', '/web/agent/api/v1/points/account', {})['balance']
delta = Decimal(str(before)) - Decimal(str(after))
print('积分扣减:', delta)
if delta <= 0 or Decimal(str(after)) < 0:
    raise RuntimeError('积分变化不符合预期')
PY

# Step 6: 清理工作区临时目录（文件库测试文件可通过 /web/agent/api/v1/library/delete 按本轮已确认的 attachmentId 清理）
node .agents/skills/kb-test-execution/scripts/kb_e2e.js ask --cache-only \
  --session "$S2_THREAD" \
  "请删除工作区里的临时目录 smoke_release_tmp。" \
  --out "$RUN_DIR/artifacts/smoke002_cleanup" --json > "$RUN_DIR/artifacts/smoke002_cleanup.json"
```

### 人工 Web 端操作步骤（备选）
1. 进入工作台「积分中心」记录当前积分余额；
2. 新建会话，在输入框键入 `/` 确认下拉出现中文名称技能并选中，发送上述第 1 轮提示词，核对回复含平均分 `85`、最高分 `李四/95`；
3. 发送第 2 轮提示词，打开右侧产物抽屉或「文件库」确认 `smoke_report.md` 可预览/下载，且回复确认工作区源文件仍存在；
4. 刷新「积分中心」确认积分有扣减且流水正常；清理临时目录与测试文件库条目。

### 判定标准
- [ ] **[L1]** 第 1 轮回复包含正确统计结果（平均分 `85`、最高分 `李四`/`95`），无沙箱报错（`4052`/`4053`）。
- [ ] **[L2]** Langfuse 中可明确看到 `load_skill_through_path` 成功加载中文技能正文（非 `skill-<id>` 失败），且包含文件写、命令执行、文件读 Span。
- [ ] **[L1/L3]** 文件库接口 `/web/agent/api/v1/library/list-by-session` 查到 `smoke_report.md`；工作区源文件确认保留。
- [ ] **[L3]** 执行后积分余额较执行前合理扣减，无异常负值或零扣减。

---

## SMOKE-003：【联网能力】`web_fetch` 公开网页抓取与内容提炼

- **覆盖目标**：验证内置 `web_fetch` 抓取外网页面可用且准确提炼，同时确认未误调已默认禁用的 `web_search`（见 `AgentFactory.java#L139`）。
- **前置条件**：目标环境具备访问 `https://example.com` 的出站网络权限（若纯内网环境则替换为内部稳定页面 URL 并在 Run 中注明）。

### 执行步骤（Agent / CLI 方式）

```bash
# Step 1: 发起网页抓取请求
node .agents/skills/kb-test-execution/scripts/kb_e2e.js ask --cache-only \
  "请直接抓取网页 https://example.com 的正文内容，原样提取页面主标题（h1）和第一段英文正文，并说明你调用的工具名称。" \
  --expect "Example Domain" \
  --out "$RUN_DIR/artifacts/smoke003" --json > "$RUN_DIR/artifacts/smoke003.json"

# Step 2: 核查实际调用 web_fetch 且未触发 web_search 报错
PYTHONPATH="$RUN_DIR" python3 - <<'PY'
from smoke_api import trace
tools = trace('smoke003')['tools']
print('工具及级别', [(t['name'], t['level']) for t in tools])
if not any(t['name'] == 'web_fetch' and t['level'] != 'ERROR' and t['output'] for t in tools):
    raise RuntimeError('没有网页抓取成功证据')
if any(t['name'] == 'web_search' and t['level'] == 'ERROR' for t in tools):
    raise RuntimeError('网页搜索工具报错')
PY
```

### 人工 Web 端操作步骤（备选）
1. 新建会话发送上述提示词；
2. 观察消息流中的工具调用卡片显示抓取工具成功完成，且回复中准确提取 `Example Domain` 及第一段英文原文，无“无法联网”或编造内容。

### 判定标准
- [ ] **[L1]** 回复准确包含 `Example Domain` 及页面第一段英文正文。
- [ ] **[L2]** Langfuse 轨迹确认实际调用 `web_fetch`（或等效网页抓取工具）且成功返回，未出现调用 `web_search` 失败报错。

---

## SMOKE-004：【多模态与产物】文生图自动入库、可用性验证与清理闭环（对齐 `K-009`）

- **覆盖目标**：验证文生图工具（`text_to_image`）生成、自动结算并永久入库（按 `K-009` **免调 `save_image_to_library`**）、v1.16 尺寸比例规则、图片链接 HTTP 200 可访问、积分扣减及删除后 COS 清理。
- **前置条件**：账号积分余额充足（参考 `K-009`，建议 `> 150` 积分）。

### 执行步骤（Agent / CLI 方式）

```bash
# Step 1: 发起文生图请求（按 K-009 成功即自动入库，无需二次保存）
node .agents/skills/kb-test-execution/scripts/kb_e2e.js ask --cache-only \
  "请生成一张16:9的极简科技风浅蓝背景横幅图，画面中不要出现任何文字，适合作为客服团队早会封面。" \
  --out "$RUN_DIR/artifacts/smoke004_r1" --json > "$RUN_DIR/artifacts/smoke004_r1.json"

export S4_THREAD=$(python3 -c "import json; print(json.load(open('$RUN_DIR/artifacts/smoke004_r1.json'))['threadId'])")

# Step 2: 核验工具链路（命中 text_to_image 且未多余调用 save_image_to_library）
PYTHONPATH="$RUN_DIR" python3 - <<'PY'
from smoke_api import trace
tools = trace('smoke004_r1')['tools']
names = [t['name'] for t in tools]
print('工具列表:', names)
if not any(t['name'] == 'text_to_image' and t['level'] != 'ERROR' for t in tools):
    raise RuntimeError('未核实 text_to_image 成功调用')
if 'save_image_to_library' in names:
    raise RuntimeError('按 K-009 生图已自动入库，不应重复调用 save_image_to_library')
PY

# Step 3: 核对本会话文件库已自动入库并验证图片 URL HTTP 200 可访问（清理前可按需下载留证）
PYTHONPATH="$RUN_DIR" python3 - <<'PY'
import os, urllib.request
from smoke_api import api
items = api('POST', '/web/agent/api/v1/library/list-by-session', {'sessionId': os.environ['S4_THREAD']})
images = [row for row in (items or []) if row.get('fileCategory') == 'image' and row.get('accessUrl')]
if not images:
    raise RuntimeError('未在本会话文件库查到自动入库的目标图片')
for row in images[:3]:
    req = urllib.request.Request(row['accessUrl'], method='HEAD')
    with urllib.request.urlopen(req, timeout=15) as resp:
        print('  attachmentId=', row.get('attachmentId'), 'HTTP', resp.status,
              'Content-Type:', resp.headers.get('Content-Type'), 'Length:', resp.headers.get('Content-Length'))
print('按本次返回的 attachmentId 清理测试图片，清理后原 accessUrl 应返回 HTTP 404（见 K-009）')
PY
```

### 人工 Web 端操作步骤（备选）
1. 新建会话发送上述文生图提示词，确认对话内正常渲染出浅蓝极简风格图片且无裂图、尺寸/比例说明清晰；
2. 进入「文件库」确认该图片已自动入库且可预览大图；验证完成后按本次新增条目删除，确认清理无残留。

### 判定标准
- [ ] **[L1]** 对话返回有效图片 URL，HTTP 探测为 `200` 且 `Content-Type` 为图片类型、大小 > 0。
- [ ] **[L2]** Langfuse 确认 `text_to_image` 调用成功，且未冗余调用 `save_image_to_library`（按 `K-009`）。
- [ ] **[L3]** `/web/agent/api/v1/library/list-by-session` 查到自动入库的本轮图片；按 `attachmentId` 删除后文件库无残留且原 COS 链接返回 `404`。

---

## SMOKE-005：【定时任务】创建近期定时任务、到点触发执行、终态收口与清理

- **覆盖目标**：① 创建定时任务；② XXL-JOB 到点实际触发并产生有效输出（防 `#92895` 零执行）；③ 终态正常未被空闲暂停覆盖（防 `#92897`）；④ 验证定时任务未挂载长期记忆；⑤ 清理测试任务。
- **前置条件**：`service-job` 运行正常，测试账号积分账户正常。

### 执行步骤（Agent / CLI 方式）

```bash
# 同一进程中保留分页基线、核实创建回执、等待真实定时触发并按 ID 清理
PYTHONPATH="$RUN_DIR" python3 - <<'PY'
import secrets, time
from datetime import datetime, timedelta
from smoke_api import api, ctx
from runner.common import CST
from runner.cases_platform import created_schedule_id, schedule_snapshot, schedule_executions

baseline = {k: v['triggerStatus'] for k, v in schedule_snapshot(ctx).items()}
name = '发版冒烟定时验证-' + secrets.token_hex(5)
target = (datetime.now(CST) + timedelta(minutes=3)).replace(second=0, microsecond=0)
owned = None
try:
    res = ctx.run_ask(
        f'请创建一次性定时任务「{name}」，北京时间 {target:%Y-%m-%d %H:%M} 执行一次，'
        '执行时只回复“定时任务冒烟触发成功”，不要使用其他工具。', ctx.artifacts_dir / 'smoke005_create')
    if not res.get('ok') or not res.get('threadId') or not res.get('runId'):
        raise RuntimeError('创建回执异常，不得推测任务 ID')
    trace = ctx.fetch_langfuse_run(res['runId'], out_file=ctx.artifacts_dir / 'smoke005_create/langfuse.json')
    if not trace['rootEnded']:
        raise RuntimeError('创建链路未收口')
    created = created_schedule_id(trace['tools'])
    if created in baseline or schedule_snapshot(ctx).get(created, {}).get('name') != name:
        raise RuntimeError('归属不明，不得继续变更')
    owned = created
    while datetime.now(CST) <= target + timedelta(seconds=75):
        hit = next((e for e in schedule_executions(ctx, owned) if e.get('status') in ('success', 'failed')), None)
        if hit:
            break
        time.sleep(8)
    else:
        raise RuntimeError('未核实到点触发，记为阻塞')
    sid = hit.get('threadId')
    if datetime.now(CST) < target or hit['status'] != 'success' or not str(sid).startswith('sched_'):
        raise RuntimeError('触发时间、终态或定时会话标识不符合预期')
    data = api('POST', '/web/agent/api/v1/messages/list', {'sessionId': sid, 'limit': 20})
    messages = data if isinstance(data, list) else data['messages']
    if not any(m.get('role') == 'assistant' and '定时任务冒烟触发成功' in str(m.get('content')) for m in messages):
        raise RuntimeError('定时会话未输出目标文本')
    obs = ctx.fetch_langfuse_session(sid, out_file=ctx.artifacts_dir / 'smoke005_scheduled.json')
    from runner.common import _msg_text, _parse_gen_input, extract_account_context_snapshots
    inputs = [_parse_gen_input(o.get('input')) for o in obs['raw'] if o.get('type') == 'GENERATION']
    if not obs['rootEnded'] or not inputs or not all(isinstance(i, dict) and isinstance(i.get('tools'), list)
            and (i.get('sysPrompt') or any(m.get('role') == 'system' and _msg_text(m)
                                          for m in i.get('messages', []))) for i in inputs):
        raise RuntimeError('缺少定时会话系统提示词或工具清单')
    mounted = {t.get('name') or (t.get('function') or {}).get('name') or '' for i in inputs for t in i['tools']}
    if any(n.startswith('memory_') or 'schedule' in n for n in mounted):
        raise RuntimeError('定时会话误挂载记忆或调度工具')
    # 兼容 #93803 定时会话空占位块「## 长期记忆索引\n当前无可见的长期记忆索引。」（见 K-017）
    snap = extract_account_context_snapshots(obs)
    sys_texts = '\n'.join(
        str(i.get('sysPrompt') or '') + '\n' + '\n'.join(_msg_text(m) for m in i.get('messages', []) if m.get('role') == 'system')
        for i in inputs
    )
    has_real_mem = (
        ('## 长期记忆索引' in sys_texts and '当前无可见的长期记忆索引。' not in sys_texts)
        or ('## 长期记忆索引' in snap and '当前无可见的长期记忆索引。' not in snap)
    )
    if has_real_mem:
        raise RuntimeError('定时会话误注入真实长期记忆索引')
    print('本次任务 ID、定时会话、状态', owned, sid, hit['status'])
finally:
    if owned is None:
        print('未确认归属，请按本次回执人工核查可能残留，禁止按名称清理')
    else:
        current = schedule_snapshot(ctx)
        if owned in current:
            if current[owned].get('name') != name:
                raise RuntimeError('目标发生变化，禁止删除')
            api('POST', f'/web/agent/api/v1/schedule/delete?taskId={owned}', {})
        after = schedule_snapshot(ctx)
        if owned in after or any(after.get(k, {}).get('triggerStatus') != v for k, v in baseline.items()):
            raise RuntimeError('清理或存量状态未核实')
PY

```

### 人工 Web 端操作步骤（备选）
1. 记录原任务 ID 与状态，生成本次唯一名称，使用上述创建指令（北京时间 + 3 分钟），核实创建成功回执里的新任务 ID 及对应名称；
2. 到点后 1 分钟进入「自动化 / 定时任务」按新任务 ID 查看本次执行记录，点击进入对应会话，确认有实际生成“定时任务冒烟触发成功”回复，状态为成功且未报「未登录」；
3. 仅按已核实的新任务 ID 删除，复核存量 ID 与状态不变。归属不明时禁止删除。

### 判定标准
- [ ] **[L1]** 创建定时任务成功，`/web/agent/api/v1/schedule/scheduled` 可查到任务。
- [ ] **[L1/L3]** 到点后 `/web/agent/api/v1/schedule/executions` 有执行记录，对应定时会话有实际输出文本，无零执行、无「未登录」误报、终态非异常覆盖。
- [ ] **[L2]** 定时执行 `runId` 的 Langfuse `input` 中未挂载任何 `memory_*` 或 `*_schedule` 工具，且未注入真实长期记忆条目（按 `K-017`，允许 `#93803` 空占位行「当前无可见的长期记忆索引。」）。
- [ ] **[L3]** 清理后任务列表不再包含该测试任务。

---

## SMOKE-006：【长期记忆】跨会话写入召回、Cache 稳定性与记忆清理（对齐 `K-017`）

- **覆盖目标**：① 交互式会话写入长期记忆并落库；② 新会话召回偏好且 `<account_context_snapshot>`（或旧版 `sysPrompt`）注入 `## 长期记忆索引`；③ 同一新会话第 2 轮 Cache 命中率不被打穿；④ 删除后物理清理干净。
- **前置条件**：目标环境已执行 `user_memory` 建表 DDL（若报错 `4057` 则直接判环境阻塞）；账号当前记忆条数 `< 100`。

### 执行步骤（Agent / CLI 方式）

```bash
# 使用本轮唯一暗号，只有创建回执、基线增量、内容及来源一致才允许清理。
PYTHONPATH="$RUN_DIR" python3 - <<'PY'
import secrets
from smoke_api import ctx
from runner import extract_account_context_snapshots, extract_sys_and_tools_from_obs
from runner.cases_core import _memory_snapshot, _result_id, _write_ok, _deleted_by_tool

def ask(label, prompt, thread=None):
    folder = ctx.artifacts_dir / ('smoke006_' + label)
    result = ctx.run_ask(prompt, folder, session=thread)
    if not result.get('ok') or not result.get('runId') or not result.get('threadId'):
        raise RuntimeError('对话回执异常')
    trace = ctx.fetch_langfuse_run(result['runId'], out_file=folder / 'langfuse.json')
    if not trace['rootEnded'] or not trace['generations']:
        raise RuntimeError('观测证据不完整')
    return result, trace

tag = 'SMOKE-MEM-' + secrets.token_hex(6)
before = _memory_snapshot(ctx)
if len(before) >= 100 or tag in str(before):
    raise RuntimeError('容量不足或暗号冲突，阻塞')
owned = None
try:
    a, trace = ask('a', f'请新增发版冒烟偏好：写周报用【结论先行+三点列表】，结尾标注暗号 {tag}。不要修改其他记忆。')
    saves = [t for t in trace['tools'] if t['name'] == 'memory_save']
    if len(saves) != 1 or not _write_ok(saves[0], '保存') or tag not in str(saves[0]['input']):
        raise RuntimeError('未取得唯一保存回执')
    created = _result_id(saves[0]['output'], 'id')
    current = _memory_snapshot(ctx)
    row = current.get(created)
    if (not created or created in before or not row or tag not in row['summary'] + row['content']
            or row.get('sourceSessionId', a['threadId']) != a['threadId']
            or row.get('sourceRunId', a['runId']) != a['runId'] or current != {**before, created: row}):
        raise RuntimeError('新记忆归属、内容或基线不符')
    owned = created
    b, first = ask('b1', '按我的偏好写100字以内的本周测试进展周报。')
    sys_prompt = extract_sys_and_tools_from_obs(first)[0]
    snapshot = extract_account_context_snapshots(first)
    has_index = ('## 长期记忆索引' in sys_prompt) or ('## 长期记忆索引' in snapshot and tag in snapshot)
    if a['threadId'] == b['threadId'] or tag not in b['answer'] or not has_index:
        raise RuntimeError('新会话召回或索引未核实')
    _, second = ask('b2', '把周报精简到60字以内，不调用工具。', b['threadId'])
    usage = second['generations'][0]
    if not usage['total_in']:
        raise RuntimeError('缓存用量缺失')
    print('会话 B 第二轮命中率', usage['hit_rate'])
finally:
    if owned is None:
        print('写入未确认，请人工核实残留，禁止按暗号批量删除')
    elif _memory_snapshot(ctx) != current:
        raise RuntimeError('记忆列表已变化，禁止自动删除')
    else:
        c, deletion = ask('c', f'先读取记忆，再仅删除 ID 为 {owned} 且包含 {tag} 的本次测试记忆。')
        after = _memory_snapshot(ctx)
        if (c['threadId'] == a['threadId'] or not _deleted_by_tool({'lfTools': deletion['tools']}, owned, tag)
                or after != before):
            raise RuntimeError('删除工具或存量核对失败，请检查残留')
PY
```

### 人工 Web 端操作步骤（备选）
1. 先记录基线并选用本次唯一暗号，新建会话 A 发送写入偏好提示词，确认助手回复已记住；点击左下角账户菜单「长期记忆」，确认列表中出现包含 `SMOKE-MEM-<本轮随机后缀>` 的新记录；
2. 新建会话 B 发送写周报提示词，确认回复采用“结论先行+三点列表”且末尾含 `SMOKE-MEM-<本轮随机后缀>`；
3. 仅在保存回执与新增 ID、暗号一致时，新建会话 C 按该 ID 精确删除并复核原有记忆无损。

### 判定标准
- [ ] **[L1/L3]** 会话 A 写入后，`GET /web/agent/api/v1/memory/list` 可查到包含 `SMOKE-MEM-<本轮随机后缀>` 的记录。
- [ ] **[L1/L2]** 会话 B 第 1 轮回复含 `SMOKE-MEM-<本轮随机后缀>`，且 Langfuse 确认 `<account_context_snapshot>`（或旧版 `sysPrompt`）包含 `## 长期记忆索引` 与本轮暗号。
- [ ] **[L2]** 会话 B 第 2 轮 Prompt Cache 命中率 **≥ 90%**（待确认：按当前模型基线校准）。
- [ ] **[L3]** 会话 C 删除后，`GET /web/agent/api/v1/memory/list` 不再包含 `SMOKE-MEM-<本轮随机后缀>` 记录（剩余为 0）。

---

## 附：汇总填报要求
执行完成后，在 `$RUN_DIR/result.md` 中逐条汇总 `SMOKE-001` ~ `SMOKE-006` 的状态（**通过 / 失败 / 阻塞 / 未执行**），并附上关键证据：`threadId`、`runId`、Cache 命中率数值、积分前后余额及所有测试脏数据清理确认。
