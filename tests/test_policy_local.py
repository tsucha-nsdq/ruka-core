"""RUKA_POLICY_LOCAL：policy.json の外から、承認の印だけを重ねる（常駐用）。"""
import contextlib
import io
import json
import os
from unittest import mock

from ruka_core import adapters, context, isolation
from tests.helpers import ROOT, NoOutsideTestCase


class PolicyLocalTest(NoOutsideTestCase):
    def write(self, data, mode=0o600):
        p = self.tmp / "local.json"
        p.write_text(json.dumps(data), encoding="utf-8")
        p.chmod(mode)
        return p

    def load(self, p):
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"RUKA_POLICY_LOCAL": str(p)}), contextlib.redirect_stderr(err):
            return context.load_policy(ROOT), err.getvalue()

    def test_unset_keeps_repo_policy_closed(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("RUKA_POLICY_LOCAL", None)
            pol = context.load_policy(ROOT)
        self.assertFalse(pol["targets"]["ollama-qwen3"]["enabled"])
        self.assertFalse(pol["targets"]["claude-cli"]["enabled"])

    def test_overlay_opens_target(self):
        p = self.write({"targets": {"ollama-qwen3": {"enabled": True, "project_ok": True}}})
        pol, err = self.load(p)
        t = pol["targets"]["ollama-qwen3"]
        self.assertTrue(t["enabled"] and t["project_ok"])
        self.assertEqual(err, "")
        adapters.check_send("ollama-qwen3", t, True, pol)           # verified はファイルの側で true のまま

    def test_disallowed_keys_and_new_targets_are_ignored(self):
        p = self.write({"extra": 1, "targets": {
            "ollama-qwen3": {"enabled": True, "url": "http://example.invalid/", "argv": ["x"], "sandbox": {}, "tier": "T0"},
            "claude-cli": {"enabled": "yes", "isolation_record": "x"},        # 型が違うものも重ねない
            "brand-new": {"enabled": True, "adapter": "command"}}})
        pol, err = self.load(p)
        base = json.loads((ROOT / "policy" / "policy.json").read_text(encoding="utf-8"))
        t = pol["targets"]["ollama-qwen3"]
        self.assertTrue(t["enabled"])
        self.assertEqual(t["url"], base["targets"]["ollama-qwen3"]["url"])
        self.assertNotIn("argv", t)
        self.assertNotIn("brand-new", pol["targets"])
        self.assertEqual(pol["targets"]["claude-cli"], base["targets"]["claude-cli"])
        self.assertNotIn("extra", pol)
        for word in ("'extra'", "url", "argv", "sandbox", "tier", "'brand-new'", "claude-cli.enabled", "claude-cli.isolation_record"):
            self.assertIn(word, err)

    def test_not_0600_is_refused(self):
        for mode in (0o644, 0o640, 0o660, 0o400):
            p = self.write({"targets": {"ollama-qwen3": {"enabled": True}}}, mode)
            with self.assertRaises(context.PolicyLocalError, msg=oct(mode)):
                self.load(p)
            p.chmod(0o600)

    def test_missing_and_broken_are_refused(self):
        with self.assertRaises(context.PolicyLocalError):
            self.load(self.tmp / "nothing.json")
        p = self.tmp / "bad.json"
        p.write_text("{", encoding="utf-8")
        p.chmod(0o600)
        with self.assertRaises(context.PolicyLocalError):
            self.load(p)

    def test_drift_still_stops_after_overlay(self):
        base = context.load_policy(ROOT)
        t = json.loads(json.dumps(base["targets"]["claude-cli"]))
        t.update(enabled=True, verified=True, isolation_verified=True)
        rec = {"囲いの設定の sha256": isolation.profile_sha256(base, t), "口の設定の sha256": isolation.adapter_sha256(t)}
        good = {"targets": {"claude-cli": {"enabled": True, "verified": True, "isolation_verified": True, "isolation_record": rec}}}
        pol, _ = self.load(self.write(good))
        adapters.check_send("claude-cli", pol["targets"]["claude-cli"], True, pol)      # 記録と合えば通る
        bad = json.loads(json.dumps(good))
        bad["targets"]["claude-cli"]["isolation_record"]["口の設定の sha256"] = "0" * 64
        pol, _ = self.load(self.write(bad))
        with self.assertRaises(adapters.NotApproved) as cm:
            adapters.check_send("claude-cli", pol["targets"]["claude-cli"], True, pol)
        self.assertIn("口の設定", str(cm.exception))
