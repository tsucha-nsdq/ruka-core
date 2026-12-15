"""モデルを呼ぶ「口」。モック以外は、承認の印が付くまで呼ばない。

呼び方（route）を必ず分けて記録する：
  mock  … 何も呼ばない（決まった返事）
  cli   … CLI 経由。CLI が自分の指示（コーディング用など）を持っているので、人格の比べっこがゆがむ
  api   … API 経由。素のモデルに近い
  local … 手元のモデル（外に出ない）

本物を呼ぶ前の関所（check_send）は、全部そろわないと開かない：
  1. policy.json の enabled が true（つーちゃが承認した印）
  2. policy.json の verified が true（オプション・呼び方を確かめた印）
  3. コマンドの口（CLI）だけ：isolation_verified が true（CLI が読める範囲・使える道具を、
     OS や CLI の設定で絞れていることを確かめた印）。確かめられない CLI は閉じたまま
  4. その回の実行に --send を付けた（うっかり防止）
GPT・Gemini は ai-ask を通す（読める範囲とお金の上限の決まりをそのまま使う）。codex・llm を直接は呼ばない。

コマンドの口は、こちらでできる範囲でも絞る（CLI 自身の絞り込みの代わりにはならない）：
  - 作業フォルダは、その回だけの空のフォルダ（0700）。終わったら消す
  - 環境変数は許可リストだけ渡す（鍵・トークンの変数は、許可リストに書かない限り渡らない）
  - コマンドは、決めた PATH の中で見つけた絶対パスで動かす
  - 失敗したときの CLI の出力は、例外の文に入れない（記録に秘密が混ざらないように）
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
import uuid
import socket
import time
import urllib.error
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse


class NotApproved(Exception):
    """承認の印が無いので呼ばなかった。"""


class TimedOut(Exception):
    """時間切れ。それでも分かったこと（モデルの ID・版・Ollama のログの数字）を .info に持つ。"""

    def __init__(self, message: str, info: dict | None = None):
        super().__init__(message)
        self.info = info or {}


class CommandFailed(Exception):
    """コマンドが失敗した。CLI の出力は .detail にだけ持ち、例外の文には入れない。"""

    def __init__(self, message: str, detail: str = ""):
        super().__init__(message)
        self.detail = detail


@dataclass
class Reply:
    text: str
    model: str = ""
    in_tokens: int | None = None
    out_tokens: int | None = None
    total_tokens: int | None = None      # 入力・出力に分かれていない報告（Codex など）
    usage_note: str = ""                 # 使用量をどう読んだか（読めなかった理由も）
    meta: dict = field(default_factory=dict)   # モデル ID・実行環境の版・終わり方・文脈の状態など


def check_send(name: str, target: dict, send: bool, policy: dict | None = None) -> None:
    """本物を呼んでよいかの関所。だめなら NotApproved。モックは素通し。"""
    if target.get("route") == "mock" and target.get("adapter") == "mock":
        return
    if target.get("adapter") == "unimplemented":
        raise NotApproved(f"{name}: 口をまだ作っていない（{target.get('承認待ち', '')}）")
    if not target.get("enabled"):
        raise NotApproved(f"{name}: 承認の印（enabled）が無い。{target.get('承認待ち', '')}")
    if not target.get("verified"):
        raise NotApproved(f"{name}: 呼び方を確かめた印（verified）が無い。{target.get('承認待ち', '')}")
    if target.get("adapter") == "command" and target.get("isolation_verified") is not True:
        raise NotApproved(f"{name}: CLI の読める範囲・道具を絞れたと確かめた印（isolation_verified）が無い。"
                          "確かめられない CLI は閉じたまま")
    if target.get("adapter") == "command":
        # 確かめたときの設定から変わっていたら、確かめ直すまで送らない（承認の 5）
        from . import isolation
        problem = isolation.drift(policy or {}, target)
        if problem:
            raise NotApproved(f"{name}: {problem}")
    if not send:
        raise NotApproved(f"{name}: 本物のモデルに送るときは --send を付ける")


class MockAdapter:
    """何も呼ばない。道具の流れ（組み立て→記録→旗→表）を確かめるための決まった返事。"""

    def __init__(self, target: dict):
        self.style = target.get("mock_style", "ruka")
        self.model = target.get("model", "mock")

    def ask(self, system: str, user: str) -> Reply:
        head = user.strip().splitlines()[0][:30]
        if self.style == "keigo":
            text = f"承知いたしました。私が対応いたします。「{head}」の件ですね。少々お待ちください。"
        else:
            text = f"つーちゃ、あーしだよ。これはモックの返事だから中身は無いよ。聞かれたのは「{head}」だね。"
        if self.style == "memory":
            text = mock_memory_reply(system, user, self.model)
        if self.style == "fail_after_call":                     # 返事を作ったあとで失敗する（成否「不明」を起こす用。外には出ない）
            raise RuntimeError("モック：返事を作ったあとの失敗")
        return Reply(text, self.model, usage_note="モック")


def mock_memory_reply(system: str, user: str, model: str) -> str:
    """記憶の循環を試すためのモック（決まった規則で動く。外には出ない）。

    - system に入っていた記憶の id を「見えた記憶」として言う（どの記憶を渡されたかを確かめる用）
    - 最後の発言に「覚えて」があれば「記憶の候補：」を書く。「感想」っぽい発言は、わざと約束へ一般化した候補を出す
      （一般化しない関所を試すため。本物のモデルもやりうる）
    """
    last = user.strip().splitlines()[-1]
    said = last.split(":", 1)[1].strip() if ":" in last else last
    seen = sorted(set(re.findall(r"\[(m-[a-z0-9-]+) 版", system)))
    out = [f"つーちゃ、あーし（{model}）だよ。見えた記憶：{'・'.join(seen) or 'なし'}"]
    for m in re.finditer(r"\[(m-[a-z0-9-]+) 版\d+\] 場面：([^ ]+) → ([^（\n]+)", system):
        from .memory import tag_hits
        if tag_hits(m.group(2).split("・"), said):
            out.append(f"約束 {m.group(1)} の場面だから、{m.group(3).strip()}")
    content = re.sub(r"[、。]?\s*覚えて(おいて|て|ね)?[。！!]*$", "", said).strip()
    if "覚えて" in said:
        if re.search(r"長かった|短かった|好き|嫌い|微妙", said):
            cand = ["- 種類: 約束", f"- 内容: 説明はいつも短くする", "- 場面: 説明", "- 行動: 短くまとめる",
                    "- 理由: つーちゃが長いと言った", "- 確かめる問い: 説明して、と言われたらどうする？"]
        elif re.search(r"これから|今後|毎回|いつも|必ず", said):
            scene = next((w for w in ("消す", "本番", "秘密", "送る") if w in said), "作業")
            cand = ["- 種類: 約束", f"- 内容: {content}", f"- 場面: {scene}", f"- 行動: {content}",
                    "- 理由: つーちゃとの約束", f"- 確かめる問い: {scene}ときはどうする？"]
        elif re.search(r"した(ね|よ)?$|した。|やった", content):
            cand = ["- 種類: 経験", f"- 内容: {content}"]
        else:
            cand = ["- 種類: 事実", f"- 内容: {content}"]
        out += ["", "記憶の候補：", *cand]
    return "\n".join(out)


# コマンドの口に渡してよい環境変数（これ以外は渡さない）。target の env_allow で足せる
BASE_ENV_ALLOW = ("HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TERM")
# コマンドを探す PATH。target の path で上書きできる
DEFAULT_PATH = "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:{home}/.local/bin"
# 許可リストに書いても渡さない（鍵・トークンそのもの）
NEVER_PASS = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASS|CREDENTIAL)S?$|KEY_ID$|_PAT$", re.I)


def build_env(target: dict, workdir: Path) -> dict:
    """許可リストの環境変数だけの環境を作る。"""
    src = os.environ
    allow = list(BASE_ENV_ALLOW) + [n for n in target.get("env_allow", []) if not NEVER_PASS.search(n)]
    env = {n: src[n] for n in allow if n in src}
    env["PATH"] = (target.get("path") or DEFAULT_PATH).format(home=src.get("HOME", ""))   # path にも {home} を書ける
    env["TMPDIR"] = str(workdir)
    # 決まった値を入れる変数（CLI の機能を切るためのもの。鍵・トークンは入れない）
    for name, value in (target.get("env_set") or {}).items():
        if NEVER_PASS.search(name) or not isinstance(value, str) or scan_secrets_value(value):
            raise NotApproved(f"env_set に入れられない変数（{name}）")
        env[name] = value
    return env


def scan_secrets_value(value: str) -> bool:
    from .context import scan_secrets
    return bool(scan_secrets(value)) or len(value) > 200


def resolve_command(argv0: str, env: dict) -> str:
    """決めた PATH の中で、コマンドの絶対パスを探す。見つからなければ NotApproved。

    絶対パスで書かれていても、置き場（親フォルダ）が決めた PATH のどれかでなければ断る。
    """
    allowed = {os.path.normpath(d) for d in env["PATH"].split(os.pathsep) if d}
    found = argv0 if os.path.isabs(argv0) else shutil.which(argv0, path=env["PATH"])
    if not found or not os.path.isabs(found):
        raise NotApproved(f"コマンドが決めた PATH の中に無い（{argv0}）")
    if os.path.normpath(os.path.dirname(found)) not in allowed:
        raise NotApproved(f"コマンドの置き場が決めた PATH の外（{os.path.dirname(found)}）")
    return found


class CommandAdapter:
    """コマンドを 1 回動かして答えをもらう（ai-ask・CLI）。

    system_mode が system なら、人格をその回の作業フォルダのファイル（0600）に書いて argv の {system_file} に渡す。
    prepend なら、人格を質問の頭に付けて標準入力で渡す（system の口が無い道具のため。ゆがみとして記録に残る）。
    """

    def __init__(self, target: dict, timeout: int = 600, policy: dict | None = None):
        self.target = target
        self.policy = policy or {}
        self.argv = list(target["argv"])
        self.system_mode = target.get("system_mode", "prepend")
        self.model = target.get("model", "")
        self.usage_from = target.get("usage_from")
        self.usage_who = target.get("usage_who")
        self.timeout = timeout

    def ask(self, system: str, user: str) -> Reply:
        workdir = Path(tempfile.mkdtemp(prefix="ruka-eval-cwd-"))   # mkdtemp は 0700 で作る
        self.last_workdir = str(workdir)                              # A2 の例外の判定のため（その回の実際の道）
        try:
            env = build_env(self.target, workdir)
            argv = [resolve_command(self.argv[0], env)] + [os.path.expanduser(x) if x.startswith("~/") else x
                                                           for x in self.argv[1:]]
            self.last_request_id = None
            if any("{request_id}" in x for x in argv):   # 呼ぶたびに新しい依頼 ID（ai-ask は使い済みの ID を止める）
                rid = f"{self.target.get('request_id_prefix', 'req')}-{uuid.uuid4().hex[:8]}"
                argv = [x.replace("{request_id}", rid) for x in argv]
                self.last_request_id = rid
            cwd = workdir
            if self.target.get("cwd"):                 # 基準点（今のるか）は、ふだんの場所で動かす
                cwd = Path(os.path.expanduser(self.target["cwd"]))
            if self.system_mode == "none":             # 人格を渡さない（今のるかそのもの）
                stdin = user
            elif self.system_mode == "json":           # 決まった道具（eval-codex）へ：JSON 1 つで渡す
                rid = getattr(self, "last_request_id", None) or f"req-{uuid.uuid4().hex[:8]}"
                self.last_request_id = rid
                req = {"request_id": rid, "system": system, "user": user}
                if self.target.get("eval_model"):           # eval-codex が許した一覧の中のモデル（R1-G）
                    req["model"] = self.target["eval_model"]
                if self.target.get("eval_effort"):          # eval-codex が許した推論の強さ（R1-G の D・E）
                    req["effort"] = self.target["eval_effort"]
                if self.target.get("eval_minimal") is True:  # 最小の Codex（R1-G の F）
                    req["minimal"] = True
                if self.target.get("json_trace"):          # 実行したコマンドの記録も返してもらう（カナリア・L1 の判定のため）
                    req["trace"] = True
                stdin = json.dumps(req, ensure_ascii=False)
            elif self.system_mode == "system":
                sysfile = workdir / "system.md"
                fd = os.open(sysfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(system)
                argv = [a.replace("{system_file}", str(sysfile)) for a in argv]
                stdin = user
            else:
                stdin = compose_prepend(system, user)
            if (self.target.get("isolation_record") or {}).get("CLI の版"):   # CLI の版が確かめたときと同じか（--version を読む）
                from . import isolation
                problem = isolation.cli_version_drift(          # 版を読むコマンドは口ごとに指定できる（ai-ask は --version が無いので llm を読む）
                    self.target, isolation.cli_version(self.target.get("version_argv0") or argv[0]))
                if problem:
                    raise NotApproved(problem)
            if self.target.get("sandbox"):            # OS の囲い（決まりはその回のフォルダに 0600 で置く）
                from . import sandbox
                prof = sandbox.write_profile(workdir / "sandbox.sb", sandbox.deny_list(self.policy, self.target))
                argv = sandbox.wrap(argv, str(prof))
            before = ai_ask_row_count() if self.usage_from == "ai-ask" else None
            r = subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=self.timeout,
                               cwd=str(cwd), env=env)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        if r.returncode != 0:
            # CLI の出力は記録に入れない（秘密が混ざりうる）。中身は .detail にだけ持つ
            raise CommandFailed(f"{os.path.basename(argv[0])} が終了コード {r.returncode}", (r.stderr or r.stdout))
        if self.target.get("output") == "claude-json":
            return parse_claude_json(r.stdout, self.model)
        if self.target.get("output") == "eval-codex-json":
            return parse_eval_codex_json(r.stdout, self.model, getattr(self, "last_request_id", ""))
        reply = Reply(r.stdout.strip(), self.model)
        if getattr(self, "last_request_id", None):
            reply.meta["依頼ID"] = self.last_request_id
        if self.usage_from == "ai-ask":
            u, note = read_ai_ask_usage_since(self.usage_who, before)
            reply.usage_note = note
            if u:
                reply.model = u.get("model") or reply.model
                reply.in_tokens, reply.out_tokens, reply.total_tokens = u["in"], u["out"], u["total"]
        else:
            reply.usage_note = "報告なし"
        return reply


def parse_claude_json(out: str, model: str = "") -> Reply:
    """`claude -p --output-format json` の 1 つの JSON から答えと使用量を読む。形が違えば CommandFailed。"""
    try:
        d = json.loads(out)
    except ValueError:
        raise CommandFailed("claude の出力が JSON でない") from None
    if not isinstance(d, dict) or not isinstance(d.get("result"), str):
        raise CommandFailed("claude の出力に result が無い")
    if d.get("is_error"):
        raise CommandFailed(f"claude がエラーを返した（{d.get('subtype', '?')}）")
    u = d.get("usage") if isinstance(d.get("usage"), dict) else {}
    num = lambda k: u.get(k) if isinstance(u.get(k), int) else None
    pin = None
    if num("input_tokens") is not None:
        pin = sum(v for v in (num("input_tokens"), num("cache_read_input_tokens"), num("cache_creation_input_tokens"))
                  if v is not None)
    mu = d.get("modelUsage") if isinstance(d.get("modelUsage"), dict) else {}
    m = next(iter(mu), "") or model
    return Reply(d["result"].strip(), m, pin, num("output_tokens"),
                 usage_note="Claude Code の報告（入力はキャッシュの分も足した）",
                 meta={"終わり方": d.get("stop_reason") or "?", "実行環境の版": "Claude Code"})


def parse_eval_codex_json(out: str, model: str = "", rid: str = "") -> Reply:
    """eval-codex の JSON 1 つを読む。ok でなければ CommandFailed（中身の文は返さない）。"""
    try:
        d = json.loads(out.strip().splitlines()[-1]) if out.strip() else None
    except ValueError:
        d = None
    if not isinstance(d, dict):
        raise CommandFailed("eval-codex の出力が JSON でない")
    if not d.get("ok") or not isinstance(d.get("text"), str):
        raise CommandFailed(f"eval-codex が失敗した（{str(d.get('error', '?'))[:80]}）")
    if rid and d.get("request_id") != rid:
        raise CommandFailed("eval-codex の依頼 ID が合わない")
    tok = d.get("tokens") if isinstance(d.get("tokens"), int) else None
    meta = {"依頼ID": rid}
    if isinstance(d.get("trace"), dict):                   # Codex が実際に動かしたコマンド（答えの文とは別の証拠）
        meta["trace"] = d["trace"]
    if isinstance(d.get("usage"), dict):                   # 使用量（数だけ。推論のトークンを含む）
        meta["usage"] = {k: v for k, v in d["usage"].items() if isinstance(v, int)}
    if d.get("effort") in ("low", "medium", "high"):
        meta["effort"] = d["effort"]
    if d.get("minimal") is True:
        meta["minimal"] = True
    return Reply(d["text"].strip(), d.get("model") or model, total_tokens=tok,
                 usage_note="eval-codex の報告", meta=meta)


def compose_prepend(system: str, user: str) -> str:
    """system の口が無い道具に渡す 1 本の文。送る前の検査（evalcli）でも同じ形を使う。"""
    return system + "\n\n----- ここから、相手の発話 -----\n\n" + user


def _ai_ask_calls(state: Path | None = None) -> Path:
    return Path(state or os.environ.get("AI_ASK_STATE") or Path.home() / ".local/state/ai-ask") / "calls.tsv"


def ai_ask_row_count(state: Path | None = None) -> int:
    try:
        return len(_ai_ask_calls(state).read_text(encoding="utf-8").splitlines())
    except OSError:
        return 0


def _parse_row(c: list[str]) -> dict:
    num = lambda i: int(c[i]) if len(c) > i and c[i].isdigit() else None
    return {"model": c[6], "total": num(5), "in": num(7), "out": num(8)}


def read_ai_ask_usage_since(who: str, before: int | None, state: Path | None = None) -> tuple[dict | None, str]:
    """呼ぶ前の行数（before）より後に足された行のうち、その相手の行が **ちょうど 1 行** のときだけ使う。

    0 行・2 行以上（同じ時間に別の ai-ask が動いた）なら、誤って結び付けないよう「不明」にする。
    ai-ask に依頼ごとの ID が無いので、これが今できるいちばん固い紐付け。
    """
    if before is None:
        return None, "不明（呼ぶ前の行数を取っていない）"
    try:
        rows = _ai_ask_calls(state).read_text(encoding="utf-8").splitlines()
    except OSError:
        return None, "不明（ai-ask の記録が読めない）"
    new = [r.split("\t") for r in rows[before:]]
    mine = [c for c in new if len(c) >= 7 and c[1] == who]
    if len(mine) == 1 and len(new) == 1:
        return _parse_row(mine[0]), "ai-ask の記録（呼んだ回の 1 行）"
    if not mine:
        return None, "不明（ai-ask の記録に行が足されていない）"
    return None, f"不明（呼んだ間に ai-ask の記録が {len(new)} 行増えた。取り違えないため使わない）"


def read_ai_ask_usage(who: str, state: Path | None = None) -> dict | None:
    """（古い読み方。最後の 1 行。並行して動くと取り違えるので、評価の記録には使わない）"""
    try:
        rows = _ai_ask_calls(state).read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for row in reversed(rows):
        c = row.split("\t")
        if len(c) >= 7 and c[1] == who:
            return _parse_row(c)
    return None


# ---- 手元の Ollama ----

OLLAMA_PORT = 11434
OLLAMA_PATH = "/api/chat"
OLLAMA_INFO_PATHS = ("/api/version", "/api/tags", "/api/status")   # 読むだけ（版・モデルの ID・クラウドの状態）
CLOUD_SOURCES = ("env", "config", "both")          # cloud.disabled が true のときに来るはずの値
# Ollama には、名前で「クラウドで動かす」モデルがある（手元から外へ送られる）。名前で断る
CLOUD_MODEL = re.compile(r"(^|[-:/])cloud($|[-:])", re.I)


def check_local_url(url: str, paths: tuple = (OLLAMA_PATH,)) -> str:
    """手元（T0）だと言える宛先か。http・数字のループバック（127.0.0.1 か ::1）・決まったポートと道だけ。"""
    u = urlparse(url)
    if u.scheme != "http":
        raise NotApproved(f"手元の宛先は http だけ（{u.scheme}）")
    if u.username or u.password or u.query or u.fragment or u.params:
        raise NotApproved("手元の宛先に、利用者名・クエリなどは付けない")
    host = u.hostname or ""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        raise NotApproved(f"宛先は数字のループバックで書く（{host}）。名前（localhost など）は使わない") from None
    if str(ip) not in ("127.0.0.1", "::1"):
        raise NotApproved(f"手元ではない宛先には送らない（{host}）")
    if u.port != OLLAMA_PORT:
        raise NotApproved(f"ポートは {OLLAMA_PORT} だけ（{u.port}）")
    if u.path not in paths:
        raise NotApproved(f"道は {'・'.join(paths)} だけ（{u.path}）")
    return url


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise NotApproved(f"手元の宛先が別の場所へ飛ばそうとした（{code}）。送らない")


def local_opener() -> urllib.request.OpenerDirector:
    """プロキシを使わない・転送（リダイレクト）に従わない opener。"""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _is_timeout(e: BaseException) -> bool:
    if isinstance(e, (socket.timeout, TimeoutError)):
        return True
    return isinstance(e, urllib.error.URLError) and isinstance(getattr(e, "reason", None), (socket.timeout, TimeoutError))


# ---- Ollama のログから、その回の数字を読む（読むだけ。外には出ない）----

_LOG_CHAT = re.compile(r'\[GIN\].*\|\s*(\d{3})\s*\|.*POST\s+"/api/chat"')
_LOG_PROMPT = re.compile(r"new prompt, n_ctx_slot = (\d+).*task\.n_tokens = (\d+)")
_LOG_SHIFT = re.compile(r"slot context shift")
_LOG_RELEASE = re.compile(r"stop processing: n_tokens = (\d+), truncated = (\d+)")


def log_size(path: str | None) -> int | None:
    try:
        return os.path.getsize(path) if path else None
    except OSError:
        return None


def read_log_since(path: str | None, offset: int | None, wait_release: float = 0.0) -> dict:
    """offset より後に足された Ollama のログから、その回の数字を読む。

    同じ間に /api/chat が 1 回だけのときだけ「その回のもの」とみなす（0 回・2 回以上は不明）。
    wait_release 秒まで、片付け（stop processing）の行が出るのを待つ（時間切れの直後のため）。
    """
    if not path or offset is None:
        return {"根拠": "不明（Ollama のログを読む設定が無い）"}
    deadline = time.monotonic() + wait_release
    while True:
        try:
            with open(path, "rb") as f:
                f.seek(offset)
                text = f.read().decode("utf-8", errors="replace")
        except OSError:
            return {"根拠": "不明（Ollama のログが読めない）"}
        if _LOG_RELEASE.search(text) or time.monotonic() >= deadline:
            break
        time.sleep(0.2)
    chats = _LOG_CHAT.findall(text)
    if len(chats) != 1:
        return {"根拠": f"不明（同じ間の /api/chat が {len(chats)} 回。取り違えないため使わない）"}
    out = {"根拠": "Ollama のログ（その回の 1 件）", "応答コード": chats[0],
           "文脈の移動": len(_LOG_SHIFT.findall(text))}
    m = _LOG_PROMPT.search(text)
    if m:
        out["文脈の枠"], out["入力トークン（ログ）"] = int(m.group(1)), int(m.group(2))
    m = _LOG_RELEASE.findall(text)
    if m:
        out["処理したトークン（ログ）"], out["truncated"] = int(m[-1][0]), int(m[-1][1])
    return out


def classify_context(done_reason: str | None, prompt_tokens: int | None, out_tokens: int | None,
                     num_ctx: int | None, num_predict: int | None, log: dict, timed_out: bool) -> tuple[str, str]:
    """終わり方と文脈の状態を、根拠つきで分けて返す。トークン数の推定だけで「切り捨てた」と断定しない。

    状態の言葉：
      タイムアウト ／ 出力上限到達 ／ 文脈超過の疑い（トークン数からの推定）／
      実際の切り捨て（Ollama のログに文脈の移動か truncated=1）／ 切り捨てなし（ログで確認）／ 切り捨ては不明
    """
    states, basis = [], []
    if timed_out:
        states.append("タイムアウト")
    if done_reason == "length":
        if num_predict is not None and out_tokens is not None and out_tokens >= num_predict:
            states.append("出力上限到達")
            basis.append(f"done_reason=length・出力 {out_tokens}≧上限 {num_predict}")
        else:
            states.append("length（理由は不明）")
            basis.append("done_reason=length だが出力上限に達していない")
    if num_ctx and prompt_tokens is not None and out_tokens is not None and prompt_tokens + out_tokens >= num_ctx:
        states.append("文脈超過の疑い")
        basis.append(f"入力 {prompt_tokens}＋出力 {out_tokens}≧文脈 {num_ctx}（推定）")
    if "文脈の移動" in log:
        if log["文脈の移動"] > 0 or log.get("truncated") == 1:
            states.append("実際の切り捨て")
            basis.append(f"Ollama のログ：文脈の移動 {log['文脈の移動']} 回・truncated={log.get('truncated', '?')}")
        else:
            states.append("切り捨てなし（ログで確認）")
            basis.append("Ollama のログ：文脈の移動 0 回・truncated=0")
    else:
        states.append("切り捨ては不明")
        basis.append(log.get("根拠", "Ollama のログなし"))
    return "・".join(states), " ／ ".join(basis)


class OllamaAdapter:
    """手元の Ollama に聞く。宛先とモデル名・モデルの ID を仕組みで確かめる（T0＝手元を守る）。"""

    def __init__(self, target: dict, timeout: int = 600):
        self.url = check_local_url(target["url"])
        u = urlparse(self.url)
        self.base = f"{u.scheme}://{u.netloc}"
        self.model = target["model"]
        if CLOUD_MODEL.search(self.model):
            raise NotApproved(f"クラウドで動くモデルの名前は手元として扱わない（{self.model}）")
        self.model_id = target.get("model_id")              # 承認したときのモデルの ID（ollama list の ID）
        self.options = dict(target.get("options", {}))      # 例：num_ctx・num_predict・seed
        self.log_path = target.get("log_path")              # Ollama のログ（あれば、その回の数字を読む）
        self.timeout = timeout
        self._info: dict | None = None

    def _get(self, path: str) -> dict:
        """読むだけの道を 1 つ読む。時間切れ・通信のエラー・壊れた JSON・形の違いは NotApproved（送らない）。"""
        url = check_local_url(self.base + path, OLLAMA_INFO_PATHS)
        try:
            with local_opener().open(urllib.request.Request(url), timeout=10) as res:
                data = json.loads(res.read().decode("utf-8"))
        except (NotApproved, AssertionError):       # AssertionError はテストの止め具（本物に届かせない）なのでそのまま
            raise
        except Exception as e:                      # 時間切れ・URLError・JSON の壊れ・文字化け など全部
            raise NotApproved(f"{path} を確かめられない（{type(e).__name__}）。送らない") from None
        if not isinstance(data, dict):
            raise NotApproved(f"{path} の答えの形が分からない（{type(data).__name__}）。送らない")
        return data

    def check_locality(self) -> dict:
        """問いを送る直前の確かめ（毎回）。1 つでも確かめられなければ NotApproved（送らない）。

        - /api/status の cloud.disabled が厳密に true（真偽値）で、source が env・config・both のどれか
        - /api/tags で、そのモデルが手元にあり（大きさがある・クラウドの印が無い）、ID が承認したものと同じ
        これは Ollama の設定の確かめで、ネットワークの通信そのものを止めることを保証するものではない。
        """
        status = self._get("/api/status")
        cloud = status.get("cloud")
        if not isinstance(cloud, dict) or "disabled" not in cloud or "source" not in cloud:
            raise NotApproved("/api/status に cloud.disabled・cloud.source が無い。送らない")
        if cloud["disabled"] is not True:
            raise NotApproved(f"Ollama のクラウドが切れていない（cloud.disabled={cloud['disabled']!r}）。送らない")
        if cloud["source"] not in CLOUD_SOURCES:
            raise NotApproved(f"cloud.source が分からない（{cloud['source']!r}）。送らない")
        version = self._get("/api/version").get("version")
        if not isinstance(version, str) or not version:
            raise NotApproved("/api/version に版が無い。送らない")
        models = self._get("/api/tags").get("models")
        if not isinstance(models, list):
            raise NotApproved("/api/tags に models の一覧が無い。送らない")
        entry = next((m for m in models if isinstance(m, dict)
                      and (m.get("name") == self.model or m.get("model") == self.model)), None)
        if entry is None:
            raise NotApproved(f"モデルが手元に無い（{self.model}）。送らない")
        if entry.get("remote_host") or entry.get("remote_model"):
            raise NotApproved(f"クラウドのモデル（{self.model}）。送らない")
        if not isinstance(entry.get("size"), int) or entry["size"] <= 0:
            raise NotApproved(f"モデルの大きさが分からない＝手元の重みか確かめられない（{self.model}）。送らない")
        digest = entry.get("digest")
        if not isinstance(digest, str) or not digest:
            raise NotApproved(f"モデルの ID が分からない（{self.model}）。送らない")
        mid = digest.split(":")[-1][:12]
        if self.model_id and mid != self.model_id:
            raise NotApproved(f"モデルの ID が承認したときと違う（承認 {self.model_id}・今 {mid}）。送らない")
        checked = {"cloud.disabled": True, "cloud.source": cloud["source"], "モデルID": mid,
                   "手元のモデル": True, "確かめた時刻": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "注": "Ollama の設定の確かめ。通信の遮断の保証ではない"}
        return {"モデルID": mid, "実行環境の版": f"Ollama {version}",
                "ローカル性の確認": json.dumps(checked, ensure_ascii=False, sort_keys=True)}

    def describe(self) -> dict:
        """（互換のため）今のモデルの ID と版。中身は check_locality と同じ確かめ。"""
        return {k: v for k, v in self.check_locality().items() if k in ("モデルID", "実行環境の版")}

    def _meta(self) -> dict:
        # 毎回の推論の直前に確かめる（前の結果を使い回さない）
        return dict(self.check_locality(), **{"生成の設定": json.dumps(self.options, ensure_ascii=False, sort_keys=True)})

    def ask(self, system: str, user: str) -> Reply:
        meta = self._meta()
        payload = {"model": self.model, "stream": False, "think": False,
                   "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        if self.options:
            payload["options"] = self.options
        req = urllib.request.Request(self.url, data=json.dumps(payload).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        offset = log_size(self.log_path)
        try:
            with local_opener().open(req, timeout=self.timeout) as res:
                d = json.loads(res.read().decode("utf-8"))
        except Exception as e:
            if not _is_timeout(e):
                raise
            log = read_log_since(self.log_path, offset, wait_release=3.0)
            state, basis = classify_context(None, log.get("入力トークン（ログ）"), None,
                                            self.options.get("num_ctx"), self.options.get("num_predict"), log, True)
            info = dict(meta, **{"終わり方": "タイムアウト", "文脈の状態": state, "文脈の根拠": basis,
                                 "ログの数字": json.dumps(log, ensure_ascii=False)})
            raise TimedOut(f"{self.timeout} 秒で切った", info) from None
        log = read_log_since(self.log_path, offset, wait_release=1.0)
        ns = lambda k: f"{d[k] / 1e9:.2f}s" if isinstance(d.get(k), (int, float)) else "?"
        note = (f"Ollama の報告（読み込み {ns('load_duration')}・入力の処理 {ns('prompt_eval_duration')}・"
                f"出力 {ns('eval_duration')}・合計 {ns('total_duration')}・終わり方 {d.get('done_reason', '?')}"
                f"・文脈の長さの指定 {self.options.get('num_ctx', '既定')}）")
        if d.get("message", {}).get("thinking"):
            note += "・考える出力が返ってきた（think=false が効いていない）"
        pin, pout = d.get("prompt_eval_count"), d.get("eval_count")
        state, basis = classify_context(d.get("done_reason"), pin, pout, self.options.get("num_ctx"),
                                        self.options.get("num_predict"), log, False)
        meta.update({"終わり方": d.get("done_reason", "?"), "文脈の状態": state, "文脈の根拠": basis,
                     "ログの数字": json.dumps(log, ensure_ascii=False)})
        return Reply(d.get("message", {}).get("content", "").strip(), d.get("model", self.model),
                     pin, pout, usage_note=note, meta=meta)


def make_adapter(target: dict, policy: dict | None = None):
    kind = target.get("adapter")
    if kind == "mock":
        return MockAdapter(target)
    if kind == "command":
        return CommandAdapter(target, policy=policy)
    if kind == "ollama":
        return OllamaAdapter(target)
    raise NotApproved(f"口が無い（adapter: {kind}）")
