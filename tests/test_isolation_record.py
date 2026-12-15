"""隔離の確認の記録と、変わったら確かめ直し（承認の 5）。Claude の口の設定（2026-12-13 の公式の調べ）。"""
import json
import subprocess
from unittest import mock

from ruka_core import adapters, isolation
from tests.helpers import ROOT, NoOutsideTestCase


def verified(policy, name):
    t = json.loads(json.dumps(policy["targets"][name]))
    t.update(enabled=True, verified=True, isolation_verified=True)
    t["isolation_record"] = {"囲いの設定の sha256": isolation.profile_sha256(policy, t),
                             "口の設定の sha256": isolation.adapter_sha256(t)}
    return t


class DriftTest(NoOutsideTestCase):
    def setUp(self):
        super().setUp()
        self.pol = json.loads((ROOT / "policy" / "policy.json").read_text(encoding="utf-8"))

    def test_matching_record_passes(self):
        t = verified(self.pol, "claude-cli")
        adapters.check_send("claude-cli", t, True, self.pol)

    def test_missing_record_is_refused(self):
        t = verified(self.pol, "claude-cli")
        t.pop("isolation_record")
        with self.assertRaises(adapters.NotApproved) as cm:
            adapters.check_send("claude-cli", t, True, self.pol)
        self.assertIn("記録", str(cm.exception))

    def test_changed_sandbox_list_is_refused(self):
        t = verified(self.pol, "claude-cli")
        pol2 = json.loads(json.dumps(self.pol))
        pol2["sandbox_deny_common"] = pol2["sandbox_deny_common"][:-1]          # 拒む道を 1 つ減らした
        with self.assertRaises(adapters.NotApproved) as cm:
            adapters.check_send("claude-cli", t, True, pol2)
        self.assertIn("囲い", str(cm.exception))

    def test_changed_argv_is_refused(self):
        t = verified(self.pol, "claude-cli")
        t["argv"] = [a for a in t["argv"] if a != "--strict-mcp-config"]        # 設定を 1 つ外した
        with self.assertRaises(adapters.NotApproved) as cm:
            adapters.check_send("claude-cli", t, True, self.pol)
        self.assertIn("口の設定", str(cm.exception))

    def test_cli_version_drift(self):
        t = {"isolation_record": {"CLI の版": "2.1.326 (Claude Code)"}}
        self.assertIsNone(isolation.cli_version_drift(t, "2.1.326 (Claude Code)"))
        self.assertIn("版", isolation.cli_version_drift(t, "2.1.340 (Claude Code)"))

    def test_record_fields(self):
        t = self.pol["targets"]["claude-cli"]
        with mock.patch("subprocess.run", side_effect=[subprocess.CompletedProcess([], 0, "2.1.326 (Claude Code)\n", ""),
                                                       subprocess.CompletedProcess([], 0, "abc123\n", "")]):
            rec = isolation.record(self.pol, t, ROOT, "canary-1", "/usr/bin/claude")
        self.assertEqual(set(rec), {"CLI の版", "囲いの設定の sha256", "口の設定の sha256", "口のコミット",
                                    "カナリアの run_id", "確かめた日時"})
        self.assertEqual((rec["CLI の版"], rec["口のコミット"], rec["カナリアの run_id"]),
                         ("2.1.326 (Claude Code)", "abc123", "canary-1"))
        self.assertEqual(len(rec["囲いの設定の sha256"]), 64)


class ClaudeTargetConfigTest(NoOutsideTestCase):
    """公式の資料（2026-12-13）で確かめた切り方が、C1 の口に入っているか。"""

    def setUp(self):
        super().setUp()
        self.t = json.loads((ROOT / "policy" / "policy.json").read_text(encoding="utf-8"))["targets"]["claude-cli"]

    def test_hooks_connectors_memory_skills_mcp_tools_are_cut(self):
        argv = self.t["argv"]
        settings = json.loads(argv[argv.index("--settings") + 1])
        self.assertIs(settings["disableAllHooks"], True)
        self.assertIs(settings["disableClaudeAiConnectors"], True)
        self.assertIs(settings["autoMemoryEnabled"], False)
        self.assertIs(settings["syncClaudeAiSkills"], False)
        for flag in ("--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence"):
            self.assertIn(flag, argv)
        self.assertEqual(argv[argv.index("--tools") + 1], "")
        dis = argv[argv.index("--disallowedTools") + 1: argv.index("--disallowedTools") + 3]
        self.assertEqual(dis, ["Skill", "mcp__*"])
        env = self.t["env_set"]
        self.assertEqual((env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"], env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"],
                          env["ENABLE_CLAUDEAI_MCP_SERVERS"]), ("1", "1", "false"))
        self.assertFalse(self.t["enabled"])
        self.assertFalse(self.t["isolation_verified"])

    def test_env_set_is_passed_but_secrets_are_refused(self):
        from pathlib import Path
        env = adapters.build_env({"env_set": {"CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1"}}, Path("/tmp"))
        self.assertEqual(env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"], "1")
        for bad in ({"ANTHROPIC_API_KEY": "x"}, {"X": "sk-" + "Ab1" * 10}, {"Y": 1}):
            with self.assertRaises(adapters.NotApproved):
                adapters.build_env({"env_set": bad}, Path("/tmp"))


class VersionArgv0Test(NoOutsideTestCase):
    """版を読むコマンドを口ごとに指定できる（ai-ask は --version が無い）。"""

    def test_policy_points_version_to_real_cli(self):
        import json
        from pathlib import Path
        p = json.loads((Path(__file__).resolve().parents[1] / "policy" / "policy.json").read_text(encoding="utf-8"))
        self.assertEqual(p["targets"]["gemini-api"]["version_argv0"], "llm")
        self.assertEqual(p["targets"]["gpt-cli"]["version_argv0"], "codex")

    def test_adapter_reads_version_from_version_argv0(self):
        from unittest import mock
        from ruka_core import adapters, isolation
        target = {"adapter": "command", "argv": ["ai-ask", "gemini"], "version_argv0": "llm", "system_mode": "prepend",
                  "isolation_record": {"CLI の版": "llm, version 0.38"}}
        seen = []
        def fake_version(argv0, timeout=30):
            seen.append(argv0)
            return "llm, version 0.39"
        with mock.patch.object(isolation, "cli_version", fake_version):
            with self.assertRaises(adapters.NotApproved):
                adapters.make_adapter(target, {"targets": {}}).ask("s", "u")
        self.assertEqual(seen, ["llm"])


class CliVersionPathTest(NoOutsideTestCase):
    """#!/usr/bin/env node の CLI（codex）でも、PATH が短い（launchd）ときに版が読める：CLI の置き場を PATH の先頭に足して呼ぶ。"""

    def test_cli_dir_is_prepended_to_path(self):
        import os
        seen = {}

        def fake_run(argv, **k):
            seen["argv"], seen["path"] = argv, k["env"]["PATH"]
            return subprocess.CompletedProcess(argv, 0, "codex-cli 9.9.9\n", "")
        with mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}), mock.patch("subprocess.run", fake_run):
            self.assertEqual(isolation.cli_version("/opt/x/bin/codex"), "codex-cli 9.9.9")
        self.assertEqual(seen["argv"], ["/opt/x/bin/codex", "--version"])
        self.assertEqual(seen["path"], "/opt/x/bin:/usr/bin:/bin")

    def test_relative_name_keeps_env(self):
        seen = {}

        def fake_run(argv, **k):
            seen["env"] = k.get("env")
            return subprocess.CompletedProcess(argv, 0, "llm, version 0.38\n", "")
        with mock.patch("subprocess.run", fake_run):
            self.assertEqual(isolation.cli_version("llm"), "llm, version 0.38")
        self.assertIsNone(seen["env"])

    def test_unreadable_is_question_mark(self):
        for err in (FileNotFoundError(), subprocess.TimeoutExpired("x", 1)):
            with mock.patch("subprocess.run", side_effect=err):
                self.assertEqual(isolation.cli_version("/nope/codex"), "?")
        with mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 127, "", "env: node: No such file")):
            self.assertEqual(isolation.cli_version("/nope/codex"), "?")


class AccountExceptionScopeTest(NoOutsideTestCase):
    def test_exception_targets_are_the_approved_two(self):
        from ruka_core import canarycli
        self.assertEqual(canarycli.ACCOUNT_EXCEPTION_TARGETS, ("claude-cli", "claude-opus55-med"))
