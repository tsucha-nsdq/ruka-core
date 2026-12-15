"""ruka-chat の入口。使い方は ruka-chat --help。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import chat
from .context import ROLES


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ruka-chat", description="るかとの会話を、モデルを手で替えながら続ける（モックだけ）。")
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("new", help="会話を作る", allow_abbrev=False)
    n.add_argument("session_id")
    n.add_argument("--role", choices=ROLES, default="work")
    n.add_argument("--target", default="mock")
    n.add_argument("--tier", default="T2")
    n.add_argument("--project", help="プロジェクトの相談にする（例 ruka-core）。資料のパックを毎回 system に足す")
    n.add_argument("--hub", help="--project の資料のハブ（既定は Ruka Core の Vault のフォルダ）")
    n.add_argument("--memory-store", help="記憶の置き場（段 0 は作り物だけ。FICTIONAL の印が要る）")
    n.add_argument("--pack", choices=("eval", "none"), default="eval", help="評価用の作り物の記憶パックを入れるか（既定は入れる）")
    n.add_argument("--trial", choices=("R1",), help="試験の会話の印（名前は r1- で始める）")
    n.add_argument("--kind", choices=("main",), help="本線の会話（シェルを替えながら続ける 1 本。--pack none）")
    n.add_argument("--blind", action="store_true", help="Console で送り先・モデル名を伏せる（--trial のときだけ）")
    s = sub.add_parser("say", help="1 発言を送る", allow_abbrev=False)
    s.add_argument("session_id")
    s.add_argument("text")
    s.add_argument("--target", help="この発言から送り先を替える")
    s.add_argument("--send", action="store_true", help="本物のモデルに送る許可（モックには要らない）")
    s.add_argument("--allow-drop", action="store_true", help="上限で古い発言が落ちても送る")
    w = sub.add_parser("switch", help="次の発言からの送り先を替える")
    w.add_argument("session_id")
    w.add_argument("target")
    m = sub.add_parser("summarize", help="古い発言の要約の下書きを作る（自動では作らない。承認するまで会話に入らない）")
    m.add_argument("session_id")
    m.add_argument("--target", help="要約を作らせる送り先（既定は今の送り先）")
    m.add_argument("--send", action="store_true", help="本物のモデルに送る許可（モックには要らない）")
    m.add_argument("--keep", type=int, default=4, help="要約に含めない直近の発言の数")
    m.add_argument("--text-file", help="人が書いた要約のファイル（モデルは呼ばない）")
    sm = sub.add_parser("summary", help="要約の下書きを読む・承認する")
    ss = sm.add_subparsers(dest="sub", required=True)
    sh = ss.add_parser("show", help="下書きを読む")
    sh.add_argument("session_id")
    sh.add_argument("draft_id")
    ap_ = ss.add_parser("approve", help="人が承認して messages.jsonl に足す")
    ap_.add_argument("session_id")
    ap_.add_argument("draft_id")
    ap_.add_argument("--by", required=True, help="承認する人の名前（空白なし）")
    lb = sub.add_parser("label", help="人が履歴と要約の機密度を確かめた印を付ける（緊急時の送り先に送れるのは、この印の範囲だけ）")
    lb.add_argument("session_id")
    lb.add_argument("--sensitivity", required=True)
    lb.add_argument("--by", required=True)
    h = sub.add_parser("show", help="会話の記録を見る")
    h.add_argument("session_id")
    a = ap.parse_args(argv)

    try:
        if a.cmd == "new":
            info = chat.new_session(a.session_id, a.role, a.target, a.tier, project=a.project,
                                    hub=Path(a.hub) if a.hub else None,
                                    memory_store=Path(a.memory_store) if a.memory_store else None,
                                    pack=a.pack, trial=a.trial, blind=a.blind, kind=a.kind)
            print(f"会話 {a.session_id} を作った（送り先 {info['target']}）")
        elif a.cmd == "label":
            lab = chat.label_history(a.session_id, a.sensitivity, a.by)
            print(f"印を付けた：{lab['sensitivity']}（発言 #{lab['covers_until']} まで、{lab['by']}）")
        elif a.cmd == "say":
            r = chat.say(a.session_id, a.text, a.target, a.send, a.allow_drop)
            note = f"（古い {r['dropped']} 件は外して送った）\n" if r["dropped"] else ""
            print(f"{note}{r['speaker']}（{r['model']}）: {r['text']}")
        elif a.cmd == "summarize":
            text = None
            if a.text_file:
                try:
                    text = Path(a.text_file).read_text(encoding="utf-8")
                except OSError as e:
                    raise chat.ChatError(f"--text-file を読めない：{e}")
            d = chat.summarize(a.session_id, a.target, a.send, a.keep, text)
            nd, no, bad = chat.draft_counts(d)
            print(f"下書き {d['draft_id']}（発言 #{d['covers_from']}〜#{d['covers_until']}・{d['made_by']}）\n"
                  f"決まったこと {nd} 件・未決 {no} 件・根拠が確かめられない項目 {bad} 件\n"
                  f"中身を見て `ruka-chat summary approve {a.session_id} {d['draft_id']} --by 名前` で承認")
        elif a.cmd == "summary":
            d = chat.load_draft(a.session_id, a.draft_id)
            if a.sub == "show":
                nd, no, bad = chat.draft_counts(d)
                who = "人" if d["made_by"] == "human" else f"モデル {d['model']}"
                st = f"承認済み（{d['approved']['by']} {d['approved']['at']}）" if d.get("approved") else "未承認"
                print(f"下書き {d['draft_id']}（{who}・発言 #{d['covers_from']}〜#{d['covers_until']}・{st}）")
                for x in d["decided"]:
                    if not x.get("evidence_ok"):
                        print(f"  ! 根拠が確かめられない：{x['text']}（{x['evidence_seq']}）")
                print(f"決まったこと {nd}・未決 {no}・根拠NG {bad}\n\n{chat.draft_text(d)}")
            else:
                r = chat.approve(a.session_id, a.draft_id, a.by)
                print(f"承認して要約を足した（#{r['seq']}・発言 #{r['covers_from']}〜#{r['covers_until']}・{a.by}）")
        elif a.cmd == "switch":
            chat.switch(a.session_id, a.target)
            print(f"送り先を {a.target} に替えた")
        else:
            chat.load_session(a.session_id)
            print((chat.session_dir(a.session_id) / "transcript.md").read_text(encoding="utf-8"))
    except chat.ChatError as e:
        print(f"ruka-chat: 止めた：{e}", file=sys.stderr)
        return 2
    return 0
