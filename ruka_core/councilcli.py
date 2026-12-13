"""ruka-council の入口。中身は ruka_core/council.py。LLM を呼ぶのは ask だけ（今はモックだけ）。"""
from __future__ import annotations

import argparse
from pathlib import Path

from . import adapters, context, council


def cmd_new(a, root: Path) -> int:
    d = council.new_agenda(root, a.id, a.question, a.participant, a.facilitator, a.material,
                           {"max_rounds": a.max_rounds, "max_calls": a.max_calls, "max_yen": a.max_yen,
                            "quote_chars": a.quote_chars})
    print(f"作った：{d}\nagenda.md を確かめて、よければ ruka-council approve {a.id} --by 名前")
    return 0


def cmd_approve(a, root: Path) -> int:
    rec = council.approve(a.id, a.by, a.evidence)
    print(f"承認を記録した：{rec['approved_by']} {rec['approved_at']}（名前の指定だけ・本人確認ではない。"
          f"根拠：{rec['evidence'] or 'なし'}。資料 {len(rec['materials'])} 件）")
    return 0


def cmd_ask(a, root: Path) -> int:
    for r in council.ask_round(root, a.id, a.round, a.send):
        print(f"第 {r['round']} 回 {r['participant']}（{r['target']}）：{r['status']} {r['seconds']} 秒 依頼 {r['request_id']}")
    return 0


def cmd_status(a, root: Path) -> int:
    s = council.status(a.id)
    lim = s["limits"]
    print(f"議題 {s['id']}（進行役：{s['facilitator']}）\n承認：{s['approval']}\nSTOP：{'あり' if s['stop'] else 'なし'}\n"
          f"聞いた回：{s['rounds_done'] or 'なし'}（上限 {lim['max_rounds']}）\n"
          f"呼んだ数：{s['calls']}/{lim['max_calls']}　円：{s['yen']:.2f}/{lim['max_yen']}")
    if s["md_differs"]:
        print("注意：agenda.md が agenda.json と違う（効くのは agenda.json）")
    for it in s["decisions"]:
        print(f"案 {it['n']}：{'決定' if it['approved'] else '案のまま'}")
    return 0


def cmd_decide(a, root: Path) -> int:
    print(council.decide(a.id, a.n, a.by, a.evidence))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ruka-council", description="議題を複数の実行環境に独立に聞いて、議事録を残す（今はモックだけ）")
    ap.add_argument("--root", default=str(context.ROOT), help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("new", help="議題のフォルダを作る")
    n.add_argument("id")
    n.add_argument("--question", required=True)
    n.add_argument("--participant", action="append", required=True, metavar="名前=実行環境[:役]")
    n.add_argument("--facilitator", default="るか", help="進行役の名前（差し替えられる。モデルは呼ばない）")
    n.add_argument("--material", action="append", help="渡してよい資料のパス")
    n.add_argument("--max-rounds", type=int)
    n.add_argument("--max-calls", type=int)
    n.add_argument("--max-yen", type=float)
    n.add_argument("--quote-chars", type=int, help="第 2 回に付ける引用の字数の上限（既定 1500）")
    p = sub.add_parser("approve", help="人が承認する（議題と資料の sha256 を記録）")
    p.add_argument("id")
    p.add_argument("--by", required=True, help="承認する人の名前（名前の指定で、本人確認ではない）")
    p.add_argument("--evidence", help="本人の承認の根拠の文（1 行・500 字まで）。本物の送り先に送るときは要る")
    k = sub.add_parser("ask", help="第 N 回を聞く")
    k.add_argument("id")
    k.add_argument("--round", type=int, required=True)
    k.add_argument("--send", action="store_true")
    s = sub.add_parser("status", help="承認・回数・呼んだ数・決めごとを見る")
    s.add_argument("id")
    d = sub.add_parser("decide", help="決めごとの案 n を承認する（人の命令）")
    d.add_argument("id")
    d.add_argument("n", type=int)
    d.add_argument("--by", required=True)
    d.add_argument("--evidence", help="本人の承認の根拠の文（1 行・500 字まで）")
    a = ap.parse_args(argv)
    try:
        return {"new": cmd_new, "approve": cmd_approve, "ask": cmd_ask, "status": cmd_status,
                "decide": cmd_decide}[a.cmd](a, Path(a.root))
    except (council.CouncilError, adapters.NotApproved) as e:
        print(f"止めた：{e}")
        return 2
