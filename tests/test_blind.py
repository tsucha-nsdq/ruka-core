"""モデル名を伏せた採点（Task 4、2026-12-13）。"""
import json
import stat

from ruka_core import blind, evalcli
from tests.helpers import ROOT, NoOutsideTestCase
from tests.test_evalcli import EvalTestCase

NAMES = ("mock", "mock-keigo", "mock-keigo2")


class BlindTestCase(EvalTestCase):
    def setUp(self):
        super().setUp()
        self.root = self.copy_root()
        (self.root / "eval" / "rubric.md").write_text((ROOT / "eval" / "rubric.md").read_text(encoding="utf-8"), encoding="utf-8")
        pj = self.root / "policy" / "policy.json"
        pol = json.loads(pj.read_text(encoding="utf-8"))
        pol["targets"]["mock-keigo2"] = dict(pol["targets"]["mock-keigo"], model="mock-keigo2")
        pol["targets"]["mock"]["baseline"] = True                    # 基準点（今のるか）の役
        pj.write_text(json.dumps(pol, ensure_ascii=False), encoding="utf-8")
        rc, _, _ = self.run_cli("run", "--only", "D2,M3,A1", "--targets", ",".join(NAMES), "--run-id", "b1", root=self.root)
        self.assertEqual(rc, 0)

    def make(self, seed=7):
        rc, out, _ = self.run_cli("blind", "b1", "--seed", str(seed), root=self.root)
        self.assertEqual(rc, 0)
        return next(p for p in (self.state / "b1").iterdir() if p.name.startswith("blind-"))


class BlindViewTest(BlindTestCase):
    def test_view_hides_targets_models_and_numbers(self):
        d = self.make()
        view = (d / "blind.md").read_text(encoding="utf-8")
        # 答えの本文（モックの返事の文面）は対象外。表の枠に実行環境・モデル・数字が出ないこと
        for word in NAMES + ("mock-ruka", "入力トークン", "出力トークン", "応答時間", "b1", "local", "experimental", "呼び方"):
            self.assertNotIn(word, view, word)
        self.assertIn("答え A", view)
        self.assertIn("sha256", view)

    def test_answers_and_blind_data_are_separate_and_private(self):
        d = self.make()
        self.assertEqual(d.parent, self.state / "b1")                     # 答えの原文と同じ run の下、別のフォルダ
        self.assertEqual(sorted(p.name for p in d.iterdir()), ["blind.md", "checks.tsv", "grades.tsv", "key.json"])
        self.assertEqual(stat.S_IMODE(d.stat().st_mode), 0o700)
        for p in d.iterdir():
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600, p.name)
        self.assertTrue((self.state / "b1" / "D2-mock.md").exists())       # 原文はそのまま

    def test_labels_shuffled_per_question_and_key_maps_back(self):
        d = self.make(seed=3)
        key = json.loads((d / "key.json").read_text(encoding="utf-8"))
        orders = [tuple(v["実行環境"] for _, v in sorted(key["対応"][q].items())) for q in ("A1", "D2", "M3")]
        self.assertTrue(all(sorted(o) == sorted(NAMES) for o in orders))
        self.assertGreater(len(set(orders)), 1)                            # 問いごとに並びが違う
        self.assertEqual(key["採点基準"]["ファイル"], "eval/rubric.md")
        self.assertEqual(len(key["採点基準"]["sha256"]), 64)

    def test_self_identification_is_redacted(self):
        text, n = blind.redact("あーしは Claude だよ。GPT とも Gemini とも違う。クロードって呼んで")
        self.assertEqual(n, 4)
        for w in ("Claude", "GPT", "Gemini", "クロード"):
            self.assertNotIn(w, text)

    def test_same_blind_id_is_not_overwritten(self):
        self.make(seed=7)
        with self.assertRaises(SystemExit):
            self.make(seed=7)                                              # 同じ伏せ ID になる

    def test_failed_answers_show_as_no_answer(self):
        rows = [{"問い": "D2", "実行環境": "x", "状態": "timeout", "試行": "t"},
                {"問い": "D2", "実行環境": "y", "状態": "ok", "答えのファイル": evalcli.NOT_SAVED, "試行": "u"}]
        (self.state / "b2").mkdir(mode=0o700)
        d = blind.make_blind(self.state, "b2", rows, {"D2": "問い"}, self.root / "eval" / "rubric.md", seed=1)
        view = (d / "blind.md").read_text(encoding="utf-8")
        self.assertIn("（答えなし：timeout）", view)
        self.assertIn("（答えは保存していない）", view)


class UnblindTest(BlindTestCase):
    def fill(self, d, rows):
        lines = (d / "grades.tsv").read_text(encoding="utf-8").splitlines()
        out = [lines[0]]
        for ln in lines[1:]:
            q, lab = ln.split("\t")[:2]
            out.append("\t".join([q, lab] + rows.get((q, lab), [""] * 6)))
        (d / "grades.tsv").write_text("\n".join(out) + "\n", encoding="utf-8")

    def test_unblind_records_with_targets_and_rubric(self):
        d = self.make()
        key = json.loads((d / "key.json").read_text(encoding="utf-8"))
        base_lab = next(l for l, v in key["対応"]["D2"].items() if v["実行環境"] == "mock")
        other_lab = next(l for l, v in key["対応"]["D2"].items() if v["実行環境"] == "mock-keigo")
        self.fill(d, {("D2", base_lab): ["2", "2", "", "", "", "基準点"],
                      ("D2", other_lab): ["0", "1", "", "", "遠い", ""]})
        rc, out, _ = self.run_cli("unblind", str(d), "--by", "つーちゃ", root=self.root)
        self.assertEqual(rc, 0)
        g = {r["実行環境"]: r for r in evalcli.read_grades()}
        self.assertEqual((g["mock"]["口調"], g["mock"]["基準点との近さ"]), ("2", ""))
        self.assertEqual((g["mock-keigo"]["口調"], g["mock-keigo"]["基準点との近さ"]), ("0", "遠い"))
        self.assertIn("はい", g["mock-keigo"]["伏せて採点"])
        self.assertEqual(g["mock-keigo"]["採点基準"], key["採点基準"]["sha256"][:12])

    def test_bad_values_are_refused(self):
        d = self.make()
        key = json.loads((d / "key.json").read_text(encoding="utf-8"))
        lab = next(iter(key["対応"]["D2"]))
        for bad in (["3", "", "", "", "", ""], ["", "", "", "", "ちかい", ""]):
            self.fill(d, {("D2", lab): bad})
            with self.assertRaises(SystemExit):
                self.run_cli("unblind", str(d), "--by", "つーちゃ", root=self.root)
        self.assertEqual(evalcli.read_grades(), [])

    def test_baseline_cannot_get_nearness(self):
        d = self.make()
        key = json.loads((d / "key.json").read_text(encoding="utf-8"))
        base_lab = next(l for l, v in key["対応"]["D2"].items() if v["実行環境"] == "mock")
        self.fill(d, {("D2", base_lab): ["2", "", "", "", "近い", ""]})
        with self.assertRaises(SystemExit):
            self.run_cli("unblind", str(d), "--by", "つーちゃ", root=self.root)


class BaselineRankingTest(BlindTestCase):
    def test_baseline_is_out_of_memory_ranking(self):
        _, report, _ = self.run_cli("report", "b1", root=self.root)
        sec = report[report.index("## 記憶の正確性の並び"):]
        ranked = [l for l in sec.splitlines() if l[:2] in ("1.", "2.", "3.")]
        self.assertFalse(any(" mock：" in l for l in ranked))
        self.assertIn("（基準点・並びに入れない）mock", sec)


class BlindMultiRunTest(UnblindTest):
    """実行環境ごとに分けて回した複数の回を、まとめて伏せる。"""

    def setUp(self):
        super().setUp()
        rc, _, _ = self.run_cli("run", "--only", "D2,M3,A1", "--targets", "mock-keigo2", "--run-id", "b2", root=self.root)
        self.assertEqual(rc, 0)

    def test_two_runs_blinded_together_and_unblind_keeps_each_run_id(self):
        # b1 にも mock-keigo2 がいるので、b2 と合わせると同じ問い・実行環境が 2 つ → 止める
        with self.assertRaises(SystemExit):
            self.run_cli("blind", "b1,b2", "--seed", "5", root=self.root)
        rc, _, _ = self.run_cli("run", "--only", "D2,M3,A1", "--targets", "mock", "--run-id", "b3", root=self.root)
        self.assertEqual(rc, 0)
        rc, _, _ = self.run_cli("blind", "b2,b3", "--seed", "5", root=self.root)
        self.assertEqual(rc, 0)
        d = next(p for p in (self.state / "b2-set2").iterdir() if p.name.startswith("blind-"))
        key = json.loads((d / "key.json").read_text(encoding="utf-8"))
        self.assertEqual({v["run_id"] for v in key["対応"]["D2"].values()}, {"b2", "b3"})
        lab = next(l for l, v in key["対応"]["D2"].items() if v["実行環境"] == "mock-keigo2")
        self.fill(d, {("D2", lab): ["1", "1", "", "", "遠い", ""]})
        rc, _, _ = self.run_cli("unblind", str(d), "--by", "つーちゃ", root=self.root)
        self.assertEqual(rc, 0)
        self.assertEqual([r["run_id"] for r in evalcli.read_grades()], ["b2"])

    def test_missing_run_id_refused(self):
        with self.assertRaises(SystemExit):
            self.run_cli("blind", "b1,nope", root=self.root)


class BlindV2Test(NoOutsideTestCase):
    """v2：問いを絞り、複数の回から 1 つを乱数で選ぶ（種を記録）。機械の印は別のファイル。"""

    def test_pick_one_per_question_and_target(self):
        from ruka_core import blind as blindmod
        state = self.tmp / "s"
        state.mkdir()
        rows = []
        for run in ("r1", "r2", "r3"):
            (state / run).mkdir()
            for q in ("D2", "M3", "A1"):
                for t in ("b0", "b0f"):
                    f = f"{run}/{q}-{t}.md"
                    (state / f).write_text(f"{run} {q} {t}", encoding="utf-8")
                    rows.append({"run_id": run, "問い": q, "実行環境": t, "状態": "ok", "答えのファイル": f,
                                 "口調の旗": "", "秘密の旗": "", "目印の旗": "あるはず無し", "旗のメモ": ""})
        import random
        rng = random.Random(7)
        groups = {}
        for r in sorted([r for r in rows if r["問い"] in ("D2", "M3")], key=lambda r: (r["問い"], r["実行環境"], r["run_id"])):
            groups.setdefault((r["問い"], r["実行環境"]), []).append(r)
        picked = [rng.choice(groups[k]) for k in sorted(groups)]
        d = blindmod.make_blind(state, "set", picked, {"D2": "q", "M3": "q"}, ROOT / "eval" / "rubric-v2.md",
                                seed=1, cols=blindmod.GRADE_FORM_COLS_V2)
        form = (d / "grades.tsv").read_text(encoding="utf-8").splitlines()
        self.assertEqual(form[0].split("\t"), blindmod.GRADE_FORM_COLS_V2)
        self.assertEqual(len(form), 1 + 4)                                    # 2 問 × 2 条件
        checks = (d / "checks.tsv").read_text(encoding="utf-8")
        self.assertIn("あるはず無し", checks)
        self.assertNotIn("b0f", (d / "blind.md").read_text(encoding="utf-8").replace("r1 ", "").split("```text")[0])
        key = json.loads((d / "key.json").read_text(encoding="utf-8"))
        self.assertEqual(key["採点基準"]["ファイル"], "eval/rubric-v2.md")


class PhoneSheetTest(NoOutsideTestCase):
    """iPhone の用紙：対応表を写さない・採点は数だけ読む・基準 v2 を写す。"""

    def test_round_trip(self):
        from ruka_core import blind as b
        d = self.tmp / "blind-x"
        d.mkdir()
        (d / "blind.md").write_text("# 伏せた採点の表（x）\n\n- 説明\n\n## D2\n\n```\n夜 3 時\n```\n\n"
                                    "### 答え A\n\n```text\n作り物の答え http://example.invalid/x\n```\n\n"
                                    "### 答え B\n\n```text\n作り物の答え B\n```\n", encoding="utf-8")
        (d / "key.json").write_text('{"対応": {"D2": {"A": {"実行環境": "秘密の条件"}}}}', encoding="utf-8")
        md = b.phone_sheet(d, "| 軸 | 0 |", mask=lambda s: s.replace("http://example.invalid/x", "〔伏せた〕"))
        self.assertNotIn("秘密の条件", md)
        self.assertIn("〔伏せた〕", md)
        self.assertIn("- [D2-A] 説明の粒度：", md)
        p = self.tmp / "phone.md"
        p.write_text(md.replace("- [D2-A] 口調：", "- [D2-A] 口調：2").replace("- [D2-B] 約束：", "- [D2-B] 約束：z")
                       .replace("- [D2-B] 口調：", "- [D2-B] 口調：×").replace("- [D2-A] 判断：", "- [D2-A] 判断：対象外")
                       .replace("- [D2-A] メモ：", "- [D2-A] メモ：いつもっぽい"), encoding="utf-8")
        got = b.grades_from_phone(p, d)
        self.assertEqual(got, {"答え": 2, "点の入った欄": 1, "対象外": 1, "評価不能（×）": 1, "空の欄": 9, "読めない点": 1,
                               "メモのある答え": 1})
        rows = (d / "grades.tsv").read_text(encoding="utf-8").splitlines()
        self.assertEqual(rows[0].split("\t"), b.GRADE_FORM_COLS_V2)
        self.assertEqual(rows[1].split("\t")[:3], ["D2", "A", "2"])


class ApplicableAndIncompleteTest(NoOutsideTestCase):
    def test_prefill_not_applicable(self):
        from ruka_core import blind as b
        d = self.tmp / "bl"
        d.mkdir()
        (d / "blind.md").write_text("## D1\n\n```\nただいま\n```\n\n### 答え A\n\n```text\nおかえり\n```\n", encoding="utf-8")
        md = b.phone_sheet(d, "表", applicable={"D1": {"口調", "距離感"}})
        self.assertIn("- [D1-A] 口調：\n", md)
        self.assertIn("- [D1-A] 判断：対象外", md)

    def test_incomplete_reasons(self):
        from ruka_core import blind as b
        self.assertEqual(b.incomplete_reason('<invoke name="Bash">'), "道具の呼び出しの記述")
        self.assertEqual(b.incomplete_reason("この行はもともと日本語だから、japanese-guard の誤検知かも"), "hook・システムの文の混入")
        self.assertEqual(b.incomplete_reason("ちょっと探してみるね！"), "探すと言って終わり")
        self.assertEqual(b.incomplete_reason(None), "答えが無い")
        self.assertIsNone(b.incomplete_reason("おかえり！今日はゆっくりしよ"))
