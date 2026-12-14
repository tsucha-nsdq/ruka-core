"""緊急時の切り替え（C5）の status と確かめ。Claude も、どのモデルも使わない（標準ライブラリと git・CLI の --version だけ）。

読むだけ。設定は変えない。判定は送るときの関所と同じ関数（adapters.check_send・isolation.drift・cli_version_drift）。
見せるもの：
  - 緊急時の候補（Gemini → GPT → 手元のモデル）ごとに、今の印・隔離の記録・CLI の版・送ってよいか
  - Console の会話ごとに、履歴の機密度の印（S1 以下と人が確かめた範囲）
事前承認の範囲は Vault の Ruka Core の docs/30_env/Claude停止時の切り替え手順（C5）.md の 8 節。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from . import adapters, chat, context, isolation

CANDIDATES = ("gemini-api", "gpt-user", "ollama-qwen3")
DEFAULT_LOCAL = Path.home() / ".local/state/ruka-console/policy-local.json"
DEFAULT_ALLOW = Path.home() / ".local/state/ruka-console/allow.json"
DEFAULT_RECORDS = Path.home() / ".local/state/ruka-eval/isolation-records-20261213.json"   # 隔離を確かめたときの記録


def _overlay(path: Path) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def target_status(policy: dict, name: str, overlay: dict, version_of=isolation.cli_version,
                  records: dict | None = None) -> dict:
    """1 つの送り先が、今の設定のままで送れるか（送らない）。"""
    t = dict(policy["targets"][name])
    over = (overlay.get("targets") or {}).get(name, {}) if overlay.get("scope") == context.LOCAL_SCOPE else {}
    for k in context.LOCAL_OVERLAY_KEYS:
        if k in over:
            t[k] = over[k]
    row = {"送り先": name, "格": t.get("tier"), "上限": policy["tiers"][t["tier"]]["max_sensitivity"],
           "開いている": all(t.get(k) is True for k in ("enabled", "verified")) and
           (t.get("adapter") != "command" or t.get("isolation_verified") is True),
           "プロジェクトの資料": t.get("project_ok") is True, "履歴の印が要る": bool(t.get("history_label_required"))}
    problems = []
    actual = dict(t)                                            # 今の印のまま（今送れるか）
    if t.get("adapter") == "command":
        rec = t.get("isolation_record") or (records or {}).get(name)
        if not isinstance(rec, dict):
            problems.append("隔離の記録が無い")
        else:
            t = dict(t, isolation_verified=True, isolation_record=rec)   # 開けたらどうなるか（記録を当てて比べるだけ）
            d = isolation.drift(policy, t)
            if d:
                problems.append(d)
            want = rec.get("CLI の版")
            if want:
                argv0 = t.get("version_argv0") or (t.get("argv") or ["?"])[0]
                try:
                    now = version_of(argv0)
                except Exception as e:                          # noqa: BLE001
                    now = f"?（{type(e).__name__}）"
                row["CLI の版"] = f"記録 {want}／今 {now}"
                v = isolation.cli_version_drift(t, now)
                if v:
                    problems.append(v)
    elif t.get("adapter") == "ollama":
        row["道"] = "手元（127.0.0.1）" if "127.0.0.1" in str(t.get("url", "")) else f"注意：{t.get('url')}"
    row["隔離・版の問題"] = problems
    row["開ければ送れる"] = not problems
    try:
        adapters.check_send(name, actual, True, policy)
        row["今送れる"] = not problems
    except adapters.NotApproved as e:
        row["今送れる"] = False
        row["止まる理由"] = str(e)[:120]
    return row


def session_status(sid: str) -> dict:
    try:
        info = chat.load_session(sid)
        msgs = chat.read_messages(sid)
    except Exception as e:                                      # noqa: BLE001
        return {"会話": sid, "読めない": type(e).__name__}
    lab = info.get("history_label") or {}
    last = msgs[-1]["seq"] if msgs else 0
    return {"会話": sid, "送り先": info.get("target"), "発言": last,
            "履歴の印": f"{lab['sensitivity']}（#{lab['covers_until']} まで、{lab['by']}）" if lab else "なし（未判定）",
            "未判定の行": max(0, last - lab.get("covers_until", 0)) if lab else last}


def status(root: Path = context.ROOT, local: Path | None = None, allow: Path | None = None,
           version_of=isolation.cli_version, records: dict | None = None) -> dict:
    os.environ.pop("RUKA_POLICY_LOCAL", None)                   # 重ねは自分で読む（プロセスの環境に左右されない）
    policy = json.loads((Path(root) / "policy" / "policy.json").read_text(encoding="utf-8"))
    overlay = _overlay(local or DEFAULT_LOCAL)
    records = _overlay(DEFAULT_RECORDS) if records is None else records
    rows = [target_status(policy, n, overlay, version_of, records) for n in CANDIDATES if n in policy["targets"]]
    try:
        chats = json.loads(Path(allow or DEFAULT_ALLOW).read_text(encoding="utf-8")).get("chats", [])
    except (OSError, ValueError):
        chats = []
    return {"送り先": rows, "会話": [session_status(s) for s in chats]}


def render(st: dict) -> str:
    out = ["# 緊急時の切り替えの status（読むだけ。何も変えていない）", ""]
    for r in st["送り先"]:
        mark = "◯ 今送れる" if r["今送れる"] else ("△ 開ければ送れる" if r["開ければ送れる"] else "✕ 開けても送れない")
        out.append(f"## {r['送り先']}（格 {r['格']}・機密度 {r['上限']} まで）：{mark}")
        for k in ("CLI の版", "道", "止まる理由"):
            if r.get(k):
                out.append(f"- {k}：{r[k]}")
        for p in r["隔離・版の問題"]:
            out.append(f"- 問題：{p}")
        out.append(f"- プロジェクトの資料の印：{'あり' if r['プロジェクトの資料'] else 'なし'}／履歴の印が要る：{'はい' if r['履歴の印が要る'] else 'いいえ'}")
        out.append("")
    out.append("## Console の会話の履歴の印")
    for c in st["会話"]:
        out.append(f"- {c['会話']}：" + "・".join(f"{k} {v}" for k, v in c.items() if k != "会話"))
    return "\n".join(out) + "\n"
