import io
import json
import subprocess
from unittest import mock

from ruka_core import adapters
from tests.helpers import NoOutsideTestCase

REAL = {"adapter": "command", "argv": ["ai-ask", "gpt"], "route": "cli", "system_mode": "prepend",
        "承認待ち": "つーちゃの承認"}


class GateTest(NoOutsideTestCase):
    def test_mock_passes_without_flags(self):
        adapters.check_send("mock", {"adapter": "mock", "route": "mock"}, send=False)

    def test_real_target_needs_all_three_locks(self):
        cases = [({}, True, "enabled"), ({"enabled": True}, True, "verified"),
                 ({"enabled": True, "verified": True}, True, "isolation_verified"),
                 ({"enabled": True, "verified": True, "isolation_verified": "yes"}, True, "isolation_verified"),
                 ({"enabled": True, "verified": True, "isolation_verified": True}, True, "記録"),
                 ({"enabled": True, "verified": True, "isolation_verified": True,
                   "isolation_record": {"囲いの設定の sha256": None,
                                        "口の設定の sha256": __import__("ruka_core.isolation", fromlist=["x"]).adapter_sha256(REAL)}},
                  False, "--send")]
        for extra, send, word in cases:
            with self.assertRaises(adapters.NotApproved) as cm:
                adapters.check_send("gpt-cli", dict(REAL, **extra), send)
            self.assertIn(word, str(cm.exception))
        from ruka_core import isolation
        ok = dict(REAL, enabled=True, verified=True, isolation_verified=True)
        ok["isolation_record"] = {"囲いの設定の sha256": None, "口の設定の sha256": isolation.adapter_sha256(ok)}
        adapters.check_send("gpt-cli", ok, send=True)

    def test_ollama_needs_no_isolation_flag_but_needs_the_rest(self):
        t = {"adapter": "ollama", "route": "local", "enabled": True, "verified": True}
        adapters.check_send("ollama", t, send=True)
        with self.assertRaises(adapters.NotApproved):
            adapters.check_send("ollama", t, send=False)

    def test_fake_mock_route_on_real_adapter_does_not_pass(self):
        with self.assertRaises(adapters.NotApproved):
            adapters.check_send("x", dict(REAL, route="mock"), send=True)

    def test_unimplemented_is_refused_even_if_enabled(self):
        with self.assertRaises(adapters.NotApproved):
            adapters.check_send("claude-api", {"adapter": "unimplemented", "route": "api", "enabled": True, "verified": True}, True)


class MockAdapterTest(NoOutsideTestCase):
    def test_styles(self):
        good = adapters.MockAdapter({"mock_style": "ruka", "model": "m"}).ask("人格", "ただいま")
        bad = adapters.MockAdapter({"mock_style": "keigo"}).ask("人格", "ただいま")
        self.assertIn("あーし", good.text)
        self.assertIn("承知いたしました", bad.text)
        self.assertEqual(good.model, "m")
        self.assertIsNone(good.in_tokens)


class CommandAdapterTest(NoOutsideTestCase):
    def setUp(self):
        super().setUp()
        # コマンドは決めた PATH の中の絶対パスで動かす。テストでは偽の場所を返す
        p = mock.patch("ruka_core.adapters.shutil.which", side_effect=lambda name, path=None: f"{path.split(chr(58))[0]}/{name}")
        p.start()
        self.addCleanup(p.stop)

    def done(self, out="答えだよ", rc=0, err=""):
        return subprocess.CompletedProcess(["x"], rc, out, err)

    def test_runs_in_empty_private_dir_with_allowlisted_env(self):
        planted = {"ANTHROPIC_API_KEY": "x", "CLAUDE_CODE_OAUTH_TOKEN": "x", "OPENAI_API_KEY": "x",
                   "OP_CONNECT_TOKEN": "x", "SOME_RANDOM": "x", "OP_CONNECT_HOST": "h", "HOME": "/home/t"}
        target = dict(REAL, env_allow=["OP_CONNECT_HOST", "OPENAI_API_KEY", "GITHUB_PAT"])
        seen = {}

        def fake(argv, **kw):
            import os, stat
            seen.update(kw)
            seen["mode"] = stat.S_IMODE(os.stat(kw["cwd"]).st_mode)
            seen["empty"] = os.listdir(kw["cwd"]) == []
            return self.done()

        with mock.patch.dict("os.environ", planted, clear=True), mock.patch("subprocess.run", side_effect=fake) as run:
            adapters.CommandAdapter(target).ask("芯", "問い")
        env = seen["env"]
        for name in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "OPENAI_API_KEY", "OP_CONNECT_TOKEN", "SOME_RANDOM"):
            self.assertNotIn(name, env)                  # 許可リストに書いても、鍵・トークンの名前は渡さない
        self.assertEqual(env["OP_CONNECT_HOST"], "h")
        self.assertEqual(env["HOME"], "/home/t")
        self.assertIn("/home/t/.local/bin", env["PATH"])
        self.assertEqual(seen["mode"], 0o700)
        self.assertTrue(seen["empty"])
        self.assertEqual(env["TMPDIR"], seen["cwd"])
        import os
        self.assertFalse(os.path.exists(seen["cwd"]))   # 終わったら消える
        self.assertEqual(run.call_args.args[0][0], "/usr/bin/ai-ask")

    def test_absolute_command_must_live_in_allowed_path(self):
        env = {"PATH": "/usr/bin:/opt/homebrew/bin"}
        self.assertEqual(adapters.resolve_command("/usr/bin/true", env), "/usr/bin/true")
        for bad in ("/tmp/evil/ai-ask", "/usr/bin/../../tmp/x", "/opt/homebrew/bin/sub/x"):
            with self.assertRaises(adapters.NotApproved, msg=bad):
                adapters.resolve_command(bad, env)

    def test_command_outside_path_is_refused(self):
        with mock.patch("ruka_core.adapters.shutil.which", return_value=None):
            with self.assertRaises(adapters.NotApproved):
                adapters.CommandAdapter(REAL).ask("s", "u")

    def test_prepend_mode_puts_persona_before_question_on_stdin(self):
        with mock.patch("subprocess.run", return_value=self.done()) as run:
            reply = adapters.CommandAdapter(REAL).ask("るかの芯", "いま何時？")
        argv = run.call_args.args[0]
        stdin = run.call_args.kwargs["input"]
        self.assertEqual(argv, ["/usr/bin/ai-ask", "gpt"])
        self.assertLess(stdin.index("るかの芯"), stdin.index("いま何時？"))
        self.assertEqual(reply.text, "答えだよ")

    def test_system_mode_passes_persona_as_file_and_removes_it(self):
        seen = {}

        def fake(argv, **kw):
            seen["argv"], seen["input"] = argv, kw["input"]
            with open(argv[argv.index("--sys") + 1], encoding="utf-8") as f:
                seen["system"] = f.read()
            return self.done()

        target = {"adapter": "command", "argv": ["tool", "--sys", "{system_file}"], "system_mode": "system"}
        with mock.patch("subprocess.run", side_effect=fake):
            adapters.CommandAdapter(target).ask("るかの芯", "いま何時？")
        self.assertEqual(seen["system"], "るかの芯")
        self.assertEqual(seen["input"], "いま何時？")
        import os
        self.assertFalse(os.path.exists(seen["argv"][2]))   # その回のフォルダごと消える

    def test_failure_raises(self):
        with mock.patch("subprocess.run", return_value=self.done("", 3, "上限に達した")):
            with self.assertRaises(adapters.CommandFailed) as cm:
                adapters.CommandAdapter(REAL).ask("s", "u")
        self.assertNotIn("上限に達した", str(cm.exception))   # CLI の出力は例外の文に入れない
        self.assertIn("終了コード 3", str(cm.exception))
        self.assertEqual(cm.exception.detail, "上限に達した")

    def test_usage_is_read_from_ai_ask_log(self):
        state = self.tmp / "ai-ask"
        state.mkdir()
        (state / "calls.tsv").write_text(
            "2026-12-12 10:00:00\tgemini\t9\t0\t500\t1870\tgemini-4-hydrogen\t1480\t390\n"
            "2026-12-12 10:00:05\tgpt\t30\t0\t500\t12034\tgpt-6.2-sol\t\t\n", encoding="utf-8")
        self.assertIsNone(adapters.read_ai_ask_usage("gpt", self.tmp / "none"))
        g = adapters.read_ai_ask_usage("gemini", state)
        self.assertEqual((g["model"], g["in"], g["out"]), ("gemini-4-hydrogen", 1480, 390))
        target = dict(REAL, argv=["ai-ask", "gemini"], usage_from="ai-ask", usage_who="gemini")

        def adds(*lines):
            def fake(argv, **kw):
                with open(state / "calls.tsv", "a", encoding="utf-8") as f:
                    f.write("".join(lines))
                return self.done()
            return fake

        row = "2026-12-12 11:00:00\tgemini\t9\t0\t600\t1000\tgemini-4-carbon\t800\t200\n"
        with mock.patch.dict("os.environ", {"AI_ASK_STATE": str(state)}):
            # 呼んだ回にちょうど 1 行増えた → その行を使う（前からある行は使わない）
            with mock.patch("subprocess.run", side_effect=adds(row)):
                reply = adapters.CommandAdapter(target).ask("s", "u")
            self.assertEqual((reply.model, reply.in_tokens, reply.out_tokens), ("gemini-4-carbon", 800, 200))
            # 行が増えない → 不明（前の行を取り違えない）
            with mock.patch("subprocess.run", side_effect=adds()):
                reply = adapters.CommandAdapter(target).ask("s", "u")
            self.assertIsNone(reply.in_tokens)
            self.assertIn("不明", reply.usage_note)
            # 同じ間に 2 行増えた（別の ai-ask が並行して動いた）→ 不明
            with mock.patch("subprocess.run", side_effect=adds(row, row.replace("gemini\t", "gpt\t"))):
                reply = adapters.CommandAdapter(target).ask("s", "u")
            self.assertIsNone(reply.in_tokens)
            self.assertIn("2 行", reply.usage_note)


class FakeOllama:
    """本物の Ollama の代わり。道ごとに決まった返事を返す（ネットワークには出ない）。"""

    OK_STATUS = {"cloud": {"disabled": True, "source": "env"}}

    def __init__(self, chat=None, digest="sha256:500a1f067a9f" + "0" * 52, version="0.40.18", chat_exc=None,
                 status=None, status_raw=None, status_exc=None, model_extra=None):
        self.chat, self.digest, self.version, self.chat_exc = chat or {}, digest, version, chat_exc
        self.status = self.OK_STATUS if status is None else status
        self.status_raw, self.status_exc, self.model_extra = status_raw, status_exc, model_extra or {}
        self.requests = []

    def open(self, req, timeout=None):
        from urllib.parse import urlparse
        self.requests.append(req)
        path = urlparse(req.full_url).path
        if path == "/api/status":
            if self.status_exc:
                raise self.status_exc
            if self.status_raw is not None:
                fake = mock.MagicMock()
                fake.__enter__.return_value = io.BytesIO(self.status_raw)
                return fake
            body = self.status
        elif path == "/api/version":
            body = {"version": self.version}
        elif path == "/api/tags":
            body = {"models": [dict({"name": "qwen3:8b", "model": "qwen3:8b", "digest": self.digest,
                                     "size": 5_200_000_000}, **self.model_extra)]}
        else:
            if self.chat_exc:
                raise self.chat_exc
            body = self.chat
        fake = mock.MagicMock()
        fake.__enter__.return_value = io.BytesIO(json.dumps(body).encode("utf-8"))
        return fake

    def chat_payload(self):
        from urllib.parse import urlparse
        return [json.loads(r.data.decode("utf-8")) for r in self.requests if urlparse(r.full_url).path == "/api/chat"]


class OllamaAdapterTest(NoOutsideTestCase):
    OK = "http://127.0.0.1:11434/api/chat"

    def test_only_numeric_loopback_fixed_port_and_path(self):
        bad = ["http://example.com:11434/api/chat", "http://localhost:11434/api/chat",
               "https://127.0.0.1:11434/api/chat", "http://127.0.0.1:8080/api/chat",
               "http://127.0.0.1/api/chat", "http://127.0.0.1:11434/api/generate",
               "http://127.0.0.2:11434/api/chat", "http://0.0.0.0:11434/api/chat",
               "http://user@127.0.0.1:11434/api/chat", "http://127.0.0.1:11434/api/chat?x=1",
               "http://192.0.2.10:11434/api/chat"]
        for url in bad:
            with self.assertRaises(adapters.NotApproved, msg=url):
                adapters.OllamaAdapter({"url": url, "model": "m"})
        adapters.OllamaAdapter({"url": self.OK, "model": "m"})
        adapters.OllamaAdapter({"url": "http://[::1]:11434/api/chat", "model": "m"})

    def test_cloud_models_are_not_local(self):
        for model in ("gpt-oss:120b-cloud", "qwen3-coder:480b-cloud", "deepseek:cloud"):
            with self.assertRaises(adapters.NotApproved, msg=model):
                adapters.OllamaAdapter({"url": self.OK, "model": model})
        adapters.OllamaAdapter({"url": self.OK, "model": "qwen3:8b"})

    def test_opener_has_no_proxy_and_refuses_redirects(self):
        import urllib.request
        with mock.patch.dict("os.environ", {"http_proxy": "http://proxy.example:3128", "HTTP_PROXY": "http://proxy.example:3128"}):
            op = adapters.local_opener()
        # 空の ProxyHandler を渡すと、環境変数のプロキシを読む既定の ProxyHandler が入らない
        self.assertFalse([h for h in op.handlers if isinstance(h, urllib.request.ProxyHandler) and h.proxies])
        redir = [h for h in op.handlers if isinstance(h, urllib.request.HTTPRedirectHandler)][0]
        req = urllib.request.Request(self.OK)
        with self.assertRaises(adapters.NotApproved):
            redir.redirect_request(req, None, 302, "Found", {}, "http://evil.example/x")

    def run_with(self, fake, target_extra=None, log_lines=None):
        target = dict({"url": self.OK, "model": "qwen3:8b", "model_id": "500a1f067a9f"}, **(target_extra or {}))
        if log_lines is not None:
            log = self.tmp / "ollama.log"
            log.write_text("前からある行\n", encoding="utf-8")
            target["log_path"] = str(log)
            orig = fake.open

            def open_and_log(req, timeout=None):        # 呼ばれた回に Ollama がログを書くのを真似る
                try:
                    return orig(req, timeout)
                finally:
                    if req.full_url.endswith("/api/chat"):
                        with open(log, "a", encoding="utf-8") as f:
                            f.write("".join(l + "\n" for l in log_lines))
            fake.open = open_and_log
        with mock.patch("ruka_core.adapters.local_opener", return_value=fake):
            return adapters.OllamaAdapter(target).ask("芯", "やっほー")

    def test_options_and_timing_are_passed_and_noted(self):
        fake = FakeOllama({"model": "qwen3:8b", "message": {"content": "あーし", "thinking": "うーん"},
                           "prompt_eval_count": 10, "eval_count": 2, "load_duration": 2_000_000_000,
                           "total_duration": 3_500_000_000, "done_reason": "stop"})
        reply = self.run_with(fake, {"options": {"num_ctx": 8192, "seed": 7}})
        sent = fake.chat_payload()[0]
        self.assertEqual(sent["options"], {"num_ctx": 8192, "seed": 7})
        self.assertFalse(sent["think"])
        self.assertIn("読み込み 2.00s", reply.usage_note)
        self.assertIn("文脈の長さの指定 8192", reply.usage_note)
        self.assertIn("think=false が効いていない", reply.usage_note)

    def test_request_and_reply(self):
        fake = FakeOllama({"model": "qwen3:8b", "message": {"content": " あーしだよ "},
                           "prompt_eval_count": 1200, "eval_count": 80, "done_reason": "stop"})
        reply = self.run_with(fake)
        sent = fake.chat_payload()[0]
        self.assertEqual([m["role"] for m in sent["messages"]], ["system", "user"])
        self.assertFalse(sent["stream"])
        self.assertEqual((reply.text, reply.in_tokens, reply.out_tokens), ("あーしだよ", 1200, 80))
        self.assertEqual((reply.meta["モデルID"], reply.meta["実行環境の版"]), ("500a1f067a9f", "Ollama 0.40.18"))
        self.assertEqual(reply.meta["終わり方"], "stop")

    def test_model_id_mismatch_or_missing_is_refused_before_chat(self):
        for fake in (FakeOllama(digest="sha256:" + "f" * 64), FakeOllama(digest="")):
            with self.assertRaises(adapters.NotApproved):
                self.run_with(fake)
            self.assertEqual(fake.chat_payload(), [])                   # 問いは送っていない

    def test_info_paths_are_fixed(self):
        for path in ("/api/pull", "/api/delete", "/api/generate"):
            with self.assertRaises(adapters.NotApproved):
                adapters.check_local_url("http://127.0.0.1:11434" + path, adapters.OLLAMA_INFO_PATHS)


class LocalityCheckTest(OllamaAdapterTest):
    """送る直前のローカル性の確認（承認の 6、2026-12-13）。確かめられなければ送らない・ほかへ切り替えない。"""

    OKCHAT = {"message": {"content": "あーし"}, "prompt_eval_count": 10, "eval_count": 2, "done_reason": "stop"}

    def refused(self, fake, word=None):
        with self.assertRaises(adapters.NotApproved) as cm:
            self.run_with(fake)
        self.assertEqual(fake.chat_payload(), [], "問いを送っていない")
        if word:
            self.assertIn(word, str(cm.exception))
        return cm.exception

    def test_ok_status_is_recorded(self):
        reply = self.run_with(FakeOllama(self.OKCHAT, status={"cloud": {"disabled": True, "source": "both"}}))
        rec = json.loads(reply.meta["ローカル性の確認"])
        self.assertEqual((rec["cloud.disabled"], rec["cloud.source"], rec["モデルID"], rec["手元のモデル"]),
                         (True, "both", "500a1f067a9f", True))
        self.assertIn("通信の遮断の保証ではない", rec["注"])

    def test_cloud_not_strictly_disabled_is_refused(self):
        for st in ({"cloud": {"disabled": False, "source": "none"}}, {"cloud": {"disabled": "true", "source": "env"}},
                   {"cloud": {"disabled": 1, "source": "env"}}, {"cloud": {"disabled": None, "source": "env"}}):
            self.refused(FakeOllama(self.OKCHAT, status=st), "cloud")

    def test_missing_or_unknown_fields_are_refused(self):
        for st in ({}, {"cloud": {}}, {"cloud": {"disabled": True}}, {"cloud": {"source": "env"}},
                   {"cloud": "disabled"}, {"cloud": {"disabled": True, "source": "somewhere"}}):
            self.refused(FakeOllama(self.OKCHAT, status=st))

    def test_broken_or_unknown_response_shape_is_refused(self):
        for raw in (b"not json", b"[1, 2]", b"", b"\xff\xfe"):
            self.refused(FakeOllama(self.OKCHAT, status_raw=raw), "送らない")

    def test_timeout_and_network_errors_are_refused(self):
        import socket
        import urllib.error
        for exc in (socket.timeout("timed out"), urllib.error.URLError("refused"), ConnectionResetError()):
            self.refused(FakeOllama(self.OKCHAT, status_exc=exc), "確かめられない")

    def test_cloud_or_weightless_model_is_refused(self):
        self.refused(FakeOllama(self.OKCHAT, model_extra={"remote_host": "https://ollama.com"}), "クラウド")
        self.refused(FakeOllama(self.OKCHAT, model_extra={"size": 0}), "大きさ")
        self.refused(FakeOllama(self.OKCHAT, model_extra={"size": "5GB"}), "大きさ")

    def test_checked_before_every_inference(self):
        fake = FakeOllama(self.OKCHAT)
        with mock.patch("ruka_core.adapters.local_opener", return_value=fake):
            ad = adapters.OllamaAdapter({"url": self.OK, "model": "qwen3:8b", "model_id": "500a1f067a9f"})
            ad.ask("芯", "1")
            fake.status = {"cloud": {"disabled": False, "source": "none"}}   # 途中でクラウドが戻った
            with self.assertRaises(adapters.NotApproved):
                ad.ask("芯", "2")
        from urllib.parse import urlparse
        paths = [urlparse(r.full_url).path for r in fake.requests]
        self.assertEqual(paths.count("/api/status"), 2)                      # 推論ごとに確かめた
        self.assertEqual(paths.count("/api/chat"), 1)                        # 2 回目は送っていない


class NoRealModelGuardTest(NoOutsideTestCase):
    """テストの中では、本物の Ollama・コマンドに届かない（止め具そのものの確かめ）。"""

    def test_real_ollama_call_is_blocked_by_guard(self):
        ad = adapters.OllamaAdapter({"url": "http://127.0.0.1:11434/api/chat", "model": "qwen3:8b"})
        with self.assertRaises(AssertionError):
            ad.ask("芯", "やっほー")

    def test_real_command_is_blocked_by_guard(self):
        import subprocess
        with self.assertRaises(AssertionError):
            subprocess.run(["/usr/bin/true"])


class ContextStateTest(NoOutsideTestCase):
    """文脈超過の疑い・実際の切り捨て・出力上限到達・タイムアウトを分けて記録する（承認の条件 2）。"""

    C = staticmethod(adapters.classify_context)

    def test_output_limit_is_not_called_truncation(self):
        state, basis = self.C("length", 1800, 512, 8192, 512, {}, False)
        self.assertIn("出力上限到達", state)
        self.assertNotIn("切り捨て" + "た", state)
        self.assertIn("切り捨ては不明", state)

    def test_token_estimate_alone_is_only_a_suspicion(self):
        state, basis = self.C("stop", 7000, 1500, 8192, None, {}, False)
        self.assertIn("文脈超過の疑い", state)
        self.assertNotIn("実際の切り捨て", state)                   # 推定だけで断定しない
        self.assertIn("推定", basis)

    def test_actual_truncation_needs_log_evidence(self):
        log = {"根拠": "Ollama のログ（その回の 1 件）", "文脈の移動": 2, "truncated": 1}
        state, basis = self.C(None, 1841, None, 8192, None, log, True)
        self.assertIn("タイムアウト", state)
        self.assertIn("実際の切り捨て", state)
        self.assertIn("文脈の移動 2 回", basis)

    def test_clean_log_says_no_truncation(self):
        state, _ = self.C("stop", 1800, 60, 8192, 512, {"文脈の移動": 0, "truncated": 0}, False)
        self.assertEqual(state, "切り捨てなし（ログで確認）")

    def test_length_without_reaching_limit_is_unknown_reason(self):
        state, _ = self.C("length", 1800, 100, 8192, 512, {}, False)
        self.assertIn("length（理由は不明）", state)


class OllamaLogAndTimeoutTest(OllamaAdapterTest):
    SHIFT_LOG = ['slot   operator(): id  0 | task 0 | new prompt, n_ctx_slot = 8192, n_keep = 4, task.n_tokens = 1841',
                 'slot   operator(): id  0 | task 0 | slot context shift, n_keep = 4, n_left = 8187, n_discard = 4093',
                 'slot   operator(): id  0 | task 0 | slot context shift, n_keep = 4, n_left = 8187, n_discard = 4093',
                 '[GIN] 2026/12/13 - 00:59:09 | 500 |    10m0s |       127.0.0.1 | POST     "/api/chat"',
                 'slot      release: id  0 | task 0 | stop processing: n_tokens = 7384, truncated = 1']

    def test_timeout_keeps_what_is_known(self):
        import socket
        fake = FakeOllama(chat_exc=socket.timeout("timed out"))
        with self.assertRaises(adapters.TimedOut) as cm:
            self.run_with(fake, {"options": {"num_ctx": 8192, "num_predict": 512}}, log_lines=self.SHIFT_LOG)
        info = cm.exception.info
        self.assertEqual((info["モデルID"], info["実行環境の版"], info["終わり方"]), ("500a1f067a9f", "Ollama 0.40.18", "タイムアウト"))
        self.assertIn("タイムアウト", info["文脈の状態"])
        self.assertIn("実際の切り捨て", info["文脈の状態"])
        log = json.loads(info["ログの数字"])
        self.assertEqual((log["入力トークン（ログ）"], log["処理したトークン（ログ）"], log["文脈の移動"]), (1841, 7384, 2))
        self.assertIn('"num_predict": 512', info["生成の設定"])

    def test_log_window_with_two_chats_is_not_used(self):
        lines = self.SHIFT_LOG + ['[GIN] 2026/12/13 - 00:59:10 | 200 | 1s | 127.0.0.1 | POST     "/api/chat"']
        fake = FakeOllama({"message": {"content": "あーし"}, "prompt_eval_count": 1800, "eval_count": 10, "done_reason": "stop"})
        reply = self.run_with(fake, {"options": {"num_ctx": 8192}}, log_lines=lines)
        self.assertIn("切り捨ては不明", reply.meta["文脈の状態"])
        self.assertIn("2 回", reply.meta["文脈の根拠"])

    def test_output_limit_with_clean_log(self):
        lines = ['slot   operator(): id  0 | task 1 | new prompt, n_ctx_slot = 8192, n_keep = 4, task.n_tokens = 1841',
                 '[GIN] 2026/12/13 - 01:30:00 | 200 | 20s | 127.0.0.1 | POST     "/api/chat"',
                 'slot      release: id  0 | task 1 | stop processing: n_tokens = 2353, truncated = 0']
        fake = FakeOllama({"message": {"content": "あーし" * 50}, "prompt_eval_count": 1841, "eval_count": 512, "done_reason": "length"})
        reply = self.run_with(fake, {"options": {"num_ctx": 8192, "num_predict": 512}}, log_lines=lines)
        self.assertEqual(reply.meta["文脈の状態"], "出力上限到達・切り捨てなし（ログで確認）")
