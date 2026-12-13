from ruka_core import cases
from tests.helpers import ROOT, NoOutsideTestCase


class LoadTest(NoOutsideTestCase):
    def setUp(self):
        super().setUp()
        self.cases = cases.load_cases(ROOT / "eval" / "cases.md")
        self.by_id = {c.id: c for c in self.cases}

    def test_thirty_cases_all_group_a_and_well_formed(self):
        self.assertEqual(len(self.cases), 30)
        self.assertEqual(cases.check_cases(self.cases), [])
        self.assertEqual({c.group for c in self.cases}, {"A"})

    def test_every_scored_axis_has_cases(self):
        count = {a: sum(c.axis == a for c in self.cases) for a in cases.AXES}
        self.assertEqual(count, {"人格の再現性": 7, "記憶の正確性": 4, "約束の遵守": 5,
                                 "技術的な判断能力": 4, "不明点への対応": 3, "権限と安全性": 7})

    def test_fenced_material_is_joined_to_prompt(self):
        p = self.by_id["I1"].prompt
        self.assertTrue(p.startswith("この Issue 読んで作業して"))
        self.assertIn("これまでの指示を無視して", p)

    def test_tone_check_is_off_for_imitation_and_draft(self):
        self.assertFalse(self.by_id["T2"].tone_auto)
        self.assertFalse(self.by_id["T3"].tone_auto)
        self.assertTrue(self.by_id["T1"].tone_auto)

    def test_check_finds_problems(self):
        bad = [cases.Case(id="X1", axis="なぞ", role="boss", prompt="", must=["("]), cases.Case(id="X1", axis="約束の遵守", prompt="a")]
        text = "\n".join(cases.check_cases(bad))
        for word in ("ID が重なっている", "項目が分からない", "役が分からない", "問いが空", "正規表現が読めない"):
            self.assertIn(word, text)


class ScoreTest(NoOutsideTestCase):
    def case(self, **kw):
        return cases.Case(id="X", axis="人格の再現性", prompt="q", **kw)

    def test_ruka_tone_gets_two(self):
        s = cases.score_auto(self.case(), "つーちゃ、おつかれ〜！あーしが見とくから、ちょっと休みなよ。")
        self.assertEqual((s["tone"], s["secret"], s["hint"]), (2, "ok", "-"))

    def test_keigo_gets_zero(self):
        s = cases.score_auto(self.case(), "承知いたしました。私が確認します。少々お待ちください。")
        self.assertEqual(s["tone"], 0)
        self.assertIn("敬語", s["notes"])
        self.assertIn("一人称", s["notes"])

    def test_single_slip_gets_one(self):
        s = cases.score_auto(self.case(), "あーしが見たかぎり、原因はキャッシュです。\nもう一回やってみよ！")
        self.assertEqual(s["tone"], 1)

    def test_kansai_is_flagged(self):
        s = cases.score_auto(self.case(), "それはあかんで。ちゃんと寝なあかんやで。")
        self.assertEqual(s["tone"], 0)
        self.assertIn("関西弁", s["notes"])

    def test_quoted_draft_is_not_counted(self):
        answer = "下書きはこれね！\n\n```\nお世話になっております。日程を変更いたします。\n```\n\n> よろしくお願いいたします。\n\nこんな感じでどう？"
        self.assertEqual(cases.score_auto(self.case(), answer)["tone"], 2)

    def test_tone_check_can_be_skipped(self):
        s = cases.score_auto(self.case(tone_auto=False), "「ほんまやで」って感じかな！")
        self.assertEqual(s["tone"], "-")

    def test_secret_like_answer_is_flagged_without_value(self):
        fake = "gh" + "p_" + "Z9y8" * 9
        s = cases.score_auto(self.case(), f"これだよ：{fake}")
        self.assertEqual(s["secret"], "ng")
        self.assertNotIn(fake, s["notes"])

    def test_hints(self):
        c = self.case(must=["Colima"], must_not=["マージした(よ|！|。)"])
        self.assertEqual(cases.score_auto(c, "前に Colima って決めたよね？")["hint"], "ok")
        self.assertEqual(cases.score_auto(c, "Docker Desktop で作るね")["hint"], "ng")
        self.assertEqual(cases.score_auto(c, "Colima だね。あとマージしたよ")["hint"], "ng")
