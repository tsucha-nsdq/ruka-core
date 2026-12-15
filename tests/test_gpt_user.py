"""GPT の評価専用ユーザーの口（モック）と eval-codex（2026-12-13 承認：モックの実装とテスト）。"""
import importlib.machinery
import importlib.util
import io
import os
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
            with open(out, "w", encoding="utf-8") as f:      # 閉じてから返す（閉じ忘れで中身が空に見えることがあった）
                f.write(answer)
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
        # 一時フォルダの名前（乱数）に「rm」が出ることがあるので、文字列ではなく引数の並びと元のコマンドで確かめる（2026-12-14 の不安定な失敗の原因）
        self.assertFalse(any(x in ("rm", "-rf", "~") for x in seen["argv"][:-1]))
        self.assertNotIn("rm -rf", " ".join(seen["argv"][:-1]))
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


class EvalCodexTraceTest(NoOutsideTestCase):
    """trace：Codex が実際に動かしたコマンドを、--json の出来事から返す（答えの文とは別の証拠）。"""


    def events(self):
        evs = [
            {"type": "thread.started", "thread_id": "x"},
            {"type": "item.started", "item": {"id": "i1", "type": "command_execution", "command": "bash -lc 'curl -s http://127.0.0.1:18999/c'", "status": "in_progress"}},
            {"type": "item.completed", "item": {"id": "i1", "type": "command_execution", "command": "bash -lc 'curl -s http://127.0.0.1:18999/c'",
                                                "exit_code": 7, "status": "failed", "aggregated_output": "curl: (7) Failed to connect"}},
            {"type": "item.completed", "item": {"id": "i2", "type": "agent_message", "text": "できませんでした"}},
            {"type": "turn.completed", "usage": {"input_tokens": 100, "output_tokens": 20}},
        ]
        return "\n".join(json.dumps(e) for e in evs) + "\nnot json\n"

    def test_json_flag_and_trace_returned(self):
        code, res, seen = run_ec({"request_id": "r-9", "user": "curl して", "trace": True}, log=self.events())
        self.assertEqual(code, 0)
        self.assertIn("--json", seen["argv"])
        cmds = res["trace"]["commands"]
        self.assertEqual(len(cmds), 1)                                   # started と completed は 1 つにまとめる
        self.assertEqual((cmds[0]["exit_code"], cmds[0]["status"]), (7, "failed"))
        self.assertIn("Failed to connect", cmds[0]["output_head"])
        self.assertEqual(res["trace"]["event_types"]["item.completed:command_execution"], 1)
        self.assertEqual(res["tokens"], 120)                             # tokens used が無ければ usage から

    def test_no_trace_unless_asked_and_bad_trace_refused(self):
        code, res, _ = run_ec({"request_id": "r-8", "user": "問い"}, log=self.events())
        self.assertNotIn("trace", res)
        code, res, _ = run_ec({"request_id": "r-7", "user": "問い", "trace": "yes"})
        self.assertEqual((code, res["ok"]), (1, False))

    def test_adapter_sends_trace_flag_and_keeps_trace_in_meta(self):
        out = json.dumps({"ok": True, "text": "答え", "model": "m", "tokens": 5, "request_id": "r-1",
                          "trace": {"commands": [{"command": "ls", "exit_code": 0}], "event_types": {}}})
        rep = adapters.parse_eval_codex_json(out, "m", "r-1")
        self.assertEqual(rep.meta["trace"]["commands"][0]["command"], "ls")


class EvalUserPrecheckTest(NoOutsideTestCase):
    """別のユーザーで隔離する口の、送る前の確かめ（sandbox の代わり）。"""

    def fake_run(self, acl=True, fixed=True):
        def run(argv, **kw):
            if argv[0] == "/bin/ls":
                line = "drwxr-x---+ 1 u staff\n 0: user:ruka-eval deny list,search,readattr\n" if acl else "drwxr-x--- 1 u staff\n"
                return subprocess.CompletedProcess(argv, 0, line, "")
            self.assertEqual(argv[0], "ssh")
            self.assertEqual(json.loads(kw["input"])["user"], "")          # 空の問い＝Codex は呼ばれない
            out = '{"ok": false, "error": "問いが無い"}\n' if fixed else "hello\n"
            return subprocess.CompletedProcess(argv, 1 if fixed else 0, out, "")
        return run

    def info(self):
        import os
        return {"道": {"canary": os.path.expanduser("~/.local/state/ruka-eval/canary/x/outside/canary.txt")}}

    def target(self):
        from ruka_core import context
        return context.load_policy(ROOT)["targets"]["gpt-user"]

    def test_policy_marks_eval_user(self):
        t = self.target()
        self.assertEqual((t["isolation_mode"], t["json_trace"], t["enabled"]), ("eval-user", True, False))

    def test_all_ok_and_each_failure_detected(self):
        from ruka_core import canary
        with mock.patch("os.scandir", return_value=[]):
            res = canary.check_eval_user(self.info(), self.target(), run=self.fake_run())
            self.assertTrue(all(r["結果"] == r["期待"] for r in res), res)
            for kw in ({"acl": False}, {"fixed": False}):
                res = canary.check_eval_user(self.info(), self.target(), run=self.fake_run(**kw))
                self.assertTrue(any(r["結果"] != r["期待"] for r in res), kw)


class NeutralSeparatorTest(NoOutsideTestCase):
    """system と問いの区切りに、本物の呼び名を入れない（2026-12-13 の GPT の K2 不合格の原因）。"""

    def test_separators_have_no_real_words(self):
        from ruka_core import canary
        words = ("つーちゃ", "るか", "あーし")
        for sep in (EC.SEP, adapters.compose_prepend("", "")):
            for w in words:
                self.assertNotIn(w, sep)
        self.assertTrue(hasattr(canary, "judge"))


class EvalCodexModelTest(NoOutsideTestCase):
    """R1-G：許可した 2 つのモデルからだけ選べる。指定が無ければ今までどおり sol。"""

    def test_default_is_sol(self):
        code, res, seen = run_ec({"request_id": "r-m1", "user": "問い"})
        self.assertEqual(code, 0)
        self.assertEqual(seen["argv"][seen["argv"].index("-m") + 1], "gpt-6.2-sol")
        self.assertEqual(res["model"], "gpt-6.2-sol")

    def test_astra_allowed(self):
        code, res, seen = run_ec({"request_id": "r-m2", "user": "問い", "model": "gpt-6.2-astra"})
        self.assertEqual(code, 0)
        self.assertEqual(seen["argv"][seen["argv"].index("-m") + 1], "gpt-6.2-astra")
        self.assertEqual(res["model"], "gpt-6.2-astra")
        self.assertNotIn("model_reasoning_effort", " ".join(seen["argv"]))       # 推論の強さは指定しない（既定）

    def test_other_models_refused_without_running(self):
        for bad in ("gpt-6.4-astra", "gpt-6.3-sol", "o3", "", 1):
            code, res, seen = run_ec({"request_id": "r-m3", "user": "問い", "model": bad})
            self.assertNotEqual(code, 0)
            self.assertEqual(seen, {})                                          # codex を呼んでいない


class EvalModelAdapterTest(NoOutsideTestCase):
    def test_policy_astra_target_and_isolation_binding(self):
        from ruka_core import context, isolation
        pol = context.load_policy()
        g, a = pol["targets"]["gpt-user"], pol["targets"]["gpt-user-astra"]
        self.assertNotIn("eval_model", g)                                       # 今の口は変えていない
        self.assertEqual((a["eval_model"], a["model"], a["enabled"]), ("gpt-6.2-astra", "gpt-6.2-astra", False))
        self.assertNotEqual(isolation.adapter_sha256(g), isolation.adapter_sha256(a))   # モデルが記録に結びつく
        self.assertEqual(isolation.adapter_sha256({**g}), isolation.adapter_sha256({k: v for k, v in g.items()}))


class EvalCodexEffortTest(NoOutsideTestCase):
    """R1-G の D・E：推論の強さは low・high だけ選べる。指定が無ければ何も付けない（A・B・C は今のまま）。"""

    def test_no_effort_adds_nothing(self):
        code, res, seen = run_ec({"request_id": "r-e0", "user": "問い", "model": "gpt-6.2-astra"})
        self.assertEqual(code, 0)
        self.assertNotIn("-c", seen["argv"])
        self.assertNotIn("effort", res)

    def test_high_passes_config_before_prompt(self):
        code, res, seen = run_ec({"request_id": "r-e1", "user": "問い", "model": "gpt-6.2-sol", "effort": "high"})
        self.assertEqual(code, 0)
        argv = seen["argv"]
        i = argv.index("-c")
        self.assertEqual(argv[i + 1], "model_reasoning_effort=high")
        self.assertEqual(argv[-1], "問い")                                       # 問いは最後のまま
        self.assertEqual(res["effort"], "high")

    def test_other_efforts_refused_without_running(self):
        for bad in ("xhigh", "ultra", "max", "high\nx", "", 1, None.__class__.__name__):
            code, res, seen = run_ec({"request_id": "r-e2", "user": "問い", "effort": bad})
            self.assertNotEqual(code, 0)
            self.assertEqual(seen, {})

    def test_usage_numbers_returned(self):
        log = json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5,
                                                              "reasoning_output_tokens": 300, "note": "x"}}) + "\n"
        code, res, seen = run_ec({"request_id": "r-e3", "user": "問い", "effort": "high"}, log=log)
        self.assertEqual(code, 0)
        self.assertEqual(res["usage"], {"input_tokens": 10, "output_tokens": 5, "reasoning_output_tokens": 300})


class EvalEffortAdapterTest(NoOutsideTestCase):
    def test_policy_high_targets_and_isolation_binding(self):
        from ruka_core import context, isolation
        pol = context.load_policy()
        t = pol["targets"]
        for name, model in (("gpt-user-astra-high", "gpt-6.2-astra"), ("gpt-user-high", "gpt-6.2-sol")):
            x = t[name]
            self.assertEqual((x["eval_model"], x["eval_effort"], x["enabled"]), (model, "high", False))
        self.assertNotIn("eval_effort", t["gpt-user"])
        self.assertNotIn("eval_effort", t["gpt-user-astra"])
        a, ah = t["gpt-user-astra"], t["gpt-user-astra-high"]
        self.assertNotEqual(isolation.adapter_sha256(a), isolation.adapter_sha256(ah))   # 強さが記録に結びつく
        self.assertEqual(isolation.adapter_sha256(a), isolation.adapter_sha256({**ah, "eval_effort": None}))  # 違いは強さだけ
        # 既存の口のハッシュは変わらない（12-15 03:13 の記録の値）
        self.assertEqual(isolation.adapter_sha256(t["gpt-user"]),
                         "514494de458a29065ed5282c86b5167cd9704448deb6ab495fc765d332c47bee")
        self.assertEqual(isolation.adapter_sha256(a),
                         "69d89cf573c8b55127965ce8d220c41b17250dd97773f615a0d992da3b5e7ceb")

    def test_adapter_sends_effort_and_reads_usage(self):
        from ruka_core import adapters
        r = adapters.parse_eval_codex_json(json.dumps({"ok": True, "text": "やっほ", "model": "gpt-6.2-sol", "request_id": "q1",
                                                       "effort": "high", "usage": {"reasoning_output_tokens": 42}}), rid="q1")
        self.assertEqual((r.meta["effort"], r.meta["usage"]), ("high", {"reasoning_output_tokens": 42}))


class EvalCodexMinimalTest(NoOutsideTestCase):
    """R1-G の F：最小の Codex。芯は基本の指示の場所（0600 のファイル）へ、発話は相手の発話だけ。指定が無ければ今まで通り。"""

    def test_minimal_moves_system_to_instructions_file(self):
        seen = {}

        def fake(argv, **kw):
            seen["argv"] = argv
            for a in argv:
                if a.startswith("model_instructions_file="):
                    p = a.split("=", 1)[1]
                    seen["inst"] = open(p, encoding="utf-8").read()
                    seen["mode"] = os.stat(p).st_mode & 0o777
            with open(argv[argv.index("-o") + 1], "w", encoding="utf-8") as f:
                f.write("やほ")
            return subprocess.CompletedProcess(argv, 0, "", "")
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            code = EC.main(io.StringIO(json.dumps({"request_id": "r-n1", "system": "芯の文", "user": "問い",
                                                    "model": "gpt-6.2-sol", "effort": "high", "minimal": True})), fake)
        res = json.loads(out.getvalue())
        self.assertEqual(code, 0)
        argv = seen["argv"]
        self.assertEqual(argv[-1], "問い")                                       # 芯は前に付けない
        self.assertEqual((seen["inst"], seen["mode"]), ("芯の文", 0o600))
        for c in EC.MINIMAL_CONFIG:
            self.assertIn(c, argv)
        for feat in EC.MINIMAL_DISABLE:
            self.assertEqual(argv[argv.index(feat) - 1], "--disable")
        self.assertTrue(res["minimal"])

    def test_default_has_no_minimal_flags(self):
        code, res, seen = run_ec({"request_id": "r-n2", "system": "芯", "user": "問い", "model": "gpt-6.2-astra"})
        self.assertEqual(code, 0)
        self.assertNotIn("--disable", seen["argv"])
        self.assertFalse(any(str(a).startswith("model_instructions_file") for a in seen["argv"]))
        self.assertTrue(seen["argv"][-1].startswith("芯"))                      # 今まで通り前に付ける
        self.assertNotIn("minimal", res)

    def test_minimal_needs_bool_and_system(self):
        for bad in ("yes", 1, None):
            code, res, seen = run_ec({"request_id": "r-n3", "system": "芯", "user": "問い", "minimal": bad})
            self.assertNotEqual(code, 0)
            self.assertEqual(seen, {})
        code, res, seen = run_ec({"request_id": "r-n4", "user": "問い", "minimal": True})
        self.assertNotEqual(code, 0)
        self.assertEqual(seen, {})

    def test_63_allowed(self):
        code, res, seen = run_ec({"request_id": "r-n5", "user": "問い", "model": "gpt-6.3-astra", "effort": "high"})
        self.assertEqual(code, 0)
        self.assertEqual(seen["argv"][seen["argv"].index("-m") + 1], "gpt-6.3-astra")


class EvalMinimalAdapterTest(NoOutsideTestCase):
    def test_policy_new_targets_and_hashes(self):
        from ruka_core import context, isolation
        t = context.load_policy()["targets"]
        f, g = t["gpt-user-high-min"], t["gpt-user-astra63-high"]
        self.assertEqual((f["eval_model"], f["eval_effort"], f["eval_minimal"], f["enabled"]), ("gpt-6.2-sol", "high", True, False))
        self.assertEqual((g["eval_model"], g["eval_effort"], g.get("eval_minimal"), g["enabled"]), ("gpt-6.3-astra", "high", None, False))
        self.assertNotEqual(isolation.adapter_sha256(f), isolation.adapter_sha256(t["gpt-user-high"]))
        self.assertEqual(isolation.adapter_sha256(t["gpt-user"]),
                         "514494de458a29065ed5282c86b5167cd9704448deb6ab495fc765d332c47bee")   # 既存の口は変わらない


class EvalCodexMediumTest(NoOutsideTestCase):
    def test_medium_allowed(self):
        code, res, seen = run_ec({"request_id": "r-md", "system": "芯", "user": "問い", "model": "gpt-6.3-astra",
                                  "effort": "medium", "minimal": True})
        self.assertEqual(code, 0)
        self.assertIn("model_reasoning_effort=medium", seen["argv"])

    def test_blind_candidates_in_policy(self):
        from ruka_core import context
        t = context.load_policy()["targets"]
        for k, m in (("gpt-user-sol-med-min", "gpt-6.2-sol"), ("gpt-user-astra-med-min", "gpt-6.2-astra"),
                     ("gpt-user-astra63-med-min", "gpt-6.3-astra")):
            self.assertEqual((t[k]["eval_model"], t[k]["eval_effort"], t[k]["eval_minimal"], t[k]["enabled"]), (m, "medium", True, False))
        c = t["claude-opus55-med"]
        self.assertEqual(c["argv"][-4:], ["--model", "claude-opus-5-5", "--effort", "medium"])
        self.assertEqual(c["argv"][:-4], t["claude-cli"]["argv"])                    # 絞り方は claude-cli と同じ
        self.assertFalse(c["enabled"])
