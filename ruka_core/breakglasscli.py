"""ruka-breakglass の入口：緊急時の切り替えの status（読むだけ）。Claude もどのモデルも使わない。"""
from __future__ import annotations

import argparse
import json
import sys

from . import breakglass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ruka-breakglass", allow_abbrev=False,
                                 description="緊急時の切り替えの status（読むだけ。何も変えない・何も送らない）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("status", help="送り先ごとの印・隔離の記録・CLI の版と、Console の会話の履歴の印")
    s.add_argument("--json", action="store_true")
    c = sub.add_parser("check", help="1 つの送り先が、開ければ送れるか（だめなら終了コード 1）")
    c.add_argument("target", choices=breakglass.CANDIDATES)
    a = ap.parse_args(argv)
    st = breakglass.status()
    if a.cmd == "status":
        sys.stdout.write(json.dumps(st, ensure_ascii=False, indent=2) + "\n" if a.json else breakglass.render(st))
        return 0
    row = next(r for r in st["送り先"] if r["送り先"] == a.target)
    print(json.dumps(row, ensure_ascii=False, indent=2))
    return 0 if row["開ければ送れる"] else 1
