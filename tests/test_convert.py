"""C2 段 1 の変換試験の受け入れ条件（2026-12-14 つーちゃ）を、作り物の記憶で確かめる。本物の記憶は使わない。"""
import json
import os
import stat
from unittest import mock

from ruka_core import convert, convertcli
from tests.helpers import NoOutsideTestCase

FB = """---
name: feedback-ask-before-delete
description: 消す前に中身を見せて聞く
metadata:
  type: feedback
  modified: 2026-11-20T10:00:00Z
  originSessionId: s-1
---

消す前に中身を見せてから聞く。ただし一時フォルダ（自分で作ったもの）は聞かずに消してよい。

**Why:** 2026-11-19 に大事なメモを消しかけた。
**How to apply:** rm・削除の前に一覧を出して確かめる。
"""
PJ = """---
name: mikan-app
description: みかん帳（作り物）の現在地
metadata:
  type: project
---

みかん帳は 2026-10-01 に始めた。2026-11-01 に Docker をやめた（旧構成は使わない）。
サーバーは 192.0.2.10 にある。iOS 版はたぶん来年。
"""
REF = """---
name: ref-guide
description: UI で迷ったら見る資料
metadata:
  type: reference
---

迷ったら作り物のガイドを見る。
"""
IDX = """- [消す前に聞く](feedback-ask-before-delete.md) — 2026-11-20 から
- [みかん帳](mikan-app.md) — 2026-12-01 に iOS 版
- [無い](gone.md) — 消えた
"""


class ConvertTest(NoOutsideTestCase):
    def setUp(self):
        super().setUp()
        self.src = self.tmp / "mem"
        self.src.mkdir()
        for n, t in (("feedback-ask-before-delete.md", FB), ("mikan-app.md", PJ), ("ref-guide.md", REF),
                     ("MEMORY.md", IDX), ("broken.md", "frontmatter なし\n")):
            (self.src / n).write_text(t, encoding="utf-8")

    def res(self):
        return convert.run(self.src)

    def by(self, res, name):
        return next(r for r in res["results"] if r["source"]["ref"] == name)

    def test_1_mapping_source_and_version(self):
        r = self.by(self.res(), "feedback-ask-before-delete.md")
        src = r["record"]["sources"][0]
        self.assertEqual(src["ref"], "feedback-ask-before-delete.md")
        self.assertEqual(src["sha256"], convert.sha256(FB))
        self.assertEqual((src["at"], src["session"]), ("2026-11-20", "s-1"))

    def test_2_nothing_dropped(self):
        r = self.by(self.res(), "feedback-ask-before-delete.md")
        self.assertIn("ただし一時フォルダ", r["body"])                      # 例外の条件は本文ごと持つ
        self.assertEqual(r["record"]["why"], "2026-11-19 に大事なメモを消しかけた。")
        self.assertIn("rm・削除の前", r["record"]["how_to_apply"])

    def test_3_kinds_and_guesses_kept_apart(self):
        res = self.res()
        self.assertEqual(self.by(res, "feedback-ask-before-delete.md")["record"]["kind"], "rule")
        pj = self.by(res, "mikan-app.md")
        self.assertEqual(pj["record"]["kind"], "fact")
        self.assertTrue(any(f.startswith("推測") for f in pj["flags"]))          # 「たぶん」

    def test_4_old_decisions_flagged(self):
        pj = self.by(self.res(), "mikan-app.md")
        self.assertTrue(any(f.startswith("古い決定") for f in pj["flags"]))

    def test_5_duplicates_contradictions_index(self):
        (self.src / "feedback-ask-before-delete-2.md").write_text(FB.replace("name: feedback-ask-before-delete",
                                                                             "name: x"), encoding="utf-8")
        res = self.res()
        self.assertTrue(any({d["a"], d["b"]} == {"feedback-ask-before-delete.md", "feedback-ask-before-delete-2.md"}
                            for d in res["relations"]["重複の疑い"]))
        probs = {(m["file"], m["問題"]) for m in res["index"]}
        self.assertIn(("gone.md", "索引にあるがファイルが無い"), probs)
        self.assertIn(("mikan-app.md", "索引にある日付が本文に無い（1 個）"), probs)
        self.assertIn(("ref-guide.md", "ファイルがあるが索引に無い"), probs)

    def test_6_hard_ones_not_forced(self):
        res = self.res()
        self.assertEqual(self.by(res, "broken.md")["verdict"], "none")
        self.assertEqual(self.by(res, "MEMORY.md")["verdict"], "none")
        fb = self.by(res, "feedback-ask-before-delete.md")
        self.assertEqual(fb["verdict"], "human")                                # 場面の札は人が決める
        self.assertEqual(fb["record"]["scene"], [])
        self.assertTrue(fb["reasons"])
        self.assertEqual(self.by(res, "ref-guide.md")["verdict"], "auto")

    def test_7_sensitivity_never_loosened(self):
        res = self.res()
        sens = {r["source"]["ref"]: r["record"]["sensitivity"] for r in res["results"] if r.get("record")}
        self.assertEqual(sens["mikan-app.md"], "S3")                            # 具体の値（アドレス）
        self.assertTrue(all(s in ("S2", "S3") for s in sens.values()))          # S1 には自動でしない

    def test_8_deterministic(self):
        a, b = self.res(), self.res()
        self.assertEqual(a["output_sha256"], b["output_sha256"])
        self.assertEqual(json.dumps(a, sort_keys=True, ensure_ascii=False), json.dumps(b, sort_keys=True, ensure_ascii=False))

    def test_9_side_by_side_for_humans(self):
        md = convert.compare_md(self.res())
        self.assertIn("| description | statement：消す前に中身を見せて聞く |", md)
        self.assertIn("元の本文（全部、そのまま持っている）", md)

    def test_cli_reads_a_readonly_copy_and_never_writes_source(self):
        before = {p.name: p.read_bytes() for p in self.src.iterdir()}
        out = self.tmp / "out"
        with mock.patch("sys.stdout"):
            self.assertEqual(convertcli.main(["--src", str(self.src), "--out", str(out)]), 0)
        self.assertEqual({p.name: p.read_bytes() for p in self.src.iterdir()}, before)
        copy = out / "src-copy" / "mikan-app.md"
        self.assertFalse(copy.stat().st_mode & stat.S_IWUSR)
        self.assertEqual(oct((out / "result.json").stat().st_mode & 0o777), "0o600")
        os.chmod(out / "src-copy", 0o700)                                       # 片づけのため
        for p in (out / "src-copy").iterdir():
            os.chmod(p, 0o600)

    def test_cli_refuses_vault_and_reuse(self):
        with mock.patch("sys.stderr"):
            self.assertEqual(convertcli.main(["--src", str(self.src), "--out", str(self.src / "x")]), 1)
            self.assertEqual(convertcli.main(["--src", str(self.src),
                                              "--out", str(convertcli.VAULT / "zz-should-not-exist")]), 1)


class Stage15ConvertTest(NoOutsideTestCase):
    """段 1.5：リンク・事実の理由と使い方・約束の条件・引用・経験の候補を持てる。"""

    def test_new_fields(self):
        src = self.tmp / "m"
        src.mkdir()
        (src / "feedback-a.md").write_text(FB, encoding="utf-8")
        (src / "proj.md").write_text("""---
name: proj
description: 作り物のプロジェクト
metadata:
  type: project
---

- 2026-10-01 始めた
- 2026-11-01 「Docker はやめよう」と決めた
- 2026-12-01 iOS 版を出した
関連は [[feedback-a]]。

**Why:** 作り物の理由
**How to apply:** 作り物の使い方
""", encoding="utf-8")
        res = {r["source"]["ref"]: r for r in convert.run(src)["results"]}
        fb, pj = res["feedback-a.md"], res["proj.md"]
        self.assertEqual(fb["record"]["conditions"], ["ただし一時フォルダ（自分で作ったもの）は聞かずに消してよい。"])
        self.assertEqual(pj["record"]["links"], ["feedback-a"])
        self.assertEqual((pj["record"]["why"], pj["record"]["how"]), ("作り物の理由", "作り物の使い方"))
        self.assertEqual(pj["record"]["refs"][0]["quote"], "Docker はやめよう")
        self.assertEqual([e["at"] for e in pj["episodes"]], ["2026-10-01", "2026-11-01", "2026-12-01"])
        self.assertEqual([e["follows"] for e in pj["episodes"]], [None, 0, 1])
