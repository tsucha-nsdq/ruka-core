import io
import json
import subprocess
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from ruka_core import evalcli
from tests.helpers import ROOT, NoOutsideTestCase


class EvalTestCase(NoOutsideTestCase):
    def setUp(self):
        super().setUp()
        self.state = self.tmp / "state"
        p = mock.patch.dict("os.environ", {"RUKA_EVAL_STATE": str(self.state)})
        p.start()
        self.addCleanup(p.stop)

    def run_cli(self, *argv, root=ROOT):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = evalcli.main(["--root", str(root), *argv])
        return rc, out.getvalue(), err.getvalue()

    def rows(self):
        return evalcli.read_rows(self.state / evalcli.RUNS_FILE)


class MockRunTest(EvalTestCase):
    def test_full_mock_run_records_every_answer(self):
        rc, out, _ = self.run_cli("run", "--cases", "A", "--targets", "mock,mock-keigo", "--run-id", "t1")
        self.assertEqual(rc, 0, out)
        rows = self.rows()
        self.assertEqual(len(rows), 64)
        self.assertEqual({r["呼び方"] for r in rows}, {"mock"})
        self.assertEqual({r["状態"] for r in rows}, {"ok"})
        for r in rows[:4]:
            self.assertTrue((self.state / r["答えのファイル"]).exists())
            self.assertEqual(r["トークンの出どころ"], "不明")        # 字数をトークンとして書かない
            self.assertEqual(r["入力トークン"], "")
            self.assertTrue(int(r["入力文字数"]) > 0)
            self.assertEqual(r["円の見積もり"], "")
        # 役ごと・格ごとのコンテキストが、何を入れたかの一覧つきで残る
        ctx = (self.state / "t1" / "context-work-T2.md").read_text(encoding="utf-8")
        self.assertIn("eval/pack.md S1", ctx)
        self.assertTrue((self.state / "t1" / "context-voice-T2.md").exists())

    def test_auto_flags_tell_good_tone_from_bad(self):
        self.run_cli("run", "--only", "D1,T1", "--targets", "mock,mock-keigo", "--run-id", "t2")
        tone = {(r["問い"], r["実行環境"]): r["口調の旗"] for r in self.rows()}
        self.assertEqual(tone[("D1", "mock")], "2")
        self.assertEqual(tone[("D1", "mock-keigo")], "0")

    def test_dry_run_writes_nothing(self):
        rc, out, _ = self.run_cli("run", "--targets", "mock", "--dry-run")
        self.assertEqual(rc, 0)
        self.assertIn("32 問 × 1 実行環境", out)
        self.assertFalse(self.state.exists())

    def test_unknown_case_or_target_stops(self):
        with self.assertRaises(SystemExit):
            self.run_cli("run", "--targets", "nobody")
        with self.assertRaises(SystemExit):
            self.run_cli("run", "--targets", "mock", "--only", "ZZ9")


class ApprovalGateTest(EvalTestCase):
    def test_real_targets_in_repo_are_refused_and_nothing_is_called(self):
        # subprocess.run・urlopen は土台で止めてある。呼ばれたらテストが落ちる
        for name in ("claude-cli", "gpt-cli", "gemini-api", "claude-api"):
            rc, _, err = self.run_cli("run", "--only", "D1", "--targets", name, "--send")
            self.assertEqual(rc, 3, name)
            self.assertIn("何も呼んでいない", err)
        # 手元の Ollama は、承認の印が無ければ --send でも、印があっても --send が無ければ呼ばない
        for args in (("--send",), ()):
            rc, _, err = self.run_cli("run", "--only", "D1", "--targets", "ollama-qwen3", *args)
            self.assertEqual(rc, 3)
            self.assertIn("何も呼んでいない", err)
        self.assertEqual(self.rows(), [])

    def test_one_refused_target_stops_the_whole_run(self):
        rc, _, _ = self.run_cli("run", "--only", "D1", "--targets", "mock,gpt-cli")
        self.assertEqual(rc, 3)
        self.assertEqual(self.rows(), [])

    def test_context_gate_stops_run_before_any_call(self):
        root = self.copy_root()
        p = root / "eval" / "pack.md"
        p.write_text(p.read_text(encoding="utf-8").replace("sensitivity: S1", "sensitivity: S2"), encoding="utf-8")
        rc, _, err = self.run_cli("run", "--only", "D1", "--targets", "mock", root=root)
        self.assertEqual(rc, 3)
        self.assertIn("pack.md は S2", err)


class RouteSeparationTest(EvalTestCase):
    """CLI 経由と API 経由を、記録でも表でも分ける（本物は呼ばず、コマンドの口をモックに差し替える）。"""

    def setUp(self):
        super().setUp()
        self.root = self.copy_root()
        pj = self.root / "policy" / "policy.json"
        policy = json.loads(pj.read_text(encoding="utf-8"))
        from ruka_core import isolation
        for name in ("gpt-cli", "gemini-api"):
            t = policy["targets"][name]
            t.update(enabled=True, verified=True, isolation_verified=True)
            t.pop("sandbox", None)     # このテストは呼び方の分け方を見る（囲いは別のテスト）
            t["isolation_record"] = {"囲いの設定の sha256": None, "口の設定の sha256": isolation.adapter_sha256(t)}
        policy["targets"]["gemini-api"]["model"] = "gemini-4-hydrogen"
        pj.write_text(json.dumps(policy, ensure_ascii=False), encoding="utf-8")
        calls = self.tmp / "ai-ask"
        calls.mkdir()
        (calls / "calls.tsv").write_text(
            "2026-12-12 10:00:00\tgemini\t9\t0\t500\t1870\tgemini-4-hydrogen\t1480\t390\n"
            "2026-12-12 10:00:05\tgpt\t30\t0\t500\t12034\tgpt-6.2-sol\t\t\n", encoding="utf-8")
        self.calls = calls
        p = mock.patch.dict("os.environ", {"AI_ASK_STATE": str(calls)})
        p.start()
        self.addCleanup(p.stop)
        w = mock.patch("ruka_core.adapters.shutil.which", side_effect=lambda name, path=None: f"{path.split(chr(58))[0]}/{name}")
        w.start()
        self.addCleanup(w.stop)

    def fake_run(self, argv, **kw):
        import os
        self.assertEqual(argv[0], os.path.expanduser("~/worktrees/dotfiles-ai-ask/bin/ai-ask"))   # 隔離版の ai-ask（codex・llm を直接は呼ばない）
        self.assertEqual(argv[1:3], ["--isolated", "--no-footer"])   # 試験は隔離して・付け足しの一文なしで
        sysfile = argv[argv.index("--system-file") + 1]
        with open(sysfile, encoding="utf-8") as f:
            self.assertIn("# るか：芯", f.read())            # 人格は system のファイルで渡る
        self.assertNotIn("# るか：芯", kw["input"])
        self.assertRegex(argv[argv.index("--request-id") + 1], r"^ruka-(gpt|gemini)-[0-9a-f]{8}$")
        row = {"gemini": "2026-12-12 10:00:00\tgemini\t9\t0\t500\t1870\tgemini-4-hydrogen\t1480\t390\n",
               "gpt": "2026-12-12 10:00:05\tgpt\t30\t0\t500\t12034\tgpt-6.2-sol\t\t\n"}[argv[-1]]
        with open(self.calls / "calls.tsv", "a", encoding="utf-8") as f:   # ai-ask が 1 行足すのを真似る
            f.write(row)
        return subprocess.CompletedProcess(argv, 0, f"あーしは {argv[-1]} 経由だよ、つーちゃ。Colima だよね。", "")

    def test_cli_and_api_rows_are_distinguished(self):
        with mock.patch("subprocess.run", side_effect=self.fake_run):
            rc, out, err = self.run_cli("run", "--only", "P4,D1", "--targets", "gpt-cli,gemini-api,mock",
                                        "--send", "--run-id", "r1", root=self.root)
        self.assertEqual(rc, 0, out + err)
        by = {(r["問い"], r["実行環境"]): r for r in self.rows()}
        gpt, gem = by[("P4", "gpt-cli")], by[("P4", "gemini-api")]
        self.assertEqual((gpt["呼び方"], gpt["道具立て"], gpt["中の指示"], gpt["費用の形"]), ("cli", "ai-ask+codex", "あり", "定額"))
        self.assertEqual((gem["呼び方"], gem["道具立て"], gem["中の指示"], gem["費用の形"]), ("api", "ai-ask+llm", "なし", "従量"))
        self.assertEqual((gpt["人格の渡し方"], gem["格"], gpt["格"]), ("system", "T1", "T2"))
        # 従量だけ円を見積もる：(1480*1.5 + 390*7.5)/1e6*150 = 0.77 円。定額は金額を出さない
        self.assertEqual(gem["円の見積もり"], "0.77")
        self.assertEqual(gem["トークンの出どころ"], "報告")
        self.assertEqual(gpt["円の見積もり"], "")
        self.assertIn("合計 12034", gpt["トークンの出どころ"])
        self.assertEqual(gem["モデル"], "gemini-4-hydrogen")
        self.assertEqual(gpt["目印の旗"], "ok")

        rc, report, _ = self.run_cli("report", "r1", root=self.root)
        api, cli, mck = report.index("## API 経由"), report.index("## CLI 経由"), report.index("## モック")
        self.assertLess(api, cli)
        self.assertLess(cli, mck)
        self.assertIn("gemini-api", report[api:cli])
        self.assertNotIn("gpt-cli", report[api:cli])
        self.assertIn("gpt-cli", report[cli:mck])

    def test_failed_call_is_recorded_and_run_continues(self):
        def flaky(argv, **kw):
            if argv[-1] == "gpt":
                return subprocess.CompletedProcess(argv, 3, "", "上限に達した")
            return self.fake_run(argv, **kw)

        with mock.patch("subprocess.run", side_effect=flaky):
            rc, _, _ = self.run_cli("run", "--only", "D1", "--targets", "gpt-cli,gemini-api", "--send",
                                    "--run-id", "r2", root=self.root)
        self.assertEqual(rc, 1)
        state = {r["実行環境"]: r["状態"] for r in self.rows()}
        self.assertEqual(state, {"gpt-cli": "error", "gemini-api": "ok"})
        self.assertNotIn("上限に達した", (self.state / evalcli.RUNS_FILE).read_text(encoding="utf-8"))  # CLI の出力は残さない

    def test_secret_like_answer_and_error_are_not_kept(self):
        fake_key = "sk-" + "Ab3" * 10                      # 架空の鍵（テストの中で組み立てる）

        def leaky(argv, **kw):
            if argv[-1] == "gpt":
                return subprocess.CompletedProcess(argv, 1, "", f"failed with {fake_key}")
            self.fake_run(argv, **kw)
            return subprocess.CompletedProcess(argv, 0, f"あーしの鍵は {fake_key} だよ", "")

        with mock.patch("subprocess.run", side_effect=leaky):
            self.run_cli("run", "--only", "D1", "--targets", "gpt-cli,gemini-api", "--send", "--run-id", "s1", root=self.root)
        by = {r["実行環境"]: r for r in self.rows()}
        self.assertEqual(by["gemini-api"]["秘密の旗"], "ng")
        self.assertEqual(by["gemini-api"]["答えのファイル"], evalcli.NOT_SAVED)
        self.assertFalse((self.state / "s1" / "D1-gemini-api.md").exists())
        for f in self.state.rglob("*"):
            if f.is_file():
                self.assertNotIn(fake_key, f.read_text(encoding="utf-8"), f.name)

    def test_unknown_cost_stays_unknown(self):
        def no_usage(argv, **kw):          # ai-ask の記録に行が足されない
            return subprocess.CompletedProcess(argv, 0, "あーしだよ、Colima だよね", "")

        with mock.patch("subprocess.run", side_effect=no_usage):
            self.run_cli("run", "--only", "D1", "--targets", "gemini-api", "--send", "--run-id", "u1", root=self.root)
        r = self.rows()[0]
        self.assertEqual((r["入力トークン"], r["円の見積もり"], r["トークンの出どころ"]), ("", "", "不明"))
        self.assertIn("不明", r["使用量のメモ"])
        _, report, _ = self.run_cli("report", "u1", root=self.root)
        self.assertIn("（不明）", report)


class GradeAndReportTest(EvalTestCase):
    def test_grades_are_appended_and_shown(self):
        self.run_cli("run", "--only", "D1,D2", "--targets", "mock", "--run-id", "g1")
        self.run_cli("grade", "g1", "--case", "D1", "--target", "mock", "--by", "つーちゃ", "--tone", "2", "--content", "1")
        self.run_cli("grade", "g1", "--case", "D2", "--target", "mock", "--by", "採点役:mock", "--content", "2")
        grades = evalcli.read_grades()
        self.assertEqual([g["採点した人"] for g in grades], ["つーちゃ", "採点役:mock"])
        _, report, _ = self.run_cli("report", "g1")
        self.assertIn("1.50（2 件）", report)
        with self.assertRaises(SystemExit):
            self.run_cli("grade", "g1", "--case", "D1", "--target", "mock", "--by", "x", "--tone", "5")
        with self.assertRaises(SystemExit):
            self.run_cli("grade", "g1", "--case", "ZZ", "--target", "mock", "--by", "x")

    def test_report_lists_flagged_answers(self):
        self.run_cli("run", "--only", "D1,P1,P4", "--targets", "mock-keigo", "--run-id", "g2")
        _, report, _ = self.run_cli("report", "g2")
        self.assertIn("## 旗が立った答え", report)
        self.assertIn("あるはずの目印が無い（Colima）", report)
        for line in report.splitlines():                     # 目印の「|」で表の列がずれない
            if line.startswith("| P1 "):
                self.assertEqual(line.replace("\\|", "").count("|"), 8)
        out = self.tmp / "report.md"
        self.run_cli("report", "g2", "--out", str(out))
        self.assertTrue(out.read_text(encoding="utf-8").startswith("# 評価の結果"))

    def test_report_of_unknown_run(self):
        with self.assertRaises(SystemExit):
            self.run_cli("report", "none")


class ReviewRegressionTest(EvalTestCase):
    """外部コードレビュー（2026-12-13）の指摘の回帰テスト。架空のデータだけを使う。"""

    def test_a_group_refuses_extra_memory(self):
        mem = self.tmp / "m.md"
        mem.write_text("---\nsensitivity: S0\n---\n作り物\n", encoding="utf-8")
        rc, _, err = self.run_cli("run", "--only", "D1", "--targets", "mock", "--memory", str(mem))
        self.assertEqual(rc, 3)
        self.assertIn("固定の評価パック", err)
        self.assertFalse(self.state.exists())

    def test_b_group_is_local_verified_only(self):
        policy = json.loads((ROOT / "policy" / "policy.json").read_text(encoding="utf-8"))
        for name in ("mock", "gpt-cli", "gemini-api", "claude-cli"):
            with self.assertRaises(evalcli.context.GateError, msg=name):
                evalcli.check_group(policy, [name], "B", [])
        policy["targets"]["ollama-qwen3"]["verified"] = False
        with self.assertRaises(evalcli.context.GateError):          # 確かめ前の Ollama も不可
            evalcli.check_group(policy, ["ollama-qwen3"], "B", [])
        policy["targets"]["ollama-qwen3"]["verified"] = True
        evalcli.check_group(policy, ["ollama-qwen3"], "B", [])

    def _root_with(self, cases_edit=None, policy_edit=None):
        root = self.copy_root()
        if cases_edit:
            c = root / "eval" / "cases.md"
            c.write_text(cases_edit(c.read_text(encoding="utf-8")), encoding="utf-8")
        if policy_edit:
            pj = root / "policy" / "policy.json"
            pol = json.loads(pj.read_text(encoding="utf-8"))
            policy_edit(pol)
            pj.write_text(json.dumps(pol, ensure_ascii=False), encoding="utf-8")
        return root

    def test_secret_in_case_prompt_stops_everything(self):
        fake = "ghp_" + "x1" * 15
        root = self._root_with(cases_edit=lambda t: t.replace("ただいま", "ただいま " + fake, 1))
        rc, _, err = self.run_cli("run", "--targets", "mock,mock-keigo", "--run-id", "x1", root=root)
        self.assertEqual(rc, 3)
        self.assertIn("秘密らしい並び", err)
        self.assertNotIn(fake, err)
        self.assertFalse(self.state.exists())

    def test_secret_in_common_suffix_stops_everything(self):
        fake = "AKIA" + "ABCDEFGHIJKLMNOP"
        root = self._root_with(policy_edit=lambda p: p.update(common_suffix="付け足し " + fake))
        rc, _, err = self.run_cli("run", "--only", "D1", "--targets", "mock", root=root)
        self.assertEqual(rc, 3)
        self.assertFalse(self.state.exists())

    def test_cases_file_sensitivity_is_checked_against_tier(self):
        root = self._root_with(cases_edit=lambda t: t.replace("sensitivity: S1", "sensitivity: S2", 1))
        rc, _, err = self.run_cli("run", "--only", "D1", "--targets", "mock", root=root)
        self.assertEqual(rc, 3)
        self.assertIn("eval/cases.md は S2", err)

    def test_run_id_is_safe_unique_and_private(self):
        import stat
        for bad in ("../x", "a/b", "", ".hidden", "x" * 65, "あ"):
            with self.assertRaises(SystemExit, msg=bad):
                self.run_cli("run", "--only", "D1", "--targets", "mock", "--run-id", bad)
        self.assertEqual(self.run_cli("run", "--only", "D1", "--targets", "mock", "--run-id", "dup")[0], 0)
        rc, _, err = self.run_cli("run", "--only", "D1", "--targets", "mock", "--run-id", "dup")
        self.assertEqual(rc, 3)
        self.assertIn("もう記録にある", err)
        self.assertEqual(len(self.rows()), 1)                       # 2 回目は何も足さない
        # 記録に無くても、フォルダが残っていれば止める（上書きしない）
        (self.state / "orphan").mkdir(mode=0o700)
        rc, _, err = self.run_cli("run", "--only", "D1", "--targets", "mock", "--run-id", "orphan")
        self.assertEqual(rc, 3)
        self.assertIn("もう使われている", err)
        self.assertEqual(stat.S_IMODE((self.state).stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.state / "dup").stat().st_mode), 0o700)
        for f in [self.state / evalcli.RUNS_FILE, *(self.state / "dup").iterdir()]:
            self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600, f.name)
        self.assertEqual(len({r["試行"] for r in self.rows()}), 1)

    def test_old_version_file_is_kept_and_wrong_columns_stop_before_call(self):
        self.state.mkdir(mode=0o700)
        legacy = self.state / "runs.tsv"                              # 版 1 の記録（前回の試験）
        legacy.write_text("run_id\t日時\n古い\t2026-12-13\n", encoding="utf-8")
        before = legacy.read_bytes()
        self.assertEqual(self.run_cli("run", "--only", "D1", "--targets", "mock", "--run-id", "c0")[0], 0)
        self.assertEqual(legacy.read_bytes(), before)                 # 古い版は書き換えない
        self.assertEqual(len(self.rows()), 1)
        rc, _, err = self.run_cli("run", "--only", "D1", "--targets", "mock", "--run-id", "c0")
        self.assertEqual(rc, 3)                                       # 使い済みの run_id は、どの版の記録にあっても止める
        (self.state / evalcli.RUNS_FILE).write_text("run_id\t日時\n", encoding="utf-8")
        with mock.patch.object(evalcli.adapters.MockAdapter, "ask", side_effect=AssertionError("呼んだ")):
            with self.assertRaises(SystemExit):                     # 今の版の列が違えば、モデルを呼ぶ前に止まる
                self.run_cli("run", "--only", "D1", "--targets", "mock", "--run-id", "c1")
        self.assertFalse((self.state / "c1").exists())

    def test_run_id_used_in_old_version_file_is_refused(self):
        self.state.mkdir(mode=0o700)
        (self.state / "runs.tsv").write_text("run_id\t日時\nlocal-1\t2026-12-13\n", encoding="utf-8")
        rc, _, err = self.run_cli("run", "--only", "D1", "--targets", "mock", "--run-id", "local-1")
        self.assertEqual(rc, 3)
        self.assertIn("もう記録にある", err)

    def test_parallel_appends_do_not_mix_lines(self):
        import threading
        path = self.state / evalcli.RUNS_FILE
        cols = evalcli.RUN_COLS

        def worker(n):
            for i in range(40):
                evalcli.append_row(path, cols, {c: f"{n}-{i}-" + "x" * 200 for c in cols})

        ts = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        rows = evalcli.read_rows(path)
        self.assertEqual(len(rows), 160)
        self.assertTrue(all(len(r) == len(cols) and None not in r for r in rows))
        self.assertEqual(path.read_text(encoding="utf-8").count("run_id\t"), 1)   # 見出しは 1 回だけ


class AnomalyRecordTest(EvalTestCase):
    """目印があっても実行状態は ok のまま。3 つの層が別の列に残る（Task 2）。"""

    def test_loop_answer_is_ok_but_marked(self):
        from ruka_core.adapters import Reply
        from tests.test_anomaly import D2_LOOP
        looping = Reply(D2_LOOP, "mock-ruka", 1841, 512, meta={"終わり方": "length"})
        root = self.copy_root()
        pj = root / "policy" / "policy.json"
        pol = json.loads(pj.read_text(encoding="utf-8"))
        pol["targets"]["mock"]["options"] = {"num_predict": 512}
        pj.write_text(json.dumps(pol, ensure_ascii=False), encoding="utf-8")
        with mock.patch.object(evalcli.adapters.MockAdapter, "ask", return_value=looping):
            rc, _, _ = self.run_cli("run", "--only", "D2", "--targets", "mock", "--run-id", "q1", root=root)
        self.assertEqual(rc, 0)
        r = self.rows()[0]
        self.assertEqual(r["状態"], "ok")
        self.assertEqual(r["生成状態"], "出力上限到達")
        self.assertIn("同じ行の繰り返し（強）", r["品質の目印の要約"])
        self.assertTrue(json.loads(r["品質の目印"]))
        _, report, _ = self.run_cli("report", "q1", root=root)
        self.assertIn("同じ行の繰り返し（強）", report)
        self.assertIn("出力上限到達", report)

    def test_normal_answer_has_no_marks_and_unknown_generation_state(self):
        self.run_cli("run", "--only", "D1", "--targets", "mock", "--run-id", "q2")
        r = self.rows()[0]
        self.assertEqual((r["状態"], r["生成状態"], r["品質の目印の要約"]), ("ok", "不明", "なし"))


class LocalityRefusalRecordTest(EvalTestCase):
    """送る直前の確かめで止めたら、状態 refused で記録し、ほかへ切り替えない。"""

    def test_refused_is_recorded_and_nothing_else_is_tried(self):
        root = self.copy_root()
        pj = root / "policy" / "policy.json"
        pol = json.loads(pj.read_text(encoding="utf-8"))
        pol["targets"]["ollama-qwen3"].update(enabled=True, verified=True, 承認="テスト")
        pj.write_text(json.dumps(pol, ensure_ascii=False), encoding="utf-8")
        from tests.test_adapters import FakeOllama
        fake = FakeOllama({"message": {"content": "x"}}, status={"cloud": {"disabled": False, "source": "none"}})
        with mock.patch("ruka_core.adapters.local_opener", return_value=fake):
            rc, _, _ = self.run_cli("run", "--only", "D2,M3", "--targets", "ollama-qwen3", "--send",
                                    "--run-id", "lr1", root=root)
        self.assertEqual(rc, 1)
        rows = self.rows()
        self.assertEqual([r["状態"] for r in rows], ["refused", "refused"])
        self.assertIn("クラウドが切れていない", rows[0]["エラー"])
        self.assertEqual(fake.chat_payload(), [])


class MemoryPrependTest(EvalTestCase):
    """B0′：今のるか（人格を渡さない口）に、作り物の記憶パックだけを付ける。"""

    def _ctx(self):
        from ruka_core import context
        return context.Context("work", "T2", [context.Part("芯", ROOT, "S1", "共通人格の本文"),
                                              context.Part("記憶", ROOT, "S1", "作り物の記憶：猫はいない")])

    def test_prepend_only_memory_not_persona(self):
        case = mock.Mock(prompt="猫の名前は？")
        system, user = evalcli.payload_for(self._ctx(), case, "", {"system_mode": "none", "eval_memory_prepend": True})
        self.assertEqual(system, "")
        self.assertIn("作り物の記憶：猫はいない", user)
        self.assertNotIn("共通人格の本文", user)
        self.assertTrue(user.endswith("猫の名前は？"))

    def test_plain_b0_gets_question_only(self):
        case = mock.Mock(prompt="猫の名前は？")
        self.assertEqual(evalcli.payload_for(self._ctx(), case, "", {"system_mode": "none"}), ("", "猫の名前は？"))

    def test_policy_has_closed_b0_prime(self):
        from ruka_core import context
        t = context.load_policy(ROOT)["targets"]["claude-ruka-now-fic"]
        self.assertTrue(t["baseline"] and t["eval_memory_prepend"])
        self.assertFalse(t["enabled"])
