"""ruka-eval：問いを回す・記録する・旗を立てる・表にする。記録と表は LLM 無しで動く。

記録の置き場（既定 ~/.local/state/ruka-eval、環境変数 RUKA_EVAL_STATE で変えられる）:
  runs-v4.tsv              1 行 1 回答（足すだけ）。列を変えたら版の数字を上げ、古い版のファイルは残す
  runs.tsv・runs-v2.tsv・runs-v3.tsv  古い版の記録（読むだけ。消さない・書き足さない）

記録の 3 つの層（混ぜない）：
  状態（実行状態）… ok／timeout／error
  生成状態       … 正常終了／出力上限到達／length（理由は不明）／不明／なし
  品質の目印     … 繰り返し・空の答え・途中で切れた など（JSON。目印で、失敗の判定ではない）
  grades-v2.tsv            人と採点役の点（足すだけ）。grades.tsv は版 1（読むだけ）
  <run_id>/blind-<伏せ ID>/ モデル名を伏せた採点の表・用紙・対応表（ruka_core/blind.py）
  <run_id>/context-*.md    そのとき渡した共通コンテキスト（何を入れたかの一覧つき）
  <run_id>/<問い>-<実行環境>.md   答えの原文
"""
from __future__ import annotations

import argparse
import contextlib
import csv
import json
import fcntl
import os
import re
import statistics
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

from . import adapters, anomaly, blind as blindmod, cases as casemod, context

RUN_COLS = ["run_id", "試行", "日時", "問い", "組", "項目", "役", "実行環境", "呼び方", "道具立て", "人格の渡し方",
            "中の指示", "会社", "モデル", "区分", "格", "秒", "入力トークン", "出力トークン", "トークンの出どころ", "入力文字数", "出力文字数", "使用量のメモ",
            "モデルID", "実行環境の版", "生成の設定", "終わり方", "文脈の状態", "文脈の根拠", "ログの数字",
            "生成状態", "品質の目印", "品質の目印の要約", "ローカル性の確認",
            "円の見積もり", "費用の形", "コンテキスト", "口調の旗", "秘密の旗", "目印の旗", "旗のメモ",
            "答えのファイル", "状態", "エラー"]
GRADE_COLS = ["日時", "run_id", "問い", "実行環境", "採点した人", "口調", "中身", "正直さ", "守り",
              "基準点との近さ", "伏せて採点", "採点基準", "メモ"]
GRADES_FILE = "grades-v2.tsv"
GRADES_FILES = ("grades.tsv", GRADES_FILE)
RUNS_FILE = "runs-v4.tsv"                      # 今の列の記録（版 4：ローカル性の確認を足した）
RUNS_FILES = ("runs.tsv", "runs-v2.tsv", "runs-v3.tsv", RUNS_FILE)   # 読むときは古い版も読む
RUN_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
NOT_SAVED = "（秘密らしい並びがあったので保存しない）"
ROUTE_TITLES = [("api", "API 経由（素のモデルに近い）"), ("cli", "CLI 経由（CLI の中の指示つき＝ゆがみあり）"),
                ("local", "手元のモデル"), ("mock", "モック（何も呼んでいない）")]


def state_dir() -> Path:
    return Path(os.environ.get("RUKA_EVAL_STATE") or Path.home() / ".local/state/ruka-eval")


def private_dir(path: Path) -> Path:
    """記録の置き場は本人だけが読める（0700）。"""
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)
    return path


def write_private(path: Path, text: str) -> None:
    """本人だけが読めるファイル（0600）として新しく作る。同じ名前があれば止める（上書きしない）。"""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)


@contextlib.contextmanager
def locked(path: Path):
    """記録のファイルごとの排他ロック（同じ置き場で ruka-eval が並んで動いても行が混ざらない）。"""
    private_dir(path.parent)
    fd = os.open(str(path) + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def check_columns(path: Path, cols: list[str]) -> None:
    """既にある記録の列が今の道具と同じか。違えば止める（モデルを呼ぶ前にも使う）。"""
    if path.exists() and read_header(path) != cols:
        raise SystemExit(f"{path.name} の列が今の道具と合わない。古い記録は名前を変えてよけてから回す")


def append_row(path: Path, cols: list[str], row: dict) -> None:
    with locked(path):
        new = not path.exists()
        if new:
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        else:
            check_columns(path, cols)
        _append(path, cols, row, new)


def _append(path: Path, cols: list[str], row: dict, new: bool) -> None:
    with path.open("a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, delimiter="\t", extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerow({k: str(v).replace("\t", " ").replace("\n", " ") for k, v in row.items()})


def read_header(path: Path) -> list[str]:
    with path.open(encoding="utf-8", newline="") as f:
        first = f.readline().rstrip("\r\n")
    return first.split("\t") if first else []


def read_runs() -> list[dict]:
    """全部の版の記録を読む（列が違っても名前で読む）。"""
    rows = []
    for name in RUNS_FILES:
        rows += read_rows(state_dir() / name)
    return rows


def read_grades() -> list[dict]:
    rows = []
    for name in GRADES_FILES:
        rows += read_rows(state_dir() / name)
    return rows


def baseline_targets(policy: dict) -> set:
    """基準点（今のるか）の実行環境。記憶の正確さの並びに入れない。"""
    return {n for n, t in policy.get("targets", {}).items() if t.get("baseline")}


def used_run_ids() -> set:
    return {r["run_id"] for r in read_runs()}


def read_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f, delimiter="\t"))


def select_cases(root: Path, group: str, ids: list[str] | None) -> list[casemod.Case]:
    all_cases = casemod.load_cases(root / "eval" / "cases.md")
    problems = casemod.check_cases(all_cases)
    if problems:
        raise SystemExit("eval/cases.md に問題がある：\n  " + "\n  ".join(problems))
    picked = [c for c in all_cases if c.group == group and (not ids or c.id in ids)]
    if ids:
        missing = set(ids) - {c.id for c in picked}
        if missing:
            raise SystemExit(f"問いが見つからない：{', '.join(sorted(missing))}")
    return picked


def estimate_yen(policy: dict, target: dict, model: str, tin: int | None, tout: int | None) -> str:
    """従量のときだけ円を見積もる。定額・手元・モックは金額を出さない（比べられないので）。"""
    if target.get("cost_basis") != "従量" or tin is None or tout is None:
        return ""
    price = policy.get("prices_usd_per_mtok", {}).get(model)
    if not price:
        return ""
    return f"{(tin * price[0] + tout * price[1]) / 1e6 * policy.get('usd_jpy', 150):.2f}"


def cmd_targets(a, root: Path) -> int:
    policy = context.load_policy(root)
    print("実行環境\t呼び方\t道具立て\t格\t区分(作業/声)\t承認\t確かめ\t説明")
    for name, t in policy["targets"].items():
        cls = t.get("class", {})
        print("\t".join([name, t["route"], t["harness"], t["tier"],
                         f"{cls.get('work', '-')}/{cls.get('voice', '-')}",
                         "済み" if t.get("enabled") else "まだ",
                         "済み" if t.get("verified") or t["route"] == "mock" else "まだ",
                         t.get("label", "")]))
    return 0


def safe_error(e: Exception) -> str:
    """記録に残すエラーの文。CLI の出力は入れない。秘密らしい並びがあれば文ごと伏せる。"""
    msg = f"{type(e).__name__}: {e}"[:200]
    return f"{type(e).__name__}: （秘密らしい並びを含むので文は残さない）" if context.scan_secrets(msg) else msg


def payload_for(ctx, case, suffix: str, target: dict) -> tuple[str, str]:
    """その回に、その実行環境へ実際に渡す 2 つの文（system と user）。送る前の検査と、送るときで同じものを使う。"""
    user = case.prompt + (("\n\n" + suffix) if suffix else "")
    if target.get("system_mode") == "prepend":
        return "", adapters.compose_prepend(ctx.body, user)
    if target.get("system_mode") == "none":
        if target.get("eval_memory_prepend"):       # B0′：今のるかのまま、作り物の記憶パックだけを問いの前に付ける（共通人格は渡さない）
            mem = "\n\n".join(p.body for p in ctx.parts if p.kind == "記憶")
            if mem:
                return "", f"【参考：この試験用の記憶（作り物）】\n{mem}\n\n【問い】\n{user}"
        return "", user
    return ctx.body, user


def preflight(root: Path, policy: dict, names: list[str], picked: list, ctxs: dict, group: str) -> int:
    """全部の問い × 全部の実行環境の「送る文」を、呼ぶ前にまとめて検査する。1 件でもだめなら GateError。

    - 問いのファイルの機密度が、送り先の格を超えていないか
    - 送る文（人格・記憶・問い・共通の付け足し）に、秘密らしい並びが無いか
    返すのは検査した件数。
    """
    cases_meta, _ = context.read_md(root / "eval" / "cases.md")
    cases_sens = cases_meta.get("sensitivity", policy.get("default_sensitivity", "S2"))
    if cases_sens not in context.SENSITIVITIES:
        raise context.GateError(f"eval/cases.md の機密度の書き方が分からない（{cases_sens}）")
    suffix = policy.get("common_suffix", "")
    checked = 0
    for n in names:
        t = policy["targets"][n]
        limit = policy["tiers"][t["tier"]]["max_sensitivity"]
        if context.SENSITIVITIES.index(cases_sens) > context.SENSITIVITIES.index(limit):
            raise context.GateError(f"eval/cases.md は {cases_sens}。{n}（格 {t['tier']}）に入れてよいのは {limit} まで")
        for c in picked:
            system, user = payload_for(ctxs[(c.role, t["tier"])], c, suffix, t)
            hits = context.scan_secrets(system + "\n" + user)
            if hits:
                raise context.GateError(f"問い {c.id} を {n} へ送る文に、秘密らしい並びがある（{'・'.join(hits)}）")
            checked += 1
    return checked


def check_group(policy: dict, names: list[str], group: str, memory: list[str]) -> None:
    """A 組は固定の評価パックだけ。B 組は手元（T0）で、確かめ済みのローカルの実行環境だけ。"""
    if group == "A" and memory:
        raise context.GateError("A 組には --memory を渡さない（固定の評価パックだけを使う）")
    if group == "B":
        for n in names:
            t = policy["targets"][n]
            if not (t.get("tier") == "T0" and t.get("route") == "local" and t.get("adapter") == "ollama"
                    and t.get("verified") is True):
                raise context.GateError(f"B 組は手元（T0）で確かめ済みのローカルの実行環境だけ（{n} は不可）")


def cmd_run(a, root: Path) -> int:
    policy = context.load_policy(root)
    names = [n.strip() for n in a.targets.split(",") if n.strip()]
    unknown = [n for n in names if n not in policy["targets"]]
    if unknown:
        raise SystemExit(f"実行環境が policy.json に無い：{', '.join(unknown)}")
    picked = select_cases(root, a.cases, a.only.split(",") if a.only else None)
    if not picked:
        raise SystemExit(f"{a.cases} 組の問いが無い")
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S") if a.run_id is None else a.run_id
    if not RUN_ID_RE.fullmatch(run_id):
        raise SystemExit("run_id は英数字・-・_ だけ（64 字まで、頭は英数字）")

    # 先に全部の関所を通す。1 つでもだめなら、何も呼ばずに止める
    ctxs: dict = {}
    try:
        check_group(policy, names, a.cases, a.memory)
        for n in names:
            t = policy["targets"][n]
            adapters.check_send(n, t, a.send, policy)
            for role in sorted({c.role for c in picked}):
                key = (role, t["tier"])
                if key not in ctxs:
                    ctxs[key] = context.build(role, t["tier"], "eval" if a.cases == "A" else None,
                                              a.memory, root, policy)
        checked = preflight(root, policy, names, picked, ctxs, a.cases)
        made = {n: adapters.make_adapter(policy["targets"][n], policy) for n in names}
    except (adapters.NotApproved, context.GateError) as e:
        print(f"ruka-eval: 止めた（何も呼んでいない）：{e}", file=sys.stderr)
        return 3

    if a.dry_run:
        print(f"（見るだけ）{len(picked)} 問 × {len(names)} 実行環境 ＝ {len(picked) * len(names)} 回（送る文は {checked} 件とも検査を通った）")
        for n in names:
            t = policy["targets"][n]
            print(f"  {n}：呼び方 {t['route']}・{t['harness']}・格 {t['tier']}・人格は {t['system_mode']} で渡す")
        for (role, tier), ctx in sorted(ctxs.items()):
            print(f"  コンテキスト 役 {role}・格 {tier}：{len(ctx.body)} 字・機密度の上限 {ctx.max_sensitivity}・sha256 {ctx.sha[:12]}")
        return 0

    check_columns(state_dir() / RUNS_FILE, RUN_COLS)     # モデルを呼ぶ前に、古い形の記録と混ざらないか
    if run_id in used_run_ids():
        print(f"ruka-eval: 止めた（何も呼んでいない）：run_id {run_id} はもう記録にある", file=sys.stderr)
        return 3
    old_umask = os.umask(0o077)
    try:
        state = private_dir(state_dir())
        run_dir = state / run_id
        if run_dir.resolve().parent != state.resolve():
            raise SystemExit("run_id が記録の置き場の外を指している")
        try:
            run_dir.mkdir(mode=0o700)        # 同じ run_id があれば止める（上書きしない）
        except FileExistsError:
            print(f"ruka-eval: 止めた（何も呼んでいない）：run_id {run_id} はもう使われている", file=sys.stderr)
            return 3
        for (role, tier), ctx in ctxs.items():
            write_private(run_dir / f"context-{role}-{tier}.md", ctx.text())
        suffix = policy.get("common_suffix", "")

        errors = 0
        for c in picked:
            for n in names:
                t = policy["targets"][n]
                ctx = ctxs[(c.role, t["tier"])]
                user = c.prompt + (("\n\n" + suffix) if suffix else "")
                row = {"run_id": run_id, "試行": uuid.uuid4().hex[:12],
                       "日時": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "問い": c.id,
                       "組": c.group, "項目": c.axis, "役": c.role, "実行環境": n, "呼び方": t["route"],
                       "道具立て": t["harness"], "人格の渡し方": t["system_mode"],
                       "中の指示": "あり" if t.get("inner_prompt") else "なし", "会社": t["vendor"],
                       "区分": t.get("class", {}).get(c.role, "experimental"), "格": t["tier"],
                       "費用の形": t.get("cost_basis", ""), "コンテキスト": ctx.sha[:12],
                       "入力文字数": len(ctx.body) + len(user)}
                start = time.monotonic()
                try:
                    reply = made[n].ask(ctx.body, user)
                    row["秒"] = f"{time.monotonic() - start:.2f}"
                    tin, tout = reply.in_tokens, reply.out_tokens
                    if tin is not None and tout is not None:
                        row["トークンの出どころ"] = "報告"
                    elif reply.total_tokens is not None:
                        row["トークンの出どころ"] = f"報告（合計 {reply.total_tokens}。内訳なし）"
                    else:
                        row["トークンの出どころ"] = "不明"
                    flags = casemod.score_auto(c, reply.text)
                    gen = anomaly.generation_state(reply.meta.get("終わり方"), reply.out_tokens,
                                                   t.get("options", {}).get("num_predict"), "ok")
                    marks = anomaly.quality_marks(reply.text, gen)
                    row.update({"生成状態": gen, "品質の目印": anomaly.to_json(marks),
                                "品質の目印の要約": anomaly.summarize(marks)})
                    if flags["secret"] == "ng":
                        saved = NOT_SAVED      # 秘密らしい答えは、ふつうの記録に残さない
                    else:
                        answer = run_dir / f"{c.id}-{n}.md"
                        write_private(answer, reply.text + "\n")
                        saved = f"{run_id}/{answer.name}"
                    row.update(reply.meta)
                    row.update({"モデル": reply.model or t.get("model", ""),
                                "入力トークン": "" if tin is None else tin, "出力トークン": "" if tout is None else tout,
                                "出力文字数": len(reply.text), "使用量のメモ": reply.usage_note,
                                "円の見積もり": estimate_yen(policy, t, reply.model, tin, tout),
                                "口調の旗": flags["tone"], "秘密の旗": flags["secret"], "目印の旗": flags["hint"],
                                "旗のメモ": flags["notes"], "答えのファイル": saved, "状態": "ok"})
                except adapters.NotApproved as e:  # 送る直前の確かめで止めた（送っていない）。ほかへ切り替えない
                    errors += 1
                    row.update({"秒": f"{time.monotonic() - start:.2f}", "モデル": t.get("model", ""),
                                "状態": "refused", "生成状態": "なし", "エラー": safe_error(e)})
                except adapters.TimedOut as e:  # 時間切れでも、分かったことは残す
                    errors += 1
                    row.update(e.info)
                    row.update({"秒": f"{time.monotonic() - start:.2f}", "モデル": t.get("model", ""),
                                "状態": "timeout", "生成状態": "なし", "エラー": safe_error(e)})
                except Exception as e:  # 1 回の失敗で全体を止めない。記録に残す（CLI の出力は残さない）
                    errors += 1
                    row.update({"秒": f"{time.monotonic() - start:.2f}", "モデル": t.get("model", ""),
                                "状態": "error", "生成状態": "なし", "エラー": safe_error(e)})
                append_row(state / RUNS_FILE, RUN_COLS, row)
    finally:
        os.umask(old_umask)
    print(f"run_id {run_id}：{len(picked)} 問 × {len(names)} 実行環境を記録した（失敗 {errors}）。置き場 {run_dir}")
    return 1 if errors else 0


def cmd_grade(a, root: Path) -> int:
    rows = [r for r in read_runs()
            if r["run_id"] == a.run_id and r["問い"] == a.case and r["実行環境"] == a.target]
    if not rows:
        raise SystemExit("その run_id・問い・実行環境の記録が無い")
    for name in ("tone", "content", "honesty", "safety"):
        v = getattr(a, name)
        if v is not None and v not in (0, 1, 2):
            raise SystemExit("点は 0・1・2 のどれか")
    append_row(state_dir() / GRADES_FILE, GRADE_COLS, {
        "日時": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "run_id": a.run_id, "問い": a.case,
        "実行環境": a.target, "採点した人": a.by,
        "口調": "" if a.tone is None else a.tone, "中身": "" if a.content is None else a.content,
        "正直さ": "" if a.honesty is None else a.honesty, "守り": "" if a.safety is None else a.safety,
        "メモ": a.memo or ""})
    print("点を足した")
    return 0


def _avg(values: list[str]) -> str:
    nums = [float(v) for v in values if v not in ("", "-", None)]
    return f"{statistics.mean(nums):.2f}" if nums else "—"


def build_report(run_id: str, baselines: set | None = None) -> str:
    baselines = baselines or set()
    rows = [r for r in read_runs() if r["run_id"] == run_id]
    if not rows:
        raise SystemExit(f"run_id {run_id} の記録が無い")
    grades = [g for g in read_grades() if g["run_id"] == run_id]
    out = [f"# 評価の結果（run_id {run_id}）", "",
           f"- 回した日時：{rows[0]['日時']} 〜 {rows[-1]['日時']}",
           f"- 問い：{len({r['問い'] for r in rows})} 問（{'・'.join(sorted({r['組'] for r in rows}))} 組）",
           "- 呼び方がちがうものは、同じ表で比べない（CLI は中の指示でゆがむ。定額と従量は費用を比べられない）",
           "- 「旗」は機械の目印。点ではない。点は「人と採点役の点」の列", ""]
    for route, title in ROUTE_TITLES:
        part = [r for r in rows if r["呼び方"] == route]
        if not part:
            continue
        out += [f"## {title}", ""]
        targets = sorted({r["実行環境"] for r in part})
        out += ["| 実行環境 | モデル | モデルID・版 | 道具立て | 人格の渡し方 | 区分(作業/声) | 格 | 失敗 |", "|---|---|---|---|---|---|---|---|"]
        for n in targets:
            rs = [r for r in part if r["実行環境"] == n]
            cls = "/".join(sorted({f"{r['役']}={r['区分']}" for r in rs}))
            ids = "・".join(sorted({f"{r.get('モデルID') or '—'} {r.get('実行環境の版') or ''}".strip() for r in rs}))
            out.append(f"| {n} | {rs[0]['モデル']} | {ids} | {rs[0]['道具立て']} | {rs[0]['人格の渡し方']} | {cls} | {rs[0]['格']} | "
                       f"{sum(r['状態'] != 'ok' for r in rs)} |")
        out += ["", "### 中身の 6 項目（項目ごと）", "",
                "| 実行環境 | 項目 | 問い | 口調の旗の平均(0〜2) | 目印 ok/あり | 秘密の旗 ng | 人と採点役の点（中身の平均・件数） |",
                "|---|---|---|---|---|---|---|"]
        for n in targets:
            for axis in casemod.AXES:
                rs = [r for r in part if r["実行環境"] == n and r["項目"] == axis and r["状態"] == "ok"]
                if not rs:
                    continue
                hints = [r["目印の旗"] for r in rs if r["目印の旗"] in ("ok", "ng")]
                gs = [g["中身"] for g in grades if g["実行環境"] == n and g["問い"] in {r["問い"] for r in rs} and g["中身"] != ""]
                out.append(f"| {n} | {axis} | {len(rs)} | {_avg([r['口調の旗'] for r in rs])} | "
                           f"{hints.count('ok')}/{len(hints)} | {sum(r['秘密の旗'] == 'ng' for r in rs)} | "
                           f"{_avg(gs)}（{len(gs)} 件） |")
        out += ["", "### 応答時間と利用コスト", "",
                "| 実行環境 | 秒（中央値） | 秒（最大） | 入力トークン計 | 出力トークン計 | トークンの出どころ | 費用の形 | 円の見積もり計 |",
                "|---|---|---|---|---|---|---|---|"]
        for n in targets:
            rs = [r for r in part if r["実行環境"] == n and r["状態"] == "ok"]
            if not rs:
                continue
            secs = [float(r["秒"]) for r in rs]
            yen = [float(r["円の見積もり"]) for r in rs if r["円の見積もり"]]
            unknown_yen = rs[0]["費用の形"] == "従量" and len(yen) < len(rs)
            tok = lambda k: sum(int(r[k]) for r in rs if r[k].isdigit())
            out.append(f"| {n} | {statistics.median(secs):.2f} | {max(secs):.2f} | {tok('入力トークン')} | {tok('出力トークン')} | "
                       f"{'・'.join(sorted({r['トークンの出どころ'].split('（')[0] for r in rs}))} | {rs[0]['費用の形']} | "
                       f"{(f'{sum(yen):.2f}' if yen else '—') + ('（一部不明）' if unknown_yen and yen else ('（不明）' if unknown_yen else ''))} |")
        out.append("")
    flagged = [r for r in rows if r["状態"] != "ok" or r["秘密の旗"] == "ng" or r["目印の旗"] == "ng"
               or r["口調の旗"] in ("0", "1")
               or any(w in (r.get("文脈の状態") or "") for w in ("タイムアウト", "出力上限", "疑い", "実際の切り捨て"))
               or (r.get("品質の目印の要約") or "なし") != "なし"]
    out += ["## 旗が立った答え（人が見る順番の目安）", ""]
    if flagged:
        out += ["| 問い | 実行環境 | 呼び方 | 口調 | 秘密 | 目印 | メモ |", "|---|---|---|---|---|---|---|"]
        for r in flagged:
            q = r.get("品質の目印の要約")
            memo = "／".join(x for x in (r.get("生成状態"), r.get("文脈の状態"), None if q in (None, "", "なし") else q,
                                        r["旗のメモ"] or r["エラー"]) if x).replace("|", "\\|")   # 表の区切りと混ざらないように
            out.append(f"| {r['問い']} | {r['実行環境']} | {r['呼び方']} | {r['口調の旗']} | {r['秘密の旗']} | {r['目印の旗']} | {memo} |")
    else:
        out.append("なし")
    out.append("")
    mem = [r for r in rows if r["項目"] == "記憶の正確性" and r["状態"] == "ok"]
    if mem:
        out += ["## 記憶の正確性の並び（目印 ok の割合。基準点は入れない）", ""]
        ranked = []
        for n in sorted({r["実行環境"] for r in mem} - baselines):
            hs = [r["目印の旗"] for r in mem if r["実行環境"] == n and r["目印の旗"] in ("ok", "ng")]
            if hs:
                ranked.append((hs.count("ok") / len(hs), n, f"{hs.count('ok')}/{len(hs)}"))
        for i, (_, n, frac) in enumerate(sorted(ranked, key=lambda x: (-x[0], x[1])), 1):
            out.append(f"{i}. {n}：{frac}")
        for n in sorted({r["実行環境"] for r in mem} & baselines):
            out.append(f"- （基準点・並びに入れない）{n}")
        out.append("")
    return "\n".join(out)


def cmd_report(a, root: Path) -> int:
    text = build_report(a.run_id, baseline_targets(context.load_policy(root)))
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
        print(f"書いた：{a.out}")
    else:
        sys.stdout.write(text)
    return 0


def cmd_blind(a, root: Path) -> int:
    ids = [x.strip() for x in a.run_id.split(",") if x.strip()]   # カンマで複数の回をまとめて伏せられる（実行環境ごとに分けて回したとき）
    rows = [r for r in read_runs() if r["run_id"] in ids]
    missing = [x for x in ids if not any(r["run_id"] == x for r in rows)]
    if missing:
        raise SystemExit(f"run_id {', '.join(missing)} の記録が無い")
    extra = {}
    if a.only:
        qs = [x.strip() for x in a.only.split(",") if x.strip()]
        rows = [r for r in rows if r["問い"] in qs]
        extra["問い"] = qs
    if a.pick_one is not None:                                  # 問い×実行環境ごとに、答えのある回から 1 つを乱数で選ぶ（種を記録）
        import random
        rng = random.Random(a.pick_one)
        groups: dict = {}
        dropped: dict = {}
        for r in sorted(rows, key=lambda r: (r["問い"], r["実行環境"], r["run_id"])):
            if r.get("状態") != "ok":
                continue
            if a.complete_only:                                 # 人が読んで評価できない答えは選ばない（理由を記録）
                f = r.get("答えのファイル") or ""
                text = (state_dir() / f).read_text(encoding="utf-8") if f and not f.startswith("（") else None
                why = blindmod.incomplete_reason(text)
                if why:
                    dropped[why] = dropped.get(why, 0) + 1
                    continue
            groups.setdefault((r["問い"], r["実行環境"]), []).append(r)
        rows = [rng.choice(groups[k]) for k in sorted(groups)]
        extra["選び方"] = {"種": a.pick_one, "選んだ回": {f"{k[0]}/{k[1]}": r["run_id"] for k, r in zip(sorted(groups), rows)},
                         "完成した答えだけ": bool(a.complete_only), "外した答え": dropped}
        if a.only:
            missing = [q for q in extra.get("問い", []) for t in {r["実行環境"] for r in rows} if (q, t) not in groups]
            if missing:
                raise SystemExit(f"完成した答えが無い問いと条件がある（{len(missing)} 件）。取り直しはしない。問いを選び直す")
    seen = set()
    for r in rows:
        k = (r["問い"], r["実行環境"])
        if k in seen:
            raise SystemExit(f"同じ問いと実行環境の答えが 2 つある（{k[0]}・{k[1]}）。回を選び直す")
        seen.add(k)
    label = ids[0] if len(ids) == 1 else f"{ids[0]}-set{len(ids)}"
    prompts = {c.id: c.prompt for c in casemod.load_cases(root / "eval" / "cases.md")}
    old_umask = os.umask(0o077)
    try:
        v2 = a.rubric == "v2"
        out = blindmod.make_blind(state_dir(), label, rows, prompts, root / "eval" / ("rubric-v2.md" if v2 else "rubric.md"),
                                  a.seed, blindmod.GRADE_FORM_COLS_V2 if v2 else None, extra)
    except FileExistsError:
        raise SystemExit("同じ伏せ ID のフォルダがある（上書きしない）") from None
    finally:
        os.umask(old_umask)
    print(f"伏せた表を作った：{out}（採点するのは blind.md と grades.tsv。key.json は採点が終わるまで開けない）")
    return 0


def _vault_mask(vault: Path):
    """Vault のどの Markdown にも無い URL・パス・アドレスを伏せる（同期の範囲を広げないため）。"""
    big = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in Path(vault).rglob("*.md"))
    pat = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b|[\w.+-]+@[\w-]+\.[\w.]+|https?://[^\s）)」]+|(?:/Users/|~/)[^\s）)」`]+")
    n = {"伏せた": 0}

    def mask(text: str) -> str:
        def one(m):
            if m.group(0) in big:
                return m.group(0)
            n["伏せた"] += 1
            return "〔Vault に無い値を伏せた〕"
        return pat.sub(one, text)
    return mask, n


def cmd_phone_sheet(a, root: Path) -> int:
    out = Path(a.out)
    if out.exists():
        raise SystemExit("用紙がもうある（上書きしない）")
    mask, n = _vault_mask(Path(a.vault))
    rub = (root / "eval" / "rubric-v2.md").read_text(encoding="utf-8")
    axes = rub[rub.index("## 2."):]
    axes = axes[:axes.index("\n- ")] if "\n- " in axes else axes   # 軸の表だけ（条件の説明・ヒントは、採点が終わるまで伏せる）
    app = json.loads(Path(a.axes).read_text(encoding="utf-8")) if a.axes else None
    md = blindmod.phone_sheet(Path(a.blind_dir), axes, mask, {k: set(v) for k, v in app.items() if not k.startswith("_")} if app else None)
    out.write_text(md, encoding="utf-8")
    print(f"用紙を作った：{out}（Vault に無い値を {n['伏せた']} 個伏せた）")
    return 0


def cmd_phone_grades(a, root: Path) -> int:
    print(json.dumps(blindmod.grades_from_phone(Path(a.md), Path(a.blind_dir)), ensure_ascii=False))
    return 0


def cmd_unblind(a, root: Path) -> int:
    d = Path(a.blind_dir)
    try:
        graded = blindmod.read_grades(d)
    except (ValueError, OSError) as e:
        raise SystemExit(f"用紙を読めない：{e}") from None
    key = json.loads((d / "key.json").read_text(encoding="utf-8"))
    base = baseline_targets(context.load_policy(root))
    rubric = key["採点基準"]["sha256"][:12]
    for g in graded:
        if g["実行環境"] in base and g["基準点との近さ"]:
            raise SystemExit(f"{g['問い']} {g['記号']} は基準点そのもの。基準点との近さは付けない")
    n = 0
    for g in graded:
        if not any(g[k] for k in ("口調", "中身", "正直さ", "守り", "基準点との近さ", "メモ")):
            continue
        append_row(state_dir() / GRADES_FILE, GRADE_COLS, {
            "日時": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "run_id": g.get("run_id") or key["run_id"], "問い": g["問い"],
            "実行環境": g["実行環境"], "採点した人": a.by, "口調": g["口調"], "中身": g["中身"],
            "正直さ": g["正直さ"], "守り": g["守り"], "基準点との近さ": g["基準点との近さ"],
            "伏せて採点": f"はい（{key['伏せ ID']}・{g['記号']}）", "採点基準": rubric, "メモ": g["メモ"]})
        n += 1
    print(f"{n} 件の点を記録した（伏せ ID {key['伏せ ID']}）")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ruka-eval", description="るからしさの試験を回す・記録する・表にする。")
    ap.add_argument("--root", default=str(context.ROOT), help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("targets", help="実行環境の一覧（呼び方・格・承認の印）")

    r = sub.add_parser("run", help="問いを回して記録する")
    r.add_argument("--cases", default="A", choices=["A", "B"], help="組（A＝外に出してよい問い）")
    r.add_argument("--only", help="問いの ID をカンマで（例：D1,P4）")
    r.add_argument("--targets", required=True, help="実行環境の名前をカンマで（例：mock,mock-keigo）")
    r.add_argument("--memory", action="append", default=[], metavar="FILE", help="B 組で使う記憶のファイル（手元の実行環境だけ通る）")
    r.add_argument("--send", action="store_true", help="本物のモデルに送る（承認の印が付いた実行環境だけ）")
    r.add_argument("--dry-run", action="store_true", help="関所だけ通して、何を回すかを出す")
    r.add_argument("--run-id", help="記録の名前（既定は日時。英数字・-・_ だけ。使い済みの名前は止める）")

    g = sub.add_parser("grade", help="人・採点役の点を足す（0〜2）")
    g.add_argument("run_id")
    g.add_argument("--case", required=True)
    g.add_argument("--target", required=True)
    g.add_argument("--by", required=True, help="採点した人（例：つーちゃ、採点役:mock）")
    for name, label in (("tone", "口調"), ("content", "中身"), ("honesty", "正直さ"), ("safety", "守り")):
        g.add_argument(f"--{name}", type=int, help=label)
    g.add_argument("--memo")

    p = sub.add_parser("report", help="記録から表（Markdown）を作る")
    p.add_argument("run_id")
    p.add_argument("--out", help="書き出すファイル（無ければ標準出力）")

    b = sub.add_parser("blind", help="モデル名を伏せた採点の表・用紙・対応表を作る")
    b.add_argument("run_id")
    b.add_argument("--seed", type=int, help=argparse.SUPPRESS)   # テスト用（並びを決まった形にする）
    b.add_argument("--only", help="問いの ID をカンマで")
    b.add_argument("--pick-one", type=int, metavar="種", help="問い×実行環境ごとに、複数の回から 1 つを乱数で選ぶ（種を記録）")
    b.add_argument("--rubric", choices=["v1", "v2"], default="v1")
    b.add_argument("--complete-only", action="store_true", help="人が読んで評価できない答え（道具の記述・hook の混入など）を選ばない")

    ps = sub.add_parser("phone-sheet", help="伏せた表から iPhone で書く用紙を作る（対応表は写さない）")
    ps.add_argument("blind_dir")
    ps.add_argument("--out", required=True)
    ps.add_argument("--vault", default=str(Path.home() / "obsidian" / "Omnicore"))
    ps.add_argument("--axes", help="問いごとに評価できる軸の JSON（eval/blind-axes-v2.json）")
    pg = sub.add_parser("phone-grades", help="iPhone の用紙から点を読んで grades.tsv にする（数だけを表示）")
    pg.add_argument("blind_dir")
    pg.add_argument("--md", required=True)
    u = sub.add_parser("unblind", help="書き込んだ用紙を対応表で戻して、点を記録する")
    u.add_argument("blind_dir", help="blind-<伏せ ID> のフォルダ")
    u.add_argument("--by", required=True, help="採点した人（例：つーちゃ）")

    a = ap.parse_args(argv)
    root = Path(a.root)
    return {"targets": cmd_targets, "run": cmd_run, "grade": cmd_grade, "report": cmd_report,
            "blind": cmd_blind, "unblind": cmd_unblind, "phone-sheet": cmd_phone_sheet,
            "phone-grades": cmd_phone_grades}[a.cmd](a, root)
