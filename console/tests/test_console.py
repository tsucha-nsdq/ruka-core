"""Ruka Console 第 1 段のテスト（venv の Python で動かす。モック・一時フォルダだけ）。

  .venv-console/bin/python -m unittest discover -s console/tests -t .
"""
import json
import os
import re
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from console import app as console_app
from ruka_core import adapters, chat, council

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

    # 書き込みの口は say の 1 つだけ
    def test_only_one_write_route(self):
        routes = [r for r in console_app.app.routes if hasattr(r, "methods")]
        self.assertTrue(routes)
        writes = []
        for r in routes:
            if not set(r.methods) <= {"GET", "HEAD"}:
                writes.append((r.path, tuple(sorted(r.methods))))
        self.assertEqual(writes, [("/api/chats/{sid}/say", ("POST",))])
        self.assertEqual(self.client.post("/api/chats", headers=H).status_code, 405)
        self.assertEqual(self.client.delete("/api/chats/c1", headers=H).status_code, 405)
        self.assertEqual(self.client.put("/api/chats/c1/say", headers=H).status_code, 405)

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
        js = (STATIC / "app.js").read_text(encoding="utf-8")
        self.assertIn("crypto.randomUUID()", js)
        self.assertIn("X-Ruka-Console", js)
        self.assertEqual(js.count('method: "POST"'), 1)
        self.assertIn("busy", js)                                  # 二度押しは無効
        self.assertNotIn("出典の無い数", js)                         # 赤字の警告にしない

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
        self.assertEqual((d["blocked"], d["last_updated"], d["verified"]), (False, "2026-12-14", None))
        self.assertIn("| 1 | **2** |", d["text"])
        self.assertNotIn("title:", d["text"])
        self.hub('---\nlast_updated: 2026-12-14\nverified: 2026-12-10\n---\n本文\n')
        d = self.get("/api/project").json()
        self.assertEqual((d["last_updated"], d["verified"]), ("2026-12-14", "2026-12-10"))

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
                 "pack": {"sources": [{"name": "A", "updated": "2026-12-14", "verified": "2026-12-12"},
                                      {"name": "B", "updated": "2026-12-10", "verified": "2026-12-09"},
                                      {"name": "C", "updated": "2026-12-13", "verified": None}]},
                 "answer_check": {"citations": 3, "unknown_sources": ["S9"], "proposals": 0}}]
        mp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        (chat.session_dir("c1") / "proposals.jsonl").write_text(
            json.dumps({"time": "t3", "text": "<i>変更案</i>"}, ensure_ascii=False) + "\nbroken\n", encoding="utf-8")
        d = self.get("/api/chats/c1").json()
        self.assertEqual((d["last_model"], d["verified_oldest"], d["updated_newest"], d["verified_missing"]),
                         ("m-new", "2026-12-09", "2026-12-14", 1))
        self.assertEqual([m["citations"] for m in d["messages_list"]], [0, 0, 3])
        self.assertEqual(d["messages_list"][2]["unknown_sources"], ["S9"])
        self.assertNotIn("uncited", d["messages_list"][2])
        self.assertEqual(d["proposals"], [{"time": "t3", "text": "<i>変更案</i>"}])

    def test_chat_without_pack(self):
        d = self.get("/api/chats/c1").json()
        self.assertEqual((d["last_model"], d["verified_oldest"], d["proposals"]), (None, None, []))

    def test_frontend_tab_order(self):
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r'data-view="(\w+)"', html), ["chats", "project", "council", "status"])


class AnswerCheckShapeTest(unittest.TestCase):
    """ruka_core.project.check_answer の形（citations・unknown_sources）を読む。"""

    def test_shape_from_project(self):
        from console import app as A
        self.assertEqual(A._cite_info({"citations": 2, "unknown_sources": ["S9"], "proposals": 1}),
                         {"citations": 2, "unknown_sources": ["S9"]})
        self.assertEqual(A._cite_info({"facts_without_source": 3}), {"citations": 0, "unknown_sources": []})   # 古い形は数えない
        self.assertEqual(A._cite_info(None), {"citations": 0, "unknown_sources": []})
        self.assertEqual(A._cite_info({"citations": True, "unknown_sources": "S1"}), {"citations": 0, "unknown_sources": []})


BASE = "http://127.0.0.1:8765"
SAY_H = {**H, "Origin": BASE, "X-Ruka-Console": "1"}
REAL_ASK = adapters.MockAdapter.ask


class SayTest(unittest.TestCase):
    """段 C：POST /api/chats/{sid}/say（モック・一時フォルダだけ。本物のモデルは呼ばない）。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ruka-console-say-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = {"RUKA_CHAT_STATE": str(self.tmp / "chat"), "RUKA_COUNCIL_STATE": str(self.tmp / "council"),
               "RUKA_CONSOLE_STATE": str(self.tmp / "console"), "RUKA_CONSOLE_OWNER": OWNER}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(lambda: os.environ.pop("RUKA_CONSOLE_ORIGIN", None))
        hub = self.tmp / "hub"
        (hub / "docs/00_overview").mkdir(parents=True)
        (hub / "docs/00_overview/現在地と計画.md").write_text(
            "---\nlast_updated: 2026-12-14\nverified: 2026-12-14\n---\n# 現在地\n済み：A。\n", encoding="utf-8")
        chat.new_session("pj", project="ruka-core", hub=hub)
        chat.new_session("plain")
        chat.new_session("hidden", project="ruka-core", hub=hub)
        (self.tmp / "console").mkdir()
        (self.tmp / "console" / "allow.json").write_text(json.dumps({"chats": ["pj", "plain"]}), encoding="utf-8")
        self.client = TestClient(console_app.app, base_url=BASE)
        self.calls = []
        self.reply = "資料では済みが A。［出典 S1］\n\n変更案：計画を直す。"

        def ask(self_, system, user):
            self.calls.append((system, user))
            return adapters.Reply(self.reply, "mock-ruka", usage_note="モック")
        pt = mock.patch.object(adapters.MockAdapter, "ask", ask)
        pt.start()
        self.addCleanup(pt.stop)

    def post(self, sid="pj", body=None, headers=SAY_H):
        return self.client.post(f"/api/chats/{sid}/say", json=body if body is not None else
                                {"text": "今どこ？", "key": "key-0001-aaaa"}, headers=headers)

    # 認証
    def test_auth_headers_origin(self):
        self.assertEqual(self.post(headers={}).status_code, 403)
        self.assertEqual(self.post(headers={"Tailscale-User-Login": "other@example.com", "Origin": BASE,
                                            "X-Ruka-Console": "1"}).status_code, 403)
        self.assertEqual(self.post(headers={**H, "Origin": BASE}).status_code, 403)         # X-Ruka-Console 無し
        self.assertEqual(self.post(headers={**H, "Origin": BASE, "X-Ruka-Console": "0"}).status_code, 403)
        self.assertEqual(self.post(headers={**H, "X-Ruka-Console": "1"}).status_code, 403)                  # Origin 無し
        self.assertEqual(self.post(headers={**SAY_H, "Origin": "http://evil.example"}).status_code, 403)
        self.assertEqual(self.post(headers={"X-Ruka-Console": "1", "Origin": BASE}).status_code, 403)       # 利用者の名前のヘッダー無し
        self.assertEqual(self.calls, [])
        self.assertEqual(chat.read_messages("pj"), [])
        self.assertEqual(self.post().status_code, 200)

    def test_host_and_origin_scheme_port(self):
        """env が無いとき：Host は 127.0.0.1:ポート／localhost:ポート だけ。Origin はスキーム・ホスト・ポートまで一致。"""
        n = iter(range(100))
        ok = lambda base, origin: self.client.post(      # noqa: E731
            base + "/api/chats/pj/say", json={"text": "x", "key": f"key-host-{next(n):04d}"},
            headers={**SAY_H, "Origin": origin}).status_code
        self.assertEqual(ok("http://localhost:8765", "http://localhost:8765"), 200)
        self.assertEqual(ok("http://localhost:8765", "http://127.0.0.1:8765"), 200)
        self.assertEqual(ok("http://127.0.0.1:8765", "https://127.0.0.1:8765"), 403)     # スキーム
        self.assertEqual(ok("http://127.0.0.1:8765", "http://127.0.0.1:9999"), 403)      # ポート
        self.assertEqual(ok("http://127.0.0.1:8765", "http://127.0.0.1"), 403)           # ポート無し
        self.assertEqual(ok("http://evil.example:8765", "http://evil.example:8765"), 403)  # rebinding：Host が手元の名前でない
        self.assertEqual(ok("http://127.0.0.1.evil.example:8765", "http://127.0.0.1.evil.example:8765"), 403)
        self.assertEqual(len(self.calls), 2)

    def test_origin_env(self):
        os.environ["RUKA_CONSOLE_ORIGIN"] = "https://console.example.ts.net"
        self.assertEqual(self.post().status_code, 403)                                                       # Host と同じでも env が優先
        self.assertEqual(self.post(headers={**SAY_H, "Origin": "https://console.example.ts.net"}).status_code, 200)
        self.assertEqual(self.post(headers={**SAY_H, "Origin": "http://console.example.ts.net"}).status_code, 403)   # スキーム
        self.assertEqual(self.post(headers={**SAY_H, "Origin": "https://console.example.ts.net:8443"}).status_code, 403)

    # 書ける会話
    def test_not_allowed_or_no_project(self):
        self.assertEqual(self.post("hidden").status_code, 404)           # 許可リストに無い
        self.assertEqual(self.post("nope").status_code, 404)
        self.assertEqual(self.post("plain").status_code, 403)            # project が無い
        self.assertEqual(self.calls, [])
        self.assertEqual(chat.read_messages("hidden"), [])
        self.assertEqual(chat.read_messages("plain"), [])

    def test_bad_body(self):
        for body in ({"text": "", "key": "key-0001-aaaa"}, {"text": "x"}, {"text": "x", "key": "短い"},
                     {"text": "x", "key": "key-0001-aaaa", "target": "../x"}, {"text": "x", "key": "key-0001-aaaa", "target": "mock"}, {"text": "x", "key": "key-0001-aaaa", "target": None}, {"text": "あ" * 8001, "key": "key-0001-aaaa"}, []):
            self.assertEqual(self.post(body=body).status_code, 400, body)
        self.assertEqual(self.calls, [])

    # 返事
    def test_reply_pack_check_proposals(self):
        r = self.post()
        self.assertEqual(r.status_code, 200)
        j = r.json()
        self.assertEqual(j["status"], "完了")
        rep = j["reply"]
        self.assertEqual((rep["model"], rep["seq"]), ("mock-ruka", 2))
        self.assertIn("済みが A", rep["text"])
        self.assertEqual(rep["sources"][0]["id"], "S1")
        self.assertEqual(rep["sources"][0]["verified"], "2026-12-14")
        self.assertEqual(rep["answer_check"], {"citations": 1, "unknown_sources": [], "proposals": 1})
        self.assertEqual(j["proposals"], [{"kind": "変更案", "text": "変更案：計画を直す。", "status": "案（未決定）"}])
        self.assertIn("［出典 S1：現在地と計画", self.calls[0][0])            # パックが system に入った
        d = self.client.get("/api/chats/pj", headers=H).json()
        self.assertEqual([m["citations"] for m in d["messages_list"]], [0, 1])
        self.assertEqual(d["proposals"][0]["text"], "変更案：計画を直す。")
        self.assertEqual(d["verified_oldest"], "2026-12-14")

    def test_proposal_not_written_to_hub(self):
        self.post()
        hub = self.tmp / "hub"
        self.assertEqual([p.name for p in (hub / "docs").rglob("*") if p.is_file()], ["現在地と計画.md"])
        self.assertNotIn("計画を直す", (hub / "docs/00_overview/現在地と計画.md").read_text(encoding="utf-8"))

    # 一意のキー
    def test_same_key_calls_model_once(self):
        a = self.post()
        b = self.post()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(a.json(), b.json())
        self.assertEqual(len(chat.read_messages("pj")), 2)
        f = chat.session_dir("pj") / "say-keys.jsonl"
        self.assertEqual(oct(f.stat().st_mode & 0o777), "0o600")
        rows = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([r["status"] for r in rows], ["受付", "完了"])
        self.assertEqual(rows[0]["key"], "key-0001-aaaa")
        self.assertEqual(len(rows[0]["sha256"]), 64)
        self.assertNotIn("今どこ", f.read_text(encoding="utf-8"))               # 本文は鍵の台帳に残さない

    def test_same_key_different_text_409(self):
        self.post()
        r = self.post(body={"text": "違う本文", "key": "key-0001-aaaa"})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.post(body={"text": "違う本文", "key": "key-0002-bbbb"}).status_code, 200)   # 新しいキーなら送れる
        self.assertEqual(len(self.calls), 2)

    def test_pending_returns_202(self):
        f = chat.session_dir("pj") / "say-keys.jsonl"
        digest = __import__("hashlib").sha256("今どこ？".encode("utf-8")).hexdigest()
        f.write_text(json.dumps({"key": "key-0001-aaaa", "sha256": digest, "status": "受付", "seq": None,
                                 "target": "mock", "time": time.time()}) + "\n", encoding="utf-8")
        r = self.post()
        self.assertEqual((r.status_code, r.json()["status"]), (202, "受付"))
        self.assertEqual(self.calls, [])
        self.assertEqual(console_app.PENDING_SECONDS, 900)
        f.write_text(json.dumps({"key": "key-0001-aaaa", "sha256": digest, "status": "受付", "seq": None,
                                 "target": "mock", "time": time.time() - 700}) + "\n", encoding="utf-8")
        self.assertEqual(self.post().status_code, 202)                            # 600 秒を超えても 900 秒まではまだ処理中

    def test_old_pending_becomes_unknown_and_never_retried(self):
        f = chat.session_dir("pj") / "say-keys.jsonl"
        digest = __import__("hashlib").sha256("今どこ？".encode("utf-8")).hexdigest()
        f.write_text(json.dumps({"key": "key-0001-aaaa", "sha256": digest, "status": "受付", "seq": None,
                                 "target": "mock", "time": time.time() - 901}) + "\n", encoding="utf-8")
        for _ in range(2):
            r = self.post()
            self.assertEqual((r.status_code, r.json()["status"]), (502, "不明"))
        self.assertEqual(self.calls, [])                                        # 自動で再試行しない
        self.assertEqual(chat.read_messages("pj"), [])
        rows = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([r["status"] for r in rows], ["受付", "不明"])
        self.assertEqual(self.post(body={"text": "今どこ？", "key": "key-0002-bbbb"}).status_code, 200)   # 人が新しいキーで

    def test_model_error_is_unknown_not_retried(self):
        def boom(self_, system, user):
            self.calls.append(1)
            raise RuntimeError("内部の詳細 SECRET-PACK-TEXT")
        with mock.patch.object(adapters.MockAdapter, "ask", boom):
            r = self.post()
            self.assertEqual((r.status_code, r.json()["status"]), (502, "不明"))
            self.assertNotIn("SECRET-PACK-TEXT", r.text)
            self.assertNotIn("新しいキーで送り直す", r.text)
            self.assertIn("会話の記録を確かめてから、必要なら送り直す", r.json()["message"])
            r2 = self.post()
        self.assertEqual((r2.status_code, r2.json()["status"]), (502, "不明"))        # 照会も 502
        self.assertEqual(len(self.calls), 1)

    def test_error_after_model_call_is_unknown(self):
        """モデルを呼んだあとの失敗（返事の書き込みなど）は「失敗」ではなく「不明」（502）。"""
        with mock.patch.object(chat.project, "check_answer", side_effect=OSError("disk")):
            r = self.post()
        self.assertEqual((r.status_code, r.json()["status"]), (502, "不明"))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.post().status_code, 502)
        self.assertEqual(len(self.calls), 1)
        rows = [json.loads(x) for x in (chat.session_dir("pj") / "say-keys.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([x["status"] for x in rows], ["受付", "不明"])

    def test_broken_ledger_stops_without_calling(self):
        f = chat.session_dir("pj") / "say-keys.jsonl"
        f.write_text("これは JSON ではない\n", encoding="utf-8")
        r = self.post()
        self.assertEqual((r.status_code, r.json()["status"]), (503, "失敗"))
        self.assertEqual(r.json()["message"], "台帳が壊れている。人が確かめる")
        self.assertEqual(self.calls, [])
        self.assertEqual(f.read_text(encoding="utf-8"), "これは JSON ではない\n")           # 追記もしない

    def test_same_key_different_target_409(self):
        self.post()
        chat.switch("pj", "claude-cli")
        self.assertEqual(self.post().status_code, 409)
        self.assertEqual(len(self.calls), 1)

    def test_fixed_reasons_only(self):
        r = self.post(body={"text": "x" * 7999 + "あ", "key": "key-0006-ffff"})
        self.assertEqual(r.status_code, 200)
        r = self.post(body={"text": "鍵は sk-ant-api03-" + "A" * 40, "key": "key-0007-gggg"})
        self.assertEqual(r.json()["message"], "秘密らしい並びがある")
        # 上限超え（資料）：現在地と計画だけで max_chars を超える
        with mock.patch.object(chat.project, "DEFAULT_MAX_CHARS", 5):
            def small(hub, **kw):
                return real_build(hub, max_chars=5)
            real_build = chat.project.build_pack
            with mock.patch.object(chat.project, "build_pack", small):
                r = self.post(body={"text": "y", "key": "key-0008-hhhh"})
        self.assertEqual((r.status_code, r.json()["message"]), (422, "資料が上限を超える"))
        # 想定外の ChatError の文は返さない
        with mock.patch.object(chat, "say", side_effect=chat.ChatError("/Users/someone/x の詳細")):
            r = self.post(body={"text": "z", "key": "key-0009-iiii"})
        self.assertEqual(r.json()["message"], "その他の理由で送る前に止めた")
        self.assertNotIn("someone", r.text)
        led = (chat.session_dir("pj") / "say-keys.jsonl").read_text(encoding="utf-8")
        self.assertIn("~/x の詳細", led)                                               # 記録には残る（家の道は ~）
        self.assertNotIn("someone", led)

    def test_gate_stop_is_failure_without_secrets(self):
        r = self.post(body={"text": "鍵は sk-ant-api03-" + "A" * 40, "key": "key-0001-aaaa"})
        self.assertEqual((r.status_code, r.json()["status"]), (422, "失敗"))
        self.assertNotIn("A" * 40, r.text)
        self.assertEqual(self.calls, [])
        self.assertEqual(chat.read_messages("pj"), [])
        self.assertNotIn("A" * 40, (chat.session_dir("pj") / "say-keys.jsonl").read_text(encoding="utf-8"))
        again = self.post(body={"text": "鍵は sk-ant-api03-" + "A" * 40, "key": "key-0001-aaaa"})
        self.assertEqual(again.status_code, 422)

    def test_real_target_is_closed(self):
        """policy の本物の送り先は今も閉じている（enabled・project_ok が無い）。Console からは送れない。"""
        r = self.post(body={"text": "x", "key": "key-0003-cccc", "target": "claude-cli"})
        self.assertEqual(r.status_code, 400)                                     # body の target は受け付けない
        chat.switch("pj", "claude-cli")                                          # 送り先は会話の session.json だけ
        r = self.post(body={"text": "x", "key": "key-0003-cccc"})
        self.assertEqual((r.status_code, r.json()["status"]), (422, "失敗"))
        self.assertEqual(r.json()["message"], "送り先の承認が無い")
        self.assertEqual(self.calls, [])
        pol = json.loads((console_app.REPO / "policy/policy.json").read_text(encoding="utf-8"))
        self.assertIs(pol["targets"]["claude-cli"]["project_ok"], False)
        self.assertIs(pol["targets"]["claude-cli"]["enabled"], False)

    def test_send_true_for_non_mock(self):
        seen = {}
        orig = chat.say

        def spy(sid, text, target=None, send=False, **kw):
            seen["send"] = send
            raise chat.ChatError("止めた")
        with mock.patch.object(chat, "say", spy):
            self.post(body={"text": "x", "key": "key-0005-eeee"})
            self.assertFalse(seen["send"])
            chat.switch("pj", "claude-cli")
            self.post(body={"text": "x", "key": "key-0004-dddd"})
            self.assertTrue(seen["send"])
        self.assertIs(chat.say, orig)

    def test_end_to_end_mock_flow(self):
        """Console の POST → ruka-chat → パック → 返事、の一続き。2 回目は履歴が渡る。"""
        self.post()
        self.reply = "続きの返事。［出典 S1］"
        r = self.post(body={"text": "もう少し", "key": "key-0002-bbbb"})
        self.assertEqual(r.json()["reply"]["seq"], 4)
        self.assertIn("今どこ？", self.calls[1][1])
        self.assertIn("もう少し", self.calls[1][1])
        self.assertEqual(len(chat.read_messages("pj")), 4)


if __name__ == "__main__":
    unittest.main()
