"""段 E の導入の前の条件：Cookie の道・Unix ソケット・端末の期限・policy の重ねの範囲・ログに秘密を残さない。
import unittest
モック・一時フォルダ（mkdtemp、0700）だけ。本物のモデル・外への通信は呼ばない。

  .venv-console/bin/python -m unittest discover -s console/tests -t .
"""
import http.client
import json
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from console import app as console_app
from console import devices
from console.tests.test_console import OWNER, PW_HOME, PW_PY, _free_port
from ruka_core import chat, context

REPO = Path(console_app.__file__).resolve().parent.parent
RUN_SH = REPO / "deploy/console/run.sh"
ORIGIN = "https://console.example.ts.net:8444"
HOST = "console.example.ts.net:8444"


class UnixConn(http.client.HTTPConnection):
    """Unix ソケットへつなぐ HTTP（curl --unix-socket 相当）。"""

    def __init__(self, path, host=HOST):
        super().__init__(host, timeout=30)
        self._path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(30)
        self.sock.connect(self._path)


class PathCookieTest(unittest.TestCase):
    """Cookie は Path=/ruka-console で出す（TestClient で見る）。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ruka-console-iso-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = {"RUKA_CHAT_STATE": str(self.tmp / "chat"), "RUKA_COUNCIL_STATE": str(self.tmp / "council"),
               "RUKA_CONSOLE_STATE": str(self.tmp / "console"), "RUKA_CONSOLE_OWNER": OWNER, "RUKA_CONSOLE_REQUIRE_DEVICE": "1"}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        (self.tmp / "console").mkdir()
        from fastapi.testclient import TestClient
        self.client = TestClient(console_app.app, base_url="http://127.0.0.1:8765")

    def test_set_cookie_path_is_prefix_only(self):
        r = self.client.post("/ruka-console/api/devices/register", json={"code": devices.add("a")},
                             headers={"Tailscale-User-Login": OWNER, "Origin": "http://127.0.0.1:8765", "X-Ruka-Console": "1"})
        self.assertEqual(r.status_code, 200)
        sc = r.headers["set-cookie"]
        self.assertIn("Path=/ruka-console", sc)
        self.assertNotRegex(sc, r"Path=/(;|$)")
        self.assertIn(f"Max-Age={30 * 86400}", sc)

    def test_every_route_is_under_prefix(self):
        paths = [r.path for r in console_app.app.routes if hasattr(r, "methods")]
        self.assertTrue(paths)
        for path in paths:
            self.assertTrue(path in ("/", "/ruka-console") or path.startswith("/ruka-console/"), path)

    def test_old_paths_are_gone_and_root_redirects(self):
        h = {"Tailscale-User-Login": OWNER}
        for old in ("/api/status", "/app.js", "/register", "/style.css"):
            self.assertEqual(self.client.get(old, headers=h).status_code, 401, old)       # 合言葉が無いので 401（あっても 404）
        for src in ("/", "/ruka-console"):
            r = self.client.get(src, headers=h, follow_redirects=False)
            self.assertEqual((r.status_code, r.headers["location"]), (307, "/ruka-console/"), src)
        self.assertEqual(self.client.get("/", follow_redirects=False).status_code, 403)

    def test_foreign_cookies_are_ignored(self):
        """ほかのサービスの Cookie が付いていても、使わない（device 判定は ruka_device だけ）。"""
        h = {"Tailscale-User-Login": OWNER}
        self.client.cookies.set("acct_session", "foreign-secret", domain="127.0.0.1")
        r = self.client.get("/ruka-console/api/status", headers=h)
        self.assertEqual(r.status_code, 401)
        self.assertNotIn("foreign-secret", r.text)


@unittest.skipUnless(PW_PY.exists() and (PW_HOME / "browsers").is_dir(), "Playwright が無い")
class PlaywrightCookiePathTest(unittest.TestCase):
    """本物のブラウザで、同じホストの別の道（別のポートの待ち受け）に Cookie が付かないことを見る（127.0.0.1・モックだけ）。"""

    def setUp(self):
        import uvicorn
        self.tmp = Path(tempfile.mkdtemp(prefix="ruka-console-pwc-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.port = _free_port()
        env = {"RUKA_CHAT_STATE": str(self.tmp / "chat"), "RUKA_COUNCIL_STATE": str(self.tmp / "council"),
               "RUKA_CONSOLE_STATE": str(self.tmp / "console"), "RUKA_CONSOLE_OWNER": OWNER,
               "RUKA_CONSOLE_REQUIRE_DEVICE": "1", "RUKA_CONSOLE_ORIGIN": f"http://127.0.0.1:{self.port}"}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        (self.tmp / "console").mkdir()
        (self.tmp / "console" / "allow.json").write_text(json.dumps({"chats": []}), encoding="utf-8")
        self.server = uvicorn.Server(uvicorn.Config(console_app.app, host="127.0.0.1", port=self.port, log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        for _ in range(100):
            if self.server.started:
                break
            time.sleep(0.1)
        self.assertTrue(self.server.started)
        self.addCleanup(self.stop)
        seen = self.seen = {}

        class Recorder(BaseHTTPRequestHandler):
            def do_GET(self):
                seen[self.path] = self.headers.get("Cookie")
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):
                pass
        self.other = HTTPServer(("127.0.0.1", 0), Recorder)
        self.other_thread = threading.Thread(target=self.other.serve_forever, daemon=True)
        self.other_thread.start()
        self.addCleanup(lambda: (self.other.shutdown(), self.other.server_close()))

    def stop(self):
        self.server.should_exit = True
        self.thread.join(10)

    def test_cookie_not_sent_to_other_paths(self):
        code = devices.add("pw")
        env = {**os.environ, "PLAYWRIGHT_BROWSERS_PATH": str(PW_HOME / "browsers")}
        r = subprocess.run([str(PW_PY), str(Path(__file__).with_name("pw_cookie.py")), f"http://127.0.0.1:{self.port}",
                            f"http://127.0.0.1:{self.other.server_address[1]}", OWNER, code],
                           capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(out["cookies"], [{"name": "ruka_device", "path": "/ruka-console", "httpOnly": True}])
        for path in ("/acct/x", "/imagegen/", "/roadbook/", "/roadbook-mock/", "/roadbook-preview/", "/", "/ruka-console-evil/"):
            self.assertIn(path, self.seen, path)
            self.assertIsNone(self.seen[path], f"{path} に Cookie が付いた：{self.seen[path]}")
        self.assertIn("ruka_device=", self.seen["/ruka-console/ctl"] or "")         # 対照：/ruka-console の下には付く（試験が空振りでない）


class RunShTest(unittest.TestCase):
    """run.sh の起動の引数・環境（uvicorn は差し替えて、引数と環境を写すだけ）。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ruka-console-run-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.run_dir = self.tmp / "rundir"
        (self.run_dir / ".venv-console/bin").mkdir(parents=True)
        fake = self.run_dir / ".venv-console/bin/uvicorn"
        fake.write_text('#!/bin/sh\necho "ARGS $*"\necho "LOCAL=${RUKA_POLICY_LOCAL:-}"\necho "SCOPE=${RUKA_POLICY_SCOPE:-}"\n'
                        'echo "UMASK=$(umask)"\n', encoding="utf-8")
        fake.chmod(0o755)
        (self.run_dir / ".venv-console/bin/python").symlink_to(sys.executable)
        self.state = self.tmp / "state"

    def run_sh(self, **extra):
        env = {"PATH": os.environ["PATH"], "HOME": str(self.tmp), "RUKA_CONSOLE_RUN_DIR": str(self.run_dir),
               "RUKA_CONSOLE_STATE": str(self.state), "RUKA_CONSOLE_OWNER": OWNER, "RUKA_CONSOLE_REQUIRE_DEVICE": "1", **extra}
        return subprocess.run(["/bin/sh", str(RUN_SH)], capture_output=True, text=True, env=env, timeout=30)

    def test_uds_is_default(self):
        r = self.run_sh()
        self.assertEqual(r.returncode, 0, r.stderr)
        sock = self.state / "run" / "console.sock"
        self.assertIn("--fd ", r.stdout)                                            # 0600 で作ったソケットを渡す（--uds は 0666 にする）
        self.assertEqual(stat.S_IMODE(sock.stat().st_mode), 0o600)
        self.assertIn("--no-server-header", r.stdout)
        self.assertNotIn("--host", r.stdout)
        self.assertNotIn("--port", r.stdout)
        self.assertNotIn("--uds", r.stdout)
        self.assertEqual(stat.S_IMODE((self.state / "run").stat().st_mode), 0o700)
        self.assertIn("UMASK=0077", r.stdout)

    def test_tcp_only_when_asked(self):
        r = self.run_sh(RUKA_CONSOLE_LISTEN="tcp")
        self.assertIn("--host 127.0.0.1 --port 7790", r.stdout)
        self.assertNotIn("--fd", r.stdout)
        r = self.run_sh(RUKA_CONSOLE_LISTEN="xxx")
        self.assertNotEqual(r.returncode, 0)

    def test_policy_local_only_via_console_variable(self):
        r = self.run_sh(RUKA_POLICY_LOCAL="/tmp/leak", RUKA_POLICY_SCOPE="console")      # 外から入れても通さない
        self.assertIn("LOCAL=\n", r.stdout)
        self.assertIn("SCOPE=\n", r.stdout)
        r = self.run_sh(RUKA_CONSOLE_POLICY_LOCAL="/x/policy-local.json")
        self.assertIn("LOCAL=/x/policy-local.json\n", r.stdout)
        self.assertIn("SCOPE=console\n", r.stdout)

    def test_refuses_without_auth_settings(self):
        r = self.run_sh(RUKA_CONSOLE_OWNER="")
        self.assertNotEqual(r.returncode, 0)
        r = self.run_sh(RUKA_CONSOLE_REQUIRE_DEVICE="0")
        self.assertNotEqual(r.returncode, 0)


def _scan_files(*roots):
    for root in roots:
        for p in Path(root).rglob("*"):
            if p.is_file() and not p.is_symlink() and p.name not in ("messages.jsonl", "transcript.md", "console.sock"):
                yield p


class UdsServerTest(unittest.TestCase):
    """run.sh で本物の uvicorn を Unix ソケットで起動する（試験の中だけ・一時フォルダ・モック）。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="ruka-console-uds-"))
        cls.addClassCleanup(shutil.rmtree, cls.tmp, True)
        cls.state = cls.tmp / "console"
        cls.state.mkdir(mode=0o700)
        cls.chat_state = cls.tmp / "chat"
        env = {"RUKA_CHAT_STATE": str(cls.chat_state), "RUKA_COUNCIL_STATE": str(cls.tmp / "council"),
               "RUKA_CONSOLE_STATE": str(cls.state), "RUKA_CONSOLE_OWNER": OWNER}
        p = mock.patch.dict(os.environ, env)
        p.start()
        cls.addClassCleanup(p.stop)
        hub = cls.tmp / "hub"
        (hub / "docs/00_overview").mkdir(parents=True)
        chat.new_session("pj", project="ruka-core", hub=hub)
        (cls.state / "allow.json").write_text(json.dumps({"chats": ["pj"]}), encoding="utf-8")
        cls.policy_local = cls.tmp / "policy-local.json"
        cls.policy_local.write_text(json.dumps({"scope": "console", "targets": {"ollama-qwen3": {"enabled": True}}}), encoding="utf-8")
        cls.policy_local.chmod(0o600)
        # 動かす用の作業ツリーの代わり：コードは本物の場所へのリンク、venv はいまの Python の venv
        cls.run_dir = cls.tmp / "rundir"
        cls.run_dir.mkdir()
        (cls.run_dir / ".venv-console").symlink_to(sys.prefix)
        for name in ("console", "ruka_core", "policy"):
            (cls.run_dir / name).symlink_to(REPO / name)
        cls.out_path, cls.err_path = cls.tmp / "stdout.txt", cls.tmp / "stderr.txt"
        env = {"PATH": os.environ["PATH"], "HOME": str(cls.tmp), "RUKA_CONSOLE_RUN_DIR": str(cls.run_dir),
               "RUKA_CHAT_STATE": str(cls.chat_state), "RUKA_COUNCIL_STATE": str(cls.tmp / "council"),
               "RUKA_CONSOLE_STATE": str(cls.state), "RUKA_CONSOLE_OWNER": OWNER, "RUKA_CONSOLE_ORIGIN": ORIGIN,
               "RUKA_CONSOLE_REQUIRE_DEVICE": "1", "RUKA_CONSOLE_POLICY_LOCAL": str(cls.policy_local),
               "RUKA_CONSOLE_HUB": str(hub)}
        cls.proc = subprocess.Popen(["/bin/sh", str(RUN_SH)], env=env, stdout=open(cls.out_path, "wb"),
                                    stderr=open(cls.err_path, "wb"), cwd=str(cls.tmp))
        cls.addClassCleanup(cls.stop)
        cls.sock = cls.state / "run" / "console.sock"
        for _ in range(150):
            if cls.sock.exists():
                try:
                    c = UnixConn(str(cls.sock))
                    c.request("GET", "/ruka-console/healthz")
                    if c.getresponse().status == 200:
                        break
                except OSError:
                    pass
            time.sleep(0.1)
        else:
            raise AssertionError("Console が立ち上がらない：" + cls.err_path.read_text(errors="replace")[-2000:])

    @classmethod
    def stop(cls):
        cls.proc.send_signal(signal.SIGTERM)
        try:
            cls.proc.wait(10)
        except subprocess.TimeoutExpired:
            cls.proc.kill()

    def req(self, method, path, host=HOST, headers=None, body=None, owner=True):
        h = {"Host": host, **({"Tailscale-User-Login": OWNER} if owner else {}), **(headers or {})}
        c = UnixConn(str(self.sock), host)
        c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        for k, v in h.items():
            c.putheader(k, v)
        data = json.dumps(body).encode() if body is not None else None
        if data is not None:
            c.putheader("Content-Type", "application/json")
            c.putheader("Content-Length", str(len(data)))
        c.endheaders(data)
        r = c.getresponse()
        text = r.read().decode("utf-8", "replace")
        c.close()
        return r, text

    def register(self, name):
        r, _ = self.req("POST", "/ruka-console/api/devices/register", headers={"Origin": ORIGIN, "X-Ruka-Console": "1"},
                        body={"code": devices.add(name)})
        self.assertEqual(r.status, 200)
        return r.getheader("set-cookie").split(";")[0]

    def test_socket_and_dir_permissions(self):
        self.assertEqual(stat.S_IMODE(self.sock.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.sock.parent.stat().st_mode), 0o700)

    def test_no_tcp_listener_and_no_server_header(self):
        r, _ = self.req("GET", "/ruka-console/healthz")
        self.assertIsNone(r.getheader("server"))
        out = subprocess.run(["lsof", "-nP", "-a", "-p", str(self.proc.pid), "-i", "TCP"], capture_output=True, text=True)
        self.assertNotIn("LISTEN", out.stdout)

    def test_host_check_over_socket(self):
        r, _ = self.req("GET", "/ruka-console/register")
        self.assertEqual(r.status, 200)                                           # tailnet の名前:8444 と RUKA_CONSOLE_ORIGIN が合う
        for bad in ("evil.example", "console.example.ts.net", "console.example.ts.net:8443", "127.0.0.1:7790", "localhost:7790"):
            r, _ = self.req("GET", "/ruka-console/register", host=bad)
            self.assertEqual(r.status, 403, bad)
        r, _ = self.req("GET", "/ruka-console/register", owner=False)
        self.assertEqual(r.status, 403)

    def test_policy_overlay_only_in_console_process(self):
        # 起動した Console（run.sh が RUKA_POLICY_SCOPE=console を付ける）では重なる
        cookie = self.register("pol")
        r, text = self.req("GET", "/ruka-console/api/status", headers={"Cookie": cookie})
        self.assertTrue(json.loads(text)["targets"]["ollama-qwen3"]["enabled"])
        # このテストのプロセス（scope の環境変数なし）では、同じファイルがあっても閉じたまま
        with mock.patch.dict(os.environ, {"RUKA_POLICY_LOCAL": str(self.policy_local)}):
            os.environ.pop("RUKA_POLICY_SCOPE", None)
            self.assertFalse(context.load_policy()["targets"]["ollama-qwen3"]["enabled"])

        # CLI（ruka-eval）も、環境変数が無ければ閉じたまま。scope があれば開く
        def eval_targets(**extra):
            env = {k: v for k, v in os.environ.items() if k not in ("RUKA_POLICY_LOCAL", "RUKA_POLICY_SCOPE")}
            env.update(extra)
            return subprocess.run(["/usr/bin/python3", str(REPO / "bin/ruka-eval"), "targets"], capture_output=True, text=True,
                                  env=env, timeout=60)
        base = eval_targets()
        closed = eval_targets(RUKA_POLICY_LOCAL=str(self.policy_local))
        self.assertEqual(closed.stdout, base.stdout)
        self.assertEqual(len(closed.stderr.strip().splitlines()), 1)
        self.assertNotEqual(eval_targets(RUKA_POLICY_LOCAL=str(self.policy_local), RUKA_POLICY_SCOPE="console").stdout, base.stdout)

    def test_zz_no_secrets_or_consult_text_in_logs_or_state(self):
        code = devices.add("logtest")
        marker = "CONSULT-MARKER-9f3b2c"
        r, _ = self.req("POST", "/ruka-console/api/devices/register", headers={"Origin": ORIGIN, "X-Ruka-Console": "1"},
                        body={"code": code})
        self.assertEqual(r.status, 200)
        token = r.getheader("set-cookie").split(";")[0].split("=", 1)[1]
        h = {"Cookie": f"ruka_device={token}; acct_session=FOREIGN-COOKIE-77aa"}
        r, _ = self.req("GET", "/ruka-console/api/chats/pj", headers=h)
        self.assertEqual(r.status, 200)
        r, text = self.req("POST", "/ruka-console/api/chats/pj/say", headers={**h, "Origin": ORIGIN, "X-Ruka-Console": "1"},
                           body={"text": f"相談です {marker}", "key": "key-log-0001-aaaa"})
        self.assertEqual(r.status, 200, text)
        r, _ = self.req("GET", "/ruka-console/api/chats/pj/say/key-log-0001-aaaa", headers=h)
        self.assertEqual(r.status, 200)
        r, _ = self.req("POST", "/ruka-console/api/devices/register", headers={"Origin": ORIGIN, "X-Ruka-Console": "1"},
                        body={"code": "WRONG-CODE-5d1e"})
        self.assertEqual(r.status, 403)
        time.sleep(0.5)
        secrets_ = [code, token, "FOREIGN-COOKIE-77aa", marker, "WRONG-CODE-5d1e"]
        blobs = {"stdout": self.out_path.read_text(errors="replace"), "stderr": self.err_path.read_text(errors="replace")}
        for p in _scan_files(self.state, self.chat_state):
            blobs[str(p)] = p.read_bytes().decode("utf-8", "replace")
        self.assertIn("/ruka-console/api/chats/pj", blobs["stderr"] + blobs["stdout"])         # アクセスログは残っている（道だけ）
        for name, blob in blobs.items():
            for s in secrets_:
                self.assertNotIn(s, blob, f"{name} に {s} が出ている")


if __name__ == "__main__":
    unittest.main()


class UdsForwardedHostTest(unittest.TestCase):
    """tailscale serve が Unix ソケットへつなぐと Host は localhost、本当の名前は X-Forwarded-Host に入る。"""

    def setUp(self):
        from unittest import mock
        self.env = mock.patch.dict("os.environ", {"RUKA_CONSOLE_ORIGIN": "https://console.example.ts.net:8444"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def req(self, host, xfh=None):
        from starlette.requests import Request
        h = [(b"host", host.encode())]
        if xfh is not None:
            h.append((b"x-forwarded-host", xfh.encode()))
        return Request({"type": "http", "method": "GET", "path": "/", "headers": h, "query_string": b""})

    def test_localhost_needs_uds_flag_and_exact_forwarded_host(self):
        import os
        from unittest import mock
        from console import app as A
        self.assertFalse(A._host_ok(self.req("localhost", "console.example.ts.net:8444")))   # ソケットでないときは通さない
        with mock.patch.dict("os.environ", {"RUKA_CONSOLE_UDS": "1"}):
            self.assertTrue(A._host_ok(self.req("localhost", "console.example.ts.net:8444")))
            self.assertFalse(A._host_ok(self.req("localhost", "evil.example:8444")))
            self.assertFalse(A._host_ok(self.req("localhost")))
            self.assertFalse(A._host_ok(self.req("127.0.0.1:7790", "console.example.ts.net:8444")))
            self.assertTrue(A._host_ok(self.req("console.example.ts.net:8444")))
