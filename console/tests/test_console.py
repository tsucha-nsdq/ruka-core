"""Ruka Console 第 1 段のテスト（venv の Python で動かす。モック・一時フォルダだけ）。

  .venv-console/bin/python -m unittest discover -s console/tests -t .
"""
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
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
        self.client = TestClient(console_app.app, base_url="http://127.0.0.1:8765")

    def allow(self, data):
        (self.tmp / "console" / "allow.json").write_text(json.dumps(data), encoding="utf-8")

    def get(self, path, headers=H):
        return self.client.get(path, headers=headers)

    # 認証
    def test_auth(self):
        for path in ("/ruka-console/", "/ruka-console/api/status", "/ruka-console/api/chats", "/ruka-console/api/council", "/ruka-console/app.js"):
            self.assertEqual(self.get(path, {}).status_code, 403, path)
            self.assertEqual(self.get(path, {"Tailscale-User-Login": "other@example.com"}).status_code, 403, path)
            self.assertEqual(self.get(path).status_code, 200, path)

    def test_no_owner_configured_denies(self):
        with mock.patch.dict(os.environ, {"RUKA_CONSOLE_OWNER": ""}):
            self.assertEqual(self.get("/ruka-console/api/status", {"Tailscale-User-Login": ""}).status_code, 403)

    def test_healthz_open(self):
        r = self.get("/ruka-console/healthz", {})
        self.assertEqual((r.status_code, r.text), (200, "ok"))

    # 書き込みの口は say と、端末の登録（モデルを呼ばない）の 2 つだけ
    def test_only_one_write_route(self):
        routes = [r for r in console_app.app.routes if hasattr(r, "methods")]
        self.assertTrue(routes)
        writes = []
        for r in routes:
            if not set(r.methods) <= {"GET", "HEAD"}:
                writes.append((r.path, tuple(sorted(r.methods))))
        self.assertEqual(sorted(writes), [("/ruka-console/api/chats/{sid}/label", ("POST",)),
                                          ("/ruka-console/api/chats/{sid}/memory/correct", ("POST",)),
                                          ("/ruka-console/api/chats/{sid}/memory/discard", ("POST",)),
                                          ("/ruka-console/api/chats/{sid}/memory/promote", ("POST",)),
                                          ("/ruka-console/api/chats/{sid}/memory/retract", ("POST",)),
                                          ("/ruka-console/api/chats/{sid}/requests", ("POST",)),
                                          ("/ruka-console/api/chats/{sid}/say", ("POST",)),
                                          ("/ruka-console/api/chats/{sid}/summarize", ("POST",)),
                                          ("/ruka-console/api/chats/{sid}/summary/approve", ("POST",)),
                                          ("/ruka-console/api/chats/{sid}/target", ("POST",)),
                                          ("/ruka-console/api/chats/{sid}/topic", ("POST",)),
                                          ("/ruka-console/api/devices/register", ("POST",))])
        self.assertEqual(self.client.post("/ruka-console/api/chats", headers=H).status_code, 405)
        self.assertEqual(self.client.delete("/ruka-console/api/chats/c1", headers=H).status_code, 405)
        self.assertEqual(self.client.put("/ruka-console/api/chats/c1/say", headers=H).status_code, 405)

    # 許可リスト
    def test_allowlist(self):
        self.assertEqual([c["id"] for c in self.get("/ruka-console/api/chats").json()], ["c1"])
        self.assertEqual(self.get("/ruka-console/api/chats/c1").status_code, 200)
        self.assertEqual(self.get("/ruka-console/api/chats/secret-chat").status_code, 404)
        self.assertEqual([c["id"] for c in self.get("/ruka-console/api/council").json()], ["a1"])
        self.assertEqual(self.get("/ruka-console/api/council/a1").status_code, 200)
        self.assertEqual(self.get("/ruka-console/api/council/a2").status_code, 404)

    def test_empty_or_missing_allowlist_shows_nothing(self):
        for data in ({"chats": [], "council": []}, {}, {"chats": "c1"}):
            self.allow(data)
            self.assertEqual(self.get("/ruka-console/api/chats").json(), [])
            self.assertEqual(self.get("/ruka-console/api/council").json(), [])
            self.assertEqual(self.get("/ruka-console/api/chats/c1").status_code, 404)
        (self.tmp / "console" / "allow.json").unlink()
        self.assertEqual(self.get("/ruka-console/api/chats").json(), [])
        self.assertEqual(self.get("/ruka-console/api/council/a1").status_code, 404)

    def test_id_shape(self):
        self.allow({"chats": ["c1", "../c1", "a/b"], "council": ["a1"]})
        for bad in ("..", "%2e%2e", "c1%2f..", "a%2fb", "c1.json", "x" * 65, "c 1"):
            self.assertEqual(self.get("/ruka-console/api/chats/" + bad).status_code, 404, bad)
            self.assertEqual(self.get("/ruka-console/api/council/" + bad).status_code, 404, bad)
        self.assertEqual([c["id"] for c in self.get("/ruka-console/api/chats").json()], ["c1"])  # 形の悪い id は一覧にも出ない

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
        lst = self.get("/ruka-console/api/chats").json()[0]
        self.assertEqual((lst["messages"], lst["role"], lst["target"]), (2, "work", "mock"))
        d = self.get("/ruka-console/api/chats/c1").json()
        self.assertEqual([m["text"] for m in d["messages_list"]], ["<b>やあ</b>", "うん"])
        self.assertEqual(d["summary"]["text"], "要約本文")
        self.assertEqual(d["drafts"], "下書き 1 件")
        self.assertNotIn("秘密の下書き本文", json.dumps(d, ensure_ascii=False))

    def test_council_detail(self):
        d = council.agenda_dir("a1")
        (d / "answers" / "round-1").mkdir()
        (d / "answers" / "round-1" / "x.txt").write_text("原文です", encoding="utf-8")
        lst = self.get("/ruka-console/api/council").json()[0]
        self.assertEqual(len(lst["question"]), 80)
        self.assertFalse(lst["stop"])
        det = self.get("/ruka-console/api/council/a1").json()
        self.assertEqual(det["answers"]["round-1"]["x"], "原文です")
        self.assertIn("議事録", det["transcript"])
        self.assertIn("決めごとの案", det["decisions"])

    def test_status_only_flags(self):
        s = self.get("/ruka-console/api/status").json()
        self.assertIn("mock", s["targets"])
        for t in s["targets"].values():
            self.assertEqual(set(t), {"enabled", "verified", "isolation_verified"})
            self.assertTrue(all(isinstance(v, bool) for v in t.values()))
        self.assertEqual(set(s), {"targets", "head", "running_commit", "merge_gate"})
        self.assertEqual(s["running_commit"], console_app.RUNNING_COMMIT)

    # ヘッダー
    def test_security_headers(self):
        for path, hdr in (("/ruka-console/api/status", H), ("/ruka-console/api/status", {}), ("/ruka-console/healthz", {}), ("/ruka-console/", H), ("/ruka-console/api/chats/nope", H)):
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
        self.assertEqual(js.count('method: "POST"'), 2)                 # say と、本線の会話の postJSON（切り替え・履歴の確かめ）だけ
        self.assertEqual(sorted(set(re.findall(r'"/(target|label|summarize|summary/approve)"', js))), ["label", "summarize", "summary/approve", "target"])
        self.assertIn("busy", js)                                  # 二度押しは無効
        self.assertNotIn("出典の無い数", js)                         # 赤字の警告にしない
        for bad in ("new Function", "setAttribute(", "href", ".src", "srcdoc", "insertAdjacent", "javascript:"):
            self.assertNotIn(bad, js, bad)                         # 返事は DOM の生成と textContent だけ
        self.assertIn("sessionStorage", js)                        # 待ちは開き直しても残る
        self.assertIn("/say/", js)                                 # 読むだけの照会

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
        d = self.get("/ruka-console/api/project").json()
        self.assertEqual((d["blocked"], d["last_updated"], d["verified"]), (False, "2026-12-14", None))
        self.assertIn("| 1 | **2** |", d["text"])
        self.assertNotIn("title:", d["text"])
        self.hub('---\nlast_updated: 2026-12-14\nverified: 2026-12-10\n---\n本文\n')
        d = self.get("/ruka-console/api/project").json()
        self.assertEqual((d["last_updated"], d["verified"]), ("2026-12-14", "2026-12-10"))

    def test_project_blocked_and_off_sections(self):
        key = "sk-ant-api03-" + "A" * 40
        self.hub(f"---\nlast_updated: 2026-12-13\n---\n本文 {key}\n")
        r = self.get("/ruka-console/api/project")
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertTrue(d["blocked"])
        self.assertIsNone(d["text"])
        self.assertEqual(d["last_updated"], "2026-12-13")
        self.assertNotIn(key, r.text)
        self.hub(f"---\nlast_updated: 2026-12-13\n---\n公開\n%%share:off%%\n{key}\n%%share:on%%\n")
        d = self.get("/ruka-console/api/project").json()
        self.assertFalse(d["blocked"])
        self.assertNotIn(key, d["text"])
        self.hub("---\nlast_updated: 2026-12-13\n---\n%%share:off%%\n開きっぱなし\n")
        self.assertTrue(self.get("/ruka-console/api/project").json()["blocked"])

    def test_project_missing_404_and_auth(self):
        with mock.patch.dict(os.environ, {"RUKA_CONSOLE_HUB": str(self.tmp / "nohub")}):
            self.assertEqual(self.get("/ruka-console/api/project").status_code, 404)
        self.assertEqual(self.get("/ruka-console/api/project", {}).status_code, 403)

    def test_council_list_readable(self):
        d = council.agenda_dir("a1")
        (d / "decisions.md").write_text("# 決めごとの案\n\n1. " + "あ" * 200 + "\n承認：つーちゃ 2026-12-14（名前の指定）\n", encoding="utf-8")
        (d / "open.md").write_text("# 割れたまま\n- 一つ目\n- 二つ目\n", encoding="utf-8")
        row = self.get("/ruka-console/api/council").json()[0]
        self.assertEqual((len(row["conclusion"]), row["conclusion_approved"], row["open_count"]), (120, True, 2))
        self.assertEqual(row["yen"], round(row["yen"], 2))

    def test_council_yen_two_digits_and_no_home(self):
        d = council.agenda_dir("a1")
        (d / "transcript.md").write_text("見た：/Users/someone/work/x.txt と /Users/other", encoding="utf-8")
        (d / "ledger.jsonl").write_text(json.dumps({"yen": 0.123456, "status": "ok"}) + "\n", encoding="utf-8")
        with mock.patch.object(council, "status", return_value={"approval": "x", "rounds_done": [1], "calls": 1,
                                                                "yen": 0.123456, "stop": False}):
            self.assertEqual(self.get("/ruka-console/api/council").json()[0]["yen"], 0.12)
        det = self.get("/ruka-console/api/council/a1")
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
        d = self.get("/ruka-console/api/chats/c1").json()
        self.assertEqual((d["last_model"], d["verified_oldest"], d["updated_newest"], d["verified_missing"]),
                         ("m-new", "2026-12-09", "2026-12-14", 1))
        self.assertEqual([m["citations"] for m in d["messages_list"]], [0, 0, 3])
        self.assertEqual(d["messages_list"][2]["unknown_sources"], ["S9"])
        self.assertNotIn("uncited", d["messages_list"][2])
        self.assertEqual(d["proposals"], [{"time": "t3", "text": "<i>変更案</i>", "seq": None, "kind": None}])

    def test_chat_without_pack(self):
        d = self.get("/ruka-console/api/chats/c1").json()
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
        return self.client.post(f"/ruka-console/api/chats/{sid}/say", json=body if body is not None else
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
            base + "/ruka-console/api/chats/pj/say", json={"text": "x", "key": f"key-host-{next(n):04d}"},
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
        base = "https://console.example.ts.net"
        n = iter(range(100))
        ok = lambda url, origin: self.client.post(      # noqa: E731
            url + "/ruka-console/api/chats/pj/say", json={"text": "x", "key": f"key-orig-{next(n):04d}"},
            headers={**SAY_H, "Origin": origin}).status_code
        self.assertEqual(self.post().status_code, 403)                                                       # env が優先（Host も Origin も違う）
        self.assertEqual(ok(base, base), 200)
        self.assertEqual(ok(base, "http://console.example.ts.net"), 403)                                    # スキーム
        self.assertEqual(ok(base, "https://console.example.ts.net:8443"), 403)
        self.assertEqual(ok("http://127.0.0.1:8765", base), 403)                                            # Host が env のホストでない

    def test_host_checked_on_get_too(self):
        """DNS rebinding：GET でも Host を確かめる（資料・会話を読ませない）。healthz だけは対象外。"""
        for path in ("/ruka-console/", "/ruka-console/api/chats", "/ruka-console/api/chats/pj", "/ruka-console/api/status", "/ruka-console/api/chats/pj/say/key-0001-aaaa", "/ruka-console/app.js"):
            self.assertEqual(self.client.get("http://evil.example:8765" + path, headers=H).status_code, 403, path)
            self.assertEqual(self.client.get("http://127.0.0.1.evil.example:8765" + path, headers=H).status_code, 403, path)
            self.assertEqual(self.client.get("http://127.0.0.1" + path, headers=H).status_code, 403, path)      # ポート無し
            self.assertNotEqual(self.client.get("http://localhost:8765" + path, headers=H).status_code, 403, path)
        os.environ["RUKA_CONSOLE_ORIGIN"] = "https://console.example.ts.net"
        self.assertEqual(self.client.get("http://127.0.0.1:8765/ruka-console/api/chats", headers=H).status_code, 403)
        self.assertEqual(self.client.get("https://console.example.ts.net/ruka-console/api/chats", headers=H).status_code, 200)
        self.assertEqual(self.client.get("http://evil.example/ruka-console/healthz").status_code, 200)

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
        d = self.client.get("/ruka-console/api/chats/pj", headers=H).json()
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
        self.assertEqual((r.status_code, r.json()["status"]), (503, "不明"))               # 呼んだかどうか確かめられない＝不明
        self.assertIn("台帳が壊れている", r.json()["message"])
        self.assertNotIn("送り直す", r.json()["message"])                                  # 再送を促さない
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


class InquiryTest(unittest.TestCase):
    """段 C の続き：照会の口（GET /api/chats/{sid}/say/{key}）・同時の二度押し・成否「不明」・出典の当時の版。"""

    setUp = SayTest.setUp
    post = SayTest.post

    def get(self, path, headers=H):
        return self.client.get(path, headers=headers)

    def counting_real(self):
        def ask(self_, system, user):
            self.calls.append(1)
            return REAL_ASK(self_, system, user)
        pt = mock.patch.object(adapters.MockAdapter, "ask", ask)
        pt.start()
        self.addCleanup(pt.stop)

    def inquire(self, key="key-0001-aaaa", sid="pj", headers=H):
        return self.client.get(f"/ruka-console/api/chats/{sid}/say/{key}", headers=headers)

    def ledger(self, sid="pj"):
        f = chat.session_dir(sid) / "say-keys.jsonl"
        return f.read_text(encoding="utf-8") if f.exists() else None

    def test_inquiry_is_read_only_and_never_calls_model(self):
        r = self.inquire()
        self.assertEqual((r.status_code, r.json()["status"]), (404, "なし"))        # 受け付けていない
        self.assertIsNone(self.ledger())                                           # 照会で台帳を作らない
        self.assertEqual(self.calls, [])
        a = self.post()
        before = self.ledger()
        g = self.inquire()
        self.assertEqual((g.status_code, g.json()["status"]), (200, "完了"))
        self.assertEqual(g.json(), a.json())
        self.assertIn("済みが A", g.json()["reply"]["text"])
        self.assertEqual(len(self.calls), 1)                                       # モデルは呼ばない
        self.assertEqual(self.ledger(), before)                                    # 何も書かない
        self.assertEqual(len(chat.read_messages("pj")), 2)

    def test_inquiry_pending_and_old_pending(self):
        d = chat.session_dir("pj")
        row = {"key": "key-0003-cccc", "sha256": "0" * 64, "target": "mock", "status": "受付", "seq": None,
               "time": time.time()}
        (d / "say-keys.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
        g = self.inquire("key-0003-cccc")
        self.assertEqual((g.status_code, g.json()["status"]), (202, "受付"))
        old = {**row, "key": "key-0004-dddd", "time": time.time() - console_app.PENDING_SECONDS - 5}
        with open(d / "say-keys.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(old) + "\n")
        before = self.ledger()
        g = self.inquire("key-0004-dddd")
        self.assertEqual((g.status_code, g.json()["status"]), (502, "不明"))
        self.assertEqual(self.ledger(), before)                                    # 照会は台帳に書かない
        self.assertEqual(self.calls, [])

    def test_inquiry_auth_allowlist_and_shape(self):
        self.post()
        self.assertEqual(self.inquire(headers={}).status_code, 403)
        self.assertEqual(self.inquire(sid="hidden").status_code, 404)              # 許可リストに無い
        self.assertEqual(self.inquire(key="short").status_code, 400)
        self.assertEqual(self.inquire(sid="plain").status_code, 404)               # 台帳が無い
        d = chat.session_dir("pj") / "say-keys.jsonl"
        d.write_text("壊れている\n", encoding="utf-8")
        g = self.inquire()
        self.assertEqual((g.status_code, g.json()["status"]), (503, "不明"))        # 台帳が壊れた＝不明（失敗ではない）

    def test_inquiry_no_record_vs_no_chat(self):
        g = self.inquire()                                                         # 台帳が無い
        self.assertEqual((g.status_code, g.json()["status"]), (404, "なし"))
        self.assertIn("受付の記録が無い", g.json()["message"])
        self.assertIn("可能性もある", g.json()["message"])
        self.assertNotIn("呼んでいない", g.json()["message"])                       # 言い切らない
        self.post()
        g2 = self.inquire("key-9999-zzzz")                                         # 台帳はあるがこのキーの行が無い
        self.assertEqual((g2.status_code, g2.json()["status"], g2.json()["message"]), (404, "なし", g.json()["message"]))
        chat.new_session("gone", project="ruka-core", hub=self.tmp / "hub")
        (self.tmp / "console" / "allow.json").write_text(json.dumps({"chats": ["pj", "gone"]}), encoding="utf-8")
        shutil.rmtree(chat.session_dir("gone"))
        g3 = self.inquire(sid="gone")                                              # 会話そのものが無い：文面を分ける
        self.assertEqual((g3.status_code, g3.json()["status"]), (404, "会話なし"))
        self.assertNotEqual(g3.json()["message"], g.json()["message"])

    def test_unreadable_ledger_is_unknown(self):
        self.post()
        f = chat.session_dir("pj") / "say-keys.jsonl"
        os.chmod(f, 0)
        self.addCleanup(os.chmod, f, 0o600)
        if os.access(f, os.R_OK):
            self.skipTest("root で読めてしまう")
        g = self.inquire()
        self.assertEqual((g.status_code, g.json()["status"]), (503, "不明"))
        r = self.post()
        self.assertEqual((r.status_code, r.json()["status"]), (503, "不明"))
        self.assertEqual(len(self.calls), 1)

    def test_concurrent_other_key_same_chat_is_409_and_model_once(self):
        """同じ会話への並行の送信：処理中なら別のキーの送信は 409（受付を残さない・モデルを呼ばない）。"""
        started = threading.Event()
        release = threading.Event()

        def slow(self_, system, user):
            self.calls.append(1)
            started.set()
            release.wait(10)
            return adapters.Reply(self.reply, "mock-ruka", usage_note="モック")
        out = []
        with mock.patch.object(adapters.MockAdapter, "ask", slow):
            t = threading.Thread(target=lambda: out.append(self.post()))
            t.start()
            self.assertTrue(started.wait(10))
            r = self.post(body={"text": "別の質問", "key": "key-0002-bbbb"})
            self.assertEqual((r.status_code, r.json()["status"]), (409, "処理中あり"))
            self.assertIn("この会話で処理中の送信がある", r.json()["message"])
            same = self.post()                                                     # 同じキーは今まで通り 202
            self.assertEqual((same.status_code, same.json()["status"]), (202, "受付"))
            release.set()
            t.join(30)
        self.assertEqual(out[0].status_code, 200)
        self.assertEqual(len(self.calls), 1)                                       # モデルは 1 回
        rows = [json.loads(x) for x in self.ledger().splitlines()]
        self.assertEqual([x["key"] for x in rows], ["key-0001-aaaa", "key-0001-aaaa"])   # 断ったキーは台帳に残さない
        self.assertEqual(self.post(body={"text": "別の質問", "key": "key-0002-bbbb"}).status_code, 200)   # 終われば送れる
        self.assertEqual(len(self.calls), 2)

    def test_resend_of_settled_key_adds_no_ledger_rows(self):
        self.post()
        before = self.ledger()
        for _ in range(3):
            self.assertEqual(self.post().status_code, 200)
        self.assertEqual(self.ledger(), before)
        unk = {"key": "key-0005-eeee", "sha256": hashlib.sha256("今どこ？".encode()).hexdigest(), "target": "mock",
               "status": "受付", "seq": None, "time": time.time() - console_app.PENDING_SECONDS - 5}
        with open(chat.session_dir("pj") / "say-keys.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(unk) + "\n")
        for _ in range(3):
            self.assertEqual(self.post(body={"text": "今どこ？", "key": "key-0005-eeee"}).status_code, 502)
        keys = [json.loads(x)["status"] for x in self.ledger().splitlines() if "key-0005-eeee" in x]
        self.assertEqual(keys, ["受付", "不明"])                                    # 状態が変わったときの 1 行だけ

    def test_old_rows_without_target_skip_target_check(self):
        old = {"key": "key-0006-ffff", "sha256": hashlib.sha256("今どこ？".encode()).hexdigest(), "status": "完了",
               "seq": None, "time": time.time()}
        (chat.session_dir("pj") / "say-keys.jsonl").write_text(json.dumps(old) + "\n", encoding="utf-8")
        chat.switch("pj", "claude-cli")                                            # 送り先が変わっていても、古い行には target が無い
        r = self.post(body={"text": "今どこ？", "key": "key-0006-ffff"})
        self.assertNotEqual(r.status_code, 409)

    def test_inquiry_is_not_a_write_route(self):
        for r in console_app.app.routes:
            if getattr(r, "path", "") == "/ruka-console/api/chats/{sid}/say/{key}":
                self.assertLessEqual(set(r.methods), {"GET", "HEAD"})
        self.assertEqual(self.client.post("/ruka-console/api/chats/pj/say/key-0001-aaaa", headers=SAY_H).status_code, 405)

    def test_concurrent_same_key_calls_model_once(self):
        def slow(self_, system, user):
            self.calls.append(1)
            time.sleep(0.4)
            return adapters.Reply(self.reply, "mock-ruka", usage_note="モック")
        results = []
        barrier = threading.Barrier(4)

        def worker():
            barrier.wait()
            r = self.post()
            results.append((r.status_code, r.json()["status"]))
        with mock.patch.object(adapters.MockAdapter, "ask", slow):
            ts = [threading.Thread(target=worker) for _ in range(4)]
            for t in ts:
                t.start()
            for t in ts:
                t.join(30)
        self.assertEqual(len(self.calls), 1)                                       # 同時に投げても、モデルは 1 回
        self.assertEqual(len(results), 4)
        self.assertTrue(all(r in {(200, "完了"), (202, "受付")} for r in results), results)
        self.assertIn((200, "完了"), results)
        self.assertEqual(len(chat.read_messages("pj")), 2)
        self.assertEqual(self.inquire().json()["status"], "完了")

    def test_mock_unknown_is_unknown_and_not_resent(self):
        chat.new_session("unk", project="ruka-core", hub=self.tmp / "hub", target="mock-unknown")
        (self.tmp / "console" / "allow.json").write_text(json.dumps({"chats": ["pj", "unk"]}), encoding="utf-8")
        self.counting_real()
        r = self.post(sid="unk")
        self.assertEqual((r.status_code, r.json()["status"]), (502, "不明"))
        self.assertIn("会話の記録を確かめてから、必要なら送り直す", r.json()["message"])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(chat.read_messages("unk"), [])                            # 記録には何も入らない
        r2 = self.post(sid="unk")                                                  # 同じキー：自動では再送しない
        self.assertEqual((r2.status_code, r2.json()["status"]), (502, "不明"))
        g = self.inquire(sid="unk")                                                # 照会でも不明
        self.assertEqual((g.status_code, g.json()["status"]), (502, "不明"))
        self.assertEqual(len(self.calls), 1)
        rows = [json.loads(x) for x in self.ledger("unk").splitlines()]
        self.assertEqual([x["status"] for x in rows], ["受付", "不明"])

    def test_mock_unknown_target_is_mock_only(self):
        t = chat.context.load_policy()["targets"]["mock-unknown"]
        self.assertEqual((t["adapter"], t["route"], t["mock_style"]), ("mock", "mock", "fail_after_call"))
        self.assertEqual(t["label"], "試験用のモック（外に送らない）")
        self.assertNotIn("project_ok", t)
        self.assertTrue(chat._is_mock(t))

    def test_reply_sources_are_the_versions_at_that_time(self):
        self.post()
        doc = self.tmp / "hub/docs/00_overview/現在地と計画.md"
        sha_then = hashlib.sha256(doc.read_bytes()).hexdigest()
        d = self.get("/ruka-console/api/chats/pj").json()
        reply = d["messages_list"][-1]
        src = reply["sources"][0]
        self.assertEqual((src["id"], src["sha256"]), ("S1", sha_then))
        self.assertEqual(set(src), {"id", "path", "title", "updated", "verified", "sha256"})
        self.assertEqual(d["messages_list"][0]["sources"], [])                     # つーちゃの発言には無い
        self.assertEqual(d["current_sha256"], {src["path"]: sha_then})
        doc.write_text(doc.read_text(encoding="utf-8") + "\n変えた。\n", encoding="utf-8")
        d2 = self.get("/ruka-console/api/chats/pj").json()
        self.assertEqual(d2["messages_list"][-1]["sources"][0]["sha256"], sha_then)          # 返事の行は当時のまま
        now = d2["current_sha256"][src["path"]]
        self.assertNotEqual(now, sha_then)                                                   # 今の資料は違う → 画面が「変わった」と出す
        self.assertEqual(now, hashlib.sha256(doc.read_bytes()).hexdigest())
        doc.unlink()
        self.assertIsNone(self.get("/ruka-console/api/chats/pj").json()["current_sha256"][src["path"]])   # 読めない


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


PW_HOME = Path.home() / ".local/share/note-browser"
PW_PY = PW_HOME / "venv/bin/python"
DANGER = """# <script>window.__xss=1</script> 見出し

**<img src=x onerror=window.__xss=1>** と <svg onload=window.__xss=1> と [x](javascript:window.__xss=1) です。
<a href="javascript:window.__xss=1">click</a> ［出典 S1］

- <script>window.__xss=1</script> 箇条書き
- `<svg onload=window.__xss=1>` コード

1. 番号の一つ目
2. 二つ目

|表ではない行です

| 列 | 値 |
|---|---|
| <img src=x onerror=window.__xss=1> | **太字** |

```
<script>window.__xss=1</script>
```
"""


@unittest.skipUnless(PW_PY.exists() and (PW_HOME / "browsers").is_dir(), "Playwright が無い")
class PlaywrightXssTest(unittest.TestCase):
    """本物のブラウザで、返事の危険な文字が要素にならず文字のまま見えることを確かめる（127.0.0.1 の空き口・モックだけ）。"""

    def setUp(self):
        import uvicorn
        self.tmp = Path(tempfile.mkdtemp(prefix="ruka-console-pw-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = {"RUKA_CHAT_STATE": str(self.tmp / "chat"), "RUKA_COUNCIL_STATE": str(self.tmp / "council"),
               "RUKA_CONSOLE_STATE": str(self.tmp / "console"), "RUKA_CONSOLE_OWNER": OWNER}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        hub = self.tmp / "hub"
        (hub / "docs/00_overview").mkdir(parents=True)
        self.doc = hub / "docs/00_overview/現在地と計画.md"
        self.doc.write_text("---\nlast_updated: 2026-12-14\nverified: 2026-12-14\n---\n# 現在地\n済み：A。\n", encoding="utf-8")
        chat.new_session("pj", project="ruka-core", hub=hub)
        with mock.patch.object(adapters.MockAdapter, "ask",
                               lambda s, sy, u: adapters.Reply(DANGER, "mock-ruka", usage_note="モック")):
            chat.say("pj", "危ない返事を出して")
        self.doc.write_text(self.doc.read_text(encoding="utf-8") + "\n返事のあとで変えた。\n", encoding="utf-8")
        (self.tmp / "console").mkdir()
        (self.tmp / "console" / "allow.json").write_text(json.dumps({"chats": ["pj"]}), encoding="utf-8")
        self.port = _free_port()
        self.server = uvicorn.Server(uvicorn.Config(console_app.app, host="127.0.0.1", port=self.port, log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        for _ in range(100):
            if self.server.started:
                break
            time.sleep(0.1)
        self.assertTrue(self.server.started)
        self.addCleanup(self.stop)

    def stop(self):
        self.server.should_exit = True
        self.thread.join(10)

    def test_dangerous_reply_stays_text(self):
        env = {**os.environ, "PLAYWRIGHT_BROWSERS_PATH": str(PW_HOME / "browsers")}
        r = subprocess.run([str(PW_PY), str(Path(__file__).with_name("pw_driver.py")),
                            f"http://127.0.0.1:{self.port}/ruka-console/", OWNER],
                           capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual((out["bad"], out["onattr"]), (0, 0))                      # script・img・svg・a などの要素は 0 個
        self.assertIsNone(out["xss"])                                              # window.__xss は立たない
        self.assertEqual(out["dialogs"], [])
        for lit in ("<script>window.__xss=1</script>", "<img src=x onerror=window.__xss=1>", "<svg onload=window.__xss=1>",
                    "[x](javascript:window.__xss=1)", '<a href="javascript:window.__xss=1">click</a>'):
            self.assertIn(lit, out["text"])                                        # 文字としてそのまま見える
        self.assertGreaterEqual(out["bold"], 2)                                    # 小さな変換は効いている
        self.assertEqual((out["ul"], out["ol"], out["table"], out["codeblock"], out["cite"]), (2, 2, 2, 1, 1))
        self.assertIn("|表ではない行です", out["text"])                            # 「|」で始まるが表でない行も消えない
        self.assertGreaterEqual(out["code"], 1)
        self.assertGreaterEqual(out["h"], 1)
        self.assertIn("docs/00_overview/現在地と計画.md", out["panel"])             # 出典の印を押すと、当時の道・版が出る
        self.assertRegex(out["panel"], r"sha256 [0-9a-f]{8}")
        self.assertIn("更新日 2026-12-14", out["panel"])
        self.assertIn("確認日 2026-12-14", out["panel"])
        self.assertIn("この返事のあとで資料が変わった", out["panel"])
        self.assertIn("この返事のあとで資料が変わった", out["details"])


@unittest.skipUnless(PW_PY.exists() and (PW_HOME / "browsers").is_dir(), "Playwright が無い")
class PlaywrightUnknownTest(unittest.TestCase):
    """mock-unknown で成否「不明」になり、表示が残り、開き直しても自動で再送されない（モデルの呼び出しは 1 回のまま）。"""

    setUp = PlaywrightXssTest.setUp
    stop = PlaywrightXssTest.stop

    def test_unknown_banner_persists_and_no_resend(self):
        calls = []

        def ask(self_, system, user):
            calls.append(1)
            return REAL_ASK(self_, system, user)
        chat.new_session("unk", project="ruka-core", hub=self.tmp / "hub", target="mock-unknown")
        (self.tmp / "console" / "allow.json").write_text(json.dumps({"chats": ["unk"]}), encoding="utf-8")
        env = {**os.environ, "PLAYWRIGHT_BROWSERS_PATH": str(PW_HOME / "browsers")}
        with mock.patch.object(adapters.MockAdapter, "ask", ask):
            r = subprocess.run([str(PW_PY), str(Path(__file__).with_name("pw_unknown.py")),
                                f"http://127.0.0.1:{self.port}/ruka-console/", OWNER],
                               capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertIn("モデルを呼んだかどうか分からない（キー ", out["banner1"])
        self.assertIn("会話の記録を確かめてから、必要なら送り直す", out["banner1"])
        key = json.loads(out["stored1"])["unk"]["key"]
        self.assertIn(key, out["banner1"])
        self.assertEqual(json.loads(out["stored2"])["unk"]["key"], key)                  # 開き直しても同じキー
        self.assertTrue(out["banner2_visible"])
        self.assertIn(key, out["banner2"])
        self.assertEqual(out["textbox"], "どう思う？")
        self.assertTrue(out["banner3_visible"])                                   # 「記録を確かめた」でも自動では消えない
        self.assertEqual(json.loads(out["stored3"])["unk"]["key"], key)
        self.assertEqual(len(calls), 1)                                           # 自動で再送しない
        self.assertEqual(chat.read_messages("unk"), [])


@unittest.skipUnless(PW_PY.exists() and (PW_HOME / "browsers").is_dir(), "Playwright が無い")
class PlaywrightMultiChatTest(unittest.TestCase):
    """会話ごとの待ち・本文を直して送るときの照会→確認・保存失敗で送らない・切り替えの競合・照会は開いた直後の 1 回だけ。"""

    setUp = PlaywrightXssTest.setUp
    stop = PlaywrightXssTest.stop

    def test_pending_per_chat_and_confirm(self):
        calls = []

        def ask(self_, system, user):
            calls.append(1)
            return REAL_ASK(self_, system, user)
        chat.new_session("unk", project="ruka-core", hub=self.tmp / "hub", target="mock-unknown")
        (self.tmp / "console" / "allow.json").write_text(json.dumps({"chats": ["unk", "pj"]}), encoding="utf-8")
        env = {**os.environ, "PLAYWRIGHT_BROWSERS_PATH": str(PW_HOME / "browsers")}
        with mock.patch.object(adapters.MockAdapter, "ask", ask):
            r = subprocess.run([str(PW_PY), str(Path(__file__).with_name("pw_multi.py")),
                                f"http://127.0.0.1:{self.port}/ruka-console/", OWNER],
                               capture_output=True, text=True, timeout=180, env=env)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        out = json.loads(r.stdout.strip().splitlines()[-1])
        # 本文を直して送る：同じキーで照会 → 確認が 1 回（キャンセル → POST しない・キーはそのまま）
        self.assertEqual(len(out["dialogs_after_edit"]), 1)
        self.assertIn("前の送信の結果が分からない", out["dialogs_after_edit"][0])
        self.assertEqual(out["inquiries_after_edit"], 1)
        self.assertTrue(out["inquiry_key_ok"])
        self.assertEqual(out["posts_after_edit"], 0)
        self.assertEqual(out["stored_key_after_cancel"], out["key1"])
        # 別の会話の送信は、ほかの会話の待ちを上書きしない
        self.assertTrue(out["unknown_hidden_in_pj"])
        self.assertEqual(out["stored_sids"], ["unk"])                              # pj は完了で消え、unk は残る
        self.assertTrue(out["unk_still_unknown"])
        # 保存に失敗したら送らない
        self.assertEqual(out["posts_when_save_fails"], 0)
        self.assertIn("保存できなかった", out["status_when_save_fails"])
        # その会話に戻ったら警告が必ず出る
        self.assertTrue(out["unknown_back_in_unk"])
        self.assertIn(out["key1"], out["unknown_text_back"])
        # OK なら新しいキーで送る（確認はあわせて 2 回）
        self.assertEqual(out["dialogs_total"], 2)
        self.assertNotEqual(out["key2"], out["key1"])
        self.assertEqual(out["posts_total"], 3)                                    # unk・pj・unk（新しいキー）
        self.assertEqual(len(calls), 3)
        # 自動の照会は開いた直後の 1 回だけ。画面の更新では照会しない
        self.assertEqual(out["inquiries_on_refresh"], 0)
        # 切り替えの競合：取得を始めた会話ではなくなったあとに届いた応答は捨てる
        self.assertEqual(out["held"], 1)
        self.assertEqual(out["h2_after_race"], "unk")


@unittest.skipUnless(PW_PY.exists() and (PW_HOME / "browsers").is_dir(), "Playwright が無い")
class PlaywrightLayoutTest(unittest.TestCase):
    """iPhone 15 Pro の形：送信ボタンがタブに隠れない・キーボード（高さ 360）でも見えて押せる・送信できる。Gen3 の幅では列ごとにスクロール。"""

    setUp = PlaywrightXssTest.setUp
    stop = PlaywrightXssTest.stop

    def test_send_button_visible_and_clickable(self):
        env = {**os.environ, "PLAYWRIGHT_BROWSERS_PATH": str(PW_HOME / "browsers")}
        r = subprocess.run([str(PW_PY), str(Path(__file__).with_name("pw_layout.py")),
                            f"http://127.0.0.1:{self.port}/ruka-console/", OWNER],
                           capture_output=True, text=True, timeout=180, env=env)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertLessEqual(out["viewport"]["width"], 760)
        for k in ("initial", "keyboard", "after_send"):
            o = out[k]
            self.assertTrue(o["hit"], f"{k}: 送信ボタンの中心がボタンではない（隠れている）")
            self.assertTrue(o["inside"], f"{k}: 送信ボタンが画面の外")
            self.assertLessEqual(o["bottom"], o["navTop"] + 1, f"{k}: 送信ボタンがタブに重なる")
            self.assertLessEqual(o["pageScroll"], 1, f"{k}: ページ全体がスクロールする")
        self.assertEqual(out["keyboard"]["vh"], 360)
        self.assertGreaterEqual(out["msgs_after"], out["msgs_before"] + 2)       # 返事が出た
        self.assertIn("返事が来た", out["status"])
        d = out["desktop"]
        self.assertLessEqual(d["pageScroll"], 1)                                  # ページ全体はスクロールしない
        self.assertEqual((d["list"], d["detail"]), ("auto", "auto"))              # 列ごとに別々にスクロール
        self.assertTrue(d["composeInside"])


class R1TrialTest(SayTest):
    """R1：試験の印（trial=R1）がある会話だけ、プロジェクトの資料なしでも書ける。ふだんの資料なしの会話は今までどおり断る。"""

    def test_trial_chat_without_project(self):
        chat.new_session("r1-c", pack="none", trial="R1")
        (self.tmp / "console" / "allow.json").write_text(json.dumps({"chats": ["pj", "plain", "r1-c"]}), encoding="utf-8")
        self.assertEqual(self.post("plain").status_code, 403)                       # ふだんの資料なしは今までどおり
        r = self.post("r1-c", {"text": "ただいま", "key": "key-r1c-0001"})
        self.assertEqual(r.status_code, 200)
        system, user = self.calls[-1]
        self.assertNotIn("記憶（評価用", system)                                    # パックなし（本文の見出し）
        self.assertNotIn("相談の決まり", system)                                   # 資料なし＝相談の決まりなし
        self.assertNotIn("プロジェクトの資料", system)

    def test_trial_needs_r1_prefix(self):
        with self.assertRaises(chat.ChatError):
            chat.new_session("c-r1", pack="none", trial="R1")


class R1BlindTest(SayTest):
    """R1 のブラインドの比べ：一覧・会話・返事の結果に、送り先・モデル名を出さない（対応表は Console の外）。"""

    def test_blind_hides_target_and_model(self):
        chat.new_session("r1-b-x1", pack="none", trial="R1", blind=True)
        chat.new_session("r1-open", pack="none", trial="R1")
        (self.tmp / "console" / "allow.json").write_text(json.dumps({"chats": ["r1-b-x1", "r1-open"]}), encoding="utf-8")
        r = self.post("r1-b-x1", {"text": "ただいま", "key": "key-blind-0001"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["reply"]["model"], console_app.BLIND)
        lst = {x["id"]: x for x in self.client.get("/ruka-console/api/chats", headers=H).json()}
        self.assertEqual(lst["r1-b-x1"]["target"], console_app.BLIND)
        self.assertEqual(lst["r1-open"]["target"], "mock")                          # ふだんの会話は今までどおり
        d = self.client.get("/ruka-console/api/chats/r1-b-x1", headers=H).json()
        self.assertEqual(d["last_model"], console_app.BLIND)
        self.assertEqual([m["model"] for m in d["messages_list"]], ["", console_app.BLIND])   # 自分の発言は空のまま
        self.assertNotIn("mock", json.dumps(d, ensure_ascii=False).replace("mock-", ""))
        st = self.client.get("/ruka-console/api/chats/r1-b-x1/say/key-blind-0001", headers=H).json()
        self.assertEqual(st["reply"]["model"], console_app.BLIND)
        self.assertEqual(chat.read_messages("r1-b-x1")[-1]["model"], "mock-ruka")   # 内部の記録には残る

    def test_blind_needs_trial(self):
        with self.assertRaises(chat.ChatError):
            chat.new_session("r1-b-x2", pack="none", blind=True)



class MainLineTest(SayTest):
    """本線の会話：シェルを替えても同じ会話が続く。替える先は main_targets だけ。履歴の機密度の印が要る送り先は、印が無い行を送らない。"""

    def setUp(self):
        super().setUp()
        from ruka_core import context as rctx
        real = rctx.load_policy

        def policy(*a, **k):                      # mock-keigo を「履歴の確かめが要る T2 の送り先」に見立てる
            pol = real(*a, **k)
            pol["targets"]["mock-keigo"] = {**pol["targets"]["mock-keigo"], "history_label_required": True, "tier": "T2"}
            return pol
        pp = mock.patch.object(rctx, "load_policy", policy)
        pp.start()
        self.addCleanup(pp.stop)
        chat.new_session("main", pack="none", kind="main")
        (self.tmp / "console" / "allow.json").write_text(json.dumps(
            {"chats": ["pj", "plain", "main"], "main_targets": ["mock", "mock-keigo"]}), encoding="utf-8")

    def sw(self, target, headers=SAY_H):
        return self.client.post("/ruka-console/api/chats/main/target", json={"target": target}, headers=headers)

    def test_main_rules(self):
        for bad in ({"trial": "R1"}, {"pack": "eval"}):
            with self.assertRaises(chat.ChatError):
                chat.new_session("main-x", kind="main", **({"pack": "none"} | bad))
        with self.assertRaises(chat.ChatError):
            chat.new_session("talk", pack="none", kind="main")              # 名前は main か main-

    def test_switch_continue_and_label_gate(self):
        self.assertEqual(self.post("main", {"text": "ただいま", "key": "key-main-0001"}).status_code, 200)
        ts = {t["name"]: t for t in self.client.get("/ruka-console/api/chats/main/targets", headers=H).json()}
        self.assertTrue(ts["mock"]["current"])
        self.assertFalse(ts["mock-keigo"]["ok"])                                 # mock の行は確かめていない
        self.assertIn("機密度", ts["mock-keigo"]["reason"])
        self.assertEqual(self.sw("mock-keigo").status_code, 200)                 # 替えるのはできる
        r = self.post("main", {"text": "続きね", "key": "key-main-0002"})
        self.assertEqual(r.status_code, 422)                                     # 送る前に止める（履歴の確かめが無い）
        self.assertEqual(r.json()["message"], console_app.STOP_REASONS["needs_label"])
        n = len(self.calls)
        self.assertEqual(self.client.post("/ruka-console/api/chats/main/label", json={"sensitivity": "S2"}, headers=SAY_H).status_code, 400)
        self.assertEqual(self.client.post("/ruka-console/api/chats/main/label", json={"sensitivity": "S1"}, headers=SAY_H).status_code, 200)
        r = self.post("main", {"text": "続きね", "key": "key-main-0003"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(self.calls), n + 1)
        self.assertIn("ただいま", self.calls[-1][1])                              # 替えても前の話が続く
        d = self.client.get("/ruka-console/api/chats/main", headers=H).json()
        self.assertEqual(d["kind"], "main")
        self.assertEqual([s["after_seq"] for s in d["switches"]], [2])
        self.assertEqual(d["history_label"]["sensitivity"], "S1")

    def test_switch_guards(self):
        self.assertEqual(self.sw("mock-unknown").status_code, 400)               # main_targets に無い
        self.assertEqual(self.sw("mock", headers=H).status_code, 403)            # 書き込みの印・Origin 無し
        self.assertEqual(self.client.post("/ruka-console/api/chats/pj/target", json={"target": "mock"}, headers=SAY_H).status_code, 404)  # 本線ではない
        with mock.patch.object(console_app, "_busy", lambda sid: True):
            self.assertEqual(self.sw("mock-keigo").status_code, 409)             # 返事待ちのあいだは替えない
        self.assertEqual(chat.read_switches("main"), [])


class MainFoldTest(MainLineTest):
    """本線の会話：文脈の上限で止まったら、要約の下書き → 人が承認 → 送れる。要約を作るときも履歴の確かめが効く。"""

    def test_fold_flow(self):
        info = chat.load_session("main")
        self.assertEqual(info["max_context_chars"], chat.MAIN_MAX_CONTEXT)
        for i in range(4):
            self.assertEqual(self.post("main", {"text": f"話その{i}" + "あ" * 30, "key": f"key-fold-{i:04d}"}).status_code, 200)
        info = chat.load_session("main")
        from ruka_core import context as rctx
        sys_len = len(rctx.build("work", "T2", None).body) + len(chat.MAIN_WORK_RULE) + len(chat.MAIN_SOURCE_NOTE) + 4
        info["max_context_chars"] = len(chat.render_history(chat.read_messages("main"))) + sys_len + 10   # 上限を当てる
        chat._write_json(chat.session_dir("main") / "session.json", info)
        r = self.post("main", {"text": "まだ続く" + "い" * 30, "key": "key-fold-9999"})
        self.assertEqual(r.status_code, 422)
        self.assertEqual(r.json()["message"], console_app.STOP_REASONS["context"])
        self.reply = "決まったこと：\n- 続ける [#1]\n未決：\n- なし\n要旨：短い話"
        d = self.client.post("/ruka-console/api/chats/main/summarize", json={}, headers=SAY_H)
        self.assertEqual(d.status_code, 200)
        self.assertIn("続ける", d.json()["text"])
        self.assertEqual(self.client.post("/ruka-console/api/chats/main/summary/approve", json={"draft_id": "bad"}, headers=SAY_H).status_code, 400)
        a = self.client.post("/ruka-console/api/chats/main/summary/approve", json={"draft_id": d.json()["draft_id"]}, headers=SAY_H)
        self.assertEqual(a.status_code, 200)
        self.reply = "続きだよ"
        self.assertEqual(self.post("main", {"text": "まだ続く" + "い" * 30, "key": "key-fold-a001"}).status_code, 200)

    def test_summarize_respects_label(self):
        for i in range(3):
            self.post("main", {"text": f"ただいま{i}", "key": f"key-fl-{i:04d}"})
        self.assertEqual(self.sw("mock-keigo").status_code, 200)
        r = self.client.post("/ruka-console/api/chats/main/summarize", json={}, headers=SAY_H)
        self.assertEqual(r.status_code, 422)                                       # 確かめていない行を、要約のためにも送らない
        self.assertEqual(r.json()["message"], console_app.STOP_REASONS["needs_label"])



class MainMemoryTest(MainLineTest):
    """本線の会話：本物の記憶の置き場（REAL の印）。候補 → 人が S0・S1 で覚える → どのシェルにも渡る。捨てる・訂正・取り消し。"""

    def setUp(self):
        super().setUp()
        from ruka_core import memory as rmem
        self.rmem = rmem
        self.store = self.tmp / "realmem"
        (self.store / "m").mkdir(parents=True)
        (self.store / chat.REAL_MARK).write_text(json.dumps({"scope": "main", "max_sensitivity": "S1"}), encoding="utf-8")
        info = chat.load_session("main")
        info["memory_store"] = str(self.store)
        chat._write_json(chat.session_dir("main") / "session.json", info)

    def mem(self, path, body):
        return self.client.post(f"/ruka-console/api/chats/main/memory/{path}", json=body, headers=SAY_H)

    def test_real_store_only_for_main(self):
        with self.assertRaises(chat.ChatError):
            chat.new_session("plain2", pack="none", memory_store=self.store)     # 本線でない会話には使えない
        chat.new_session("main-b", pack="none", kind="main", memory_store=self.store)

    def test_candidate_promote_and_pass_to_every_shell(self):
        self.reply = "やほ！\n\n記憶の候補：\n- 種類: 事実\n- 内容: るかの名前は、つーちゃと二人で決めた\n- 札: 名前"
        self.assertEqual(self.post("main", {"text": "名前の話しよ", "key": "key-mem-0001"}).status_code, 200)
        m = self.client.get("/ruka-console/api/chats/main/memory", headers=H).json()
        self.assertEqual(len(m["candidates"]), 1)
        cid = m["candidates"][0]["cid"]
        self.assertEqual(self.mem("promote", {"cid": cid, "sensitivity": "S2"}).status_code, 400)   # S2 は付けられない
        self.assertEqual(self.mem("promote", {"cid": cid, "sensitivity": "S1"}).status_code, 200)
        m = self.client.get("/ruka-console/api/chats/main/memory", headers=H).json()
        self.assertEqual((len(m["candidates"]), len(m["memories"])), (0, 1))
        mid = m["memories"][0]["id"]
        self.reply = "うん"
        self.post("main", {"text": "名前って誰が決めたっけ", "key": "key-mem-0002"})
        self.assertIn("二人で決めた", self.calls[-1][0])                         # 記憶は system に（今のシェル）
        self.client.post("/ruka-console/api/chats/main/label", json={"sensitivity": "S1"}, headers=SAY_H)
        self.assertEqual(self.sw("mock-keigo").status_code, 200)
        self.assertEqual(self.post("main", {"text": "名前の由来は？", "key": "key-mem-0004"}).status_code, 200)
        self.assertIn("二人で決めた", self.calls[-1][0])                         # 替えたシェルにも同じ記憶
        self.assertEqual(self.mem("correct", {"id": mid, "statement": "るかの名前は、つーちゃの提案でるかが候補を出し、二人で決めた"}).status_code, 200)
        self.assertEqual(self.mem("retract", {"id": mid}).status_code, 200)
        self.assertEqual(self.client.get("/ruka-console/api/chats/main/memory", headers=H).json()["memories"], [])

    def test_discard_keeps_file(self):
        c = self.rmem.propose(self.store, {"kind": "事実", "statement": "テスト"}, {"type": "test", "ref": "main#1"}, by="るか（作業）")
        self.assertEqual(self.mem("discard", {"cid": c["cid"]}).status_code, 200)
        self.assertTrue((self.store / "candidates" / "discarded" / f"{c['cid']}.json").is_file())
        self.assertEqual(self.mem("discard", {"cid": "c-zzzz"}).status_code, 400)

    def test_s2_memory_not_sent(self):
        c = self.rmem.propose(self.store, {"kind": "事実", "statement": "ひみつの話", "when": "ひみつ"}, {"type": "test", "ref": "main#1"}, by="るか（作業）")
        self.rmem.promote(self.store, c["cid"], "つーちゃ", "S2")                  # コマンドで S2 にしても
        self.post("main", {"text": "ひみつの話", "key": "key-mem-0101"})
        self.assertNotIn("ひみつの話（", self.calls[-1][0])                       # T2 の送り先には渡らない



class MainTopicRequestTest(MainLineTest):
    """本線の会話：話題（承認したプロジェクトのハブ）の資料を付ける・作業の依頼案を依頼の箱へ渡す。"""

    def setUp(self):
        super().setUp()
        base = self.tmp / "hubs"
        hub = base / "テスト PJ"
        (hub / "docs/00_overview").mkdir(parents=True)
        (hub / "docs/00_overview/現在地と計画.md").write_text(
            "---\nlast_updated: 2026-12-16\nverified: 2026-12-16\n---\n# 現在地\n次はログイン画面。\n", encoding="utf-8")
        (base / "ひみつPJ").mkdir()
        p = mock.patch.dict(os.environ, {"RUKA_MAIN_HUBS": str(base)})
        p.start()
        self.addCleanup(p.stop)
        a = json.loads((self.tmp / "console" / "allow.json").read_text(encoding="utf-8"))
        a["main_projects"] = ["テスト PJ"]
        (self.tmp / "console" / "allow.json").write_text(json.dumps(a), encoding="utf-8")

    def topic(self, name):
        return self.client.post("/ruka-console/api/chats/main/topic", json={"topic": name}, headers=SAY_H)

    def test_topic_attaches_pack_only_when_approved(self):
        self.assertEqual(self.topic("ひみつPJ").status_code, 400)                    # 承認の一覧に無い
        self.assertEqual(self.topic("../x").status_code, 400)
        self.assertEqual(self.topic("テスト PJ").status_code, 200)
        ts = self.client.get("/ruka-console/api/chats/main/topics", headers=H).json()
        self.assertEqual(ts, [{"name": "テスト PJ", "current": True}])
        self.assertEqual(self.post("main", {"text": "今どこ？", "key": "key-tp-0001"}).status_code, 200)
        self.assertIn("次はログイン画面", self.calls[-1][0])                         # mock は project_ok の関所を通る
        self.assertIn("作業の頼み方", self.calls[-1][0])
        self.assertEqual(self.topic("").status_code, 200)
        self.post("main", {"text": "雑談", "key": "key-tp-0002"})
        self.assertNotIn("次はログイン画面", self.calls[-1][0])                      # 外したら付かない

    def test_topic_needs_project_ok_for_real_shells(self):
        chat.set_topic("main", "テスト PJ", by="テスト")
        self.assertEqual(chat.send_check("main", "mock"), None)
        from ruka_core import context as rctx
        pol = rctx.load_policy()
        t = dict(pol["targets"]["claude-cli"], enabled=True, verified=True, isolation_verified=True)
        with mock.patch.object(chat.adapters, "check_send", lambda *a, **k: None), \
             mock.patch.object(chat, "_target", lambda pol_, name: t):
            self.assertEqual(chat.send_check("main", "claude-cli"), "not_approved")   # project_ok が無い口には付けない

    def test_request_box(self):
        self.reply = "やっとくね。\n\n作業の依頼案：Console の文字を大きくする。なぜ：読みにくいから。終わりの形：iPhone で読める"
        self.assertEqual(self.post("main", {"text": "文字小さい", "key": "key-rq-0001"}).status_code, 200)
        d = self.client.get("/ruka-console/api/chats/main", headers=H).json()
        pr = [p for p in d["proposals"] if p["kind"] == "作業の依頼案"]
        self.assertEqual(len(pr), 1)
        r = self.client.post("/ruka-console/api/chats/main/requests", json={"seq": pr[0]["seq"], "index": 0}, headers=SAY_H)
        self.assertEqual(r.status_code, 200)
        rows = (self.tmp / "console" / "requests.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(rows), 1)
        self.assertIn("文字を大きく", json.loads(rows[0])["text"])
        again = self.client.post("/ruka-console/api/chats/main/requests", json={"seq": pr[0]["seq"], "index": 0}, headers=SAY_H)
        self.assertTrue(again.json().get("already"))                                  # 二重に入れない
        self.assertEqual(self.client.post("/ruka-console/api/chats/main/requests", json={"seq": 999, "index": 0}, headers=SAY_H).status_code, 404)
        d = self.client.get("/ruka-console/api/chats/main", headers=H).json()
        self.assertEqual(d["handed"], [[pr[0]["seq"], 0, "依頼-0001"]])

    def test_auto_hand_only_on_explicit_request(self):
        self.reply = "うん。\n\n作業の依頼案：ちらつきを直す。"
        r = self.post("main", {"text": "ちらつき気になるね", "key": "key-ah-0001"})         # 頼んでいない
        self.assertNotIn("handed", r.json())
        self.assertFalse((self.tmp / "console" / "requests.jsonl").exists())
        self.reply = "おけ！\n\n作業の依頼案：ちらつきを直す。終わりの形：iPhone でちらつかない"
        r = self.post("main", {"text": "それ作業のるかに頼んで", "key": "key-ah-0002"})
        self.assertEqual(r.json()["handed"], ["依頼-0001"])
        r = self.post("main", {"text": "依頼して", "key": "key-ah-0003"})                    # 2 件目は 2 番
        self.assertEqual(r.json()["handed"], ["依頼-0002"])
        self.reply = "作業の依頼案：資料に書いてあったので頼みます。依頼してください"
        r = self.post("main", {"text": "資料どう？", "key": "key-ah-0004"})                  # 返事の中の「依頼して」では渡さない
        self.assertNotIn("handed", r.json())
        rows = (self.tmp / "console" / "requests.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(x)["no"] for x in rows], ["依頼-0001", "依頼-0002"])


    def test_auto_all_projects_with_exclude(self):
        base = self.tmp / "hubs"
        (base / "もう一つ" / "docs").mkdir(parents=True)
        (base / ".hidden" / "docs").mkdir(parents=True)
        (base / "docs なし").mkdir()
        a = json.loads((self.tmp / "console" / "allow.json").read_text(encoding="utf-8"))
        a["main_projects"] = ["*"]
        a["main_projects_exclude"] = ["もう一つ"]
        (self.tmp / "console" / "allow.json").write_text(json.dumps(a), encoding="utf-8")
        self.assertEqual(console_app.main_projects(), ["テスト PJ"])
        a["main_projects_exclude"] = []
        (self.tmp / "console" / "allow.json").write_text(json.dumps(a), encoding="utf-8")
        self.assertEqual(sorted(console_app.main_projects()), sorted(["テスト PJ", "もう一つ"]))   # 隠し・docs の無いものは入らない



class ExplicitRequestTest(unittest.TestCase):
    """自動で依頼の箱に入れる言い方（つーちゃ本人の発言だけ）。相談・打ち消し・引用では入れない。"""

    def test_cases(self):
        yes = ["それ作業のるかに頼んで", "依頼して", "発行して", "これ実装してほしい", "ここ直してほしい", "改修してくれる？",
               "ログイン画面作ってほしいな", "対応お願い", "調べてもらえる？", "修正よろしく",
               "コレはじゃまになるので消してもらおうかな", "メニューは上に吸着していてほしいかな",
               "おｋ、それでいこう", "その案で進めて", "じゃあ進めて"]
        no = ["実装してほしい機能について相談したい", "まだ頼まないで", "依頼しなくていいよ", "直さなくていい",
              "「直してほしい」みたいな言い方を判定したい", "ちらつき気になるね", "依頼見て", "どう思う？", "それはいらない",
              "それでいこうか相談したい", "まだ進めないで"]
        for t in yes:
            self.assertTrue(console_app.explicit_request(t), t)
        for t in no:
            self.assertFalse(console_app.explicit_request(t), t)
