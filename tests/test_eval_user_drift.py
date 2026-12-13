"""評価専用ユーザーの口（isolation_mode: eval-user）の、送る前の確かめ直し（eval-codex の中身・CLI の版）。"""
import hashlib
import json
from unittest import mock

from ruka_core import adapters, isolation
from tests.helpers import ROOT, NoOutsideTestCase


class EvalUserDriftTest(NoOutsideTestCase):
    def setUp(self):
        super().setUp()
        self.bin = self.tmp / "eval-codex"
        self.bin.write_bytes(b"#!/bin/sh\necho v1\n")
        self.t = {"adapter": "command", "isolation_mode": "eval-user", "argv": ["ssh", "x"],
                  "version_argv0": "/opt/homebrew/bin/codex", "isolation_verified": True, "system_mode": "json"}
        self.t["isolation_record"] = {"囲いの設定の sha256": None, "口の設定の sha256": isolation.adapter_sha256(self.t),
                                       "eval-codex の道": str(self.bin), "CLI の版": "codex-cli 1.0",
                                       "eval-codex の sha256": hashlib.sha256(self.bin.read_bytes()).hexdigest()}

    def test_all_match_passes(self):
        self.assertIsNone(isolation.drift({}, self.t))

    def test_sha_differs_stops(self):
        self.bin.write_bytes(b"changed")
        self.assertIn("評価専用ユーザーの実行環境が、確かめたときと違う", isolation.drift({}, self.t))

    def test_unreadable_stops(self):
        self.bin.unlink()
        self.assertIn("読めない", isolation.drift({}, self.t))

    def test_missing_recorded_sha_stops(self):
        del self.t["isolation_record"]["eval-codex の sha256"]
        self.assertIsNotNone(isolation.drift({}, self.t))

    def test_default_path_used_when_not_recorded(self):
        del self.t["isolation_record"]["eval-codex の道"]
        self.assertIn(isolation.EVAL_CODEX_DEFAULT, isolation.drift({}, self.t))

    def test_non_eval_user_not_checked(self):
        t = dict(self.t, isolation_mode="sandbox")
        t["isolation_record"] = dict(t["isolation_record"], **{"口の設定の sha256": isolation.adapter_sha256(t)})
        self.bin.write_bytes(b"changed")
        self.assertIsNone(isolation.drift({}, t))

    def test_version_differs_stops_via_adapter(self):
        seen = []

        def fake_version(argv0, timeout=30):
            seen.append(argv0)
            return "codex-cli 2.0"
        with mock.patch.object(isolation, "cli_version", fake_version):
            with self.assertRaisesRegex(adapters.NotApproved, "評価専用ユーザーの実行環境が、確かめたときと違う"):
                adapters.make_adapter(self.t, {"targets": {}}).ask("s", "u")
        self.assertEqual(seen, ["/opt/homebrew/bin/codex"])
        self.assertIsNone(isolation.cli_version_drift(self.t, "codex-cli 1.0"))

    def test_policy_gpt_user_points_version_to_codex(self):
        p = json.loads((ROOT / "policy" / "policy.json").read_text(encoding="utf-8"))
        self.assertEqual(p["targets"]["gpt-user"]["version_argv0"], "/opt/homebrew/bin/codex")
