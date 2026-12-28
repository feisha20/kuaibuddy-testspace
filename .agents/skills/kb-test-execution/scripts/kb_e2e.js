#!/usr/bin/env node
'use strict';
/**
 * KuaiBuddy 多环境 E2E 工具：登录 + 发起对话 + 回读会话 + 站内接口调用。
 *
 * 纯 Node 内置模块实现（crypto + fetch），无第三方依赖。
 * 登录密码按前端同款算法加密（md5 + AES-256-GCM）。
 *
 * 子命令：
 *   login                     仅登录，打印账号信息与令牌缓存路径（不含密码/令牌明文）
 *   token-path                离线输出当前配置对应的隔离令牌缓存路径
 *   api <METHOD> <PATH>       复用当前环境令牌调用站内 REST 接口
 *   ask "<问题>"              登录 + 发起一轮对话，打印最终回复
 *   ask --file prompt.txt     从文件读取问题
 *   ask --session <id>        在已有会话上继续对话（多轮）
 *   ask --skill <name>        指定技能
 *   ask --agent-id <id>       指定 agent
 *   ask --expect "关键词"     断言回复包含关键词（可多次指定）
 *   ask --not-expect "关键词" 断言回复不包含关键词
 *   ask --out <目录>          保存事件流/回复/请求到目录
 *   batch <cases.jsonl>       批量跑用例，输出逐条断言结果
 *   sessions                  列出最近会话
 *   messages --session <id>   读某个会话的消息
 *   agents                    列出可用 agent
 *   skills                    列出可用技能
 *
 * 通用参数：
 *   --url <地址>              仅在进程变量模式下覆盖环境地址
 *   --token-file <路径>       显式指定令牌缓存路径（覆盖默认隔离路径）
 *   --cache-only              只用已核验的默认隔离缓存，禁止重登、旧缓存和显式路径覆盖
 *   --timeout <秒>            对话或 API 超时，默认分别为 300、30
 *   --verbose                 打印 SSE 事件明细
 *   --json                    以 JSON 输出
 */

const fs = require('fs');
const path = require('path');
const crypto = require('crypto');

const DEFAULT_UA =
  'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36';
const WORKSPACE_ROOT = path.resolve(__dirname, '../../../..');
// 按环境与身份隔离保存令牌，避免多环境/多账号并发互相覆盖；保留旧路径只读兼容迁移。
const DEFAULT_TOKEN_DIR = path.join(WORKSPACE_ROOT, '.runtime', 'cache', 'kuaibuddy');
const LEGACY_CACHE_FILE = path.join(WORKSPACE_ROOT, '.runtime', 'cache', 'kuaibuddy-preprod', 'token.json');
const BOOLEAN_FLAGS = new Set(['verbose', 'json', 'help', 'force', 'cache-only', 'confirm-prod']);
const ALLOWED_API_METHODS = new Set(['GET', 'POST', 'PUT', 'PATCH', 'DELETE']);
const PROD_HOSTNAMES = new Set(['kuaibuddy.kuaishang.cn']);
const READONLY_POST_PATHS = new Set([
  '/web/agent/api/v1/points/account',
  '/web/agent/api/v1/points/records',
  '/web/agent/api/v1/sessions/list',
  '/web/agent/api/v1/messages/list',
  '/web/agent/api/v1/agent/user/list',
  '/web/agent/api/v1/skill/user/list',
  '/web/agent/api/v1/library/list',
  '/web/agent/api/v1/library/list-by-session',
  '/web/agent/api/v1/mcp/personal/list',
  '/service/agent/api/v1/agent/run/active',
]);

function isProdTarget(cfg) {
  if (!cfg) return false;
  const label = String(cfg.envLabel || '').toLowerCase();
  if (label === 'prod' || label === 'production') return true;
  if (cfg.baseUrl) {
    try {
      return PROD_HOSTNAMES.has(new URL(cfg.baseUrl).hostname.toLowerCase());
    } catch {
      return false;
    }
  }
  return false;
}

function isReadOnlyApiCall(method, apiPath) {
  const upper = String(method || '').toUpperCase();
  if (upper === 'GET') return true;
  if (upper !== 'POST' || typeof apiPath !== 'string') return false;
  const cleanPath = apiPath.split('?')[0].replace(/\/+$/, '') || '/';
  return READONLY_POST_PATHS.has(cleanPath);
}

function requireProdWriteConfirmation(cfg, flags, { cmd, method, apiPath } = {}) {
  if (!isProdTarget(cfg)) return;
  const needsConfirm =
    cmd === 'ask' ||
    cmd === 'batch' ||
    (cmd === 'api' && !isReadOnlyApiCall(method, apiPath));
  if (needsConfirm && !(flags && flags['confirm-prod'])) {
    throw new Error(
      '安全拦截：目标为生产环境，执行对话或写接口必须获用户明确授权并显式传入 --confirm-prod'
    );
  }
}

/* ------------------------------------------------------------------ 工具函数 */

function die(msg, code = 1) {
  console.error(`[kb_e2e] ${msg}`);
  process.exit(code);
}

function md5(s) {
  return crypto.createHash('md5').update(s, 'utf8').digest('hex');
}

/** 在 buf 的 index 处插入 extra，返回新 Buffer */
function insertAt(buf, extra, index) {
  const out = Buffer.alloc(buf.length + extra.length);
  buf.copy(out, 0, 0, index);
  extra.copy(out, index);
  buf.copy(out, index + extra.length, index);
  return out;
}

function parseArgs(argv) {
  const positional = [];
  const flags = {};
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a.startsWith('--')) {
      const key = a.slice(2);
      if (BOOLEAN_FLAGS.has(key)) {
        flags[key] = true;
      } else {
        const next = argv[i + 1];
        if (next === undefined || next.startsWith('--')) flags[key] = true;
        else {
          flags[key] = ['expect', 'not-expect'].includes(key) ? [].concat(flags[key] || [], next) : next;
          i++;
        }
      }
    } else {
      positional.push(a);
    }
  }
  return { positional, flags };
}

/* ------------------------------------------------------------ 配置与凭据 */

function deriveEnvLabel(envFile, baseUrl) {
  let raw = '';
  if (envFile) {
    const base = path.basename(String(envFile));
    if (base.startsWith('.env.')) raw = base.slice(5);
    else if (base === '.env') raw = 'default';
    else raw = base.replace(/^\.+/, '');
  } else if (baseUrl) {
    try {
      raw = new URL(baseUrl).hostname;
    } catch {
      raw = 'custom';
    }
  }
  const cleaned = raw.toLowerCase().replace(/[^a-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '');
  return (cleaned || 'env').slice(0, 32);
}

function resolveTokenCachePath(cfg, { tokenDir, tokenFile } = {}) {
  if (tokenFile) return path.resolve(String(tokenFile));
  const dir = tokenDir ? path.resolve(String(tokenDir)) : DEFAULT_TOKEN_DIR;
  const label = (cfg && cfg.envLabel) || deriveEnvLabel(cfg && cfg.envFile, cfg && cfg.baseUrl);
  const identity = `${cfg.baseUrl}|${cfg.companyId}|${cfg.username}`;
  const hash = crypto.createHash('sha256').update(identity, 'utf8').digest('hex').slice(0, 12);
  return path.join(dir, `token-${label}-${hash}.json`);
}

/** 读取指定的环境配置文件，兼容按注释分块的旧配置。 */
function parseEnvFile(file) {
  const raw = fs.readFileSync(file, 'utf8');
  const blocks = [];
  const flat = {};
  let comment = '';
  let current = null;
  for (const line of raw.split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    if (trimmed.startsWith('#')) {
      comment = trimmed.replace(/^#+\s*/, '');
      current = { comment, vars: {} };
      blocks.push(current);
      continue;
    }
    const eq = trimmed.indexOf('=');
    if (eq < 0) continue;
    const key = trimmed.slice(0, eq).trim();
    let value = trimmed.slice(eq + 1).trim();
    if (/^".*"$|^'.*'$/.test(value)) value = value.slice(1, -1);
    flat[key] = value;
    if (!current) { current = { comment: '', vars: {} }; blocks.push(current); }
    current.vars[key] = value;
  }
  return { blocks, flat };
}

function resolveConfig(flags = {}, env = process.env) {
  const cacheOnly = !!flags['cache-only'];
  if (cacheOnly && (flags.force || flags['token-file'] || env.KB_TOKEN_FILE || env.KB_TOKEN_DIR)) {
    throw new Error('--cache-only 模式禁止强制登录和覆盖缓存路径');
  }
  const envFile = env.KB_ENV_FILE;
  let rawUrl = flags.url || env.KB_URL;
  let companyId = env.KB_COMPANY_ID;
  let username = env.KB_USERNAME;
  let password = env.KB_PASSWORD;

  if (envFile) {
    if (rawUrl || companyId || username || password) {
      throw new Error('配置冲突：请在 KB_ENV_FILE 与进程变量配置之间选择一种，文件模式也不接受 --url');
    }
    let parsed;
    try {
      parsed = parseEnvFile(envFile);
    } catch {
      throw new Error('无法读取 KB_ENV_FILE 指定的配置，请检查文件是否存在以及读取权限');
    }
    const block =
      parsed.blocks.find(({ vars }) => vars.companyid && vars.url && !vars.username) ||
      parsed.blocks.find(({ vars }) => vars.companyid && vars.url);
    const values = block ? block.vars : parsed.flat;
    rawUrl = values.url || values.kb_url;
    companyId = values.companyid || values.kb_company_id;
    username = values.usrname || values.kb_username || values.username;
    password = values.password || values.kb_password;
  } else if (!rawUrl || !companyId || !username || !password) {
    throw new Error('未明确配置目标环境：请设置 KB_ENV_FILE（.env.test、.env.preprod、.env.prod 或 .env.bloc），或完整提供进程变量配置');
  }

  if (!rawUrl || !companyId || !username || !password) {
    throw new Error('环境文件缺少登录所需字段，请检查 url、companyid、usrname 和 password');
  }
  let url;
  try {
    url = new URL(rawUrl);
  } catch {
    throw new Error('环境地址无效，请提供完整的 HTTP 或 HTTPS 地址');
  }
  if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) {
    throw new Error('环境地址须使用 HTTP 或 HTTPS，且不能包含账号或密码');
  }
  const explicitTokenFile = flags['token-file'] && flags['token-file'] !== true
    ? flags['token-file']
    : env.KB_TOKEN_FILE;
  const explicitTokenDir = env.KB_TOKEN_DIR;
  const tokenFileExplicit = Boolean(explicitTokenFile || explicitTokenDir);
  const envLabel = deriveEnvLabel(envFile, url.origin);
  const tokenFile = resolveTokenCachePath(
    { baseUrl: url.origin, companyId, username, envLabel },
    { tokenDir: explicitTokenDir, tokenFile: explicitTokenFile },
  );
  // 配置可能使用前端页面地址，API 请求只使用站点 origin。
  return {
    baseUrl: url.origin,
    companyId,
    username,
    password,
    ua: env.KB_UA || DEFAULT_UA,
    envLabel,
    tokenFile,
    tokenFileExplicit,
    cacheOnly,
  };
}

/* ---------------------------------------------------- 登录密码加密（同前端） */

/**
 * 前端算法（web-agent 前端 bundle）：
 *   key        = md5(userAgent + lt + companyId + md5(username))
 *   nonce      = 12 字节随机
 *   plaintext  = md5(password) + '§' + username
 *   ciphertext = AES-256-GCM(key, nonce, plaintext)  // 密文后跟 16 字节 tag
 *   插值       = 把 nonce 插到密文索引 l，把 8 字节大端 timestamp 插到索引 s
 *                i = lt[last] & (255 % len), a = lt[last-1] & (255 % len)
 *                s = min(i,a), l = max(i,a)
 *   password   = base64(插值后的字节)
 */
function encryptPassword({ password, companyId, username, ua, lt, timestamp }) {
  const key = md5(`${ua}${lt}${companyId}${md5(username)}`);
  const nonce = crypto.randomBytes(12);
  const plain = Buffer.from(md5(password) + '§' + username, 'utf8');
  const cipher = crypto.createCipheriv('aes-256-gcm', Buffer.from(key, 'utf8'), nonce);
  const ct = Buffer.concat([cipher.update(plain), cipher.final(), cipher.getAuthTag()]);

  const ts = Buffer.alloc(8);
  ts.writeBigUInt64BE(BigInt(timestamp));
  const mod = 255 % ct.length;
  const i = lt.charCodeAt(lt.length - 1) & mod;
  const a = lt.charCodeAt(lt.length - 2) & mod;
  return insertAt(insertAt(ct, nonce, Math.max(i, a)), ts, Math.min(i, a)).toString('base64');
}

/* ------------------------------------------------------------------ 登录 */

async function apiPostForm(baseUrl, urlPath, fields, ua) {
  const res = await fetch(`${baseUrl}${urlPath}`, {
    method: 'POST',
    redirect: 'error',
    headers: {
      'Content-Type': 'application/x-www-form-urlencoded',
      'User-Agent': ua,
      Accept: 'application/json, text/plain, */*',
    },
    body: new URLSearchParams(fields),
  });
  const text = await res.text();
  let json;
  try { json = JSON.parse(text); } catch { json = { code: -1, msg: text.slice(0, 300) }; }
  return { status: res.status, json };
}

async function login(cfg, { force = false } = {}) {
  if (cfg.cacheOnly) return requireCurrentCache(cfg).token;
  if (!force) {
    const cached = readTokenCache(cfg);
    if (cached) return cached;
  }

  const ltRes = await apiPostForm(cfg.baseUrl, '/web/agent/auth/lt', {
    cid: cfg.companyId,
    ln: md5(cfg.username),
    tt: 'pc',
    isIOS: '1',
    isWebCs: 'true',
  }, cfg.ua);
  if (ltRes.status !== 200 || ltRes.json.code !== 8 || !ltRes.json.data || !ltRes.json.data.lt) {
    die(`获取登录票据失败（HTTP ${ltRes.status}）`);
  }
  const lt = ltRes.json.data.lt;
  const timestamp = ltRes.json.data.timestamp;

  const loginRes = await apiPostForm(cfg.baseUrl, '/web/agent/auth/login', {
    compId: cfg.companyId,
    loginName: md5(cfg.username),
    bindEmail: '',
    mobileVerifyCode: '',
    bindPhone: '',
    password: encryptPassword({
      password: cfg.password,
      companyId: cfg.companyId,
      username: cfg.username,
      ua: cfg.ua,
      lt,
      timestamp,
    }),
    customerMac: cfg.ua,
    dynamicNumber: '',
    verifyCode: '',
    curVersion: '9.64.10',
    csVersion: '9.64.10',
    os: 'Darwin',
    terminalType: 'pc',
    isIOS: '1',
    isWebCs: 'true',
  }, cfg.ua);

  if (loginRes.status !== 200 || loginRes.json.code !== 8 || !loginRes.json.data || !loginRes.json.data.accessToken) {
    const hint = loginRes.json.code === 1200 ? '（用户名或密码错误，或密码加密与前端不一致）' : '';
    die(`登录失败（HTTP ${loginRes.status}）${hint}`);
  }
  const data = loginRes.json.data;
  const token = {
    accessToken: data.accessToken,
    refreshToken: data.refreshToken,
    expiresAt: Date.now() + (data.expiresIn || 86400) * 1000,
    userInfo: data.userInfo || {},
    baseUrl: cfg.baseUrl,
    companyId: cfg.companyId,
    username: cfg.username,
  };
  writeTokenCache(cfg, token);
  return token;
}

function isValidCachedToken(cached, cfg) {
  if (!cached || typeof cached !== 'object') return false;
  if (cached.baseUrl !== cfg.baseUrl || cached.companyId !== cfg.companyId || cached.username !== cfg.username) {
    return false;
  }
  return typeof cached.accessToken === 'string' && /^\S+$/.test(cached.accessToken) &&
    Number.isSafeInteger(cached.expiresAt) && cached.expiresAt >= Date.now() + 60_000;
}

// 回归期间不自动登录或迁移历史缓存。供 SSE 和文件上传核对的是已验证的同一份文件快照。
function requireCurrentCache(cfg) {
  try {
    const bytes = fs.readFileSync(cfg.tokenFile);
    const token = JSON.parse(bytes.toString('utf8'));
    if (isValidCachedToken(token, cfg)) return { token, bytes };
  } catch {
    // 缺失或损坏均阻塞，不回显文件内容。
  }
  throw new Error('隔离缓存缺失、身份不匹配或即将过期，请重新核实环境并登录');
}

function readTokenCache(cfg, { legacyFallback = true, legacyFile = LEGACY_CACHE_FILE } = {}) {
  const cacheFile = cfg.tokenFile || resolveTokenCachePath(cfg);
  try {
    const cached = JSON.parse(fs.readFileSync(cacheFile, 'utf8'));
    if (isValidCachedToken(cached, cfg)) return cached;
  } catch {
    /* 缓存不存在或不可读 */
  }
  if (legacyFallback && !cfg.tokenFileExplicit && legacyFile && cacheFile !== legacyFile) {
    try {
      const legacy = JSON.parse(fs.readFileSync(legacyFile, 'utf8'));
      if (isValidCachedToken(legacy, cfg)) {
        writeTokenCache(cfg, legacy);
        return legacy;
      }
    } catch {
      /* 无匹配历史缓存 */
    }
  }
  return null;
}

function writeTokenCache(cfg, token) {
  const cacheFile = (cfg && cfg.tokenFile) || resolveTokenCachePath(cfg);
  const dir = path.dirname(cacheFile);
  const tmpFile = `${cacheFile}.${process.pid}.${crypto.randomBytes(4).toString('hex')}.tmp`;
  try {
    fs.mkdirSync(dir, { recursive: true });
    fs.writeFileSync(tmpFile, JSON.stringify(token, null, 2), { mode: 0o600 });
    fs.chmodSync(tmpFile, 0o600);
    fs.renameSync(tmpFile, cacheFile);
  } catch {
    try { fs.rmSync(tmpFile, { force: true }); } catch {}
    /* 缓存失败不影响使用 */
  }
}

function requireLocalPath(apiPath) {
  if (typeof apiPath !== 'string' || !apiPath.startsWith('/') || apiPath.startsWith('//') ||
      /[\\\x00-\x1f]/.test(apiPath)) {
    throw new Error('接口路径必须是以单斜杠 / 开头的站内相对路径，禁止向外部 URL 发送令牌');
  }
}

async function apiRequest(cfg, token, { method, apiPath, body, timeoutSec = 30 } = {}) {
  const upper = String(method || '').toUpperCase();
  if (!ALLOWED_API_METHODS.has(upper)) {
    throw new Error(`不支持的 HTTP 方法：${method}（仅支持 GET/POST/PUT/PATCH/DELETE）`);
  }
  requireLocalPath(apiPath);
  const headers = {
    Accept: 'application/json, text/plain, */*',
    Authorization: `Bearer ${token.accessToken}`,
    'User-Agent': cfg.ua,
  };
  const init = { method: upper, headers, redirect: 'error', signal: AbortSignal.timeout(timeoutSec * 1000) };
  if (body !== undefined && upper !== 'GET') {
    headers['Content-Type'] = 'application/json';
    init.body = typeof body === 'string' ? body : JSON.stringify(body);
  }
  const res = await fetch(`${cfg.baseUrl}${apiPath}`, init);
  const text = await res.text();
  let data;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = { raw: text.slice(0, 2000) };
  }
  return { ok: res.ok, status: res.status, data };
}

async function apiPostJson(cfg, token, urlPath, payload) {
  const res = await fetch(`${cfg.baseUrl}${urlPath}`, {
    method: 'POST',
    redirect: 'error',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json, text/plain, */*',
      Authorization: `Bearer ${token.accessToken}`,
      'User-Agent': cfg.ua,
    },
    body: JSON.stringify(payload),
  });
  const text = await res.text();
  try { return JSON.parse(text); } catch { return { code: -1, msg: text.slice(0, 300) }; }
}

/* ------------------------------------------------------------------ 对话 */

/**
 * 发起一轮对话，SSE 事件流解析。
 * 返回 { threadId, runId, answer, reasoning, events, finished, error, elapsedMs }
 */
async function chat(cfg, token, { prompt, threadId, runId, skill, agentId, title, timeoutSec = 300, verbose = false }) {
  const thread = threadId || `thread_${crypto.randomUUID()}`;
  const run = runId || crypto.randomUUID();
  const payload = {
    threadId: thread,
    runId: run,
    message: { role: 'user', content: [{ type: 'text', text: prompt }] },
  };
  if (skill) payload.skillNames = [].concat(skill);
  if (agentId) payload.agentId = agentId;
  if (title) payload.title = title;

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutSec * 1000);
  const startedAtMs = Date.now();
  const startedAt = new Date(startedAtMs).toISOString();

  let answer = '';
  let reasoning = '';
  const events = [];
  let serverThreadId = thread;
  let serverRunId = run;
  let finished = false;
  let error = null;

  try {
    const res = await fetch(`${cfg.baseUrl}/service/agent/api/v1/agent/run`, {
      method: 'POST',
      redirect: 'error',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'text/event-stream',
        Authorization: `Bearer ${token.accessToken}`,
        'User-Agent': cfg.ua,
      },
      body: JSON.stringify(payload),
      signal: controller.signal,
    });
    if (!res.ok || !res.body) {
      throw new Error(`对话接口返回 HTTP ${res.status}`);
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split('\n');
      buffer = lines.pop();
      for (const line of lines) {
        if (!line.startsWith('data:')) continue;
        const raw = line.slice(5).trim();
        if (!raw) continue;
        let ev;
        try { ev = JSON.parse(raw); } catch { continue; }
        events.push(ev);
        if (verbose) console.error(`[sse] ${raw.slice(0, 400)}`);
        if (ev.threadId) serverThreadId = ev.threadId;
        if (ev.runId) serverRunId = ev.runId;
        if (ev.type === 'TEXT_MESSAGE_CONTENT' && typeof ev.delta === 'string') answer += ev.delta;
        if (ev.type === 'REASONING_MESSAGE_CONTENT' && typeof ev.delta === 'string') reasoning += ev.delta;
        if (ev.type === 'RUN_FINISHED') finished = true;
        if (ev.type === 'RUN_FAILED' || ev.type === 'ERROR') {
          finished = true;
          error = ev.error || ev.message || ev.reason || JSON.stringify(ev).slice(0, 500);
        }
      }
    }
  } catch (err) {
    if (err.name === 'AbortError') error = `对话超时（${timeoutSec}s）`;
    else error = err.message;
  } finally {
    clearTimeout(timer);
  }

  return {
    threadId: serverThreadId,
    runId: serverRunId,
    answer,
    reasoning,
    events,
    finished,
    error,
    request: payload,
    startedAt,
    finishedAt: new Date().toISOString(),
    elapsedMs: Date.now() - startedAtMs,
  };
}

function assertExpectations(answer, { expect = [], notExpect = [] }) {
  const failures = [];
  for (const kw of expect) {
    if (!answer.includes(kw)) failures.push(`期望包含「${kw}」但未命中`);
  }
  for (const kw of notExpect) {
    if (answer.includes(kw)) failures.push(`期望不包含「${kw}」但命中`);
  }
  return failures;
}

function saveArtifacts(outDir, result, extra = {}) {
  fs.mkdirSync(outDir, { recursive: true });
  fs.writeFileSync(path.join(outDir, 'request.json'), JSON.stringify(result.request, null, 2));
  fs.writeFileSync(path.join(outDir, 'answer.txt'), result.answer || '');
  fs.writeFileSync(
    path.join(outDir, 'events.json'),
    JSON.stringify({ threadId: result.threadId, runId: result.runId, events: result.events }, null, 2),
  );
  fs.writeFileSync(
    path.join(outDir, 'result.json'),
    JSON.stringify({ ...result, events: undefined, ...extra }, null, 2),
  );
  return outDir;
}

/* -------------------------------------------------------------- 子命令实现 */

async function cmdLogin(cfg, flags) {
  const token = await login(cfg, { force: !!flags.force });
  const out = {
    ok: true,
    baseUrl: cfg.baseUrl,
    username: cfg.username,
    companyId: cfg.companyId,
    loginName: token.userInfo && token.userInfo.loginName,
    nickName: token.userInfo && token.userInfo.nickName,
    roleName: token.userInfo && token.userInfo.roleName,
    userId: token.userInfo && token.userInfo.userId,
    expiresAt: new Date(token.expiresAt).toISOString(),
    tokenPath: cfg.tokenFile,
  };
  console.log(flags.json ? JSON.stringify(out, null, 2) : formatLogin(out));
  return out;
}

function formatLogin(o) {
  return [
    `登录成功：${o.loginName || o.username}${o.nickName ? `（${o.nickName}）` : ''}`,
    `环境：${o.baseUrl}`,
    `公司 ID：${o.companyId}`,
    o.roleName ? `角色：${o.roleName}` : null,
    `令牌有效期至：${o.expiresAt}`,
    o.tokenPath ? `令牌缓存：${o.tokenPath}` : null,
  ].filter(Boolean).join('\n');
}

async function cmdTokenPath(cfg, flags) {
  let snapshot = {};
  if (cfg.cacheOnly) {
    const { bytes } = requireCurrentCache(cfg);
    snapshot = { cacheSha256: crypto.createHash('sha256').update(bytes).digest('hex') };
  }
  const out = {
    ok: true,
    baseUrl: cfg.baseUrl,
    companyId: cfg.companyId,
    username: cfg.username,
    envLabel: cfg.envLabel,
    ...snapshot,
    tokenPath: cfg.tokenFile,
  };
  console.log(flags.json ? JSON.stringify(out, null, 2) : cfg.tokenFile);
  return out;
}

async function cmdApi(cfg, flags, positional) {
  const method = positional[0];
  const apiPath = positional[1];
  if (!method || !apiPath) {
    die('用法：api <METHOD> <PATH> [--data <JSON> | --data-file <文件>] [--json]');
  }
  const upper = String(method).toUpperCase();
  if (!ALLOWED_API_METHODS.has(upper)) {
    die(`不支持的 HTTP 方法：${method}（仅支持 GET/POST/PUT/PATCH/DELETE）`);
  }
  requireLocalPath(apiPath);
  requireProdWriteConfirmation(cfg, flags, { cmd: 'api', method: upper, apiPath });
  let body;
  if (flags['data-file']) {
    const raw = fs.readFileSync(flags['data-file'] === '-' ? 0 : flags['data-file'], 'utf8');
    try { body = JSON.parse(raw); } catch { die('--data-file 不是合法 JSON'); }
  } else if (flags.data !== undefined && flags.data !== true) {
    try { body = JSON.parse(flags.data); } catch { die('--data 不是合法 JSON'); }
  }

  const token = await login(cfg);
  const result = await apiRequest(cfg, token, { method: upper, apiPath, body, timeoutSec: Number(flags.timeout || 30) });
  if (flags.json) {
    console.log(JSON.stringify({
      ok: result.ok,
      status: result.status,
      method: upper,
      path: apiPath,
      data: result.data,
    }, null, 2));
  } else {
    console.log(JSON.stringify(result.data, null, 2));
  }
  if (!result.ok) process.exitCode = 2;
  return result;
}

async function cmdAsk(cfg, flags, positional) {
  let prompt = positional.join(' ').trim();
  if (flags.file) prompt = fs.readFileSync(flags.file, 'utf8').trim();
  if (!prompt) die('缺少问题内容：用 ask "问题" 或 ask --file <文件>');
  requireProdWriteConfirmation(cfg, flags, { cmd: 'ask' });

  const token = await login(cfg);
  const result = await chat(cfg, token, {
    prompt,
    threadId: flags.session,
    skill: flags.skill,
    agentId: flags['agent-id'],
    title: flags.title,
    timeoutSec: Number(flags.timeout || 300),
    verbose: !!flags.verbose,
  });

  const expect = [].concat(flags.expect || []);
  const notExpect = [].concat(flags['not-expect'] || []);
  const failures = assertExpectations(result.answer, { expect, notExpect });
  const ok = result.finished && !result.error && failures.length === 0;

  const out = {
    ok,
    threadId: result.threadId,
    runId: result.runId,
    answer: result.answer,
    error: result.error,
    failures,
    startedAt: result.startedAt,
    finishedAt: result.finishedAt,
    elapsedMs: result.elapsedMs,
  };
  if (flags.out) out.artifacts = saveArtifacts(flags.out, result, { ok, failures });

  if (flags.json) {
    console.log(JSON.stringify(out, null, 2));
  } else {
    console.log(result.answer || '(无回复)');
    if (result.error) console.error(`[错误] ${result.error}`);
    if (failures.length) console.error(`[断言失败] ${failures.join('；')}`);
    console.error(`\n[threadId] ${result.threadId}  [耗时] ${(result.elapsedMs / 1000).toFixed(1)}s`);
    if (flags.out) console.error(`[产物] ${out.artifacts}`);
  }
  if (!ok) process.exitCode = 2;
  return out;
}

/** 目录名清洗：保留中文、字母、数字、下划线、连字符、点 */
function safeDirName(name) {
  const cleaned = String(name).replace(/[^\w.\-一-鿿]/g, '_').replace(/^\.+/, '_');
  return cleaned.slice(0, 80) || 'case';
}

async function cmdBatch(cfg, flags, positional) {
  const file = positional[0];
  if (!file) die('缺少用例文件：batch <cases.jsonl>');
  const lines = fs.readFileSync(file, 'utf8').split(/\r?\n/).filter((l) => l.trim() && !l.trim().startsWith('//'));
  const cases = lines.map((l, idx) => {
    try {
      const c = JSON.parse(l);
      c.name = c.name || `case-${idx + 1}`;
      return c;
    } catch {
      die(`第 ${idx + 1} 行不是合法 JSON`);
    }
  });
  requireProdWriteConfirmation(cfg, flags, { cmd: 'batch' });

  const parent = flags.out || path.join(WORKSPACE_ROOT, '.runtime', 'scratch');
  fs.mkdirSync(parent, { recursive: true, mode: 0o700 });
  const outDir = flags.out || fs.mkdtempSync(path.join(parent, 'kb-batch-'));
  const token = await login(cfg);
  const results = [];

  for (const c of cases) {
    const startedAt = Date.now();
    const result = await chat(cfg, token, {
      prompt: c.prompt,
      threadId: c.session,
      skill: c.skill,
      agentId: c.agentId,
      title: c.title || c.name,
      timeoutSec: Number(flags.timeout || c.timeout || 300),
      verbose: !!flags.verbose,
    });
    const failures = assertExpectations(result.answer, {
      expect: c.expect || [],
      notExpect: c.notExpect || [],
    });
    const ok = result.finished && !result.error && failures.length === 0;
    const item = {
      name: c.name,
      ok,
      threadId: result.threadId,
      answer: result.answer,
      error: result.error,
      failures,
      elapsedMs: Date.now() - startedAt,
    };
    saveArtifacts(path.join(outDir, safeDirName(c.name)), result, { name: c.name, ok, failures });
    results.push(item);
    console.error(`[${ok ? 'PASS' : 'FAIL'}] ${c.name} (${item.elapsedMs}ms)`);
  }

  const summary = {
    artifacts: outDir,
    total: results.length,
    passed: results.filter((r) => r.ok).length,
    failed: results.filter((r) => !r.ok).length,
    results,
  };
  fs.writeFileSync(path.join(outDir, 'summary.json'), JSON.stringify(summary, null, 2));
  fs.writeFileSync(
    path.join(outDir, 'summary.csv'),
    ['name,ok,threadId,elapsedMs,failures,answer',
      ...results.map((r) => [r.name, r.ok, r.threadId, r.elapsedMs,
        `"${String(r.failures.join('；')).replace(/"/g, '""')}"`,
        `"${String(r.answer || '').replace(/"/g, '""').replace(/\n/g, ' ')}"`].join(','))].join('\n'),
  );
  if (flags.json) console.log(JSON.stringify(summary, null, 2));
  else {
    console.log(`共 ${summary.total} 条，通过 ${summary.passed}，失败 ${summary.failed}`);
    console.log(`产物目录：${outDir}`);
  }
  if (summary.failed > 0) process.exitCode = 2;
  return summary;
}

async function cmdSessions(cfg, flags) {
  const token = await login(cfg);
  const res = await apiPostJson(cfg, token, '/web/agent/api/v1/sessions/list', {
    curPage: Number(flags.page || 1),
    pageSize: Number(flags['page-size'] || 20),
  });
  if (res.code !== 8) die(`列会话失败：${JSON.stringify(res)}`);
  const list = (res.data && res.data.resultlist) || [];
  if (flags.json) { console.log(JSON.stringify(list, null, 2)); return list; }
  for (const s of list) {
    console.log(`${s.sessionId}\t${s.status}\t${s.title || ''}\t${s.createdAt || ''}`);
  }
  return list;
}

async function cmdMessages(cfg, flags) {
  if (!flags.session) die('缺少 --session <sessionId>');
  const token = await login(cfg);
  const res = await apiPostJson(cfg, token, '/web/agent/api/v1/messages/list', {
    sessionId: flags.session,
    limit: Number(flags.limit || 50),
  });
  if (res.code !== 8) die(`读消息失败：${JSON.stringify(res)}`);
  const data = res.data || {};
  const list = Array.isArray(data) ? data : data.messages || [];
  if (flags.json) { console.log(JSON.stringify(list, null, 2)); return list; }
  for (const m of list) {
    console.log(`[${m.role}] ${formatMessageContent(m.content)}`);
  }
  return list;
}

/** 消息正文是 JSON 字符串（形如 [{"type":"text","text":"..."}]），取文本部分 */
function formatMessageContent(content) {
  if (content == null) return '';
  if (typeof content !== 'string') return JSON.stringify(content);
  try {
    const parsed = JSON.parse(content);
    if (Array.isArray(parsed)) {
      return parsed.map((p) => (p && p.text) || JSON.stringify(p)).join('\n');
    }
    if (parsed && typeof parsed === 'object' && parsed.text) return parsed.text;
    return JSON.stringify(parsed);
  } catch {
    return content;
  }
}

// 单个辅助接口的业务失败只表示该接口失败，不推断对话接口不可用。
function requireApiSuccess(res, label) {
  if (!res || res.code !== 8) {
    const code = res && res.code != null ? String(res.code) : '无';
    throw new Error(`${label}失败：业务码 ${code}`);
  }
  return res;
}

async function cmdAgents(cfg, flags) {
  const token = await login(cfg);
  const res = await apiPostJson(cfg, token, '/web/agent/api/v1/agent/user/list', {});
  requireApiSuccess(res, '查询 Agent 列表');
  if (flags.json) { console.log(JSON.stringify(res, null, 2)); return res; }
  console.log(JSON.stringify(res.data || [], null, 2));
  return res;
}

async function cmdSkills(cfg, flags) {
  const token = await login(cfg);
  const res = await apiPostJson(cfg, token, '/web/agent/api/v1/skill/user/list', {});
  requireApiSuccess(res, '查询 Skill 列表');
  if (flags.json) { console.log(JSON.stringify(res, null, 2)); return res; }
  console.log(JSON.stringify(res.data || [], null, 2));
  return res;
}

/* ------------------------------------------------------------------ 入口 */

const USAGE = `用法：kb_e2e.js <子命令> [参数]

  login [--force]                    登录并打印账号信息及令牌缓存路径
  token-path                         离线输出当前环境对应的隔离令牌缓存路径
  api <METHOD> <PATH>                复用当前环境令牌调用站内 REST 接口
      [--data <JSON> | --data-file <文件>]
  ask "<问题>"                       登录 + 发起对话
  ask --file <文件>                  从文件读取问题
  ask --session <sessionId>          在已有会话上继续对话
  ask --skill <名称>                 指定技能
  ask --agent-id <id>                指定 agent
  ask --expect "关键词"              断言回复包含关键词（可重复）
  ask --not-expect "关键词"          断言回复不包含关键词（可重复）
  ask --out <目录>                   保存产物
  batch <cases.jsonl> [--out <目录>] 批量执行用例
  sessions [--page N] [--page-size N] 列出最近会话
  messages --session <sessionId>    读取会话消息
  agents                            列出可用 agent
  skills                            列出可用技能

配置：KB_ENV_FILE 选择 .env.test、.env.preprod、.env.prod 或 .env.bloc
也可完整提供 KB_URL、KB_COMPANY_ID、KB_USERNAME、KB_PASSWORD，进程变量模式支持 --url <地址>
通用：--token-file <路径> --timeout <秒> --verbose --json
生产保护：针对生产环境执行 ask / batch / 非只读 api 须显式加 --confirm-prod
回归：--cache-only 只用有效的默认隔离缓存，不重登、不迁移、不允许路径覆盖；--data-file - 从标准输入读取
`;

async function main() {
  const { positional, flags } = parseArgs(process.argv.slice(2));
  const cmd = positional.shift();
  if (!cmd || flags.help) { console.log(USAGE); process.exit(flags.help ? 0 : 1); }

  const cfg = resolveConfig(flags);
  switch (cmd) {
    case 'login': return cmdLogin(cfg, flags);
    case 'token-path': return cmdTokenPath(cfg, flags);
    case 'api': return cmdApi(cfg, flags, positional);
    case 'ask': return cmdAsk(cfg, flags, positional);
    case 'batch': return cmdBatch(cfg, flags, positional);
    case 'sessions': return cmdSessions(cfg, flags);
    case 'messages': return cmdMessages(cfg, flags);
    case 'agents': return cmdAgents(cfg, flags);
    case 'skills': return cmdSkills(cfg, flags);
    default:
      console.error(`未知子命令：${cmd}\n`);
      console.log(USAGE);
      process.exit(1);
  }
}

if (require.main === module) {
  main().catch((err) => {
    die(err && err.message ? err.message : String(err));
  });
}

module.exports = {
  apiRequest,
  chat,
  deriveEnvLabel,
  isProdTarget,
  isReadOnlyApiCall,
  readTokenCache,
  requireApiSuccess,
  requireProdWriteConfirmation,
  resolveConfig,
  resolveTokenCachePath,
  writeTokenCache,
};
