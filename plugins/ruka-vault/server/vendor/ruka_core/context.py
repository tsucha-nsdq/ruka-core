"""共通コンテキストの組み立て。LLM を呼ばない・ネットワークに出ない。

芯（identity）→ 役（role）→ 記憶（評価用のパックか、渡されたファイル）→ 承認の一覧、の順に
Markdown をつなぐだけ。つなぐ前に「送り先の格」で関所を通す：

- ファイルごとの機密度（このフォルダの中のファイルは frontmatter の sensitivity、無ければ S2。
  外から渡す記憶は policy.json の trusted_memory だけを信じ、ファイルの申告では下げられない）が、
  送り先の格（T0〜T3）で許される上限を超えたら、組み立てない
- できあがった文に、秘密の値らしい並びがあったら、組み立てない

関所はモデルへのお願いではなく、ここ（動かす側）で止める。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SENSITIVITIES = ["S0", "S1", "S2", "S3", "S4"]
ROLES = ["work", "voice"]
IDENTITY_MAX_CHARS = 1500

# 人格の文に書かない言葉（作る会社・モデル・道具の名前）
VENDOR_WORDS = re.compile(
    r"claude|anthropic|gpt|openai|gemini|google|codex|ollama|sonnet|haiku|opus|fable|qwen", re.I)

# 秘密の値らしい並び。当たったら名前だけを知らせる（値は出さない）
SECRET_PATTERNS = [
    ("API キーの形（sk-）", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}")),
    ("GitHub のトークンの形", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}")),
    ("AWS のキーの形", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Google の API キーの形", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}")),
    ("秘密鍵", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    # 字と数字の両方が混ざった 40 字以上（区切りの線や長い単語は当てない）
    ("長い英数字の並び", re.compile(
        r"(?<![A-Za-z0-9_/-])(?=[A-Za-z0-9_-]{0,200}[0-9])(?=[A-Za-z0-9_-]{0,200}[A-Za-z])"
        r"[A-Za-z0-9_-]{40,}(?![A-Za-z0-9_/-])")),
]


class GateError(Exception):
    """関所で止めた（機密度が送り先の格を超えた・秘密らしい並びがあった）。"""


def read_md(path: Path) -> tuple[dict, str]:
    """frontmatter（key: value の行だけ読む。入れ子は一番内側の名前で拾う）と本文を返す。

    本文からは <!-- --> の中（下書きの注）を外す。
    """
    text = Path(path).read_text(encoding="utf-8")
    meta: dict = {}
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end != -1:
            for line in text[4:end].splitlines():
                m = re.match(r"\s*([A-Za-z_][\w-]*)\s*:\s*(.*?)\s*(?:#.*)?$", line)
                if m and m.group(2):
                    meta[m.group(1)] = m.group(2).strip("\"'")
            text = text[end + 5:]
    body = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    body = re.sub(r"[ \t]+\n", "\n", body)          # 注を外したあとの行末の空白
    body = re.sub(r"\n{3,}", "\n\n", body).strip() + "\n"
    return meta, body


class PolicyLocalError(RuntimeError):
    """RUKA_POLICY_LOCAL（ファイルの外から重ねる設定）が読めない・信用できない。送らずに止める。"""


# 重ねてよいのは、送り先ごとのこの 5 つだけ（型もここで決める）。argv・sandbox・url などは重ねられない
LOCAL_OVERLAY_KEYS = {"enabled": bool, "verified": bool, "isolation_verified": bool,
                      "isolation_record": dict, "project_ok": bool,
                      "fictional_memory": dict}   # R1：確定した架空の記憶の sha256（{"sha256": …, "承認": …}）。Console の重ねでだけ


LOCAL_SCOPE = "console"


def _apply_local(policy: dict) -> dict:
    path = os.environ.get("RUKA_POLICY_LOCAL")
    if not path:
        return policy
    if os.environ.get("RUKA_POLICY_SCOPE") != LOCAL_SCOPE:       # Console の常駐（deploy/console/run.sh）だけが付ける。評価・Council・開発の実行は重ねない
        print(f"RUKA_POLICY_LOCAL: RUKA_POLICY_SCOPE={LOCAL_SCOPE} のプロセスではないので重ねない", file=sys.stderr)
        return policy
    p = Path(path)
    try:
        st = p.stat()
    except OSError as e:
        raise PolicyLocalError(f"RUKA_POLICY_LOCAL が読めない（{e.strerror}）") from None
    if not stat.S_ISREG(st.st_mode) or stat.S_IMODE(st.st_mode) != 0o600:
        raise PolicyLocalError("RUKA_POLICY_LOCAL は通常のファイルで、権限が 0600 でなければ読まない")
    try:
        local = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise PolicyLocalError("RUKA_POLICY_LOCAL が JSON として読めない") from None
    if not isinstance(local, dict):
        raise PolicyLocalError("RUKA_POLICY_LOCAL の形が違う（{\"targets\": {名前: {...}}}）")
    if local.get("scope") != LOCAL_SCOPE:
        print(f"RUKA_POLICY_LOCAL: ファイルに \"scope\": \"{LOCAL_SCOPE}\" が無いので重ねない", file=sys.stderr)
        return policy
    for k in local:
        if k not in ("targets", "scope"):
            print(f"RUKA_POLICY_LOCAL: キー {k!r} は重ねない（無視）", file=sys.stderr)
    targets = local.get("targets", {})
    if not isinstance(targets, dict):
        raise PolicyLocalError("RUKA_POLICY_LOCAL の targets の形が違う")
    base = policy.get("targets", {})
    for name, over in targets.items():
        if name not in base:
            print(f"RUKA_POLICY_LOCAL: 送り先 {name!r} は policy.json に無い（無視。新しい送り先は作れない）", file=sys.stderr)
            continue
        if not isinstance(over, dict):
            print(f"RUKA_POLICY_LOCAL: {name!r} の形が違う（無視）", file=sys.stderr)
            continue
        for k, v in over.items():
            typ = LOCAL_OVERLAY_KEYS.get(k)
            if typ is None or not isinstance(v, typ):
                print(f"RUKA_POLICY_LOCAL: {name}.{k} は重ねない（無視）", file=sys.stderr)
                continue
            base[name][k] = v
    return policy


def load_policy(root: Path = ROOT) -> dict:
    policy = json.loads((Path(root) / "policy" / "policy.json").read_text(encoding="utf-8"))
    return _apply_local(policy)


def scan_secrets(text: str) -> list[str]:
    """秘密の値らしい並びの「種類の名前」を返す。値そのものは返さない。"""
    return [name for name, pat in SECRET_PATTERNS if pat.search(text)]


@dataclass
class Part:
    kind: str           # 芯・役・記憶・承認
    path: Path
    sensitivity: str
    body: str

    @property
    def sha(self) -> str:
        return hashlib.sha256(self.body.encode("utf-8")).hexdigest()


@dataclass
class Context:
    role: str
    tier: str
    parts: list[Part] = field(default_factory=list)
    root: Path = ROOT

    @property
    def body(self) -> str:
        return "\n---\n\n".join(p.body for p in self.parts)

    @property
    def sha(self) -> str:
        return hashlib.sha256(self.body.encode("utf-8")).hexdigest()

    @property
    def max_sensitivity(self) -> str:
        return max((p.sensitivity for p in self.parts), key=SENSITIVITIES.index)

    def header(self) -> str:
        """何を入れたかの一覧。モデルに渡す文には入れず、記録に残す。"""
        lines = ["<!-- ruka-context", f"役: {self.role}", f"送り先の格: {self.tier}",
                 f"入れたものの機密度の上限: {self.max_sensitivity}", "入れたもの:"]
        for p in self.parts:
            try:
                shown = p.path.resolve().relative_to(Path(self.root).resolve())
            except ValueError:
                shown = p.path.name      # 外のファイルは名前だけ（場所を記録に残さない）
            lines.append(f"  - [{p.kind}] {shown} {p.sensitivity} sha256:{p.sha[:12]}")
        lines += [f"本文の sha256: {self.sha}", "-->", ""]
        return "\n".join(lines)

    def text(self, with_header: bool = True) -> str:
        return (self.header() if with_header else "") + self.body


def _part(kind: str, path: Path, default_sensitivity: str) -> Part:
    meta, body = read_md(path)
    sens = meta.get("sensitivity", default_sensitivity)
    if sens not in SENSITIVITIES:
        raise GateError(f"{path.name}: 機密度の書き方が分からない（{sens}）。S0〜S4 で書く")
    return Part(kind, Path(path), sens, body)


def _memory_part(path: Path, trusted: dict, default: str) -> Part:
    """外から渡された記憶のファイル。機密度は **ファイル自身の申告を信じない**。

    信じるのは policy.json の trusted_memory（つーちゃが承認した一覧：絶対パス → 機密度と中身の sha256）だけ。
    中身が承認のときから変わっていたら止める。
    一覧に無いファイルは既定（S2）。ファイルの申告は、機密度を **上げる** ときだけ効く（下げられない）。
    """
    part = _part("記憶", path, default)
    claimed = part.sensitivity
    entry = trusted.get(str(Path(path).expanduser().resolve()))
    if entry is None:
        base = default
    else:
        # 承認は「そのときの中身」に対して。{"sensitivity": "S1", "sha256": "<ファイル全体の sha256>"}
        if not isinstance(entry, dict) or "sensitivity" not in entry or "sha256" not in entry:
            raise GateError(f"{path.name}: trusted_memory には sensitivity と中身の sha256 を書く")
        actual = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        if actual != entry["sha256"]:
            raise GateError(f"{path.name}: 承認したときから中身が変わっている（sha256 が合わない）。承認し直す")
        base = entry["sensitivity"]
    if base not in SENSITIVITIES:
        raise GateError(f"trusted_memory の機密度の書き方が分からない（{base}）")
    part.sensitivity = max(claimed, base, key=SENSITIVITIES.index)
    return part


def build(role: str, tier: str, pack: str | None = None, memory: list[str] | tuple = (),
          root: Path = ROOT, policy: dict | None = None) -> Context:
    """共通コンテキストを組み立てる。関所に引っかかったら GateError。"""
    root = Path(root)
    policy = policy or load_policy(root)
    if role not in ROLES:
        raise ValueError(f"役は {ROLES} のどれか（{role}）")
    if tier not in policy["tiers"]:
        raise ValueError(f"送り先の格は {sorted(policy['tiers'])} のどれか（{tier}）")
    default = policy.get("default_sensitivity", "S2")

    parts = [_part("芯", root / "persona" / "identity.md", default),
             _part("役", root / "persona" / "roles" / f"{role}.md", default)]
    if pack:
        parts.append(_part("記憶", root / "eval" / f"{'pack' if pack == 'eval' else pack}.md", default))
    trusted = {str(Path(k).expanduser().resolve()): v for k, v in policy.get("trusted_memory", {}).items()}
    for m in memory:
        parts.append(_memory_part(Path(m), trusted, default))
    parts.append(_part("承認", root / "policy" / "approval.md", default))

    limit = policy["tiers"][tier]["max_sensitivity"]
    for p in parts:
        if p.sensitivity == "S4":
            raise GateError(f"{p.path.name}: S4（秘密の値）はどこにも入れない")
        if SENSITIVITIES.index(p.sensitivity) > SENSITIVITIES.index(limit):
            raise GateError(f"{p.path.name} は {p.sensitivity}。送り先の格 {tier} に入れてよいのは {limit} まで")

    ctx = Context(role, tier, parts, root)
    hits = scan_secrets(ctx.body)
    if hits:
        raise GateError("秘密の値らしい並びがある（" + "・".join(hits) + "）。どのファイルかを確かめて外す")
    return ctx


def lint(root: Path = ROOT) -> list[str]:
    """人格の下書きの点検。問題の一覧を返す（空なら良い）。"""
    root = Path(root)
    problems = []
    files = [root / "persona" / "identity.md"] + [root / "persona" / "roles" / f"{r}.md" for r in ROLES]
    files += [root / "eval" / "pack.md", root / "policy" / "approval.md"]
    for f in files:
        if not f.exists():
            problems.append(f"{f.relative_to(root)}: ファイルが無い")
            continue
        meta, body = read_md(f)
        if "sensitivity" not in meta:
            problems.append(f"{f.relative_to(root)}: frontmatter に sensitivity が無い")
        if "persona" in f.parts:
            found = sorted({m.group(0) for m in VENDOR_WORDS.finditer(body)})
            if found:
                problems.append(f"{f.relative_to(root)}: 会社・モデルの名前が入っている（{', '.join(found)}）")
    ident = root / "persona" / "identity.md"
    if ident.exists():
        n = len(read_md(ident)[1])
        if n > IDENTITY_MAX_CHARS:
            problems.append(f"persona/identity.md: 芯が長い（{n} 字。{IDENTITY_MAX_CHARS} 字まで）")
    return problems


def main(argv: list[str] | None = None) -> int:
    import argparse
    import sys
    ap = argparse.ArgumentParser(
        prog="ruka-context",
        description="るかの共通コンテキスト（芯＋役＋記憶＋承認の一覧）を組み立てて標準出力に出す。LLM は呼ばない。")
    ap.add_argument("--role", choices=ROLES, help="役（work＝作業／voice＝声）")
    ap.add_argument("--tier", default="T2", help="送り先の格（T0 手元〜T3 学習されうる）。既定は T2")
    ap.add_argument("--pack", help="評価用の記憶パック（eval）")
    ap.add_argument("--memory", action="append", default=[], metavar="FILE",
                    help="記憶のファイル（何個でも）。機密度が書いていなければ S2＝手元（T0）にしか入らない")
    ap.add_argument("--no-header", action="store_true", help="先頭の「何を入れたか」の一覧を付けない")
    ap.add_argument("--check", action="store_true", help="人格の下書きを点検するだけ（長さ・会社名・機密度の書き忘れ）")
    ap.add_argument("--root", default=str(ROOT), help=argparse.SUPPRESS)
    a = ap.parse_args(argv)

    if a.check:
        problems = lint(Path(a.root))
        for p in problems:
            print("✘", p)
        if not problems:
            n = len(read_md(Path(a.root) / "persona" / "identity.md")[1])
            print(f"✔ 点検は通った（芯は {n} 字）")
        return 1 if problems else 0
    if not a.role:
        ap.error("--role が要る（--check のときは要らない）")
    try:
        ctx = build(a.role, a.tier, a.pack, a.memory, Path(a.root))
    except (GateError, ValueError, OSError) as e:
        print(f"ruka-context: 止めた：{e}", file=sys.stderr)
        return 2
    sys.stdout.write(ctx.text(with_header=not a.no_header))
    return 0
