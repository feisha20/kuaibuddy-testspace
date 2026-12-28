'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {
  apiRequest,
  chat,
  isProdTarget,
  isReadOnlyApiCall,
  readTokenCache,
  requireApiSuccess,
  requireProdWriteConfirmation,
  resolveConfig,
  resolveTokenCachePath,
  writeTokenCache,
} = require('../scripts/kb_e2e.js');

test('辅助接口返回业务错误时不当作成功，也不输出服务正文', () => {
  assert.throws(() => requireApiSuccess({ code: 9001, msg: '可能含敏感数据' }, '查询 Agent 列表'),
    (error) => error.message === '查询 Agent 列表失败：业务码 9001');
  assert.throws(() => requireApiSuccess(null, '查询 Skill 列表'), /业务码 无/);
  assert.deepEqual(requireApiSuccess({ code: 8, data: [] }, '查询 Agent 列表').data, []);
});

test('单轮请求记录实际 UTC 起止时间及正常终态', async () => {
  const original = global.fetch;
  const encoder = new TextEncoder();
  global.fetch = async () => ({ ok: true, body: new ReadableStream({ start(c) {
    c.enqueue(encoder.encode('data: {"type":"TEXT_MESSAGE_CONTENT","delta":"13"}\n' +
      'data: {"type":"RUN_FINISHED","threadId":"thread-test","runId":"run-test"}\n'));
    c.close();
  } }) });
  try {
    const before = Date.now();
    const value = await chat({ baseUrl: 'http://127.0.0.1', ua: 'test' }, { accessToken: 'fake' }, { prompt: '8+5' });
    const after = Date.now();
    assert.equal(value.answer, '13'); assert.equal(value.finished, true); assert.equal(value.error, null);
    assert.ok(Date.parse(value.startedAt) >= before && Date.parse(value.finishedAt) <= after);
    assert.ok(Date.parse(value.finishedAt) >= Date.parse(value.startedAt));
    assert.match(value.startedAt, /Z$/); assert.match(value.finishedAt, /Z$/);
  } finally { global.fetch = original; }
});

test('对话失败时仍记录起止时间且不标记正常完成', async () => {
  const original = global.fetch; global.fetch = async () => { throw new Error('模拟网络错误'); };
  try {
    const value = await chat({ baseUrl: 'http://127.0.0.1', ua: 'test' }, { accessToken: 'fake' }, { prompt: '8+5' });
    assert.equal(value.finished, false); assert.equal(value.error, '模拟网络错误');
    assert.ok(Date.parse(value.finishedAt) >= Date.parse(value.startedAt));
  } finally { global.fetch = original; }
});

test('四套环境分别从指定文件读取，站点使用 URL 的 origin', (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'kb-config-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  for (const env of ['test', 'preprod', 'prod', 'bloc']) {
    const file = path.join(dir, `.env.${env}`);
    const origin = `https://${env}.example.invalid`;
    fs.writeFileSync(file, [
      '# 本地单测使用的模拟配置',
      `url=${origin}/work/chat`,
      `companyid=company-${env}`,
      `usrname=user-${env}`,
      'password=dummy',
    ].join('\n'));
    const config = resolveConfig({}, { KB_ENV_FILE: file });
    assert.equal(config.baseUrl, origin);
    assert.equal(config.companyId, `company-${env}`);
    assert.equal(config.username, `user-${env}`);
    assert.equal(config.envLabel, env);
    if (env === 'bloc') {
      assert.equal(isProdTarget(config), false);
    }
  }
});

test('缺少环境、文件无法读取或配置冲突时在请求前失败', (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'kb-config-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const file = path.join(dir, '.env.test');
  assert.throws(() => resolveConfig({}, {}), /未明确配置目标环境/);
  assert.throws(() => resolveConfig({}, { KB_ENV_FILE: file }), /无法读取/);
  assert.throws(
    () => resolveConfig({}, { KB_ENV_FILE: file, KB_URL: 'https://prod.example.invalid' }),
    /配置冲突/,
  );
  assert.throws(
    () => resolveConfig({ url: 'https://prod.example.invalid' }, { KB_ENV_FILE: file }),
    /配置冲突/,
  );
  fs.writeFileSync(file, 'url=https://test.example.invalid');
  assert.throws(() => resolveConfig({}, { KB_ENV_FILE: file }), /环境文件缺少登录所需字段/);
});

test('直接配置保留独立账号调用方式，拒绝不完整或无效的地址', () => {
  const env = {
    KB_URL: 'https://preprod.example.invalid',
    KB_COMPANY_ID: 'company-fixture',
    KB_USERNAME: 'control-fixture',
    KB_PASSWORD: 'dummy',
  };
  assert.equal(resolveConfig({}, env).username, env.KB_USERNAME);
  assert.equal(resolveConfig({ url: 'https://override.example.invalid' }, env).baseUrl,
    'https://override.example.invalid');
  assert.throws(() => resolveConfig({}, { ...env, KB_PASSWORD: '' }), /未明确配置目标环境/);
  assert.throws(() => resolveConfig({}, { ...env, KB_URL: 'file:///tmp' }), /须使用 HTTP 或 HTTPS/);
});

test('多环境与多账号令牌隔离写入0600，互不覆盖且支持旧缓存迁移校验', (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'kb-token-iso-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const tokenDir = path.join(dir, 'cache');

  const envTest = path.join(dir, '.env.test');
  const envPreprod = path.join(dir, '.env.preprod');
  const envPreprod2 = path.join(dir, '.env.preprod');
  fs.writeFileSync(envTest, 'url=https://test.example.invalid\ncompanyid=100\nusrname=alice\npassword=p1\n');
  fs.writeFileSync(envPreprod, 'url=https://preprod.example.invalid\ncompanyid=200\nusrname=bob\npassword=p2\n');

  const cfgTest = resolveConfig({}, { KB_ENV_FILE: envTest, KB_TOKEN_DIR: tokenDir });
  const cfgPreprod = resolveConfig({}, { KB_ENV_FILE: envPreprod, KB_TOKEN_DIR: tokenDir });
  const cfgOtherUser = resolveConfig({}, {
    KB_URL: 'https://preprod.example.invalid',
    KB_COMPANY_ID: '200',
    KB_USERNAME: 'carol',
    KB_PASSWORD: 'p3',
    KB_TOKEN_DIR: tokenDir,
  });

  assert.notEqual(cfgTest.tokenFile, cfgPreprod.tokenFile);
  assert.notEqual(cfgPreprod.tokenFile, cfgOtherUser.tokenFile);
  assert.match(path.basename(cfgTest.tokenFile), /^token-test-[0-9a-f]{12}\.json$/);
  assert.match(path.basename(cfgPreprod.tokenFile), /^token-preprod-[0-9a-f]{12}\.json$/);

  const tokTest = {
    accessToken: 'tok-test',
    expiresAt: Date.now() + 3600_000,
    baseUrl: cfgTest.baseUrl,
    companyId: cfgTest.companyId,
    username: cfgTest.username,
  };
  const tokPreprod = {
    accessToken: 'tok-preprod',
    expiresAt: Date.now() + 3600_000,
    baseUrl: cfgPreprod.baseUrl,
    companyId: cfgPreprod.companyId,
    username: cfgPreprod.username,
  };

  writeTokenCache(cfgTest, tokTest);
  writeTokenCache(cfgPreprod, tokPreprod);

  const statMode = fs.statSync(cfgTest.tokenFile).mode & 0o777;
  assert.equal(statMode, 0o600);
  assert.equal(readTokenCache(cfgTest, { legacyFallback: false }).accessToken, 'tok-test');
  assert.equal(readTokenCache(cfgPreprod, { legacyFallback: false }).accessToken, 'tok-preprod');
  assert.equal(readTokenCache(cfgOtherUser, { legacyFallback: false }), null);

  // 显式 --token-file 覆盖默认隔离路径
  const customFile = path.join(dir, 'custom.json');
  const cfgCustom = resolveConfig({ 'token-file': customFile }, { KB_ENV_FILE: envPreprod2 });
  assert.equal(cfgCustom.tokenFile, path.resolve(customFile));
  assert.equal(resolveTokenCachePath(cfgTest, { tokenFile: customFile }), path.resolve(customFile));

  // 旧版单文件缓存：身份匹配时自动迁移至隔离路径，不匹配时拒绝复用
  const legacyFile = path.join(dir, 'legacy-token.json');
  const migratedTarget = path.join(dir, 'migrated-preprod.json');
  fs.writeFileSync(legacyFile, JSON.stringify(tokPreprod));
  const cfgNoExplicit = { ...cfgPreprod, tokenFile: migratedTarget, tokenFileExplicit: false };
  const migrated = readTokenCache(cfgNoExplicit, { legacyFallback: true, legacyFile });
  assert.equal(migrated && migrated.accessToken, 'tok-preprod');
  assert.ok(fs.existsSync(migratedTarget));
  assert.equal(
    readTokenCache({ ...cfgTest, tokenFile: path.join(dir, 'no-hit.json'), tokenFileExplicit: false }, { legacyFallback: true, legacyFile }),
    null,
  );
});

test('apiRequest 拒绝非法方法或站外路径并正常透传站内 Bearer 请求', async () => {
  const cfg = { baseUrl: 'https://preprod.example.invalid', ua: 'test-ua' };
  const token = { accessToken: 'fake-jwt-token' };

  await assert.rejects(() => apiRequest(cfg, token, { method: 'TRACE', apiPath: '/api/v1/ok' }), /不支持的 HTTP 方法/);
  await assert.rejects(() => apiRequest(cfg, token, { method: 'GET', apiPath: 'https://evil.invalid/steal' }), /站内相对路径/);
  await assert.rejects(() => apiRequest(cfg, token, { method: 'GET', apiPath: '//evil.invalid/steal' }), /站内相对路径/);

  const original = global.fetch;
  let captured = null;
  global.fetch = async (url, init) => {
    captured = { url, init };
    return {
      ok: true,
      status: 200,
      text: async () => JSON.stringify({ code: 8, data: { balance: 100 } }),
    };
  };
  try {
    const res = await apiRequest(cfg, token, {
      method: 'post',
      apiPath: '/web/agent/api/v1/points/account',
      body: { page: 1 },
    });
    assert.equal(res.ok, true);
    assert.equal(res.status, 200);
    assert.equal(res.data.code, 8);
    assert.equal(captured.url, 'https://preprod.example.invalid/web/agent/api/v1/points/account');
    assert.equal(captured.init.method, 'POST');
    assert.equal(captured.init.headers.Authorization, 'Bearer fake-jwt-token');
    assert.equal(captured.init.body, '{"page":1}');
  } finally {
    global.fetch = original;
  }
});

test('严格缓存模式拒绝路径覆盖、强制登录，以及站外或含控制字符的路径', async () => {
  for (const [flags, env] of [
    [{ 'token-file': 'custom.json' }, {}],
    [{ force: true }, {}],
    [{}, { KB_TOKEN_FILE: 'custom.json' }],
    [{}, { KB_TOKEN_DIR: 'custom' }],
  ]) {
    assert.throws(() => resolveConfig({ 'cache-only': true, ...flags }, env), /禁止强制登录和覆盖缓存路径/);
  }
  for (const apiPath of ['/\\other.invalid', '/\n/other.invalid']) {
    await assert.rejects(() => apiRequest({}, {}, { method: 'GET', apiPath }), /站内相对路径/);
  }
});

test('批量 CLI 省略 --out 时在工作区 Runtime 隔离两次证据，同次多项断言都生效', (t) => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'kb-batch-fixture-'));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const script = path.join(root, '.agents/skills/kb-test-execution/scripts/kb_e2e.js');
  fs.mkdirSync(path.dirname(script), { recursive: true });
  fs.copyFileSync(require.resolve('../scripts/kb_e2e.js'), script);
  const envFile = path.join(root, '.env.test');
  fs.writeFileSync(envFile, 'url=https://test.example.invalid\ncompanyid=demo\nusrname=fixture\npassword=dummy\n');
  const env = { KB_ENV_FILE: envFile };
  const cfg = require(script).resolveConfig({}, env);
  writeTokenCache(cfg, {
    baseUrl: cfg.baseUrl, companyId: cfg.companyId, username: cfg.username,
    expiresAt: Date.now() + 3600_000, accessToken: 'fixture',
  });
  const mock = path.join(root, 'offline.cjs');
  fs.writeFileSync(mock, String.raw`
    global.fetch = async () => new Response(
      'data: {"type":"TEXT_MESSAGE_CONTENT","delta":"ok"}\n' +
      'data: {"type":"RUN_FINISHED"}\n'
    );
  `);
  fs.writeFileSync(path.join(root, 'cases.jsonl'), '{"name":"demo","prompt":"test"}\n');
  const run = (args) => require('node:child_process').spawnSync(process.execPath,
    ['--require', mock, script, ...args, '--cache-only', '--json'], { cwd: root, env, encoding: 'utf8' });
  const outputs = [];
  for (let n = 0; n < 2; n++) {
    const proc = run(['batch', 'cases.jsonl']);
    assert.equal(proc.status, 0, proc.stderr);
    const { passed, artifacts } = JSON.parse(proc.stdout);
    assert.equal(passed, 1);
    // macOS 的临时目录可能同时以 /var 和 /private/var 出现。产物须真实落在本工作区内。
    const actualDir = fs.realpathSync(artifacts);
    assert.equal(path.dirname(actualDir), path.join(fs.realpathSync(root), '.runtime/scratch'));
    assert.equal(fs.statSync(artifacts).mode & 0o077, 0);
    assert.ok(fs.existsSync(path.join(artifacts, 'demo/events.json')));
    assert.ok(fs.existsSync(path.join(artifacts, 'summary.json')));
    outputs.push(actualDir);
  }
  assert.notEqual(outputs[0], outputs[1]);
  assert.equal(fs.readdirSync(root).some(name => name.startsWith('kb-batch-')), false);
  const ask = run(['ask', 'test', '--expect', 'absent', '--expect', 'ok']);
  assert.equal(ask.status, 2);
  assert.equal(JSON.parse(ask.stdout).failures.length, 1);
});

test('生产环境写操作必须显式传 --confirm-prod，只读查询不受阻断', (t) => {
  const prodByLabel = { envLabel: 'prod', baseUrl: 'https://custom-prod.example.invalid' };
  const prodByHost = { envLabel: 'custom', baseUrl: 'https://kuaibuddy.kuaishang.cn' };
  const preprodCfg = { envLabel: 'preprod', baseUrl: 'https://test-kuaibuddy.dingningtalk.com' };
  const testCfg = { envLabel: 'test', baseUrl: 'https://tkf-kuaibuddy.kuaishang.cn' };

  assert.equal(isProdTarget(prodByLabel), true);
  assert.equal(isProdTarget(prodByHost), true);
  assert.equal(isProdTarget(preprodCfg), false);
  assert.equal(isProdTarget(testCfg), false);

  assert.equal(isReadOnlyApiCall('GET', '/service/agent/api/v1/agent/maintenance'), true);
  assert.equal(isReadOnlyApiCall('POST', '/web/agent/api/v1/points/account'), true);
  assert.equal(isReadOnlyApiCall('POST', '/web/agent/api/v1/points/records?page=1'), true);
  assert.equal(isReadOnlyApiCall('POST', '/web/agent/api/v1/memory/delete'), false);
  assert.equal(isReadOnlyApiCall('DELETE', '/web/agent/api/v1/memory/1'), false);

  assert.throws(() => requireProdWriteConfirmation(prodByLabel, {}, { cmd: 'ask' }), /--confirm-prod/);
  assert.throws(() => requireProdWriteConfirmation(prodByHost, {}, { cmd: 'batch' }), /--confirm-prod/);
  assert.throws(
    () => requireProdWriteConfirmation(prodByHost, {}, { cmd: 'api', method: 'POST', apiPath: '/web/agent/api/v1/memory/delete' }),
    /--confirm-prod/,
  );
  assert.throws(
    () => requireProdWriteConfirmation(prodByLabel, {}, { cmd: 'api', method: 'DELETE', apiPath: '/web/agent/api/v1/x' }),
    /--confirm-prod/,
  );

  // 只读调用与显式确认均放行
  assert.doesNotThrow(() => requireProdWriteConfirmation(prodByHost, {}, { cmd: 'api', method: 'GET', apiPath: '/service/agent/api/v1/agent/maintenance' }));
  assert.doesNotThrow(() => requireProdWriteConfirmation(prodByHost, {}, { cmd: 'api', method: 'POST', apiPath: '/web/agent/api/v1/points/account' }));
  assert.doesNotThrow(() => requireProdWriteConfirmation(prodByLabel, { 'confirm-prod': true }, { cmd: 'ask' }));
  assert.doesNotThrow(() => requireProdWriteConfirmation(preprodCfg, {}, { cmd: 'ask' }));

  // 子进程 CLI 实测：未带 --confirm-prod 时拒绝执行且零网络调用
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'kb-prod-guard-'));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const envFile = path.join(root, '.env.prod');
  fs.writeFileSync(envFile, 'url=https://kuaibuddy.kuaishang.cn\ncompanyid=1\nusrname=demo\npassword=dummy\n');
  const mock = path.join(root, 'block-fetch.cjs');
  fs.writeFileSync(mock, "global.fetch = async () => { throw new Error('FETCH_MUST_NOT_RUN'); };");
  const script = require.resolve('../scripts/kb_e2e.js');
  const proc = require('node:child_process').spawnSync(
    process.execPath,
    ['--require', mock, script, 'ask', '你好', '--json'],
    { cwd: root, env: { ...process.env, KB_ENV_FILE: envFile }, encoding: 'utf8' },
  );
  assert.notEqual(proc.status, 0);
  assert.match(proc.stderr, /--confirm-prod/);
  assert.doesNotMatch(proc.stderr, /FETCH_MUST_NOT_RUN/);
});
