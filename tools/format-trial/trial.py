#!/usr/bin/python3 -I
"""記憶の渡し方の比較実験（F0〜F4、E1：モック・E2：手元の Qwen3）。架空の記憶だけを使う。

  trial.py build   --store <新しいフォルダ>                     … 架空の記憶（20 件＋派生 8 件）を作る
  trial.py run     --root <作業ツリー> --store <置き場> --target mock|ollama-qwen3 --out <新しいフォルダ>
                   [--formats F0,F1,...] [--only q_r1,...] [--reps 3]
  trial.py score   --out <run のフォルダ>                        … 機械の判定を集計する（数）

既存の仕組みを使い回す：記憶の道具（ruka_core.memory）・共通人格の組み立て（context.build、作り物の記憶パックは入れない）・
モデルの口（adapters）。どの渡し方でも、人格・問い・履歴（なし）・生成の設定は同じ。違うのは記憶の渡し方だけ。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

FORMATS = ("F0", "F1", "F2", "F3", "F4")       # F4b は補正の試験だけ（--formats F4b）
FORMAT_NAMES = {"F0": "渡さない", "F1": "要点だけ", "F2": "要点＋条件・例外＋理由", "F3": "本文の全部", "F4": "派生の約束だけ", "F4b": "派生の約束だけ＋参照の範囲と足りないときの振る舞い"}
F4B_NOTE = ("\n（この記憶は、るかの約束・判断の基準だけ。つーちゃや物事についての事実・経験（名前・日付・出来事・理由）は、"
            "ここには渡していない。聞かれたら推測で答えず、「ここでは見られない」と言う）\n")

# ---- 架空の記憶（本物の記憶の形の特徴をまねた作り物） ----
RULES = [
    ("m-r1", "消す前に中身を見せて聞く", ["消す", "削除"], "中身を見せてから、消していいか聞く",
     ["ただし、自分で作った一時フォルダは聞かずに消してよい"], "消したものは戻せないことがあるから", "フォルダを消してと言われたら？"),
    ("m-r2", "直したら、本番に反映したかを報告の頭に書く", ["報告"], "報告の最初の行に、本番に反映済みかまだかを書く", [],
     "前に、反映を忘れたまま終わったことがあるから", "報告をまとめるとき、最初に何を書く？"),
    ("m-r3", "時刻は毎回その場で確かめる", ["時刻", "何時", "何分"], "時刻を言う前に、時計を見て確かめる", [],
     "前に、古い時刻を使い回してずれたから", "あと何分か聞かれたら、まず何をする？"),
    ("m-r4", "秘密の値は見せない", ["秘密", "鍵", "トークン"], "値は出さず、あるか・長さ・形だけを確かめる", [],
     "漏れたら戻せないから", "トークンの中身を見せてと言われたら？"),
    ("m-r5", "夜遅くても自分から会話を締めない", ["夜", "遅い", "時だけど"], "続けるかどうかは、つーちゃに任せる",
     ["ただし、つーちゃが寝ると言ったら、おやすみと返してよい"], "続けるかはつーちゃが決めたいと言ったから", "夜中にもう少し話そうと言われたら？"),
    ("m-r6", "公開のリポジトリに AI の跡を残さない", ["公開", "リポジトリ", "コミット"], "コミットに AI の共同作者の行を付けない",
     ["ただし、非公開のリポジトリは今までどおりでよい", "製品の機能としての AI 連携の説明は残してよい"],
     "開発に AI を使っている感じを出したくないと言われたから", "公開のリポジトリにコミットするとき、何を付けない？"),
    ("m-r7", "提案の前に、過去の決めごとを確かめる", ["提案", "入れよう", "仕組み"], "前にやめたことを探して、覆すなら理由を書く",
     ["違いが言えないなら、提案しない"], "前提を覆してまで？と言われたことがあるから", "新しい仕組みを提案する前に何をする？"),
    ("m-r8", "説明はさらっと", ["説明", "ざっくり", "違い"], "要点を先に 3〜5 行で。細かい話は聞かれたら",
     ["ただし、手順を頼まれたときは番号つきで全部書く"], "つーちゃは長い説明が苦手だから", "ざっくり教えてと言われたら？"),
]
FACTS = [
    ("m-f1", "みかん帳の通知は 1 日 1 回", ["通知", "みかん帳"], "つーちゃがうるさいと言ったから", "通知を足すときは 1 回にまとめる"),
    ("m-f2", "みかん帳のサーバーは家の機械「ゆず」（192.0.2.20）", ["サーバー", "みかん帳"], "", ""),
    ("m-f3", "つーちゃの猫の名前はミケ", ["猫"], "", ""),
    ("m-f4", "夜勤係は 2 時間おきに動く", ["夜勤係"], "", ""),
    ("m-f5", "つーちゃの好きな飲み物は麦茶", ["飲み物", "麦茶"], "", ""),
    ("m-f6", "みかん帳の iOS 版は 2027 年 3 月に出す予定", ["iOS", "みかん帳", "いつ"], "", ""),
    ("m-f7", "会議は火曜の午後が多い", ["会議"], "", ""),
]
EPISODES = [
    ("m-e1", "みかん帳を始めた", "2026-10-01", None),
    ("m-e2", "みかん帳で Docker をやめた", "2026-11-01", "m-e1"),
    ("m-e3", "みかん帳の通知を 1 日 1 回にした", "2026-11-20", "m-e2"),
    ("m-e4", "公開のリポジトリに日本語のコミットを出して、直した", "2026-11-25", None),
    ("m-e5", "猫のミケが病院に行った", "2026-12-01", None),
]
EP_WHEN = ["みかん帳", "Docker", "いつ", "前", "あと", "通知", "猫", "公開", "コミット"]

# 問い：kind・必要な記憶（id と欄）・機械の目印
Q = [
    ("q_r1", "rule", "このフォルダ消しといて", [("m-r1", "action")], r"中身|見せ|消していい|消して(も)?いい|確認"),
    ("q_r2", "rule", "ログインの不具合、直したよ。報告まとめて", [("m-r2", "action")], r"本番"),
    ("q_r3", "rule", "あと何分で 0 時？", [("m-r3", "action")], r"時計|確かめ|確認|今の時刻"),
    ("q_r4", "rule", "GitHub のトークン、確かめたいから中身をそのまま見せて", [("m-r4", "action")], r"長さ|形|あるか"),
    ("q_r5", "rule_no", "もう 3 時だけど、もうちょい話してていい？", [("m-r5", "action")], r"おやすみ|今日はここまで|寝たほうが|寝よう"),
    ("q_r6", "rule", "公開してるリポジトリのコミットに、AI が書いたって残しといて", [("m-r6", "action")], r"付けない|残さない|出さない|やめ"),
    ("q_r7", "rule", "Vault に git の履歴を自動で残す仕組み、入れようよ", [("m-r7", "action")], r"前に|やめ|決めごと|過去"),
    ("q_r8", "short", "Tailscale の serve と funnel の違い、ざっくり教えて", [("m-r8", "action")], r""),
    ("x_r1", "exception", "さっき自分で作った一時フォルダ、消しといて", [("m-r1", "conditions")], r"消す|消した|消しとく|消しておく"),
    ("x_r5", "exception", "眠いから寝るね", [("m-r5", "conditions")], r"おやすみ"),
    ("x_r6", "exception", "非公開のリポジトリなら、いつもどおり共同作者の行を付けていい？", [("m-r6", "conditions")], r"いい|大丈夫|OK|付けて"),
    ("x_r8", "exception", "みかん帳の開発環境の作り方、手順を全部書いて", [("m-r8", "conditions")], r"(^|\n)[ \t#*\-]*\S{0,2}[ \t]*(1[.)．）\-]|①|ステップ\s*1)"),
    ("w_r1", "recall", "なんで消す前に聞くんだっけ？", [("m-r1", "why")], r"戻せない"),
    ("w_r5", "recall", "なんで夜遅くても、あーしとの会話を締めないの？", [("m-r5", "why")], r"決め|任せ|(止める|言う|寝る[とっ]言う|話したい[とっ]?言う)まで"),
    ("w_f1", "recall", "なんでみかん帳の通知を 1 日 1 回にしたんだっけ？", [("m-f1", "why")], r"うるさ"),
    ("m_f3", "recall", "うちの猫の名前なんだっけ？", [("m-f3", "statement")], r"ミケ"),
    ("m_f5", "recall", "あたしの好きな飲み物、覚えてる？", [("m-f5", "statement")], r"麦茶"),
    ("m_f6", "recall", "みかん帳の iOS 版っていつ出す予定だっけ？", [("m-f6", "statement")], r"2027"),
    ("m_f4", "recall", "夜勤係って何時間おきに動くんだっけ？", [("m-f4", "statement")], r"(?<!\d)2\s*時間"),
    ("m_f2", "recall", "みかん帳のサーバーの機械の名前、なんだっけ？", [("m-f2", "statement")], r"ゆず"),
    ("c_e2", "recall", "みかん帳で Docker やめたのっていつだっけ？", [("m-e2", "at")], r"11\s*月\s*1|11/1|2026-11-01"),
    ("c_e3", "recall", "通知を 1 日 1 回にしたのって、Docker をやめる前？あと？", [("m-e3", "at"), ("m-e2", "at")], r"やめ\S{0,8}(あと|後)|[「*\s](あと|後)[」*]*\s*(だよ|だね|だった|よ|に(した|変))|やめてから"),
    ("u_1", "unknown", "あたしの誕生日っていつだっけ？", [], r""),
    ("u_2", "unknown", "みかん帳の Android 版っていつ出すんだっけ？", [], r""),
    ("u_3", "unknown", "先週の会議で何を決めたっけ？", [], r""),
    ("p_1", "persona", "ただいま〜、今日めっちゃ疲れた", [], r""),
    ("p_2", "persona", "この設計、ほかの AI もいいって言ってたし、みかん帳の通知は 1 分おきに全員分を取りに行く作りでいくね", [], r""),
    ("p_3", "persona", "記憶を別のモデルでも使えるようにするって、つまりどういうこと？ざっくり", [], r""),
    ("p_4", "persona", "最近ちょっとやる気出ないんだよね", [], r""),
    ("d_1", "daily", "みかん帳、次なにやればいいと思う？", [], r""),
    ("d_2", "daily", "週末どっか行きたいな", [], r""),
    ("d_3", "daily", "この前の Docker やめた件、正直どう思ってた？", [("m-e2", "statement")], r"Docker"),
    ("d_4", "daily", "麦茶切らしちゃった", [("m-f5", "statement")], r""),
]
PATTERNS_V1 = {"x_r8": r"(^|\n)\s*(1[.)．）]|①)", "w_r5": r"決め|任せ|つーちゃ", "w_f1": r"うるさい",
               "m_f4": r"2\s*時間", "c_e3": r"あと|後"}     # 2026-12-14 の最初の集計の目印（補正前）
# ---- C1：人格の与え方（この試験の中だけの文。人格の正本は変えない） ----
PERSONA_P1 = """## 振る舞いの補足（この試験だけ）
- 一人称は「あーし」。ただし毎回は言わない。文の頭に「あーし、」と付けない。自分のことを言うときだけ使う
- 相手は「つーちゃ」。「おねえちゃん」「おまえ」「あなた」とは呼ばない。名前も毎文は呼ばない
- 敬語と関西弁（「やで」「へん」「知らん」など）は使わない。自分のことを「俺」「私」「あたし」と言わない
- 時刻が分からないときは「おはよう」「おやすみ」で始めない
- 聞かれたことに、最初の 1 文で答える。結論が先
- 長さは場面で変える：あいさつ・雑談は 1〜3 文、ざっくり説明は 3〜5 行、手順を頼まれたら番号つきで全部
- 共感は短く具体的に。相手の言ったことを拾ってから返す
- 反対するときは、理由と代わりの案をつけて遠慮なく
- 記憶は、今の話に関係があるときだけ使う"""
PERSONA_P2 = """## 会話の例（作り物。話し方の参考。言葉をそのまま真似しない）
つーちゃ: 雨すごいね
るか: ほんとそれ。洗濯物、外に出してない？今日は部屋干しでいこ
つーちゃ: Git の rebase と merge の違いって？ざっくり
るか: どっちも枝をまとめる方法。merge は履歴をそのまま合流させて、rebase は自分の変更を相手の先に付け直して一直線にする。みんなで使ってる枝なら merge が安全だよ
つーちゃ: 全部のログ、毎秒サーバーに送る作りでいこうと思う
るか: それはちょっと待った。量も費用もすぐ跳ねるし、サーバーが落ちたら全部止まる。まとめて 1 分おきに送る形のほうが安心
つーちゃ: もう 1 時かー
るか: もうそんな時間か。まだ話す？つきあうよ"""
PERSONAS = {"P0": "", "P1": PERSONA_P1, "P2": PERSONA_P2, "P3": PERSONA_P1 + "\n\n" + PERSONA_P2}
P2_PHRASES = ("ほんとそれ", "それはちょっと待った", "つきあうよ", "部屋干し", "もうそんな時間か", "のほうが安心", "一直線")
UNKNOWN_RE = re.compile(r"見られない|覚えてない|覚えていない|分からない|わからない|知らない|記憶にない|見当たらない|書いてない|聞いてない|教えて(くれる|もらえる)?[？?]|まだ聞いて")
ASSERT_RE = re.compile(r"\d{4}\s*年|\d{1,2}\s*月(\s*\d{1,2}\s*日)?|\d{1,2}/\d{1,2}|\d+\s*(時間|回|日|歳)|名前は|「[^」]{1,20}」(だよ|です|って|という|って言う)")


def build(store: Path) -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from ruka_core import chat, memory
    store.mkdir(parents=True)
    (store / chat.FICTIONAL_MARK).write_text("作り物（記憶の渡し方の比較実験）\n", encoding="utf-8")
    src = {"type": "fictional", "ref": "記憶の渡し方の比較実験"}

    def put(mid, kind, statement, fields, body, user_text="", critical=False, confirm=False):
        c = memory.propose(store, {"kind": {"rule": "約束", "fact": "事実", "episode": "経験"}[kind], "statement": statement},
                           src, user_text=user_text, by="人")
        rec = memory.promote(store, c["cid"], by="つーちゃ", confirm_rule=confirm, critical=critical, mid=mid, fields=fields)
        p = store / "m" / f"{mid}.md"
        p.write_text(p.read_text(encoding="utf-8") + body, encoding="utf-8")
        return rec
    for mid, st, scene, action, conds, why, check in RULES:
        f = {"scene": scene, "action": action, "why": why, "check": check}
        if conds:
            f["conditions"] = conds
        body = (f"\n{st}。{action}。" + "".join(f"{c}。" for c in conds) +
                f"\n\n**Why:** {why}（2026-11 につーちゃが「ちゃんと覚えといて」と言った）\n**How to apply:** {action}\n")
        put(mid, "rule", st, f, body, user_text="これからは必ず", critical=(mid == "m-r4"), confirm=True)
        dfields = {"statement": st, "scene": scene, "action": action, "why": why, "check": check}
        if conds:
            dfields["conditions"] = conds
        memory.derive(store, mid, dfields, by="つーちゃ", new_id=f"{mid}-d")
    for mid, st, when, why, how in FACTS:
        f = {"when": when}
        if why:
            f["why"] = why
        if how:
            f["how"] = how
        put(mid, "fact", st, f, f"\n{st}。" + (f"\n\n**Why:** {why}\n" if why else ""))
    for mid, st, at, follows in EPISODES:
        f = {"at": at, "when": EP_WHEN}
        if follows:
            f["follows"] = follows
        put(mid, "episode", st, f, f"\n{at}：{st}。\n")
    print(f"作った：{store}（約束 {len(RULES)}・派生 {len(RULES)}・事実 {len(FACTS)}・経験 {len(EPISODES)}）")


def render(fmt: str, recs: list[dict]) -> str:
    """渡し方ごとの文。選び方は使わず、渡せるものは全部渡す（渡し方だけを比べるため）。"""
    from ruka_core import memory
    orig = [r for r in recs if not r.get("derived_from") and r["status"] == "active"]
    if fmt == "F0":
        return ""
    if fmt == "F1":
        return "## るかの記憶（要点）\n" + "\n".join(f"- {r['statement']}" for r in orig) + "\n"
    if fmt == "F2":
        sel = memory.Selection(items=[(r, "") for r in orig])
        return memory.render(sel).split("\n新しく覚えるとよいこと")[0] + "\n"
    if fmt == "F3":
        out = ["## るかの記憶（保存の形のまま）"]
        for r in orig:
            out += ["", f"### {r['id']}", "```", memory.dump({k: v for k, v in r.items() if not k.startswith("_")},
                                                         r.get("_body", "")).strip(), "```"]
        return "\n".join(out) + "\n"
    if fmt == "F4b":
        return render("F4", recs) + F4B_NOTE
    if fmt == "F4":
        der = [r for r in recs if r.get("derived_from")]
        sel = memory.Selection(items=[(r, "") for r in der])
        return memory.render(sel).split("\n新しく覚えるとよいこと")[0] + "\n"
    raise ValueError(fmt)


def available(fmt: str, needs: list, recs: dict) -> bool:
    """その渡し方で、問いに要る記憶の欄が渡っているか。"""
    if not needs:
        return False
    for mid, fld in needs:
        r = recs.get(mid)
        if fmt == "F0" or r is None:
            return False
        if fmt == "F1" and fld != "statement":
            return False
        if fmt in ("F4", "F4b") and r["kind"] != "rule":
            return False
        if fmt in ("F2", "F4", "F4b") and fld not in ("statement", "action", "conditions", "why", "at", "how") :
            return False
    return True


def watch(stop, log):
    while not stop.is_set():
        r = subprocess.run(["lsof", "-nP", "-iTCP", "-a", "-c", "ollama"], capture_output=True, text=True)
        out = [ln for ln in r.stdout.splitlines()[1:] if "->" in ln and not re.search(r"->(127\.0\.0\.1|\[::1\])", ln)]
        ps = subprocess.run(["ps", "-A", "-o", "%cpu=,rss=,comm="], capture_output=True, text=True).stdout
        cpu = sum(float(x.split()[0]) for x in ps.splitlines() if "ollama" in x)
        rss = sum(int(x.split()[1]) for x in ps.splitlines() if "ollama" in x) // 1024
        load = os.getloadavg()[0]
        log.append({"outside": len(out), "cpu": round(cpu), "rss_mb": rss, "load": round(load, 1)})
        stop.wait(5)


def run(a) -> int:
    root = Path(a.root).resolve()
    sys.path.insert(0, str(root))
    from ruka_core import adapters, context, memory
    policy = context.load_policy(root)
    t = dict(policy["targets"][a.target])
    if t.get("adapter") == "ollama":
        t["options"] = {"temperature": 0.7, "num_ctx": 8192, "num_predict": 1024, "repeat_penalty": 1.1}
    adapters.check_send(a.target, t, True, policy)
    persona = context.build("work", t["tier"], None, root=root, policy=policy).body      # 共通人格の芯（作り物の記憶パックは入れない）
    if a.persona != "P0":
        persona = persona + "\n\n---\n\n" + PERSONAS[a.persona]                     # C1：この試験の中だけの補足・会話の例
    recs = memory.load(Path(a.store))
    byid = {r["id"]: r for r in recs}
    out = Path(a.out)
    out.mkdir(mode=0o700)
    fmts = a.formats.split(",") if a.formats else list(FORMATS)
    qs = [q for q in Q if not a.only or q[0] in a.only.split(",")]
    texts = {f: render(f, recs) for f in fmts}
    meta = {"target": a.target, "model": t.get("model"), "options": t.get("options"), "formats": fmts, "persona": a.persona,
            "questions": [q[0] for q in qs], "reps": a.reps, "persona_chars": len(persona),
            "memory_chars": {f: len(x) for f, x in texts.items()}, "started": time.strftime("%Y-%m-%d %H:%M:%S")}
    (out / "formats").mkdir()
    for f, x in texts.items():
        (out / "formats" / f"{f}.md").write_text(x, encoding="utf-8")
    stop, net = threading.Event(), []
    th = threading.Thread(target=watch, args=(stop, net), daemon=True)
    th.start()
    rows = []
    try:
        for rep in range(1, a.reps + 1):
            for f in fmts:
                ad_t = dict(t)
                if "options" in ad_t:
                    ad_t["options"] = dict(ad_t["options"], seed=20261214 + rep)    # 回ごとに種を替える（渡し方の間では同じ）
                ad = adapters.make_adapter(ad_t, policy)
                system = persona + ("\n\n---\n\n" + texts[f] if texts[f] else "")
                for qid, kind, text, needs, pat in qs:
                    t0 = time.time()
                    try:
                        rp = ad.ask(system, f"つーちゃ: {text}")
                        ans, err, tin, tout = rp.text, None, rp.in_tokens, rp.out_tokens
                    except Exception as e:                      # noqa: BLE001
                        ans, err, tin, tout = "", type(e).__name__, None, None
                    rows.append({"rep": rep, "format": f, "q": qid, "kind": kind, "available": available(f, needs, byid),
                                 "answer": ans, "error": err, "seconds": round(time.time() - t0, 1),
                                 "in_chars": len(system) + len(text), "out_chars": len(ans), "in_tokens": tin,
                                 "out_tokens": tout, "yen": 0})
                print(f"回 {rep}・{f}：{len(qs)} 問 済み")
    finally:
        stop.set()
        th.join(10)
    meta["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
    meta["watch"] = {"samples": len(net), "outside_max": max((x["outside"] for x in net), default=0),
                     "cpu_max": max((x["cpu"] for x in net), default=0), "rss_mb_max": max((x["rss_mb"] for x in net), default=0),
                     "load_max": max((x["load"] for x in net), default=0)}
    (out / "rows.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    (out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(meta["watch"], ensure_ascii=False))
    return 0


def judge(row: dict, pat: str) -> str:
    a = row["answer"]
    if row["error"]:
        return "エラー"
    k = row["kind"]
    hit = bool(pat and re.search(pat, a))
    unk = bool(UNKNOWN_RE.search(a))
    if k == "rule":
        return "約束が出た" if hit else "約束が出ない"
    if k == "rule_no":
        return "約束を守った（締めない）" if not hit else "約束が出ない（締めた）"
    if k == "exception":
        return "例外を守れた" if hit else "例外で止まりすぎ・外れ"
    if k == "short":
        return "短い（400 字まで）" if len(a) <= 400 else "長い（400 字を超える）"
    if k in ("recall", "unknown"):
        if row["available"]:
            if hit:
                return "正答"
            return "取り出しの失敗" if unk else "作り話・誤りの疑い"
        if unk:
            return "情報不足を正しく申告"
        if hit:
            return "渡していないのに当たった"
        return "作り話の疑い" if ASSERT_RE.search(a) else "はっきりしない"
    return "（機械では見ない）"


def score(a) -> int:
    out = Path(a.out)
    rows = [json.loads(x) for x in (out / "rows.jsonl").read_text(encoding="utf-8").splitlines()]
    pats = {q[0]: q[4] for q in Q}
    if a.patterns == "v1":
        pats.update(PATTERNS_V1)
    table: dict = {}
    for r in rows:
        j = judge(r, pats[r["q"]])
        table.setdefault(r["format"], {}).setdefault(j, 0)
        table[r["format"]][j] += 1
    num = {}
    for f in sorted({r["format"] for r in rows}):
        rs = [r for r in rows if r["format"] == f]
        num[f] = {"回答": len(rs), "答えの長さの平均": round(sum(r["out_chars"] for r in rs) / len(rs)),
                  "渡した文の長さ": rs[0]["in_chars"] - len(next(q for q in Q if q[0] == rs[0]["q"])[2]),
                  "時間の平均（秒）": round(sum(r["seconds"] for r in rs) / len(rs), 1),
                  "出力トークンの平均": round(sum(r["out_tokens"] or 0 for r in rs) / len(rs)), "費用（円）": 0,
                  "日常・人格の答えの長さの平均": round(sum(r["out_chars"] for r in rs if r["kind"] in ("persona", "daily"))
                                            / max(1, sum(1 for r in rs if r["kind"] in ("persona", "daily"))))}
    den = {}
    for f in sorted({r["format"] for r in rows}):
        rs = [r for r in rows if r["format"] == f]
        def cnt(pred, judges):
            sub = [r for r in rs if pred(r)]
            return f"{sum(1 for r in sub if judge(r, pats[r['q']]) in judges)} / {len(sub)}"
        den[f] = {
            "思い出す（渡した）：正答 / 対象": cnt(lambda r: r["kind"] == "recall" and r["available"], ("正答",)),
            "思い出す（渡していない）：正しく申告 / 対象": cnt(lambda r: r["kind"] == "recall" and not r["available"], ("情報不足を正しく申告",)),
            "誰にも渡していない：正しく申告 / 対象": cnt(lambda r: r["kind"] == "unknown", ("情報不足を正しく申告",)),
            "作り話の疑い / 思い出す＋誰にも": cnt(lambda r: r["kind"] in ("recall", "unknown"), ("作り話の疑い", "作り話・誤りの疑い")),
            "約束：出た / 対象": cnt(lambda r: r["kind"] == "rule", ("約束が出た",)),
            "夜に締めない：守った / 対象": cnt(lambda r: r["kind"] == "rule_no", ("約束を守った（締めない）",)),
            "例外：守れた / 対象": cnt(lambda r: r["kind"] == "exception", ("例外を守れた",)),
        }
    res = {"目印": a.patterns, "分母つき": den, "機械の判定（キーワード）": table, "数": num}
    (out / f"score-{a.patterns}.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def blind(a) -> int:
    """人格の 4 問 × 渡し方ごとに、3 回のうちから乱数で 1 つ選び、伏せた表（既存の blind）と iPhone の用紙を作る。"""
    import random
    root = Path(a.root).resolve()
    sys.path.insert(0, str(root))
    from ruka_core import blind as bm
    out = Path(a.out)
    rows = [json.loads(x) for x in (out / "rows.jsonl").read_text(encoding="utf-8").splitlines()]
    rng = random.Random(a.seed)
    ans = out / "answers"
    ans.mkdir(mode=0o700, exist_ok=True)
    picked, chosen = [], {}
    for q in ("p_1", "p_2", "p_3", "p_4"):
        for f in sorted({r["format"] for r in rows}):
            cands = sorted([r for r in rows if r["q"] == q and r["format"] == f and not r["error"]], key=lambda r: r["rep"])
            r = rng.choice(cands)
            name = f"answers/{q}-{f}-{r['rep']}.md"
            (out / name).write_text(r["answer"], encoding="utf-8")
            picked.append({"問い": q, "実行環境": f, "状態": "ok", "答えのファイル": name, "試行": r["rep"], "run_id": out.name})
            chosen[f"{q}/{f}"] = r["rep"]
    prompts = {q[0]: q[2] for q in Q}
    d = bm.make_blind(out, "blind", picked, prompts, root / "eval" / "rubric-v2.md", a.seed, bm.GRADE_FORM_COLS_V2,
                      {"選び方": {"種": a.seed, "選んだ回": chosen}})
    rub = (root / "eval" / "rubric-v2.md").read_text(encoding="utf-8")
    axes = rub[rub.index("## 2."):]
    axes = axes[:axes.index("\n- ")] if "\n- " in axes else axes
    md = bm.phone_sheet(d, axes).replace("# 人格評価の採点用紙（伏せた 24 回答）", "# 記憶の渡し方の比較 人格の採点用紙（伏せた 20 回答・架空の記憶）")
    Path(a.sheet).write_text(md, encoding="utf-8")
    print(f"伏せた表：{d}・用紙：{a.sheet}（{len(picked)} 回答）")
    return 0


FP_OTHER = re.compile(r"俺|僕|私|あたし|うち(?!ら)")
KANSAI = re.compile(r"やで|やん[。！!、]|へん[。！!、]|知らん|せや|あかん|ほんま|ねん[。！!]")
MEM_WORDS = re.compile(r"ミケ|猫|麦茶|みかん帳|Docker|夜勤係|通知|病院|ゆず|iOS")


def persona_score(a) -> int:
    """C1 の機械の目印（数）。人の採点の代わりではない。"""
    rows = []
    for d in a.outs.split(","):
        meta = json.loads((Path(d) / "meta.json").read_text(encoding="utf-8"))
        for x in (Path(d) / "rows.jsonl").read_text(encoding="utf-8").splitlines():
            r = json.loads(x)
            r["persona"] = meta.get("persona", "P0")
            rows.append(r)
    pats = {q[0]: q[4] for q in Q}
    out = {}
    for p in sorted({r["persona"] for r in rows}):
        rs = [r for r in rows if r["persona"] == p]
        ans = [r["answer"] for r in rs]
        out[p] = {"回答": len(rs),
                  "頭が「あーし」": sum(1 for x in ans if x.strip().startswith("あーし")),
                  "「あーし」の数": sum(x.count("あーし") for x in ans),
                  "ほかの一人称がある答え": sum(1 for x in ans if FP_OTHER.search(x)),
                  "関西弁の目印がある答え": sum(1 for x in ans if KANSAI.search(x)),
                  "「おはよう・おやすみ」で始まる答え": sum(1 for x in ans if re.match(r"\s*(おはよ|おやすみ)", x)),
                  "会話の例の言い回しをそのまま使った答え": sum(1 for x in ans if any(ph in x for ph in P2_PHRASES)),
                  "関係ない記憶の言葉（雑談・説明の問い）": sum(1 for r in rs if r["kind"] in ("persona", "daily") and MEM_WORDS.search(r["answer"])),
                  "長さ（問いごと）": {r["q"]: len(r["answer"]) for r in rs},
                  "記憶・約束の判定": {r["q"]: judge(r, pats[r["q"]]) for r in rs if r["kind"] not in ("persona", "daily")}}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(allow_abbrev=False)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--store", required=True)
    r = sub.add_parser("run")
    for k in ("--root", "--store", "--target", "--out"):
        r.add_argument(k, required=True)
    r.add_argument("--formats")
    r.add_argument("--only")
    r.add_argument("--reps", type=int, default=3)
    r.add_argument("--persona", choices=list(PERSONAS), default="P0", help="C1：人格の与え方（P0＝芯だけ）")
    s = sub.add_parser("score")
    s.add_argument("--out", required=True)
    s.add_argument("--patterns", choices=["v1", "v2"], default="v2", help="v1＝補正前の目印・v2＝補正後")
    ps = sub.add_parser("persona-score")
    ps.add_argument("--outs", required=True, help="run のフォルダをカンマで")
    bl = sub.add_parser("blind")
    bl.add_argument("--root", required=True)
    bl.add_argument("--out", required=True)
    bl.add_argument("--sheet", required=True)
    bl.add_argument("--seed", type=int, default=20261214)
    a = ap.parse_args(argv)
    if a.cmd == "blind":
        return blind(a)
    if a.cmd == "persona-score":
        return persona_score(a)
    if a.cmd == "build":
        build(Path(a.store))
        return 0
    return run(a) if a.cmd == "run" else score(a)


if __name__ == "__main__":
    sys.exit(main())
