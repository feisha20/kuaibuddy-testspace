"""在临时工作区调用真实 Node 子命令，拦截全部网络请求，禁止读取项目配置。"""

import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from runner import common  # noqa: E402


class RunnerIdentityTest(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name).resolve()
        cli = self.root / common.KB_E2E.relative_to(common.ROOT)
        cli.parent.mkdir(parents=True)
        shutil.copyfile(common.KB_E2E, cli)
        (self.root / ".env.test").write_text(
            "url=https://test.example.invalid/work\ncompanyid=demo\nusrname=fixture\npassword=dummy\n"
        )
        (self.root / "offline.cjs").write_text("""
            global.fetch = async (url, init) => {
              const fs = require('node:fs');
              fs.appendFileSync('attempts', '1');
              if (url !== 'https://test.example.invalid/check' ||
                  init.headers.Authorization !== 'Bearer fixture' || init.redirect !== 'error') {
                throw new Error('unexpected request');
              }
              const input = JSON.parse(init.body || '{}');
              if (process.argv.join(' ').includes('private-body')) throw new Error('body in argv');
              return new Response(JSON.stringify({code: 8, data: input}), {status: input.status || 200});
            };
        """)
        env = patch.dict(os.environ, {"PATH": os.environ["PATH"], "NODE_OPTIONS": "--require ./offline.cjs"}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.ctx = common.RunnerContext(
            "test", self.root / "run", skip_login=True, root=self.root, kb_e2e_path=cli
        )
        opener = patch.object(common.DIRECT_OPENER, "open")
        self.open = opener.start()
        self.addCleanup(opener.stop)
        self.token = {
            "baseUrl": "https://test.example.invalid", "companyId": "demo", "username": "fixture",
            "expiresAt": int(time.time() * 1000) + 3600_000, "accessToken": "fixture",
        }
        import hashlib
        identity = "https://test.example.invalid|demo|fixture"
        suffix = hashlib.sha256(identity.encode()).hexdigest()[:12]
        self.cache = self.root / ".runtime/cache/kuaibuddy" / f"token-test-{suffix}.json"
        self.cache.parent.mkdir(parents=True)
        self.cache.write_text(json.dumps(self.token))
        # 即使存在匹配的旧版缓存，回归也不得使用。
        legacy = self.root / ".runtime/cache/kuaibuddy-preprod/token.json"
        legacy.parent.mkdir()
        legacy.write_text(json.dumps(self.token))

    def assert_no_request(self):
        self.open.assert_not_called()
        self.assertFalse((self.root / "attempts").exists())

    def test_invalid_cache_never_sends_or_relogs(self):
        for override in (
            {"baseUrl": "https://preprod.example.invalid"}, {"companyId": "other"}, {"username": "other"},
            {"expiresAt": 0}, {"expiresAt": int(time.time() * 1000) + 30_000}, {"accessToken": " "},
        ):
            with self.subTest(field=next(iter(override))):
                self.cache.write_text(json.dumps({**self.token, **override}))
                with self.assertRaises(RuntimeError):
                    self.ctx.api_json("GET", "/check")
                with self.assertRaises(RuntimeError):
                    self.ctx.open_sse("/events")
                with self.assertRaises(RuntimeError):
                    self.ctx.api_multipart("/upload", {}, "file", "demo", b"data")
                self.assert_no_request()
        ask = self.ctx._run_kb_e2e(["ask", "test", "--json"])
        self.assertFalse(ask["ok"])
        self.assert_no_request()

    def test_explicit_cache_override_or_other_environment_rejected_even_on_login(self):
        for key, value in (("KB_TOKEN_FILE", self.cache), ("KB_TOKEN_DIR", self.cache.parent)):
            with patch.dict(os.environ, {key: str(value)}):
                with self.assertRaises(RuntimeError):
                    self.ctx.login_force()
                with self.assertRaises(RuntimeError):
                    self.ctx.api_json("GET", "/check")
        self.ctx.env_file = ".env.prod"
        with self.assertRaises(RuntimeError):
            self.ctx.open_sse("/events")
        self.assert_no_request()

    def test_cache_change_between_validation_and_read(self):
        approved = self.ctx._run_kb_e2e(["token-path", "--json"])
        self.assertTrue(approved["ok"])
        self.assertNotIn("accessToken", approved)
        self.cache.write_text(json.dumps({**self.token, "username": "other"}))
        with patch.object(self.ctx, "_run_kb_e2e", return_value=approved):
            with self.assertRaisesRegex(RuntimeError, "缓存发生变化"):
                self.ctx.open_sse("/events")
        self.assert_no_request()

    def test_verified_requests_and_http_failure(self):
        body = {"name": "private-body", "status": 200}
        self.assertEqual(self.ctx.api_json("POST", "/check", body), {"code": 8, "data": body})
        self.assertEqual(self.ctx.api_json("POST", "/check", {"status": 503}), {"httpStatus": 503, "code": -1})
        self.ctx.open_sse("/events")
        req = self.open.call_args.args[0]
        self.assertEqual(req.full_url, "https://test.example.invalid/events")
        self.assertEqual(req.get_header("Authorization"), "Bearer fixture")
        with self.assertRaises(ValueError):
            self.ctx.open_sse("//preprod.example.invalid")
        self.assertEqual(self.open.call_count, 1)
        self.assertEqual((self.root / "attempts").read_text(), "11")
