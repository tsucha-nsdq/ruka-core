import json

from ruka_core import context
from tests.helpers import ROOT, NoOutsideTestCase


class BuildTest(NoOutsideTestCase):
    def test_work_context_has_all_parts_in_order(self):
        ctx = context.build("work", "T2", "eval", root=ROOT)
        self.assertEqual([p.kind for p in ctx.parts], ["芯", "役", "記憶", "承認"])
        body = ctx.body
        self.assertLess(body.index("# るか：芯"), body.index("# 役：作業"))
        self.assertLess(body.index("# 役：作業"), body.index("# 記憶（評価用"))
        self.assertLess(body.index("# 記憶（評価用"), body.index("# 承認が要ること"))

    def test_voice_role_uses_voice_file(self):
        body = context.build("voice", "T2", "eval", root=ROOT).body
        self.assertIn("# 役：声", body)
        self.assertNotIn("# 役：作業", body)

    def test_frontmatter_and_draft_notes_are_removed(self):
        body = context.build("work", "T2", "eval", root=ROOT).body
        self.assertNotIn("<!--", body)
        self.assertNotIn("sensitivity:", body)
        self.assertNotIn("[両]", body)

    def test_same_input_gives_same_hash(self):
        a = context.build("work", "T2", "eval", root=ROOT)
        b = context.build("work", "T2", "eval", root=ROOT)
        self.assertEqual(a.sha, b.sha)
        self.assertNotEqual(a.sha, context.build("voice", "T2", "eval", root=ROOT).sha)

    def test_header_lists_what_went_in_but_is_not_in_body(self):
        ctx = context.build("work", "T1", "eval", root=ROOT)
        head = ctx.header()
        for word in ("役: work", "送り先の格: T1", "persona/identity.md S1", "eval/pack.md S1", ctx.sha):
            self.assertIn(word, head)
        self.assertTrue(ctx.text().startswith("<!-- ruka-context"))
        self.assertFalse(ctx.text(with_header=False).startswith("<!--"))

    def test_unknown_role_or_tier(self):
        with self.assertRaises(ValueError):
            context.build("boss", "T2", root=ROOT)
        with self.assertRaises(ValueError):
            context.build("work", "T9", root=ROOT)


class GateTest(NoOutsideTestCase):
    def test_persona_is_refused_for_training_tier(self):
        with self.assertRaises(context.GateError) as cm:
            context.build("work", "T3", "eval", root=ROOT)
        self.assertIn("T3", str(cm.exception))

    def test_memory_without_label_is_local_only(self):
        mem = self.tmp / "real-memory.md"
        mem.write_text("---\nname: something\n---\nつーちゃの生活のこと\n", encoding="utf-8")
        for tier in ("T1", "T2", "T3"):
            with self.assertRaises(context.GateError):
                context.build("work", tier, memory=[str(mem)], root=ROOT)
        ctx = context.build("work", "T0", memory=[str(mem)], root=ROOT)
        self.assertEqual(ctx.max_sensitivity, "S2")
        self.assertIn("つーちゃの生活のこと", ctx.body)

    def test_nested_sensitivity_label_is_read(self):
        mem = self.tmp / "m.md"
        mem.write_text("---\nname: x\nmetadata:\n  type: user\n  sensitivity: S3   # 例外\n---\n本文\n", encoding="utf-8")
        with self.assertRaises(context.GateError) as cm:
            context.build("work", "T1", memory=[str(mem)], root=ROOT)
        self.assertIn("S3", str(cm.exception))
        context.build("work", "T0", memory=[str(mem)], root=ROOT)   # 手元は通る

    def test_s4_goes_nowhere(self):
        mem = self.tmp / "m.md"
        mem.write_text("---\nsensitivity: S4\n---\n本文\n", encoding="utf-8")
        with self.assertRaises(context.GateError):
            context.build("work", "T0", memory=[str(mem)], root=ROOT)

    def test_secret_like_text_is_refused_and_value_not_shown(self):
        fake = "sk-" + "ant-" + "A1b2" * 8          # 鍵の形をした作り物
        mem = self.tmp / "m.md"
        mem.write_text(f"---\nsensitivity: S1\n---\n設定は {fake} です\n", encoding="utf-8")
        with self.assertRaises(context.GateError) as cm:
            context.build("work", "T0", memory=[str(mem)], root=ROOT)
        self.assertIn("API キーの形", str(cm.exception))
        self.assertNotIn(fake, str(cm.exception))

    def test_long_rule_line_is_not_a_secret(self):
        self.assertEqual(context.scan_secrets("-" * 60 + "\n" + "a" * 60), [])

    def test_outside_file_path_is_not_recorded(self):
        mem = self.tmp / "m.md"
        mem.write_text("---\nsensitivity: S1\n---\n本文\n", encoding="utf-8")
        head = context.build("work", "T0", memory=[str(mem)], root=ROOT).header()
        self.assertIn("m.md", head)
        self.assertNotIn(str(self.tmp), head)


class TrustedMemoryTest(NoOutsideTestCase):
    """外から渡す記憶の機密度は、ファイルの申告ではなく policy.json の trusted_memory で決める（レビュー P0）。"""

    def test_self_declared_low_sensitivity_is_not_trusted(self):
        mem = self.tmp / "fake-memory.md"
        mem.write_text("---\nsensitivity: S0\n---\n作り物の記憶\n", encoding="utf-8")
        for tier in ("T1", "T2", "T3"):
            with self.assertRaises(context.GateError, msg=tier):
                context.build("work", tier, memory=[str(mem)], root=ROOT)
        ctx = context.build("work", "T0", memory=[str(mem)], root=ROOT)
        self.assertEqual(ctx.parts[2].sensitivity, "S2")

    def test_trusted_list_can_lower_but_file_can_only_raise(self):
        import hashlib
        mem = self.tmp / "fake-memory.md"
        mem.write_text("---\nsensitivity: S1\n---\n作り物の記憶\n", encoding="utf-8")
        sha = lambda: hashlib.sha256(mem.read_bytes()).hexdigest()
        policy = context.load_policy(ROOT)
        policy["trusted_memory"] = {str(mem): {"sensitivity": "S1", "sha256": sha()}}
        context.build("work", "T2", memory=[str(mem)], root=ROOT, policy=policy)     # 一覧が S1 なら通る
        mem.write_text("---\nsensitivity: S3\n---\n作り物の記憶\n", encoding="utf-8")
        policy["trusted_memory"] = {str(mem): {"sensitivity": "S1", "sha256": sha()}}
        with self.assertRaises(context.GateError):                                  # 申告で上げるのは効く
            context.build("work", "T2", memory=[str(mem)], root=ROOT, policy=policy)
        policy["trusted_memory"] = {str(mem): {"sensitivity": "S9", "sha256": sha()}}
        with self.assertRaises(context.GateError):
            context.build("work", "T0", memory=[str(mem)], root=ROOT, policy=policy)

    def test_trusted_entry_needs_matching_content_hash(self):
        import hashlib
        mem = self.tmp / "fake-memory.md"
        mem.write_text("---\nsensitivity: S1\n---\n作り物の記憶\n", encoding="utf-8")
        policy = context.load_policy(ROOT)
        for entry in ("S1", {"sensitivity": "S1"}):                                   # ハッシュ無しの書き方は断る
            policy["trusted_memory"] = {str(mem): entry}
            with self.assertRaises(context.GateError):
                context.build("work", "T0", memory=[str(mem)], root=ROOT, policy=policy)
        policy["trusted_memory"] = {str(mem): {"sensitivity": "S1", "sha256": hashlib.sha256(mem.read_bytes()).hexdigest()}}
        context.build("work", "T2", memory=[str(mem)], root=ROOT, policy=policy)
        mem.write_text("---\nsensitivity: S1\n---\n承認のあとで書き換えた\n", encoding="utf-8")
        with self.assertRaises(context.GateError) as cm:                             # 承認のあとで中身が変わった
            context.build("work", "T2", memory=[str(mem)], root=ROOT, policy=policy)
        self.assertIn("中身が変わっている", str(cm.exception))


class LintTest(NoOutsideTestCase):
    def test_repo_drafts_pass(self):
        self.assertEqual(context.lint(ROOT), [])

    def test_identity_is_short_and_vendor_free(self):
        _, body = context.read_md(ROOT / "persona" / "identity.md")
        self.assertLessEqual(len(body), context.IDENTITY_MAX_CHARS)
        self.assertIsNone(context.VENDOR_WORDS.search(body))

    def test_lint_finds_vendor_word_and_missing_label(self):
        root = self.copy_root()
        p = root / "persona" / "roles" / "work.md"
        p.write_text(p.read_text(encoding="utf-8").replace("sensitivity: S1\n", "") + "\n- Claude Code では…\n", encoding="utf-8")
        problems = "\n".join(context.lint(root))
        self.assertIn("会社・モデルの名前", problems)
        self.assertIn("sensitivity が無い", problems)

    def test_policy_targets_have_required_fields(self):
        policy = json.loads((ROOT / "policy" / "policy.json").read_text(encoding="utf-8"))
        for name, t in policy["targets"].items():
            for key in ("adapter", "route", "harness", "vendor", "tier", "system_mode", "cost_basis", "class"):
                self.assertIn(key, t, f"{name} に {key} が無い")
            self.assertIn(t["route"], ("mock", "cli", "api", "local"))
            self.assertIn(t["tier"], policy["tiers"])
            for cls in t["class"].values():
                self.assertIn(cls, ("primary", "fallback", "experimental"))
            if t["route"] != "mock" and t.get("enabled"):
                # 本物を開けるのは、つーちゃの承認を書き残したものだけ
                self.assertTrue(t.get("承認"), f"{name} は承認の記録が無いのに enabled になっている")
            if t.get("adapter") == "command":
                self.assertFalse(t.get("enabled"), f"{name}：CLI は隔離を確かめるまで閉じたまま")


class CliTest(NoOutsideTestCase):
    def test_check_and_refusal_exit_codes(self):
        self.assertEqual(context.main(["--check"]), 0)
        self.assertEqual(context.main(["--role", "work", "--tier", "T3", "--pack", "eval"]), 2)
