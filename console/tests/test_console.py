"""Ruka Console 第 1 段のテスト（venv の Python で動かす。モック・一時フォルダだけ）。

  .venv-console/bin/python -m unittest discover -s console/tests -t .
"""
import json
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from console import app as console_app
from ruka_core import chat, council

OWNER = "owner@example.com"
H = {"Tailscale-User-Login": OWNER}
STATIC = Path(console_app.__file__).resolve().parent / "static"


class ConsoleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ruka-console-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = {"RUKA_CHAT_STATE": str(self.tmp / "chat"), "RUKA_COUNCIL_STATE": str(self.tmp / "council"),
               "RUKA_CONSOLE_STATE": str(self.tmp / "console"), "RUKA_CONSOLE_OWNER": OWNER}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        chat.new_session("c1")
        chat.new_session("secret-chat")
        council.new_agenda(console_app.REPO, "a1", "問いです" * 40, ["x=mock:役"])
        council.new_agenda(console_app.REPO, "a2", "別の議題", ["x=mock"])
        (self.tmp / "console").mkdir()
        self.allow({"chats": ["c1"], "council": ["a1"]})
        self.client = TestClient(console_app.app)

    def allow(self, data):
        (self.tmp / "console" / "allow.json").write_text(json.dumps(data), encoding="utf-8")

    def get(self, path, headers=H):
        return self.client.get(path, headers=headers)

    # 認証
    def test_auth(self):
        for path in ("/", "/api/status", "/api/chats", "/api/council", "/app.js"):
            self.assertEqual(self.get(path, {}).status_code, 403, path)
            self.assertEqual(self.get(path, {"Tailscale-User-Login": "other@example.com"}).status_code, 403, path)
            self.assertEqual(self.get(path).status_code, 200, path)

    def test_no_owner_configured_denies(self):
        with mock.patch.dict(os.environ, {"RUKA_CONSOLE_OWNER": ""}):
            self.assertEqual(self.get("/api/status", {"Tailscale-User-Login": ""}).status_code, 403)

    def test_healthz_open(self):
        r = self.get("/healthz", {})
        self.assertEqual((r.status_code, r.text), (200, "ok"))

    # 書き込みの口が無い
    def test_only_get_head(self):
        routes = [r for r in console_app.app.routes if hasattr(r, "methods")]
        self.assertTrue(routes)
        for r in routes:
            self.assertLessEqual(set(r.methods), {"GET", "HEAD"}, r.path)
        self.assertEqual(self.client.post("/api/chats", headers=H).status_code, 405)
        self.assertEqual(self.client.delete("/api/chats/c1", headers=H).status_code, 405)

    # 許可リスト
    def test_allowlist(self):
        self.assertEqual([c["id"] for c in self.get("/api/chats").json()], ["c1"])
        self.assertEqual(self.get("/api/chats/c1").status_code, 200)
        self.assertEqual(self.get("/api/chats/secret-chat").status_code, 404)
        self.assertEqual([c["id"] for c in self.get("/api/council").json()], ["a1"])
        self.assertEqual(self.get("/api/council/a1").status_code, 200)
        self.assertEqual(self.get("/api/council/a2").status_code, 404)

    def test_empty_or_missing_allowlist_shows_nothing(self):
        for data in ({"chats": [], "council": []}, {}, {"chats": "c1"}):
            self.allow(data)
            self.assertEqual(self.get("/api/chats").json(), [])
            self.assertEqual(self.get("/api/council").json(), [])
            self.assertEqual(self.get("/api/chats/c1").status_code, 404)
        (self.tmp / "console" / "allow.json").unlink()
        self.assertEqual(self.get("/api/chats").json(), [])
        self.assertEqual(self.get("/api/council/a1").status_code, 404)

    def test_id_shape(self):
        self.allow({"chats": ["c1", "../c1", "a/b"], "council": ["a1"]})
        for bad in ("..", "%2e%2e", "c1%2f..", "a%2fb", "c1.json", "x" * 65, "c 1"):
            self.assertEqual(self.get("/api/chats/" + bad).status_code, 404, bad)
            self.assertEqual(self.get("/api/council/" + bad).status_code, 404, bad)
        self.assertEqual([c["id"] for c in self.get("/api/chats").json()], ["c1"])  # 形の悪い id は一覧にも出ない

    # 中身
    def test_chat_detail(self):
        mp = chat.session_dir("c1") / "messages.jsonl"
        rows = [{"seq": 1, "time": "t1", "speaker": "つーちゃ", "model": "", "text": "<b>やあ</b>"},
                {"seq": 2, "time": "t2", "speaker": "るか", "model": "mock-ruka", "text": "うん"},
                {"seq": 3, "time": "t3", "speaker": "要約", "kind": "summary", "covers_from": 1, "covers_until": 2,
                 "approved_by": "つーちゃ", "approved_at": "t3", "text": "要約本文"}]
        mp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        dd = chat.session_dir("c1") / "summary-drafts"
        dd.mkdir()
        (dd / "20261214-120000-abcd.json").write_text(json.dumps({"decided": ["秘密の下書き本文"]}), encoding="utf-8")
        lst = self.get("/api/chats").json()[0]
        self.assertEqual((lst["messages"], lst["role"], lst["target"]), (2, "work", "mock"))
        d = self.get("/api/chats/c1").json()
        self.assertEqual([m["text"] for m in d["messages_list"]], ["<b>やあ</b>", "うん"])
        self.assertEqual(d["summary"]["text"], "要約本文")
        self.assertEqual(d["drafts"], "下書き 1 件")
        self.assertNotIn("秘密の下書き本文", json.dumps(d, ensure_ascii=False))

    def test_council_detail(self):
        d = council.agenda_dir("a1")
        (d / "answers" / "round-1").mkdir()
        (d / "answers" / "round-1" / "x.txt").write_text("原文です", encoding="utf-8")
        lst = self.get("/api/council").json()[0]
        self.assertEqual(len(lst["question"]), 80)
        self.assertFalse(lst["stop"])
        det = self.get("/api/council/a1").json()
        self.assertEqual(det["answers"]["round-1"]["x"], "原文です")
        self.assertIn("議事録", det["transcript"])
        self.assertIn("決めごとの案", det["decisions"])

    def test_status_only_flags(self):
        s = self.get("/api/status").json()
        self.assertIn("mock", s["targets"])
        for t in s["targets"].values():
            self.assertEqual(set(t), {"enabled", "verified", "isolation_verified"})
            self.assertTrue(all(isinstance(v, bool) for v in t.values()))
        self.assertEqual(set(s), {"targets", "head", "merge_gate"})

    # ヘッダー
    def test_security_headers(self):
        for path, hdr in (("/api/status", H), ("/api/status", {}), ("/healthz", {}), ("/", H), ("/api/chats/nope", H)):
            r = self.get(path, hdr)
            self.assertEqual(r.headers["cache-control"], "no-store", path)
            self.assertEqual(r.headers["content-security-policy"],
                             "default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'")
            self.assertEqual(r.headers["x-content-type-options"], "nosniff")
            self.assertEqual(r.headers["referrer-policy"], "no-referrer")

    # 画面
    def test_frontend_has_no_innerhtml(self):
        for f in STATIC.iterdir():
            text = f.read_text(encoding="utf-8")
            for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
                self.assertNotIn(bad, text, f"{f.name}: {bad}")
        self.assertNotRegex((STATIC / "index.html").read_text(encoding="utf-8"), r"<script(?![^>]*\bsrc=)")
        self.assertIn("承認は Suzune で", (STATIC / "app.js").read_text(encoding="utf-8"))

    # 段 B
    def hub(self, text):
        hub = self.tmp / "hub"
        (hub / "docs/00_overview").mkdir(parents=True, exist_ok=True)
        (hub / "docs/00_overview/現在地と計画.md").write_text(text, encoding="utf-8")
        p = mock.patch.dict(os.environ, {"RUKA_CONSOLE_HUB": str(hub)})
        p.start()
        self.addCleanup(p.stop)

    def test_project_api(self):
        self.hub('---\ntitle: "x"\nlast_updated: 2026-12-14\n---\n# 見出し\n\n| a | b |\n|---|---|\n| 1 | **2** |\n')
        d = self.get("/api/project").json()
        self.assertEqual((d["blocked"], d["last_updated"]), (False, "2026-12-14"))
        self.assertIn("| 1 | **2** |", d["text"])
        self.assertNotIn("title:", d["text"])

    def test_project_blocked_and_off_sections(self):
        key = "sk-ant-api03-" + "A" * 40
        self.hub(f"---\nlast_updated: 2026-12-13\n---\n本文 {key}\n")
        r = self.get("/api/project")
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertTrue(d["blocked"])
        self.assertIsNone(d["text"])
        self.assertEqual(d["last_updated"], "2026-12-13")
        self.assertNotIn(key, r.text)
        self.hub(f"---\nlast_updated: 2026-12-13\n---\n公開\n%%share:off%%\n{key}\n%%share:on%%\n")
        d = self.get("/api/project").json()
        self.assertFalse(d["blocked"])
        self.assertNotIn(key, d["text"])
        self.hub("---\nlast_updated: 2026-12-13\n---\n%%share:off%%\n開きっぱなし\n")
        self.assertTrue(self.get("/api/project").json()["blocked"])

    def test_project_missing_404_and_auth(self):
        with mock.patch.dict(os.environ, {"RUKA_CONSOLE_HUB": str(self.tmp / "nohub")}):
            self.assertEqual(self.get("/api/project").status_code, 404)
        self.assertEqual(self.get("/api/project", {}).status_code, 403)

    def test_council_list_readable(self):
        d = council.agenda_dir("a1")
        (d / "decisions.md").write_text("# 決めごとの案\n\n1. " + "あ" * 200 + "\n承認：つーちゃ 2026-12-14（名前の指定）\n", encoding="utf-8")
        (d / "open.md").write_text("# 割れたまま\n- 一つ目\n- 二つ目\n", encoding="utf-8")
        row = self.get("/api/council").json()[0]
        self.assertEqual((len(row["conclusion"]), row["conclusion_approved"], row["open_count"]), (120, True, 2))
        self.assertEqual(row["yen"], round(row["yen"], 2))

    def test_council_yen_two_digits_and_no_home(self):
        d = council.agenda_dir("a1")
        (d / "transcript.md").write_text("見た：/Users/someone/work/x.txt と /Users/other", encoding="utf-8")
        (d / "ledger.jsonl").write_text(json.dumps({"yen": 0.123456, "status": "ok"}) + "\n", encoding="utf-8")
        with mock.patch.object(council, "status", return_value={"approval": "x", "rounds_done": [1], "calls": 1,
                                                                "yen": 0.123456, "stop": False}):
            self.assertEqual(self.get("/api/council").json()[0]["yen"], 0.12)
        det = self.get("/api/council/a1")
        self.assertNotIn("/Users/", det.text)
        self.assertIn("~/work/x.txt", det.json()["transcript"])

    def test_chat_pack_check_proposals(self):
        mp = chat.session_dir("c1") / "messages.jsonl"
        rows = [{"seq": 1, "time": "t1", "speaker": "つーちゃ", "model": "", "text": "q"},
                {"seq": 2, "time": "t2", "speaker": "るか", "model": "m-old", "text": "a1"},
                {"seq": 3, "time": "t3", "speaker": "るか", "model": "m-new", "text": "a2",
                 "pack": {"sources": [{"name": "A", "last_updated": "2026-12-14"}, {"name": "B", "last_updated": "2026-12-10"}]},
                 "answer_check": {"uncited_numbers": [3, 7]}}]
        mp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        (chat.session_dir("c1") / "proposals.jsonl").write_text(
            json.dumps({"time": "t3", "text": "<i>変更案</i>"}, ensure_ascii=False) + "\nbroken\n", encoding="utf-8")
        d = self.get("/api/chats/c1").json()
        self.assertEqual((d["last_model"], d["pack_oldest"]), ("m-new", "2026-12-10"))
        self.assertEqual([m["uncited"] for m in d["messages_list"]], [0, 0, 2])
        self.assertEqual(d["proposals"], [{"time": "t3", "text": "<i>変更案</i>"}])

    def test_chat_without_pack(self):
        d = self.get("/api/chats/c1").json()
        self.assertEqual((d["last_model"], d["pack_oldest"], d["proposals"]), (None, None, []))

    def test_frontend_tab_order(self):
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r'data-view="(\w+)"', html), ["chats", "project", "council", "status"])


if __name__ == "__main__":
    unittest.main()


class AnswerCheckShapeTest(unittest.TestCase):
    """ruka_core.project.check_answer の形（facts_without_source・unknown_sources）を数える。"""

    def test_shape_from_project(self):
        from console import app as A
        self.assertEqual(A._uncited({"facts_without_source": 2, "unknown_sources": ["S9"], "proposals": 1}), 3)
        self.assertEqual(A._uncited({"facts_without_source": 0, "unknown_sources": []}), 0)
        self.assertEqual(A._uncited({"uncited": 4}), 4)
        self.assertEqual(A._uncited(None), 0)
