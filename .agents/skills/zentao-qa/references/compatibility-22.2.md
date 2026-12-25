# 禅道22.2兼容记录

核实日期为 2026-10-19，后续补充于 2026-11-12。版本 22.2 由用户提供，工具未从服务端独立检测。以下为脱敏后的历史兼容结论，适用范围限当时的实例、账号权限和测试对象。新实例须重新核实权限、配置、字段和通知行为。

## 实现依据

- 官方22.2标签：`zentaopms_22.2_20260527`。
- 测试任务原生父子关系依据[22.2任务表单](https://github.com/easysoft/zentaopms/blob/zentaopms_22.2_20260527/module/task/config/form.php)的parent字段和[任务模型](https://github.com/easysoft/zentaopms/blob/zentaopms_22.2_20260527/module/task/model.php)的updateParent逻辑。使用POST v2/tasks传入parent，回读子任务parent和父任务isParent，不通过任务描述模拟关联。
- 启动任务使用PUT v2/tasks/{id}/start。[22.2任务数据处理](https://github.com/easysoft/zentaopms/blob/zentaopms_22.2_20260527/module/task/zen.php)的buildTaskForStart明确将left=0的单人任务直接置为done，因此工具要求用户确认正数剩余工时，不凭空填入工时，也不把开始误操作为完成。
- [官方22.2执行结果实现](https://github.com/easysoft/zentaopms/blob/zentaopms_22.2_20260527/api/v1/entries/testresults.php)：结果读取和新增使用v1；testtask和version是查询参数，请求体steps包含result/real，步骤按顺序映射。
- [官方22.2测试单详情实现](https://github.com/easysoft/zentaopms/blob/zentaopms_22.2_20260527/api/v1/entries/testtask.php)：用例执行条目随详情返回，使用page/limit分页。
- [官方22.2关联用例控制器](https://github.com/easysoft/zentaopms/blob/zentaopms_22.2_20260527/module/testtask/control.php)：linkCase和batchRun为控制器动作，经v2动态路由调用，并非官方OpenAPI登记接口。关联使用PUT v2/testtasks/{id}/linkCase，表单case/version为对应数组；模型使用replace，因此工具在提交前排除已有关联，避免覆盖执行条目。整体报告使用PUT v2/testtasks/batchRun，查询参数依次为productID、orderBy、from=testtask、testtaskID；22.2写路由按位置映射参数，不能随意交换顺序。batchRun的results独立保存整体结果，steps可用空字符串保留步骤未知状态，reals保存来源说明。
- [官方SDK](https://github.com/easysoft/zentao-api)：仅用于核对API定义。MVP无SDK运行依赖，未采用22.5新增的用例模块等接口。
- [官方22.2 API路由](https://github.com/easysoft/zentaopms/blob/zentaopms_22.2_20260527/framework/api/router.class.php)：编辑操作会从原表单补齐省略字段；工具提交明确变更，并在提交前核对修改时间。该检查不是服务端原子条件更新，无法完全消除检查后发生的并发写入。
- 用例评审依据上述22.2动态路由及[官方testcase控制器](https://github.com/easysoft/zentaopms/blob/zentaopms_22.2_20260527/module/testcase/control.php)的review方法，使用 `PUT /testcases/{id}/review`；[表单](https://github.com/easysoft/zentaopms/blob/zentaopms_22.2_20260527/module/testcase/config/form.php)接收result/reviewedBy/comment，[数据处理](https://github.com/easysoft/zentaopms/blob/zentaopms_22.2_20260527/module/testcase/zen.php)将pass映射为normal并写入评审日期，[模型](https://github.com/easysoft/zentaopms/blob/zentaopms_22.2_20260527/module/testcase/model.php)记录Reviewed操作。这是源码核实的动态动作，不是官方OpenAPI清单中的已登记接口。

## 能力与验证层次

2026-11-12 新增 `bug.close`：依据官方22.2 [Bug控制器close](https://github.com/easysoft/zentaopms/blob/zentaopms_22.2_20260527/module/bug/control.php)、[关闭表单](https://github.com/easysoft/zentaopms/blob/zentaopms_22.2_20260527/module/bug/config/form.php)及[Bug模型close](https://github.com/easysoft/zentaopms/blob/zentaopms_22.2_20260527/module/bug/model.php)，经v2动态路由调用 `PUT /bugs/{id}/close`，仅发送comment。表单默认写入closed状态、confirmed=1、当前账号及关闭时间；模型记录Closed历史并将assignedTo设为closed。工具锁定原状态、需求和修改时间，回读关闭元数据并核对原解决字段等。初期仅核对源码及合成测试，后续实机已验证 active 状态 Bug 的关闭。回读确认 status、assignedTo 均为 closed，closedBy 和 closedDate 有效，关联需求、解决字段、优先级、严重程度和类型未变。未验证其他权限、resolved 状态或通知送达，关闭操作本身不证明产品修复。

| 能力 | 适配接口 | 历史验证范围 |
|---|---|---|
| 登录 | POST v2/users/login | 已成功，Token不输出 |
| 产品、项目 | GET v2/products、projects | 已成功 |
| 冲刺列表 | GET v2/projects/{id}/executions | 已成功 |
| 冲刺需求 | GET v2/executions/{id}/stories | 已成功，已检查空集合与非空清单、完整分页 |
| 需求正文与验收标准 | GET v2/stories/{id} | 已成功，spec/verify字段均可读取 |
| 用例列表和详情 | GET v2/{scope}/{id}/testcases、testcases/{id} | 已成功 |
| 测试单列表 | GET v2/{scope}/{id}/testtasks | 已成功 |
| 测试单及用例执行条目 | GET v1/testtasks/{id} | 已成功 |
| 用例执行历史 | GET v1/testcases/{id}/results | 已成功 |
| Bug详情和修改时间 | GET v2/bugs/{id} | 已成功 |
| 构建列表 | GET v2/executions/{id}/builds | 已成功，已检查空集合响应 |
| 新增用例 | POST v2/testcases | 已按用户要求新增两条用例并回读通过 |
| 用例评审通过 | PUT v2/testcases/{id}/review | 已按用户确认，将新增两条用例正式评审通过并回读状态、评审人和日期 |
| 冲刺测试主子任务创建 | POST v2/tasks，子任务传parent | 已按用户要求创建主任务与需求子任务，回读parent及isParent正确 |
| 启动叶子测试任务 | PUT v2/tasks/{id}/start | 实机确认子任务与主任务均进入 doing，剩余工时联动，已有消耗保持不变 |
| 测试单创建 | POST v2/testtasks | 仅本地模拟，未验证实机写入 |
| 编辑 Bug 描述 | PUT v2/bugs/{id} | 已按实例默认模板更新正文并回读 |
| Bug 创建及创建时指派 | POST v2/bugs | 已用模拟缺陷核验指派、责任人、标签、需求及构建关联 |
| 新增逐步执行结果 | POST v1/testcases/{id}/results | 已回读四步模拟结果及实际情况，非 JSON 响应经只读核实恢复账本，未重发 |
| 测试单追加关联用例 | PUT v2/testtasks/{id}/linkCase | 已回读新增执行条目，原条目和历史结果保留 |
| 用户整体结果报告 | PUT v2/testtasks/batchRun | 实机保存模拟整例失败，步骤结果留空 |
| 删除任务 | DELETE v2/tasks/{id} | 实机按「先子后父」删除冲刺 884 的 42 条已关闭任务（39 devel / 2 misc / 1 test，13 父 + 29 子），全部 verified 并全量核对剩余集合一致 |
| 读取 Bug 操作历史/备注 | GET v2/bugs/{id}（`actions` 字段） | 实机已核验 `#94193` 的 `actions` 列表含 `id`/`objectType`/`objectID`/`actor`/`action`/`date`/`comment` |
| Bug 添加备注 | POST v2/actions/comment | 实机已在 `#94193` 写入结构化 HTML 备注（`actionId=15531298`，`action=commented`），回读正文一致且原字段与 `lastEditedDate` 未变 |

## Bug 添加备注（`bug.comment`）实机与源码核实（2026-12-22）

- **接口与参数顺序依据**：`zentaopms_22.2_20260527` 的 `module/action/control.php::comment(string $objectType, int $objectID)` 原生支持 `RUN_MODE == 'api'` 并返回 `{"status":"success","data":<actionID>}`；经 `framework/api/router.class.php::routeV2` + `setParams` 按位置映射参数，必须以有序查询参数 `params=[('objectType', 'bug'), ('objectID', bugID)]` 发送 `POST /api.php/v2/actions/comment`，请求体为 `{"comment": "..."}`。
- **回读与防篡改**：复用 `GET /api.php/v2/bugs/{id}` 返回的 `actions`（兼容 `list` 与 `dict` 两种形态），按 `actionID` 精确核验 `objectType=bug`、`objectID`、`action=commented`、`actor`、`date` 及备注正文，并断言原 Bug 的 `status`/`story`/`assignedTo`/`pri`/`severity`/`type` 未变化。实机 `#94193` 验证通过（`actionId=15531298`，`actor=linjt`，`date=2026-12-22 18:34:10`，`lastEditedDate` 保持 `2026-12-22 18:12:36` 不变）。
- **富文本白名单避坑**：22.2 `config/config.php` 第 169 行 `$config->allowedTags` 包含 `<p>`、`<span>`、`<strong>`、`<ul>`、`<ol>`、`<li>`、`<br>`、`<a>`、`<pre>` 等，**不含 `<code>`**；备注中若使用 `<code>` 会被服务端 HTMLPurifier 剥离并触发回读 `VERIFY_FAILED`。另将 `normalized_bug_steps` 放宽至同时归一化相邻开/闭块标签间的纯空白（不影响段内文字与空格）。
- **未验证边界**：未在其他对象类型（`task`/`story`/`testcase`）或 `resolved`/`closed` 状态 Bug 上做实机写入验证；未验证备注附件上传与编辑备注（`editComment`）。

## 任务删除（`task.delete`）实机与源码核实（2026-12-21）

- **为何禁用 API v1**：`zentaopms_22.2_20260527` 的 `api/v1/entries/task.php::delete($taskID)` 仍调用 `$control->delete(0, $taskID, 'true')`，与同版本 `module/task/control.php::delete(int $taskID, string $from = '')` 签名不匹配；v2 路由 `DELETE /api.php/v2/tasks/{id}`（请求体 `{}`）经 `checkPriv()` 与 `checkAccess()` 直接映射至 `task::delete`，并返回 `{"status":"success",...}`。
- **防级联保护**：`task::delete` 在服务端若遇到 `isParent=1` 会静默级联删掉所有子任务，因此 `zentao_qa.py` 在 `preflight` 拒绝删除仍为父节点或含未删子任务的任务，强制先子后父显式删除。
- **删后回读双口径**：实机确认公司实例在软删任务后调用 `GET /api.php/v2/tasks/{id}` 会返回 `BUSINESS_ERROR`（`Task does not exist.`），而非返回 `deleted="1"` 的详情对象。工具同时兼容 `deleted="1"`（`detail_deleted_flag`）和「详情报不存在且所属冲刺全量列表 `complete=true` 中已消失」（`not_found_and_absent_from_execution`）；遇到无关 `BUSINESS_ERROR` 或仍在列表中的情形均不放行。
- **父任务联动实测**：删除仍有剩余子任务的子节点时，服务端会更新父任务 `lastEditedBy`/`lastEditedDate`；删除最后一个子节点后，13 个父任务 `isParent` 均自动清零为 `0`（仅 1 个子节点的 3 个父任务未触发 `computeWorkingHours`，保持原 `lastEditedDate`；多子节点的 10 个父任务均更新了 `lastEditedDate`）。因此删父任务前必须重新读取父任务。
- **未验证边界**：未在含工时消耗（`consumed>0`）、关联需求（`story>0`）或进行中（`doing`）任务上实测删除；未验证后台回收站还原操作。

## 实例差异与复核要点

### 连接与凭据

- v2 `/testtasks` 无范围列表曾返回控制器风格的 tasks 等字段，与标准 testtasks 契约不同。工具要求指定 product、project 或 execution 范围。
- 当时仅直连 HTTP 成功，HTTPS 与代理路径未验证可用。连接方案依实例而定，按实际传输方式记录。
- 实机验证账号密码登录，失效 Token 触发 HTTP 401 后自动登录一次并重试只读产品查询。未以真实业务写请求验证续期。离线测试覆盖错误密码停止、凭据范围隔离和写请求不重发。

### 评审与任务

- 评审接口省略 reviewedDate 时返回日期校验错误，应显式发送 YYYY-MM-DD。首次失败后先核对待评审状态、空评审字段和无 Reviewed 历史，确认未生效后再恢复本地状态。成功后回读状态、评审人及日期，评审未产生执行结果。
- 默认评审、显式保留待评审、评审超时防重与回读恢复已做离线验证。创建后自动评审的组合仅经模拟，实机分别验证了创建与评审。
- 同一冲刺的测试主子任务已核对 parent、isParent 及指派。未指定的预计工时和截止日期留空。确认正数剩余工时后启动叶子任务并回读联动状态。跨冲刺、错误类型、已关闭父任务拦截和防重经离线验证。

### 关联用例与结果展示

- 追加用例前核对版本、范围与已有条目。整体报告 `result.report` 可独立写入整例结果。即使 API 已保存 real，[22.2 结果页](https://github.com/easysoft/zentaopms/blob/zentaopms_22.2_20260527/module/testtask/ui/results.html.php)仍以非空 stepResult.result 作为逐步结果和实际情况的展示条件。
- 逐步提交 `result.submit` 已回读 pass、pass、fail、blocked 及各步模拟标记。模拟使用 simulation=true，不传真实起止时间。实测结果仍需真实时间。曾遇 POST 返回非 JSON 但结果已落库，经唯一 key、执行条目、版本和所有步骤核对后，`reconcile-result` 仅恢复本地账本为 verified，无需重发。已核对 API 与页面源码，未复查浏览器显示。

### 缺陷与附图

- 官方 OpenAPI 包含 assignedTo。该实例另要求 bugLabel[] 和 responsible。指派人和问题责任人分别核对。标签数组提交、字符串回读时按集合比较。请求被拒后，先分页核对范围内无重复对象并保存证据，再按补齐字段的新计划创建，旧计划不得重跑。
- 服务端编辑器可能移除相邻 ol/p 块间空白。核验只规范化块间空白，保留正文和段内空格比较。已提交计划遇 VERIFY_FAILED 时仅重读核验，避免重复创建。首次编辑的 lastEditedDate 可为空字符串，仍须严格比较以识别并发变化。
- GET v2/bugs/create 曾返回 [步骤]、[结果]、[期望] 三段模板。按实际实例的栏目和顺序填入正文，API 创建不会自动套用页面模板。将必要初始状态融入操作，模拟现象简短标注，追溯信息留在受控记录，不宣称原生外键关联。实机已核实仅更新 steps 后的正文。
- 根据官方 22.2 OpenAPI 的 POST /files 和 [文件控制器](https://github.com/easysoft/zentaopms/blob/zentaopms_22.2_20260527/module/file/control.php) ajaxUpload，`bug.attach` 用 multipart 的 file、objectType 和 objectID 原生关联截图。回读核对附件归属、PNG 字节数和 SHA256。当前限 10 MiB 以内 PNG，未验证 JPEG 压缩。超时或回读失败时不得盲目重传。
- 上传返回的 url 曾为 HTTP 200 的 HTML 页。附件元数据 webPath 可读取与原图一致的 PNG。`read bugimage` 仅从目标附件元数据选取同站点 data/upload 路径，不带 Token、不跟随跳转。核实后用可读地址更新正文图片引用，原上传地址留作诊断。实机已核对图片字节及正文保存，未复查浏览器显示。
