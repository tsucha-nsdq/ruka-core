"""ruka-share の入口。使い方は ruka-share --help。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import share


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ruka-share", description="許可リストに載せた Vault の資料だけを、手元に書き出す（外へは送らない）。")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, h in (("export", "書き出す"), ("check", "dry-run と同じ（何も書かない）")):
        s = sub.add_parser(name, help=h)
        s.add_argument("--allow", default=str(share.DEFAULT_ALLOW))
        s.add_argument("--hub", default=str(share.DEFAULT_HUB))
        s.add_argument("--out", default=str(share.DEFAULT_OUT))
        s.add_argument("--state", default=str(share.DEFAULT_STATE))
        s.add_argument("--by", default="")
        if name == "export":
            s.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    dry = a.cmd == "check" or a.dry_run
    try:
        r = share.export(Path(a.allow), Path(a.hub).expanduser(), Path(a.out).expanduser(),
                         Path(a.state).expanduser(), a.by, dry)
    except share.ShareError as e:
        print(f"ruka-share: 止めた：{e}", file=sys.stderr)
        for line in e.details:
            print(f"  {line}", file=sys.stderr)
        return e.code
    d = r["diff"]
    print(f"export_id: {r['export_id']}{'（dry-run：何も書いていない）' if dry else ''}")
    print(f"ファイル数: {r['files']}　抜いた区間: {r['cuts']}　検査: 当たり 0 件")
    print(f"差分: 足した {len(d['added'])}・変わった {len(d['changed'])}・外した {len(d['removed'])}")
    print(f"out: {r['out']}")
    return 0
