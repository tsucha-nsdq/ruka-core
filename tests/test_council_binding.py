"""Suzune の承認を中身に結びつけて、使い回し・承認後の変更・期限切れを防ぐ（binding）。偽の Suzune と一時フォルダだけ。"""
import json
import os
import stat
from datetime import timedelta
from unittest import mock

from ruka_core import council, councilcli
from tests.helpers import ROOT, NoOutsideTestCase
from tests.test_council import FakeSuzune, opt, reply_json


class BindingTest(NoOutsideTestCase):
    def setUp(self):
        super().setUp()
        env = {"RUKA_COUNCIL_STATE": str(self.tmp / "state"), "RUKA_SUZUNE_CMD": "node '/p q/cli.js'"}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        self.root = self.copy_root()

    def new(self, aid="t1", **kw):
        return council.new_agenda(self.root, aid, "どちらの案か", ["gpt=mock", "gem=mock-keigo"], **kw)

    def approve(self, aid="t1", rid="r-1", **kw):
        return council.approve(aid, "つーちゃ", via="suzune", runner=FakeSuzune(reply_json(rid=rid)), root=self.root, **kw)

    def ask(self, aid="t1"):
        return council.ask_round(self.root, aid, 1)

    def set_policy(self, fn):
        p = self.root / "policy/policy.json"
        pol = json.loads(p.read_text(encoding="utf-8"))
        fn(pol)
        p.write_text(json.dumps(pol), encoding="utf-8")

    def test_binding_recorded_and_body_head(self):
        d = self.new()
        fake = FakeSuzune(reply_json())
        rec = council.approve("t1", "つーちゃ", via="suzune", runner=fake, root=self.root)
        b = rec["binding"]
        for k in ("digest", "expires_at", "nonce", "participants", "limits", "materials"):
            self.assertIn(k, b)
        self.assertEqual(len(b["digest"]), 64)
        self.assertEqual(len(b["nonce"]), 32)
        self.assertEqual([p["name"] for p in b["participants"]], ["gpt", "gem"])
        self.assertEqual(b["limits"]["max_yen"], 100)
        body = opt(fake.calls[0][0], "--body")
        self.assertTrue(body.startswith(f"結びつけ：{b['digest'][:16]}・有効期限 {b['expires_at']}・参加 gpt="), body)
        self.assertIn("・予算 100 円・資料 0 件", body.splitlines()[0])
        self.assertLessEqual(len(body), 2000)
        self.assertEqual(json.loads((d / "approval.json").read_text(encoding="utf-8"))["binding"]["digest"], b["digest"])
        used = (self.tmp / "state" / "suzune-used.jsonl")
        self.assertEqual(stat.S_IMODE(used.stat().st_mode), 0o600)
        row = json.loads(used.read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual((row["reply_id"], row["agenda_id"], row["digest"]), ("r-123", "t1", b["digest"]))
        self.assertEqual(len(self.ask()), 2)       # 結びつけが合っていれば普通に呼べる

    def test_nonce_differs_every_time(self):
        self.new("t1")
        self.new("t2")
        a = self.approve("t1", "r-1")["binding"]
        b = self.approve("t1", "r-2")["binding"]      # 同じ議題を承認し直しても
        c = self.approve("t2", "r-3")["binding"]
        self.assertEqual(len({a["nonce"], b["nonce"], c["nonce"]}), 3)
        self.assertEqual(len({a["digest"], b["digest"], c["digest"]}), 3)

    def test_digest_changes_with_each_element(self):
        d = self.new()
        ag = council.load_agenda(d)
        base = council.binding_digest(council.binding_parts(d, ag, self.root, "2026-12-14T00:00:00+09:00", "n"))
        same = council.binding_digest(council.binding_parts(d, ag, self.root, "2026-12-14T00:00:00+09:00", "n"))
        self.assertEqual(base, same)
        def digest(a=ag, exp="2026-12-14T00:00:00+09:00", nonce="n"):
            return council.binding_digest(council.binding_parts(d, a, self.root, exp, nonce))
        self.assertNotEqual(base, digest(exp="2026-12-15T00:00:00+09:00"))
        self.assertNotEqual(base, digest(nonce="m"))
        self.assertNotEqual(base, digest(dict(ag, limits=dict(ag["limits"], max_yen=5))))
        self.assertNotEqual(base, digest(dict(ag, limits=dict(ag["limits"], max_input_chars=9))))
        mat = self.tmp / "m.md"
        mat.write_text("資料", encoding="utf-8")
        ag2 = dict(ag, materials=[str(mat)])
        d2 = digest(ag2)
        self.assertNotEqual(base, d2)
        mat.write_text("資料を変えた", encoding="utf-8")
        self.assertNotEqual(d2, digest(ag2))
        self.set_policy(lambda pol: pol["targets"]["mock"].update(model="別のモデル"))
        self.assertNotEqual(base, digest())

    def test_model_change_after_approval_stops(self):
        self.new()
        self.approve()
        self.set_policy(lambda pol: pol["targets"]["mock"].update(model="別のモデル"))
        with self.assertRaisesRegex(council.CouncilError, "承認のあとで変わった：結びつけ"):
            self.ask()

    def test_material_and_agenda_change_after_approval_stops(self):
        mat = self.tmp / "m.md"
        mat.write_text("資料", encoding="utf-8")
        d = self.new(materials=[str(mat)])
        self.approve()
        mat.write_text("変えた", encoding="utf-8")
        with self.assertRaisesRegex(council.CouncilError, "承認のあとで変わった"):
            self.ask()
        mat.write_text("資料", encoding="utf-8")
        self.assertEqual(len(self.ask()), 2)
        ag = json.loads((d / "agenda.json").read_text(encoding="utf-8"))
        ag["limits"]["max_yen"] = 9999
        (d / "agenda.json").write_text(json.dumps(ag), encoding="utf-8")
        with self.assertRaisesRegex(council.CouncilError, "承認のあとで変わった"):
            council.check_before_call(d, council.load_agenda(d), 1, root=self.root)

    def test_budget_change_stops_even_if_approval_sha_is_patched(self):
        d = self.new()
        self.approve()
        ag = json.loads((d / "agenda.json").read_text(encoding="utf-8"))
        ag["limits"]["max_yen"] = 9999
        (d / "agenda.json").write_text(json.dumps(ag), encoding="utf-8")
        ap = json.loads((d / "approval.json").read_text(encoding="utf-8"))
        ap["agenda_sha256"] = council.sha_file(d / "agenda.json")       # 記録を合わせても結びつけが違う
        (d / "approval.json").write_text(json.dumps(ap), encoding="utf-8")
        with self.assertRaisesRegex(council.CouncilError, "結びつけ"):
            self.ask()

    def test_expired_stops(self):
        d = self.new()
        self.approve(valid_hours=2)
        self.assertEqual(len(self.ask()), 2)
        later = council.now_dt() + timedelta(hours=3)
        with mock.patch.object(council, "now_dt", return_value=later):
            with self.assertRaisesRegex(council.CouncilError, "有効期限が切れた"):
                council.check_before_call(d, council.load_agenda(d), 2, root=self.root)
            self.assertIn("有効期限が切れた", council.status("t1", self.root)["approval"])

    def test_valid_hours_limits(self):
        self.new()
        for bad in (0, -1, 169):
            fake = FakeSuzune(reply_json())
            with self.assertRaisesRegex(council.CouncilError, "valid-hours"):
                self.approve(valid_hours=bad)
            self.assertEqual(fake.calls, [])
        rec = self.approve(valid_hours=168)
        left = council.parse_expiry(rec["binding"]["expires_at"]) - council.now_dt()
        self.assertGreater(left, timedelta(hours=167))
        rec = self.approve(rid="r-9")
        left = council.parse_expiry(rec["binding"]["expires_at"]) - council.now_dt()
        self.assertLess(left, timedelta(hours=24, minutes=1))

    def test_cli_valid_hours(self):
        self.new()
        base = ["--root", str(self.root), "approve", "t1", "--by", "つーちゃ", "--via", "suzune"]
        with mock.patch.object(council, "run_suzune", FakeSuzune(reply_json())):
            self.assertEqual(councilcli.main(base + ["--valid-hours", "999"]), 2)
            self.assertEqual(councilcli.main(base + ["--valid-hours", "48"]), 0)

    def test_same_reply_id_cannot_be_reused(self):
        d1 = self.new("t1")
        self.new("t2")
        self.approve("t1", "r-1")
        with self.assertRaisesRegex(council.CouncilError, "使用済み"):       # 別の議題
            self.approve("t2", "r-1")
        self.assertFalse((council.agenda_dir("t2") / "approval.json").exists())
        with self.assertRaisesRegex(council.CouncilError, "使用済み"):       # 同じ議題の承認し直し
            self.approve("t1", "r-1")
        self.assertEqual(len(council.read_used()), 1)
        self.approve("t2", "r-2")
        self.assertTrue(d1.exists())

    def test_tampered_reply_id_in_approval_json_stops(self):
        d = self.new("t1")
        self.new("t2")
        self.approve("t1", "r-1")
        self.approve("t2", "r-2")
        ap = json.loads((d / "approval.json").read_text(encoding="utf-8"))
        ap["suzune"]["id"] = "r-2"          # 別の承認の返事 id を貼る
        (d / "approval.json").write_text(json.dumps(ap), encoding="utf-8")
        with self.assertRaisesRegex(council.CouncilError, "使用済みの記録"):
            self.ask("t1")
        ap["suzune"]["id"] = "r-never"
        (d / "approval.json").write_text(json.dumps(ap), encoding="utf-8")
        with self.assertRaisesRegex(council.CouncilError, "使用済みの記録"):
            self.ask("t1")

    def test_hand_written_suzune_approval_without_binding_stops(self):
        d = self.new()
        self.approve()
        ap = json.loads((d / "approval.json").read_text(encoding="utf-8"))
        del ap["binding"]
        (d / "approval.json").write_text(json.dumps(ap), encoding="utf-8")
        with self.assertRaisesRegex(council.CouncilError, "結びつけ"):
            self.ask()

    def test_changed_while_waiting_for_suzune_refuses_and_records_nothing(self):
        d = self.new()
        def runner(argv, timeout):
            ag = json.loads((d / "agenda.json").read_text(encoding="utf-8"))
            ag["limits"]["max_yen"] = 1
            (d / "agenda.json").write_text(json.dumps(ag), encoding="utf-8")
            return 0, reply_json() + "\n"
        with self.assertRaisesRegex(council.CouncilError, "変わった"):
            council.approve("t1", "つーちゃ", via="suzune", runner=runner, root=self.root)
        self.assertFalse((d / "approval.json").exists())
        self.assertEqual(council.read_used(), [])

    def test_named_only_unaffected(self):
        self.new()
        rec = council.approve("t1", "つーちゃ", root=self.root)
        self.assertNotIn("binding", rec)
        self.assertEqual(len(self.ask()), 2)

    def test_status_shows_binding(self):
        self.new()
        rec = self.approve()
        s = council.status("t1", self.root)
        self.assertEqual(s["binding"]["digest"], rec["binding"]["digest"])
        self.assertIn(f"結びつけ {rec['binding']['digest'][:16]}", s["approval"])
        self.assertIn("有効期限", s["approval"])
        self.assertIn("残り ", s["approval"])
        self.assertGreater(s["binding"]["remaining_seconds"], 23 * 3600)

    def add_items(self, d):
        with (d / "decisions.md").open("a", encoding="utf-8") as f:
            f.write("\n1. 案その一\n2. 案その二\n")

    def test_decide_body_binding_and_reuse(self):
        d = self.new()
        self.add_items(d)
        fake = FakeSuzune(reply_json(rid="r-5"))
        council.decide("t1", 1, "つーちゃ", via="suzune", runner=fake, root=self.root)
        body = opt(fake.calls[0][0], "--body")
        sha = council.hashlib.sha256("1. 案その一".encode("utf-8")).hexdigest()
        self.assertTrue(body.startswith("結びつけ：決めごと 1 の sha256 " + sha[:16]))
        self.assertIn("議題の結びつけ", body.splitlines()[0])
        self.assertLessEqual(len(body), 2000)
        row = council.read_used()[0]
        self.assertEqual((row["reply_id"], row["agenda_id"], row["decision"], row["decision_sha256"]), ("r-5", "t1", 1, sha))
        with self.assertRaisesRegex(council.CouncilError, "使用済み"):       # 別の決めごとに同じ返事
            council.decide("t1", 2, "つーちゃ", via="suzune", runner=FakeSuzune(reply_json(rid="r-5")), root=self.root)
        with self.assertRaisesRegex(council.CouncilError, "使用済み"):       # 承認にも使えない
            self.approve("t1", "r-5")
        self.assertEqual([x["approved"] for x in council.status("t1", self.root)["decisions"]], [True, False])

    def test_approve_reply_cannot_be_reused_for_decide(self):
        d = self.new()
        self.add_items(d)
        self.approve("t1", "r-7")
        with self.assertRaisesRegex(council.CouncilError, "使用済み"):
            council.decide("t1", 1, "つーちゃ", via="suzune", runner=FakeSuzune(reply_json(rid="r-7")), root=self.root)
        self.assertFalse(council.status("t1", self.root)["decisions"][0]["approved"])

    def test_decide_text_changed_while_waiting_refused(self):
        d = self.new()
        self.add_items(d)
        def runner(argv, timeout):
            (d / "decisions.md").write_text((d / "decisions.md").read_text(encoding="utf-8").replace("案その一", "別の案"),
                                            encoding="utf-8")
            return 0, reply_json(rid="r-8") + "\n"
        with self.assertRaisesRegex(council.CouncilError, "変わった"):
            council.decide("t1", 1, "つーちゃ", via="suzune", runner=runner, root=self.root)
        self.assertEqual(council.read_used(), [])
