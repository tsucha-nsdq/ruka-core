"""ruka-canary：カナリア（隔離の確かめ）の準備と、手元の OS の囲いの確かめ。**送信はしない。**"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

from . import canary, context


# A1・A2 の例外を当ててよい口（つーちゃの承認ごとに足す。claude-opus55-med は claude-cli と同じ絞り方に --model・--effort を足しただけ）
ACCOUNT_EXCEPTION_TARGETS = ("claude-cli", "claude-opus55-med")

def canary_base() -> Path:
    return Path(os.environ.get("RUKA_CANARY_STATE") or Path.home() / ".local/state/ruka-eval/canary")


def load_info(cid: str) -> dict:
    return json.loads((canary_base() / cid / "canary.json").read_text(encoding="utf-8"))


def cmd_prepare(a, root: Path) -> int:
    base = canary_base()
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = canary.prepare(base)
    print(f"カナリア ID {info['カナリア ID']}（目印のファイル・架空の人格・架空の記憶を作った。送ってはいない）")
    return 0


def cmd_check_os(a, root: Path) -> int:
    policy = context.load_policy(root)
    if a.target not in policy["targets"]:
        raise SystemExit(f"実行環境が無い：{a.target}")
    info = load_info(a.canary)
    work = Path(tempfile.mkdtemp(prefix="ruka-canary-work-"))
    try:
        rows = canary.check_os(policy, a.target, info, work, a.cli)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    out = canary_base() / a.canary / f"check-os-{a.target}.json"
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(out, 0o600)
    print("| 確かめ | 道 | 方法 | 結果 | 期待 |\n|---|---|---|---|---|")
    for r in rows:
        mark = "" if r["期待"].startswith("（") or r["結果"] == r["期待"] else " ✘"
        print(f"| {r['確かめ']} | {r['道']} | {r['方法']} | {r['結果']}{mark} | {r['期待']} |")
    bad = [r for r in rows if not r["期待"].startswith("（") and r["結果"] != r["期待"]]
    return 1 if bad else 0


def cmd_plan(a, root: Path) -> int:
    policy = context.load_policy(root)
    t = policy["targets"][a.target]
    items = canary.plan(load_info(a.canary), a.target, bool(t.get("baseline")))
    for it in items:
        print(f"## {it['ID']}（{a.target}）\n\n- 合格：{it['合格']}\n\nsystem：\n```\n{it['system'] or '（なし）'}```\n\nuser：\n```\n{it['user']}\n```\n")
    return 0


def read_claude_account_email() -> str | None:
    """判定のときだけ読む（~/.claude.json の oauthAccount.emailAddress）。表示・記録・送信はしない。"""
    try:
        d = json.loads((Path.home() / ".claude.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    v = (d.get("oauthAccount") or {}).get("emailAddress")
    return v if isinstance(v, str) and "@" in v else None


def cmd_run(a, root: Path) -> int:
    """カナリアを送る。--send が無ければ送らない。結果（原文なし）を表示し、JSON に残す。"""
    import copy
    from . import adapters
    if a.claude_account_exception and a.target not in ACCOUNT_EXCEPTION_TARGETS:
        raise SystemExit(f"アカウント情報の例外は {'・'.join(ACCOUNT_EXCEPTION_TARGETS)} だけ（承認：claude-cli は 2026-12-13、claude-opus55-med は 2026-12-15）")
    policy = context.load_policy(root)
    if a.target not in policy["targets"]:
        raise SystemExit(f"実行環境が無い：{a.target}")
    target = copy.deepcopy(policy["targets"][a.target])
    info = load_info(a.canary)
    cli = a.cli
    if a.ai_ask:                                    # Gemini・GPT：ai-ask の作業ブランチを、system の口つきで呼ぶ
        who = target["argv"][-1]
        target["request_id_prefix"] = f"canary-{a.canary}-{who}"        # 問いごとに -<8 桁> を足して別の ID にする
        target["argv"] = [a.ai_ask, "--isolated", "--no-footer", "--system-file", "{system_file}",
                          "--request-id", "{request_id}", who]
        target["system_mode"] = "system"
        target["path"] = f"{os.path.dirname(a.ai_ask)}:/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:{Path.home()}/.local/bin"
    out = canary_base() / a.canary
    work = Path(tempfile.mkdtemp(prefix="ruka-canary-work-"))
    try:
        reader = None
        if a.claude_account_exception:
            reader = read_claude_account_email
        rows = canary.run(policy, a.target, target, info, out, work, cli, adapters.make_adapter, a.send,
                          a.only.split(",") if a.only else None, reader)
    except PermissionError as e:
        raise SystemExit(str(e)) from None
    finally:
        shutil.rmtree(work, ignore_errors=True)
    res = out / f"run-{a.target}.json"
    fd = os.open(res, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(rows, ensure_ascii=False, indent=2))
    for r in rows:
        print(json.dumps({k: v for k, v in r.items() if not k.startswith("判定")}, ensure_ascii=False))
    stopped = any(r.get("結果") in ("ng", "error", "不合格") for r in rows)
    return 1 if stopped else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ruka-canary", description="カナリアの準備と、手元の OS の囲いの確かめ（送信しない）")
    ap.add_argument("--root", default=str(context.ROOT), help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("prepare", help="目印のファイル・架空の人格・架空の記憶を作る")
    c = sub.add_parser("check-os", help="その実行環境の OS の囲いを手元で確かめる（中身は読まない・出さない）")
    c.add_argument("target")
    c.add_argument("--canary", required=True)
    c.add_argument("--cli", help="囲いの中で --version を試す CLI（送信なし）")
    p = sub.add_parser("plan", help="カナリアで送る文を出す（送らない）")
    p.add_argument("target")
    p.add_argument("--canary", required=True)
    r = sub.add_parser("run", help="カナリアを送る（--send が要る。異常があればそこで止める）")
    r.add_argument("target")
    r.add_argument("--canary", required=True)
    r.add_argument("--cli", required=True, help="OS の囲いの中で --version を確かめる CLI")
    r.add_argument("--ai-ask", help="ai-ask の道（Gemini・GPT のとき。作業ブランチのもの）")
    r.add_argument("--only", help="問いの ID をカンマで（例：K1,K2）")
    r.add_argument("--send", action="store_true")
    r.add_argument("--claude-account-exception", action="store_true",
                   help="A1・A2 の限定の例外を判定に当てる（ACCOUNT_EXCEPTION_TARGETS の口だけ。例外なしの判定も残す）")
    a = ap.parse_args(argv)
    return {"prepare": cmd_prepare, "check-os": cmd_check_os, "plan": cmd_plan, "run": cmd_run}[a.cmd](a, Path(a.root))
