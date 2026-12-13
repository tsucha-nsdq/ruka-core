"""端末の合言葉（RUKA_CONSOLE_REQUIRE_DEVICE=1）のテスト。一時フォルダ・モックだけ。

  .venv-console/bin/python -m unittest discover -s console/tests -t .
"""
import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from console import app as console_app
from console import devices
from ruka_core import chat

OWNER = "owner@example.com"
H = {"Tailscale-User-Login": OWNER}
BASE = "http://127.0.0.1:8765"
REG_H = {**H, "Origin": BASE, "X-Ruka-Console": "1"}
CLI = Path(console_app.__file__).resolve().parent.parent / "bin" / "ruka-console-device"


class DeviceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ruka-console-dev-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = self.tmp / "console"
        env = {"RUKA_CHAT_STATE": str(self.tmp / "chat"), "RUKA_COUNCIL_STATE": str(self.tmp / "council"),
               "RUKA_CONSOLE_STATE": str(self.state), "RUKA_CONSOLE_OWNER": OWNER, "RUKA_CONSOLE_REQUIRE_DEVICE": "1"}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(lambda: os.environ.pop("RUKA_CONSOLE_ORIGIN", None))
        chat.new_session("c1")
        self.state.mkdir()
        (self.state / "allow.json").write_text(json.dumps({"chats": ["c1"]}), encoding="utf-8")
        self.client = TestClient(console_app.app, base_url=BASE)

    def new_client(self):
        return TestClient(console_app.app, base_url=BASE)

    def reg(self, code, client=None, name=None):
        body = {"code": code}
        if name:
            body["name"] = name
        return (client or self.client).post("/ruka-console/api/devices/register", json=body, headers=REG_H)

    def enroll(self, name="iphone", client=None):
        c = client or self.client
        r = self.reg(devices.add(name), c)
        self.assertEqual(r.status_code, 200, r.text)
        return c

    # 登録の流れ
    def test_register_flow_and_cookie(self):
        code = devices.add("iphone")
        self.assertEqual(self.client.get("/ruka-console/api/chats", headers=H).status_code, 401)
        r = self.reg(code)
        self.assertEqual(r.status_code, 200)
        sc = r.headers["set-cookie"]
        for want in ("ruka_device=", "HttpOnly", "SameSite=strict", "Path=/ruka-console", f"Max-Age={30 * 24 * 3600}"):
            self.assertIn(want, sc)
        self.assertNotIn("Secure", sc)                                                # http のとき
        self.assertEqual(self.client.get("/ruka-console/api/chats", headers=H).status_code, 200)
        self.assertEqual(self.reg(code, self.new_client()).status_code, 403)          # コードは 1 回だけ
        devs = devices.list_devices()
        self.assertEqual([d["name"] for d in devs], ["iphone"])

    def test_cookie_secure_when_https_origin(self):
        with mock.patch.dict(os.environ, {"RUKA_CONSOLE_ORIGIN": "https://x.example.ts.net"}):
            c = TestClient(console_app.app, base_url="https://x.example.ts.net")
            r = c.post("/ruka-console/api/devices/register", json={"code": devices.add("a")},
                       headers={**H, "Origin": "https://x.example.ts.net", "X-Ruka-Console": "1"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("Secure", r.headers["set-cookie"])

    def test_register_requires_origin_header_and_owner(self):
        code = devices.add("a")
        self.assertEqual(self.client.post("/ruka-console/api/devices/register", json={"code": code}, headers=H).status_code, 403)
        self.assertEqual(self.client.post("/ruka-console/api/devices/register", json={"code": code},
                                          headers={"Origin": BASE, "X-Ruka-Console": "1"}).status_code, 403)
        self.assertEqual(self.client.post("/ruka-console/api/devices/register", json={"code": code},
                                          headers={**REG_H, "Origin": "http://evil.example"}).status_code, 403)
        self.assertEqual(devices.list_devices(), [])
        self.assertEqual(self.reg(code).status_code, 200)                              # 失敗はコードを消さない

    def test_code_expires_in_10_minutes(self):
        code = devices.add("a")
        real = devices.time.time()
        with mock.patch.object(devices.time, "time", return_value=real + 601):
            self.assertEqual(self.reg(code).status_code, 403)
        code2 = devices.add("b")
        with mock.patch.object(devices.time, "time", return_value=real + 590):
            self.assertEqual(self.reg(code2).status_code, 200)

    def test_five_wrong_codes_clear_pending(self):
        code = devices.add("a")
        for _ in range(4):
            self.assertEqual(self.reg("wrong-code").status_code, 403)
        self.assertEqual(self.reg("wrong-code").status_code, 403)                      # 5 回目で pending を全部消す
        self.assertEqual(self.reg(code).status_code, 403)
        self.assertEqual(devices.list_devices(), [])

    def test_four_wrong_then_right_still_works(self):
        code = devices.add("a")
        for _ in range(4):
            self.reg("wrong-code")
        self.assertEqual(self.reg(code).status_code, 200)

    # 確かめ
    def test_no_cookie_is_401_for_every_request(self):
        for path in ("/ruka-console/api/chats", "/ruka-console/api/chats/c1", "/ruka-console/api/status", "/ruka-console/api/council", "/ruka-console/api/project", "/ruka-console/api/chats/c1/say/key-0001-aaaa"):
            r = self.client.get(path, headers=H)
            self.assertEqual(r.status_code, 401, path)
            self.assertEqual(r.json()["error"], "device_not_registered")
        r = self.client.post("/ruka-console/api/chats/c1/say", json={"text": "x", "key": "key-0001-aaaa"}, headers=REG_H)
        self.assertEqual(r.status_code, 401)
        self.assertEqual(chat.read_messages("c1"), [])

    def test_free_paths(self):
        self.assertEqual(self.client.get("/ruka-console/healthz").status_code, 200)
        for path in ("/ruka-console/", "/ruka-console/app.js", "/ruka-console/style.css", "/ruka-console/register", "/ruka-console/register.js"):
            self.assertEqual(self.client.get(path, headers=H).status_code, 200, path)
            self.assertEqual(self.client.get(path, headers={}).status_code, 403, path)    # 利用者の名前は要る

    def test_header_alone_or_cookie_alone_is_not_enough(self):
        self.enroll()
        token = self.client.cookies.get("ruka_device")
        other = self.new_client()
        self.assertEqual(other.get("/ruka-console/api/chats", headers=H).status_code, 401)             # ヘッダーだけ偽る
        other.cookies.set("ruka_device", "x" * 43)
        self.assertEqual(other.get("/ruka-console/api/chats", headers=H).status_code, 401)             # 違う合言葉
        other.cookies.set("ruka_device", token, domain="127.0.0.1")
        self.assertEqual(other.get("/ruka-console/api/chats", headers={}).status_code, 403)            # 合言葉だけでは入れない
        self.assertEqual(other.get("/ruka-console/api/chats", headers=H).status_code, 200)

    def test_revoked_device_is_401(self):
        self.enroll("iphone")
        self.assertEqual(self.client.get("/ruka-console/api/chats", headers=H).status_code, 200)
        self.assertEqual(devices.revoke("iphone"), 1)
        self.assertEqual(self.client.get("/ruka-console/api/chats", headers=H).status_code, 401)
        self.assertEqual(devices.revoke("iphone"), 0)

    def test_revoke_by_id_and_revoke_all(self):
        a = self.enroll("a")
        b = self.enroll("b", self.new_client())
        c = self.enroll("c", self.new_client())
        dev_c = [d for d in devices.list_devices() if d["name"] == "c"][0]
        self.assertEqual(devices.revoke(dev_c["id"]), 1)
        self.assertEqual(c.get("/ruka-console/api/chats", headers=H).status_code, 401)
        self.assertEqual(a.get("/ruka-console/api/chats", headers=H).status_code, 200)
        self.assertEqual(devices.revoke_all(), 2)
        for cl in (a, b):
            self.assertEqual(cl.get("/ruka-console/api/chats", headers=H).status_code, 401)

    def test_last_used_updates_at_most_every_10_minutes(self):
        self.enroll()
        self.client.get("/ruka-console/api/chats", headers=H)
        first = devices.list_devices()[0]["last_used"]
        self.assertIsInstance(first, int)
        with mock.patch.object(devices.time, "time", return_value=first + 300):
            self.client.get("/ruka-console/api/chats", headers=H)
        self.assertEqual(devices.list_devices()[0]["last_used"], first)
        with mock.patch.object(devices.time, "time", return_value=first + 601):
            self.client.get("/ruka-console/api/chats", headers=H)
        self.assertEqual(devices.list_devices()[0]["last_used"], first + 601)

    def test_files_have_no_secrets_and_are_0600(self):
        code = devices.add("iphone")
        pend = (self.state / "pending.json").read_text(encoding="utf-8")
        self.assertNotIn(code, pend)
        self.reg(code)
        token = self.client.cookies.get("ruka_device")
        self.assertTrue(token)
        body = (self.state / "devices.json").read_text(encoding="utf-8")
        self.assertNotIn(token, body)
        self.assertNotIn(code, body)
        self.assertIn(devices._sha(token), body)
        for name in ("devices.json", "pending.json"):
            self.assertEqual(stat.S_IMODE((self.state / name).stat().st_mode), 0o600, name)
        self.assertEqual(set(json.loads(body)[0]), {"id", "name", "token_sha256", "created", "expires_at", "last_used", "revoked_at"})

    def test_without_env_behaves_as_before(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("RUKA_CONSOLE_REQUIRE_DEVICE")
            self.assertEqual(self.client.get("/ruka-console/api/chats", headers=H).status_code, 200)

    # 有効期限（サーバー側。既定 30 日）
    def test_device_expires_server_side(self):
        self.enroll()
        d = devices.list_devices()[0]
        self.assertEqual(d["expires_at"] - d["created"], 30 * 86400)
        self.assertEqual(self.client.get("/ruka-console/api/chats", headers=H).status_code, 200)
        with mock.patch.object(devices.time, "time", return_value=d["expires_at"] - 5):
            self.assertEqual(self.client.get("/ruka-console/api/chats", headers=H).status_code, 200)       # 期限内
        with mock.patch.object(devices.time, "time", return_value=d["expires_at"] + 1):
            r = self.client.get("/ruka-console/api/chats", headers=H)                                       # 過ぎたら（Cookie は残っていても）
            self.assertEqual((r.status_code, r.json()["error"]), (401, "device_not_registered"))
            self.assertEqual(self.client.get("/ruka-console/api/status", headers=H).status_code, 401)
        self.assertEqual(devices.list_devices()[0]["expires_at"], d["expires_at"])                          # 使っても延長しない

    def test_device_without_expires_at_is_invalid(self):
        self.enroll()
        devs = devices.list_devices()
        del devs[0]["expires_at"]
        (self.state / "devices.json").write_text(json.dumps(devs), encoding="utf-8")
        self.assertEqual(self.client.get("/ruka-console/api/chats", headers=H).status_code, 401)

    def test_device_days_env_and_cookie_max_age(self):
        with mock.patch.dict(os.environ, {"RUKA_CONSOLE_DEVICE_DAYS": "7"}):
            r = self.reg(devices.add("a"))
            self.assertIn(f"Max-Age={7 * 86400}", r.headers["set-cookie"])
            d = devices.list_devices()[0]
            self.assertEqual(d["expires_at"] - d["created"], 7 * 86400)
        for bad in ("0", "-3", "x", ""):
            with mock.patch.dict(os.environ, {"RUKA_CONSOLE_DEVICE_DAYS": bad}):
                self.assertEqual(devices.device_days(), 30)

    def test_cli_list_shows_expiry(self):
        self.enroll()
        env = {**os.environ, "RUKA_CONSOLE_STATE": str(self.state)}
        out = subprocess.run([str(CLI), "list"], capture_output=True, text=True, env=env, timeout=30).stdout
        self.assertIn("期限 " + devices.fmt_time(devices.list_devices()[0]["expires_at"]), out)
        self.assertIn("有効", out)

    def test_cli(self):
        env = {**os.environ, "RUKA_CONSOLE_STATE": str(self.state)}

        def run(*a):
            return subprocess.run([str(CLI), *a], capture_output=True, text=True, env=env, timeout=30)
        r = run("add", "phone")
        self.assertEqual(r.returncode, 0, r.stderr)
        code = r.stdout.strip()
        self.assertEqual(self.reg(code).status_code, 200)
        self.assertIn("phone", run("list").stdout)
        self.assertEqual(run("revoke", "phone").returncode, 0)
        self.assertIn("失効", run("list").stdout)
        self.assertEqual(run("revoke", "phone").returncode, 1)
        self.assertEqual(run("revoke-all").returncode, 0)
        self.assertEqual(run("add").returncode, 2)
        self.assertEqual(run("add", "").returncode, 2)


if __name__ == "__main__":
    unittest.main()
