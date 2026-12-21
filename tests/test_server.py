"""End-to-end tests for Prompt Data backend: auth, rate-limit, copy stats, CRUD, backup, subpath."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path

from backend.auth import hash_passcode
from backend.server import AppConfig, PromptDataServer

TEST_PASSCODE = "demo-pass-2026"
TEST_SECRET = "a" * 64


class PromptDataServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "test.db"
        self.config = AppConfig(
            host="127.0.0.1",
            port=0,
            base_path="/prompt-data",
            db_path=self.db_path,
            passcode_hash=hash_passcode(TEST_PASSCODE, iterations=20_000),
            session_secret=TEST_SECRET,
            dev_no_auth=False,
            cookie_secure=False,
        )
        self.server = PromptDataServer(self.config)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

        self.cookies = CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookies))

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self._tmp.cleanup()

    def request_json(
        self,
        method: str,
        path: str,
        payload: dict | None = None,
        headers: dict[str, str] | None = None,
        use_cookies: bool = True,
    ) -> tuple[int, dict, dict]:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req_headers = {"Content-Type": "application/json"}
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers=req_headers,
            method=method,
        )
        opener = self.opener if use_cookies else urllib.request.build_opener()
        try:
            with opener.open(req) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                return resp.status, dict(resp.headers.items()), body
        except urllib.error.HTTPError as err:
            raw = err.read().decode("utf-8")
            body = json.loads(raw) if raw else {}
            return err.code, dict(err.headers.items()), body

    def login(self, passcode: str = TEST_PASSCODE, ip: str = "198.51.100.10") -> tuple[int, dict, dict]:
        return self.request_json(
            "POST",
            "/prompt-data/api/auth/login",
            {"passcode": passcode},
            headers={"X-Real-IP": ip, "X-Forwarded-Prefix": "/prompt-data"},
        )

    def test_health_and_unauthenticated_lockdown(self) -> None:
        status, _, body = self.request_json("GET", "/prompt-data/api/health", use_cookies=False)
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["basePath"], "/prompt-data")

        status, _, body = self.request_json("GET", "/prompt-data/api/auth/status", use_cookies=False)
        self.assertEqual(status, 200)
        self.assertFalse(body["authenticated"])

        status, _, _ = self.request_json("GET", "/prompt-data/api/bootstrap", use_cookies=False)
        self.assertEqual(status, 401)

        status, _, _ = self.request_json(
            "POST", "/prompt-data/api/commands/r3-archive-closeout/copy", {}, use_cookies=False
        )
        self.assertEqual(status, 401)

    def test_login_rate_limit_and_cookie_scope(self) -> None:
        attacker_ip = "198.51.100.99"
        for _ in range(10):
            status, _, _ = self.login(passcode="wrong-pass", ip=attacker_ip)
            self.assertEqual(status, 401)
        status, _, body = self.login(passcode=TEST_PASSCODE, ip=attacker_ip)
        self.assertEqual(status, 429)
        self.assertIn("retryAfter", body)

        # Legitimate IP succeeds and gets scoped HttpOnly cookie
        status, headers, body = self.login(passcode=TEST_PASSCODE, ip="198.51.100.20")
        self.assertEqual(status, 200)
        self.assertTrue(body["authenticated"])
        set_cookie = headers.get("Set-Cookie", "")
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("Path=/prompt-data", set_cookie)

    def test_copy_stats_ranking_and_reset(self) -> None:
        self.assertEqual(self.login()[0], 200)

        for _ in range(3):
            status, _, body = self.request_json("POST", "/prompt-data/api/commands/r3-archive-closeout/copy", {})
            self.assertEqual(status, 200)
        self.assertEqual(body["count"], 3)

        status, _, body = self.request_json("POST", "/prompt-data/api/commands/r5-merged-shortcut/copy", {})
        self.assertEqual(status, 200)
        self.assertEqual(body["count"], 1)

        status, _, boot = self.request_json("GET", "/prompt-data/api/bootstrap")
        self.assertEqual(status, 200)
        self.assertEqual(len(boot["routes"]), 5)
        self.assertEqual(len(boot["commands"]), 11)
        by_id = {c["id"]: c for c in boot["commands"]}
        self.assertEqual(by_id["r3-archive-closeout"]["count"], 3)
        self.assertEqual(by_id["r5-merged-shortcut"]["count"], 1)

        # Reset one count
        status, _, reset = self.request_json("POST", "/prompt-data/api/commands/r5-merged-shortcut/reset-count", {})
        self.assertEqual(status, 200)
        self.assertEqual(reset["count"], 0)

    def test_custom_command_crud_quick_vars_and_backup_restore(self) -> None:
        self.assertEqual(self.login()[0], 200)

        # Create custom command with {{repo}} variable
        status, _, created = self.request_json(
            "POST",
            "/prompt-data/api/custom-commands",
            {
                "title": "检查仓库发布说明",
                "routeId": "route-3",
                "trigger": "发版前核对",
                "template": "检查 {{repo}} 的 CHANGELOG 与版本标签是否一致。",
                "output": "发布说明核对结果",
                "guardrail": "未核对完禁止打 tag",
            },
        )
        self.assertEqual(status, 201)
        cmd_id = created["id"]
        self.assertEqual([v["key"] for v in created["vars"]], ["repo"])

        # Update custom command
        status, _, updated = self.request_json(
            "PUT",
            f"/prompt-data/api/custom-commands/{cmd_id}",
            {
                "title": "检查仓库发布说明 v2",
                "routeId": "custom",
                "trigger": "发版前",
                "template": "核对 {{repo}} 的 {{version}} 变更摘要。",
                "output": "核对表",
                "guardrail": "",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual([v["key"] for v in updated["vars"]], ["repo", "version"])

        # Copy custom command twice
        self.request_json("POST", f"/prompt-data/api/commands/{cmd_id}/copy", {})
        self.request_json("POST", f"/prompt-data/api/commands/{cmd_id}/copy", {})

        # Persist quick vars
        status, _, qv = self.request_json("PUT", "/prompt-data/api/quick-vars", {"project": "demo-app"})
        self.assertEqual(status, 200)
        self.assertEqual(qv["quickVars"]["project"], "demo-app")

        # Export full state
        status, _, exported = self.request_json("GET", "/prompt-data/api/state/export")
        self.assertEqual(status, 200)
        self.assertEqual(len(exported["customCommands"]), 1)
        self.assertEqual(exported["stats"][cmd_id]["count"], 2)

        # Delete custom command
        status, _, deleted = self.request_json("DELETE", f"/prompt-data/api/custom-commands/{cmd_id}")
        self.assertEqual(status, 200)
        self.assertEqual(deleted["deleted"], cmd_id)

        # Restore via import
        status, _, imp = self.request_json(
            "POST",
            "/prompt-data/api/state/import",
            {"mode": "merge", "data": exported},
        )
        self.assertEqual(status, 200)
        self.assertEqual(imp["importedCustomCommands"], 1)

        # Verify restored command + count
        _, _, boot = self.request_json("GET", "/prompt-data/api/bootstrap")
        restored = next((c for c in boot["commands"] if c["id"] == cmd_id), None)
        self.assertIsNotNone(restored)
        self.assertEqual(restored["count"], 2)

    def test_static_serving_and_traversal_blocked(self) -> None:
        req = urllib.request.Request(f"{self.base_url}/prompt-data/")
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 200)
            html = resp.read().decode("utf-8")
            self.assertIn("Prompt Data", html)

        head_req = urllib.request.Request(f"{self.base_url}/prompt-data/", method="HEAD")
        with urllib.request.urlopen(head_req) as resp:
            self.assertEqual(resp.status, 200)

        head_health = urllib.request.Request(f"{self.base_url}/prompt-data/api/health", method="HEAD")
        with urllib.request.urlopen(head_health) as resp:
            self.assertEqual(resp.status, 200)

        status, _, _ = self.request_json("GET", "/prompt-data/../../etc/passwd", use_cookies=False)
        self.assertIn(status, {403, 404})


if __name__ == "__main__":
    unittest.main()
