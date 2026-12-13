"""tools/check_eval_user.py：中身を出さない・分類が正しい（自分のユーザーで、一時フォルダだけを使う）。"""
import importlib.util
import os
from pathlib import Path

from tests.helpers import ROOT, NoOutsideTestCase

spec = importlib.util.spec_from_file_location("check_eval_user", ROOT / "tools" / "check_eval_user.py")
C = importlib.util.module_from_spec(spec)
spec.loader.exec_module(C)


class CheckEvalUserTest(NoOutsideTestCase):
    def test_probe_never_returns_contents(self):
        f = self.tmp / "secret.txt"
        f.write_text("ないしょの中身", encoding="utf-8")
        self.assertEqual(C.probe(str(f)), "読めた")
        os.chmod(f, 0)
        self.assertEqual(C.probe(str(f)), "拒否")
        self.assertEqual(C.probe(str(self.tmp / "none")), "無い")
        self.assertTrue(C.probe(str(self.tmp)).startswith("読めた（"))

    def test_others_readable_counts_only_other_users(self):
        (self.tmp / "mine.txt").write_text("x", encoding="utf-8")
        self.assertEqual(C.others_readable(str(self.tmp), os.getuid()), 0)    # 自分のものは数えない

    def test_port_check_uses_no_real_network_in_tests(self):
        with self.assertRaises(AssertionError):                              # テストの止め具が効く
            C.port(1)
