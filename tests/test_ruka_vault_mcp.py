"""ruka-vault（読むだけの MCP サーバー）のテスト。サーバーを本物の子プロセスで起動して、標準入出力で確かめる。"""
import filecmp
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PLUGIN = REPO / "plugins/ruka-vault"
SERVER = PLUGIN / "server/ruka_vault_mcp.py"
BUILD = REPO / "tools/build-ruka-vault-plugin"
PY = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable


class VaultMcpTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ruka-vault-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.hub = self.tmp / "hub"
        self.hub.mkdir()
        self.put("a.md", "---\ntitle: エー\n---\n\n# 見出しA\nくじらの話。Whale は大きい。\n")
        self.put("b.md", "# 見出しB\n本文B\n%%share:off%%\n秘めごと\n%%share:on%%\n残る行\n")
        self.put("evil.md", "# 悪い\n連絡は taro@corp-mail.jp まで\n")
        self.put("big.md", "# 大\n" + ("あ" * 70000) + "\n")
        self.allow_lines = ["a.md", "b.md", "evil.md", "big.md"]
        self.write_config()

    def put(self, rel, text):
        p = self.hub / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def write_config(self):
        (self.tmp / "dummy.allow").write_text("\n".join(self.allow_lines) + "\n", encoding="utf-8")
        (self.tmp / "config.json").write_text(
            json.dumps({"hub": str(self.hub), "allow": "dummy.allow"}), encoding="utf-8")

    def run_server(self, lines, config=None):
        env = dict(os.environ, HOME=str(self.home))
        raw = "\n".join(l if isinstance(l, str) else json.dumps(l) for l in lines) + "\n"
        r = subprocess.run([PY, str(SERVER), "--config", str(config or self.tmp / "config.json")],
                           input=raw, capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = [json.loads(l) for l in r.stdout.splitlines()]   # 全行が JSON でなければここで落ちる
        self.assertTrue(all(o.get("jsonrpc") == "2.0" for o in out))
        return out, r.stderr

    def call(self, name, arguments=None):
        out, _ = self.run_server([{"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": name, "arguments": arguments or {}}}])
        return out[0]

    def text(self, resp):
        return resp["result"]["content"][0]["text"]

    # --- プロトコル ---
    def test_protocol_flow(self):
        out, _ = self.run_server([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 4, "method": "no/such"},
            "{ここは壊れた JSON",
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "nope"}},
        ])
        self.assertEqual([o["id"] for o in out], [1, 2, 3, 4, None, 5])   # initialized には返事なし
        init = out[0]["result"]
        self.assertEqual(init["protocolVersion"], "2025-03-26")
        self.assertEqual(init["capabilities"], {"tools": {}})
        self.assertLessEqual(len(init["instructions"]), 500)
        self.assertEqual(out[1]["result"], {})
        self.assertEqual(out[3]["error"]["code"], -32601)
        self.assertEqual(out[4]["error"]["code"], -32700)
        self.assertEqual(out[5]["error"]["code"], -32602)

    def test_initialize_default_protocol(self):
        out, _ = self.run_server([{"jsonrpc": "2.0", "id": 1, "method": "initialize"}])
        self.assertEqual(out[0]["result"]["protocolVersion"], "2025-06-18")

    def test_three_read_only_tools(self):
        out, _ = self.run_server([{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}])
        tools = out[0]["result"]["tools"]
        self.assertEqual(sorted(t["name"] for t in tools), ["fetch", "get_manifest", "search"])
        for t in tools:
            self.assertEqual(t["annotations"],
                             {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False})

    # --- 道具 ---
    def test_manifest(self):
        m = json.loads(self.text(self.call("get_manifest")))
        files = {f["path"]: f for f in m["files"]}
        self.assertEqual(sorted(files), ["a.md", "b.md", "big.md"])
        self.assertEqual(files["a.md"]["title"], "エー")
        self.assertEqual(files["b.md"]["title"], "見出しB")
        self.assertEqual(len(files["a.md"]["sha256"]), 64)
        self.assertEqual(m["withheld"], [{"path": "evil.md", "reason": "検査に当たったので出さない"}])
        self.assertNotIn("corp-mail", json.dumps(m, ensure_ascii=False))

    def test_search(self):
        r = json.loads(self.text(self.call("search", {"query": "WHALE"})))
        self.assertEqual([h["path"] for h in r["results"]], ["a.md"])
        self.assertIn("Whale", r["results"][0]["snippet"])
        self.assertEqual(json.loads(self.text(self.call("search", {"query": "taro"})))["count"], 0)   # 検査に当たる資料
        self.assertEqual(json.loads(self.text(self.call("search", {"query": "秘めごと"})))["count"], 0)   # 抜く区間
        capped = json.loads(self.text(self.call("search", {"query": "あ"})))
        self.assertEqual(capped["count"], 20)    # 1 字ずつ当たるので上限で止まる
        self.assertLessEqual(len(capped["results"][0]["snippet"]), 241)

    def test_search_max_20(self):
        self.put("many.md", "# 多\n" + "\n".join("ほげ %d" % i for i in range(50)) + "\n")
        self.allow_lines.append("many.md")
        self.write_config()
        self.assertEqual(json.loads(self.text(self.call("search", {"query": "ほげ"})))["count"], 20)

    def test_fetch_strips_sections(self):
        t = self.text(self.call("fetch", {"path": "b.md"}))
        self.assertIn("残る行", t)
        self.assertNotIn("秘めごと", t)
        self.assertNotIn("%%share", t)

    def test_fetch_truncates(self):
        t = self.text(self.call("fetch", {"path": "big.md"}))
        self.assertIn("ここで切った", t)
        self.assertLess(len(t), 60300)

    def test_fetch_refuses(self):
        for p in ["nowhere.md", "../a.md", "/etc/passwd", str(self.hub / "a.md"), "evil.md", ""]:
            r = self.call("fetch", {"path": p})
            self.assertTrue(r["result"].get("isError"), p)
            self.assertNotIn("corp-mail", self.text(r))
        self.assertTrue(self.call("fetch", {})["result"]["isError"])
        self.assertTrue(self.call("search", {"query": ""})["result"]["isError"])
        self.assertTrue(self.call("search", {"query": 5})["result"]["isError"])

    def test_unclosed_section_is_withheld(self):
        self.put("open.md", "# 閉じない\n%%share:off%%\n中身\n")
        self.allow_lines.append("open.md")
        self.write_config()
        m = json.loads(self.text(self.call("get_manifest")))
        self.assertIn("open.md", [w["path"] for w in m["withheld"]])
        self.assertTrue(self.call("fetch", {"path": "open.md"})["result"]["isError"])

    def test_bad_allow_list_stops_all_tools(self):
        for bad in ["../outside.md", "/etc/hosts", "missing.md", "claude-memory/x.md"]:
            self.allow_lines = ["a.md", bad]
            self.write_config()
            for name, args in [("get_manifest", {}), ("search", {"query": "くじら"}), ("fetch", {"path": "a.md"})]:
                r = self.call(name, args)
                self.assertTrue(r["result"].get("isError"), (bad, name))
                self.assertNotIn("くじら", self.text(r))

    def test_symlink_out_of_hub_stops(self):
        outside = self.tmp / "outside.md"
        outside.write_text("# 外\n", encoding="utf-8")
        os.symlink(outside, self.hub / "link.md")
        self.allow_lines = ["a.md", "link.md"]
        self.write_config()
        self.assertTrue(self.call("get_manifest")["result"]["isError"])

    def test_bad_config(self):
        (self.tmp / "config.json").write_text("{}", encoding="utf-8")
        self.assertTrue(self.call("get_manifest")["result"]["isError"])

    def test_access_log(self):
        self.call("fetch", {"path": "a.md"})
        log = self.home / ".local/state/ruka-vault-mcp/access.log"
        self.assertEqual(stat.S_IMODE(log.stat().st_mode), 0o600)
        text = log.read_text(encoding="utf-8")
        self.assertIn("fetch\ta.md\t1", text)
        self.assertNotIn("くじら", text)

    # --- 同梱のダミー ---
    def test_bundled_dummy_works(self):
        out, _ = self.run_server([{"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": "get_manifest", "arguments": {}}}],
                                 config=PLUGIN / "config.json")
        m = json.loads(out[0]["result"]["content"][0]["text"])
        self.assertEqual([f["path"] for f in m["files"]], ["接続テスト.md"])
        self.assertEqual(m["withheld"], [])

    def test_plugin_files(self):
        pj = json.loads((PLUGIN / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(pj["name"], "ruka-vault")
        mj = json.loads((PLUGIN / "mcp.json").read_text(encoding="utf-8"))
        s = mj["mcpServers"]["ruka-vault"]
        self.assertEqual((s["type"], s["command"]), ("stdio", "/usr/bin/python3"))
        self.assertEqual(s["args"], ["${PLUGIN_ROOT}/server/ruka_vault_mcp.py"])

    # --- vendor ---
    def test_vendor_matches_source(self):
        out = self.tmp / "vendor-build"
        r = subprocess.run([PY, str(BUILD), "--out", str(out)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        built = out / "ruka_core"
        have = PLUGIN / "server/vendor/ruka_core"
        names = sorted(p.name for p in built.iterdir())
        self.assertEqual(names, sorted(p.name for p in have.iterdir() if p.name != "__pycache__"))
        for n in names:
            self.assertTrue(filecmp.cmp(built / n, have / n, shallow=False), f"vendor の {n} が元と違う（build を流す）")

    def test_vendor_does_not_need_repo(self):
        """プラグインのフォルダだけを別の場所に写しても動く（Gen3 にはリポジトリが無い）。"""
        copy = self.tmp / "plugin-copy"
        shutil.copytree(PLUGIN, copy, ignore=shutil.ignore_patterns("__pycache__"))
        env = dict(os.environ, HOME=str(self.home))
        req = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                          "params": {"name": "get_manifest", "arguments": {}}}) + "\n"
        r = subprocess.run([PY, str(copy / "server/ruka_vault_mcp.py")], input=req, capture_output=True,
                           text=True, env=env, cwd=str(copy), timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("isError", json.loads(r.stdout))
        self.assertNotIn("isError", json.loads(r.stdout)["result"])


if __name__ == "__main__":
    unittest.main()


class VaultScopeAllTest(VaultMcpTest):
    """scope: all：ハブの下の Markdown を全部。検査（秘密・ハブの外・記憶など）はそのまま。"""

    def write_config(self):
        (self.tmp / "config.json").write_text(json.dumps({"hub": str(self.hub), "scope": "all"}), encoding="utf-8")

    # 許可リストの誤りで止まる試験は、許可リストを使わないこの設定には当てはまらない（ハブの外のリンクは下の試験で「外す」を見る）
    def test_bad_allow_list_stops_all_tools(self):
        pass

    def test_symlink_out_of_hub_stops(self):
        pass

    def test_all_md_listed_and_checks_still_apply(self):
        self.put("sub/new.md", "# 新しい\n増えた資料\n")
        self.put("sub/note.txt", "md ではない\n")
        self.put(".hidden/x.md", "# 隠し\n")
        self.put("01_CONFIG/claude-memory/m.md", "# 記憶\n")
        outside = self.tmp / "outside.md"
        outside.write_text("# 外\n", encoding="utf-8")
        os.symlink(outside, self.hub / "link.md")
        man = json.loads(self.text(self.call("get_manifest")))
        paths = [f["path"] for f in man["files"]]
        held = [w["path"] for w in man["withheld"]]
        self.assertIn("sub/new.md", paths)                       # 増えた資料も読める（許可リストを書き足さない）
        self.assertNotIn("sub/note.txt", paths + held)
        self.assertNotIn(".hidden/x.md", paths + held)
        self.assertIn("evil.md", held)                          # 秘密の検査に当たれば外す
        self.assertIn("link.md", held)                          # ハブの外を指すシンボリックリンクは外す
        self.assertIn("01_CONFIG/claude-memory/m.md", held)    # 記憶は外す
        self.assertNotIn("taro@", self.text(self.call("get_manifest")))
        self.assertTrue(self.call("fetch", {"path": "link.md"})["result"].get("isError"))
        self.assertIn("増えた資料", self.text(self.call("fetch", {"path": "sub/new.md"})))
