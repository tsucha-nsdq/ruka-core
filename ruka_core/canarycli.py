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
    a = ap.parse_args(argv)
    return {"prepare": cmd_prepare, "check-os": cmd_check_os, "plan": cmd_plan}[a.cmd](a, Path(a.root))
