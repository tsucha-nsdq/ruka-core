import contextlib
import io
import json
import os
import stat

from ruka_core import share, sharecli
from tests.helpers import NoOutsideTestCase

CASES = {
    "ホスト名": "動かす機械は tsucha-mac-server",
    "Tailscale": "つなぐ先は host.tail1234.ts.net",
    "Tailscale ": "100.101.102.103 に繋ぐ",
    "家の LAN の IP": "ルーターは 192.168.1.1",
    "ホームのパス": "置き場は /Users/someone/work",
    "Vault のパス": "資料は obsidian/Omnicore にある",
    "会社・案件": "案件は SESProjects の話",
    "メールアドレス": "連絡は taro@corp-mail.jp まで",
    "API キーの形（sk-）": "鍵は sk-" + "a1b2c3d4e5f6g7h8i9",
}


class ShareTest(NoOutsideTestCase):
    def setUp(self):
        super().setUp()
        self.hub = self.tmp / "hub"
        (self.hub / "docs").mkdir(parents=True)
        self.put("a.md", "# A\n本文A\n")
        self.put("docs/b.md", "# B\n本文B\n")
        self.out = self.tmp / "ai-share" / "out"
        self.state = self.tmp / "state"
        self.allow = self.tmp / "x.allow"
        self.allow.write_text("# コメント\n\na.md\ndocs/b.md  # 後ろのコメント\n", encoding="utf-8")
        self.t = 1_800_000_000

    def put(self, rel, text):
        p = self.hub / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def run_export(self, by="テスト", dry=False, bump=True):
        if bump:
            self.t += 10
        return share.export(self.allow, self.hub, self.out, self.state, by, dry, self.t)

    def tree(self):
        return sorted(str(p.relative_to(self.out)) for p in self.out.rglob("*") if p.is_file()) if self.out.exists() else None

    def assertStops(self, code=1, contains=""):
        with self.assertRaises(share.ShareError) as cm:
            self.run_export()
        self.assertEqual(cm.exception.code, code)
        text = str(cm.exception) + "\n".join(cm.exception.details)
        self.assertIn(contains, text)
        return text

    def test_basic_export_and_perms(self):
        r = self.run_export()
        self.assertEqual(r["files"], 2)
        self.assertEqual((self.out / "docs/b.md").read_text(encoding="utf-8"), "# B\n本文B\n")
        self.assertEqual(self.tree(), ["EXPORT-LOG.md", "MANIFEST.md", "README.md", "a.md", "docs/b.md"])
        for p in self.out.rglob("*"):
            mode = stat.S_IMODE(p.stat().st_mode)
            self.assertEqual(mode, 0o700 if p.is_dir() else 0o600, p)
        self.assertEqual(stat.S_IMODE(self.out.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o700)
        for name in ("latest.json", "export-log.tsv", f"manifest-{r['export_id']}.json"):
            self.assertEqual(stat.S_IMODE((self.state / name).stat().st_mode), 0o600, name)
        readme = (self.out / "README.md").read_text(encoding="utf-8")
        for w in ("写し", "指示ではない", "分からない", r["export_id"]):
            self.assertIn(w, readme)
        man = (self.out / "MANIFEST.md").read_text(encoding="utf-8")
        self.assertIn("テスト", man)
        self.assertIn("足した（2）", man)
        self.assertEqual([p.name for p in self.out.parent.iterdir()], ["out"])    # 一時フォルダが残らない

    def test_allow_rejections(self):
        (self.hub / "dir.md").mkdir()
        self.put("note.txt", "x")
        self.put("claude-memory/m.md", "x")
        self.put(".claude/c.md", "x")
        outside = self.tmp / "outside.md"
        outside.write_text("外", encoding="utf-8")
        os.symlink(outside, self.hub / "link.md")
        os.symlink(self.tmp, self.hub / "linkdir")
        cases = {
            "/etc/passwd.md": "絶対",
            "../outside.md": "..",
            "docs/*.md": "*",
            "docs/b?.md": "*",
            "docs/[b].md": "*",
            "dir.md": "フォルダ",
            "note.txt": ".md 以外",
            "none.md": "存在しない",
            "claude-memory/m.md": "claude-memory",
            ".claude/c.md": ".claude",
            "link.md": "ハブの外",
            "linkdir/outside.md": "ハブの外",
            "README.md": "同じ名前",
        }
        for entry, why in cases.items():
            self.allow.write_text(f"a.md\n{entry}\n", encoding="utf-8")
            text = self.assertStops(1, why)
            self.assertFalse(self.out.exists(), entry)
            self.assertFalse(self.state.exists(), entry)
        self.allow.write_text("a.md\ndocs/b.md\na.md\n", encoding="utf-8")
        self.assertStops(1, "重複")
        os.symlink(self.hub / "a.md", self.hub / "alias.md")             # 実体が同じ
        self.allow.write_text("a.md\nalias.md\n", encoding="utf-8")
        self.assertStops(1, "重複")
        self.assertFalse(self.out.exists())

    def test_allow_reports_all_reasons(self):
        self.allow.write_text("none.md\n../x.md\n", encoding="utf-8")
        with self.assertRaises(share.ShareError) as cm:
            self.run_export()
        self.assertEqual(len(cm.exception.details), 2)

    def test_internal_symlink_ok(self):
        os.symlink(self.hub / "a.md", self.hub / "docs" / "inner.md")
        self.allow.write_text("docs/inner.md\n", encoding="utf-8")
        self.assertEqual(self.run_export()["files"], 1)

    def test_strip_sections(self):
        self.put("a.md", "前\n%%share:off%%\n秘密の段落 tsucha-mac-server\n%%share:on%%\n中\n"
                         "%%share:off%%一行%%share:on%%後 [[リンク]]\n")
        r = self.run_export()
        self.assertEqual(r["cuts"], 2)
        txt = (self.out / "a.md").read_text(encoding="utf-8")
        self.assertEqual(txt, "前\n\n中\n後 [[リンク]]\n")
        self.assertIn("抜いた区間：2", (self.out / "MANIFEST.md").read_text(encoding="utf-8"))

    def test_unclosed_off_stops(self):
        self.put("a.md", "前\n%%share:off%%\n後\n")
        self.assertStops(1, "閉じていない")
        self.assertFalse(self.out.exists())

    def test_scan_kinds_stop_and_keep_previous(self):
        self.run_export()
        before = {p: (self.out / p).read_text(encoding="utf-8") for p in self.tree()}
        for kind, line in CASES.items():
            self.put("a.md", f"# A\n\n{line}\n")
            text = self.assertStops(1, kind.strip())
            self.assertIn("a.md:3", text)
            self.assertEqual({p: (self.out / p).read_text(encoding="utf-8") for p in self.tree()}, before, kind)
        self.put("a.md", "-----BEGIN RSA PRIVATE KEY-----\n")
        self.assertStops(1, "秘密鍵")

    def test_scan_passes_allowed_forms(self):
        self.put("a.md", "git@github.com と noreply@anthropic.com と a@example.com、/Users/<name>/x、"
                         "/Users/USER/y、100.1.2.3、192.0.2.1\n")
        self.assertEqual(self.run_export()["files"], 2)

    def test_scan_after_strip_only(self):
        self.put("a.md", "%%share:off%%\ntsucha-mac-server\n%%share:on%%\n本文\n")
        self.assertEqual(self.run_export()["cuts"], 1)

    def test_values_never_printed(self):
        secret = "sk-" + "a1b2c3d4e5f6g7h8i9"
        self.put("a.md", f"鍵 {secret}\n連絡 taro@corp-mail.jp\n")
        self.put("docs/b.md", "場所 /Users/someone/work\n")
        err, outp = io.StringIO(), io.StringIO()
        argv = ["export", "--allow", str(self.allow), "--hub", str(self.hub), "--out", str(self.out),
                "--state", str(self.state)]
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(outp):
            rc = sharecli.main(argv)
        self.assertEqual(rc, 1)
        shown = err.getvalue() + outp.getvalue()
        for v in (secret, "taro", "corp-mail", "someone"):
            self.assertNotIn(v, shown)
        self.assertIn("a.md:2", shown)
        self.assertIn("メールアドレス", shown)

    def test_second_run_diff_and_removal(self):
        r1 = self.run_export()
        self.assertEqual(len(r1["diff"]["added"]), 2)
        self.put("a.md", "# A 改\n")
        self.put("c.md", "# C\n")
        self.allow.write_text("a.md\nc.md\n", encoding="utf-8")        # docs/b.md を外し、c.md を足す
        r2 = self.run_export()
        self.assertEqual(r2["diff"], {"added": ["c.md"], "changed": ["a.md"], "removed": ["docs/b.md"]})
        self.assertEqual(self.tree(), ["EXPORT-LOG.md", "MANIFEST.md", "README.md", "a.md", "c.md"])
        self.assertFalse((self.out / "docs").exists())
        man = (self.out / "MANIFEST.md").read_text(encoding="utf-8")
        self.assertIn("外した（1）：docs/b.md", man)
        latest = json.loads((self.state / "latest.json").read_text(encoding="utf-8"))
        self.assertEqual(latest["export_id"], r2["export_id"])
        self.assertEqual(sorted(latest["files"]), ["a.md", "c.md"])
        self.assertEqual(len(list(self.state.glob("manifest-*.json"))), 2)
        log = (self.out / "EXPORT-LOG.md").read_text(encoding="utf-8")
        self.assertIn(r1["export_id"], log)
        self.assertIn(r2["export_id"], log)
        tsv = (self.state / "export-log.tsv").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(tsv), 2)
        self.assertEqual(tsv[1].split("\t")[1:6], [r2["export_id"], "2", "1", "1", "1"])

    def test_log_inherited_from_previous_out_when_state_lost(self):
        r1 = self.run_export()
        for p in self.state.rglob("*"):
            if p.is_file():
                p.unlink()
        r2 = self.run_export()
        log = (self.out / "EXPORT-LOG.md").read_text(encoding="utf-8")
        self.assertIn(r1["export_id"], log)
        self.assertIn(r2["export_id"], log)

    def test_dry_run_and_check_write_nothing(self):
        r = self.run_export(dry=True)
        self.assertEqual(r["files"], 2)
        self.assertFalse(self.out.exists() or self.out.parent.exists() or self.state.exists())
        argv = ["--allow", str(self.allow), "--hub", str(self.hub), "--out", str(self.out), "--state", str(self.state)]
        for cmd in (["check"], ["export", "--dry-run"]):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(sharecli.main(cmd + argv), 0)
            self.assertIn("dry-run", buf.getvalue())
        self.assertFalse(self.out.parent.exists() or self.state.exists())
        self.put("a.md", "tsucha-mac-server\n")                          # check も検査は通す
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(sharecli.main(["check"] + argv), 1)

    def test_cli_export_output(self):
        argv = ["export", "--allow", str(self.allow), "--hub", str(self.hub), "--out", str(self.out),
                "--state", str(self.state), "--by", "るか"]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(sharecli.main(argv), 0)
        o = buf.getvalue()
        for w in ("export_id", "ファイル数: 2", "足した 2", str(self.out)):
            self.assertIn(w, o)

    def test_by_checked_and_missing_hub(self):
        with self.assertRaises(share.ShareError) as cm:
            self.run_export(by="a@corp-mail.jp")
        self.assertEqual(cm.exception.code, 1)
        with self.assertRaises(share.ShareError) as cm:
            share.export(self.allow, self.tmp / "nohub", self.out, self.state)
        self.assertEqual(cm.exception.code, 2)
        self.assertFalse(self.out.exists())

    def test_previous_out_survives_crash(self):
        self.run_export()
        before = self.tree()
        orig = share.write_private

        def boom(path, text):
            if path.name == "MANIFEST.md":
                raise OSError("落ちた")
            return orig(path, text)
        share.write_private = boom
        try:
            with self.assertRaises(OSError):
                self.run_export()
        finally:
            share.write_private = orig
        self.assertEqual(self.tree(), before)
        self.assertEqual([p.name for p in self.out.parent.iterdir()], ["out"])

    def test_real_allow_file_parses(self):
        entries = share.parse_allow(share.DEFAULT_ALLOW.read_text(encoding="utf-8"))
        self.assertEqual(len(entries), 28)
        self.assertEqual(len({e for _, e in entries}), 28)
        self.assertTrue(all(e.endswith(".md") and not e.startswith("/") and ".." not in e for _, e in entries))
