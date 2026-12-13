"""GPT の評価専用ユーザーの口（モック）と eval-codex（2026-12-13 承認：モックの実装とテスト）。"""
import importlib.machinery
import importlib.util
import io
import json
import subprocess
from unittest import mock

from ruka_core import adapters
from tests.helpers import ROOT, NoOutsideTestCase

_loader = importlib.machinery.SourceFileLoader("eval_codex", str(ROOT / "tools" / "eval-codex"))
_spec = importlib.util.spec_from_loader("eval_codex", _loader)
EC = importlib.util.module_from_spec(_spec)
_loader.exec_module(EC)


def run_ec(payload, rc=0, answer="こんにちは", log="tokens used\n1,234\n"):
    seen = {}

    def fake(argv, **kw):
        seen.update(argv=argv, kw=kw)
        if rc == 0:
            out = argv[argv.index("-o") + 1]
            open(out, "w", encoding="utf-8").write(answer)
        return subprocess.CompletedProcess(argv, rc, log, "")

    out = io.StringIO()
    with mock.patch("sys.stdout", out):
        code = EC.main(io.StringIO(payload if isinstance(payload, str) else json.dumps(payload)), fake)
    return code, json.loads(out.getvalue()), seen


class EvalCodexTest(NoOutsideTestCase):
    def test_fixed_command_and_clean_env(self):
        code, res, seen = run_ec({"request_id": "r-1", "system": "芯", "user": "問い"})
        self.assertEqual(code, 0)
        self.assertEqual((res["ok"], res["text"], res["tokens"], res["request_id"]), (True, "こんにちは", 1234, "r-1"))
        argv = seen["argv"]
        self.assertEqual(argv[:4], [EC.CODEX, "exec", "-m", EC.MODEL])
        for flag in ("--ignore-user-config", "--ignore-rules", "--ephemeral", "--skip-git-repo-check"):
            self.assertIn(flag, argv)
        self.assertEqual(argv[argv.index("-s") + 1], "read-only")
        self.assertTrue(argv[-1].startswith("芯"))                      # system は問いの頭に
        self.assertEqual(set(seen["kw"]["env"]), {"HOME", "USER", "LANG", "PATH", "TMPDIR"})

    def test_ssh_original_command_is_ignored(self):
        with mock.patch.dict("os.environ", {"SSH_ORIGINAL_COMMAND": "rm -rf ~"}):
            code, res, seen = run_ec({"request_id": "r-2", "user": "問い"})
        self.assertNotIn("rm", " ".join(seen["argv"][:-1]))
        self.assertNotIn("SSH_ORIGINAL_COMMAND", seen["kw"]["env"])

    def test_bad_inputs_are_refused_without_running(self):
        for bad in ("not json", "[1]", {"request_id": "../x", "user": "q"}, {"request_id": "r", "user": ""},
                    {"request_id": "r", "user": "q", "cmd": "ls"}, "x" * (EC.MAX_INPUT + 1)):
            calls = []
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                code = EC.main(io.StringIO(bad if isinstance(bad, str) else json.dumps(bad)),
                               lambda *a, **k: calls.append(1))
            self.assertEqual(code, 1)
            self.assertFalse(json.loads(out.getvalue())["ok"])
            self.assertEqual(calls, [])

    def test_codex_failure_does_not_leak_output(self):
        code, res, _ = run_ec({"request_id": "r-3", "user": "q"}, rc=2, log="秘密の出力")
        self.assertFalse(res["ok"])
        self.assertNotIn("秘密の出力", json.dumps(res, ensure_ascii=False))


class GptUserAdapterTest(NoOutsideTestCase):
    def setUp(self):
        super().setUp()
        self.pol = json.loads((ROOT / "policy" / "policy.json").read_text(encoding="utf-8"))
        self.t = self.pol["targets"]["gpt-user"]
        p = mock.patch("ruka_core.adapters.shutil.which", side_effect=lambda n, path=None: f"/usr/bin/{n}")
        p.start()
        self.addCleanup(p.stop)

    def test_policy_is_closed_and_hardened(self):
        argv = self.t["argv"]
        self.assertFalse(self.t["enabled"])
        self.assertFalse(self.t["isolation_verified"])
        self.assertNotIn("sandbox", self.t)                              # 外側の囲いはかけない（入れ子になる）
        for opt in ("BatchMode=yes", "IdentitiesOnly=yes", "StrictHostKeyChecking=yes", "ClearAllForwardings=yes",
                    "ForwardAgent=no", "ForwardX11=no", "RequestTTY=no"):
            self.assertIn(opt, argv)
        self.assertEqual(argv[-1], "ruka-eval@127.0.0.1")                # ローカルだけ
        with self.assertRaises(adapters.NotApproved):
            adapters.check_send("gpt-user", self.t, True, self.pol)

    def test_json_mode_sends_one_json_and_checks_request_id(self):
        seen = {}

        fake_argv = []

        def fake(argv, **kw):
            fake_argv.extend(argv)
            req = json.loads(kw["input"])
            seen.update(req)
            return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "text": "あーし", "model": "gpt-x",
                                                                     "tokens": 10, "request_id": req["request_id"]}), "")

        with mock.patch("subprocess.run", side_effect=fake):
            r = adapters.CommandAdapter(self.t, policy=self.pol).ask("芯", "問い")
        self.assertEqual((seen["system"], seen["user"]), ("芯", "問い"))
        import os
        self.assertIn(os.path.expanduser("~/.ssh/ruka-eval-codex"), fake_argv)       # ~ を広げて渡す
        self.assertEqual((r.text, r.model, r.total_tokens), ("あーし", "gpt-x", 10))

        def wrong_id(argv, **kw):
            return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "text": "x", "request_id": "other"}), "")

        with mock.patch("subprocess.run", side_effect=wrong_id):
            with self.assertRaises(adapters.CommandFailed):
                adapters.CommandAdapter(self.t, policy=self.pol).ask("芯", "問い")

    def test_failure_json_raises(self):
        with mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, json.dumps({"ok": False, "error": "時間切れ"}), "")):
            with self.assertRaises(adapters.CommandFailed):
                adapters.CommandAdapter(self.t, policy=self.pol).ask("芯", "問い")
