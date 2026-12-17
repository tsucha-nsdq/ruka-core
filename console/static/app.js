"use strict";
// 見る画面と、会話の下の入力欄（POST は say と、本線の会話のシェルの切り替え・履歴の確かめだけ）。表示はすべて textContent（LLM の出力・議事録をそのまま HTML にしない）。15 秒ごとに取り直す。
let view = "chats";
let current = null;
let currentTarget = null;   // 開いている会話の今の送り先（本線の会話でシェルを替えたら変わる）
let currentIsMain = false;

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = String(text);
  return e;
}

async function get(path) {
  const r = await fetch(path, { cache: "no-store" });
  if (r.status === 401) showUnregistered();
  if (!r.ok) throw new Error(r.status);
  return r.json();
}

function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }

async function postJSON(path, body) {
  const r = await fetch(path, { method: "POST", cache: "no-store",
    headers: { "Content-Type": "application/json", "X-Ruka-Console": "1" }, body: JSON.stringify(body) });
  let j = {};
  try { j = await r.json(); } catch (e) { j = {}; }
  return { r: r, j: j };
}

// ---- 本線の会話：シェルを替える・履歴の機密度を確かめる（替えても話は同じ会話の続き） ----
function shellBar(d, extra) {
  const bar = el("div", "shellbar");
  bar.appendChild(el("span", "meta", "今のシェル：" + (d.shell || d.target)));
  const row = el("div", "shells");
  bar.appendChild(row);
  const lab = el("div", "meta");
  bar.appendChild(lab);
  if (d.history_label) lab.textContent = "履歴の機密度：" + d.history_label.sensitivity + "（#" + d.history_label.covers_until + " まで確かめた）";
  const sid = d.id;
  const topicRow = el("div", "shells");
  bar.appendChild(topicRow);
  Promise.resolve((extra && extra.tps) || []).then(tps => {
    if (current !== sid || !tps.length) return;
    topicRow.appendChild(el("span", "meta", "話題の資料："));
    [{ name: "", current: !d.topic }].concat(tps).forEach(t => {
      const b = el("button", "shell" + (t.current ? " current" : ""), t.name || "なし");
      b.type = "button";
      b.disabled = t.current;
      b.onclick = async () => {
        if (!confirm(t.name ? "次の発言から「" + t.name + "」の現在地と計画などを付けて話す？（資料は今のシェルに送られる）" : "話題の資料を外す？")) return;
        const res = await postJSON("/ruka-console/api/chats/" + encodeURIComponent(sid) + "/topic", { topic: t.name });
        sayStatus(res.r.ok ? (t.name ? "話題を「" + t.name + "」にした" : "話題の資料を外した") : (res.j.message || "替えられなかった（" + res.r.status + "）"));
        renderDetail(false);
      };
      topicRow.appendChild(b);
    });
  }).catch(() => {});
  Promise.resolve((extra && extra.ts) || []).then(ts => {
    if (current !== sid) return;
    let needLabel = false;
    ts.forEach(t => {
      const b = el("button", "shell" + (t.current ? " current" : ""), t.shell);
      b.type = "button";
      if (t.reason === "履歴の機密度を確かめてから（下のボタン）") needLabel = true;
      if (t.current) b.disabled = true;
      else if (!t.ok && t.reason !== "履歴の機密度を確かめてから（下のボタン）") { b.disabled = true; b.title = t.reason; }
      b.onclick = async () => {
        if (!confirm("次の発言から「" + t.shell + "」で話す？（会話はこのまま続く）")) return;
        const res = await postJSON("/ruka-console/api/chats/" + encodeURIComponent(sid) + "/target", { target: t.name });
        sayStatus(res.r.ok ? "シェルを「" + t.shell + "」に替えた" : (res.j.message || "替えられなかった（" + res.r.status + "）"));
        renderDetail(true);
      };
      if (!t.current && t.reason) b.appendChild(el("span", "why", "・" + t.reason));
      row.appendChild(b);
    });
    if (needLabel) {
      const b = el("button", "label-btn", "ここまでの履歴を見て、S1（ふつうの話）以下だと確かめた");
      b.type = "button";
      b.onclick = async () => {
        if (!confirm("今までの会話と要約に、S1 を超える話（秘密・人の個人情報など）が無いと確かめた？")) return;
        const res = await postJSON("/ruka-console/api/chats/" + encodeURIComponent(sid) + "/label", { sensitivity: "S1" });
        sayStatus(res.r.ok ? "履歴に S1 の印を付けた（#" + res.j.covers_until + " まで）" : (res.j.message || "付けられなかった（" + res.r.status + "）"));
        renderDetail(false);
      };
      bar.appendChild(b);
    }
  }).catch(() => {});
  return bar;
}

// ---- 本線の会話：記憶。るかが出した候補を、つーちゃが覚える（S0・S1）・捨てる。正式な記憶は訂正・取り消しができる ----
const memOpen = {};
const KIND_JA = { fact: "事実", episode: "経験", rule: "約束" };
function memoryPanel(sid, mem) {
  const box = el("details", "mem");
  box.open = !!memOpen[sid];
  box.addEventListener("toggle", () => { memOpen[sid] = box.open; });
  const sum = el("summary", "", "記憶（読み込み中）");
  box.appendChild(sum);
  const body = el("div");
  box.appendChild(body);
  const api = "/ruka-console/api/chats/" + encodeURIComponent(sid) + "/memory";
  const act = async (path, payload, okMsg) => {
    const res = await postJSON(api + path, payload);
    sayStatus(res.r.ok ? okMsg : (res.j.message || "できなかった（" + res.r.status + "）"));
    renderDetail(false);
  };
  (mem ? Promise.resolve(mem) : get(api)).then(m => {
    if (current !== sid) return;
    sum.textContent = "記憶（候補 " + m.candidates.length + "・覚えている " + m.memories.length + "）";
    if (m.candidates.length) body.appendChild(el("h3", "", "候補（まだ覚えていない。どのシェルにも渡らない）"));
    m.candidates.forEach(c => {
      const it = el("div", "mem-item cand");
      it.appendChild(el("div", "who", (KIND_JA[c.kind] || c.kind) + "・" + (c.by || "") + (c.source ? "・" + c.source : "")));
      it.appendChild(el("pre", "", c.statement));
      if (c.requested) it.appendChild(el("div", "meta", "るかの案（約束にするなら）：" + (c.requested.action || c.requested.statement || "")));
      const row = el("div", "mem-btns");
      const b1 = el("button", "", "覚える（S1）"), b0 = el("button", "", "覚える（S0）"), bx = el("button", "", "捨てる");
      [b1, b0, bx].forEach(b => { b.type = "button"; row.appendChild(b); });
      b1.onclick = () => confirm("この候補を覚える？（S1＝ふつうの話。どのシェルにも渡る）") && act("/promote", { cid: c.cid, sensitivity: "S1" }, "覚えた");
      b0.onclick = () => confirm("この候補を覚える？（S0＝公開してもいい話）") && act("/promote", { cid: c.cid, sensitivity: "S0" }, "覚えた");
      bx.onclick = () => confirm("この候補を捨てる？（消さずに取っておく）") && act("/discard", { cid: c.cid }, "捨てた");
      it.appendChild(row);
      body.appendChild(it);
    });
    if (m.memories.length) body.appendChild(el("h3", "", "覚えていること（どのシェルにも同じように渡る）"));
    m.memories.forEach(r => {
      const it = el("div", "mem-item");
      it.appendChild(el("div", "who", (KIND_JA[r.kind] || r.kind) + "・" + r.sensitivity + "・版" + r.rev + "・" + (r.confirmed_at || "")));
      it.appendChild(el("pre", "", r.statement));
      const row = el("div", "mem-btns");
      const bc = el("button", "", "訂正"), br = el("button", "", "取り消す");
      [bc, br].forEach(b => { b.type = "button"; row.appendChild(b); });
      bc.onclick = () => { const t = prompt("正しい内容に書き直す（前の版は残る）", r.statement); if (t && t.trim() && t !== r.statement) act("/correct", { id: r.id, statement: t }, "訂正した"); };
      br.onclick = () => confirm("この記憶を取り消す？（もう渡さない。記録は残る）") && act("/retract", { id: r.id }, "取り消した");
      it.appendChild(row);
      body.appendChild(it);
    });
    if (!m.candidates.length && !m.memories.length) body.appendChild(el("p", "empty", "まだ何も無い。るかが返事の最後に「記憶の候補」を出すと、ここに並ぶ"));
  }).catch(() => { sum.textContent = "記憶（読み込めなかった）"; });
  return box;
}

function switchMark(s) {
  return el("div", "switch-mark", "── ここから " + s.to_shell + " ──");
}

// 端末の合言葉が無い・失効（401）。画面のほかの部分は空にして、登録のしかたを出す
function showUnregistered() {
  const d = document.getElementById("detail");
  d.dataset.key = "";
  clear(d);
  clear(document.getElementById("list"));
  document.getElementById("compose").hidden = true;
  const n = el("div", "note", "この端末は登録されていない。AriaServer で `ruka-console-device add` を打って、出たコードを ");
  n.appendChild(document.createTextNode("登録の画面（/register）に入れる。"));
  d.appendChild(n);
  const b = el("button", "item", "登録の画面を開く");
  b.type = "button";
  b.onclick = () => location.assign("/ruka-console/register");
  d.appendChild(b);
}

// iPhone のキーボードが出ると visualViewport だけが縮む。画面の高さ・位置を CSS 変数に写し、入力欄を見える位置に保つ
function syncViewport() {
  const vv = window.visualViewport;
  const root = document.documentElement.style;
  if (!vv) return;
  if (vv.height >= 120) root.setProperty("--vvh", vv.height + "px");   // 裏のタブ・閉じかけのときの 0 に近い高さは使わない
  root.setProperty("--vvt", vv.offsetTop + "px");
  if (document.activeElement && document.activeElement.id === "say-text") {
    document.getElementById("say-text").scrollIntoView({ block: "nearest" });
  }
}
if (window.visualViewport) {
  window.visualViewport.addEventListener("resize", syncViewport);
  window.visualViewport.addEventListener("scroll", syncViewport);
}
window.addEventListener("resize", syncViewport);
document.addEventListener("visibilitychange", () => { if (!document.hidden) syncViewport(); });   // タブが表に出たら測り直す
window.addEventListener("pageshow", syncViewport);
syncViewport();

function item(title, sub, onclick, active) {
  const b = el("button", "item" + (active ? " active" : ""));
  b.appendChild(el("div", "title", title));
  b.appendChild(el("div", "sub", sub));
  b.onclick = onclick;
  return b;
}

function block(label, text) {
  const s = el("div", "block");
  s.appendChild(el("h3", "", label));
  s.appendChild(el("pre", "", text || "（なし）"));
  return s;
}

function details(label, body) {
  const d = el("details");
  d.appendChild(el("summary", "", label));
  d.appendChild(body);
  return d;
}

// 小さな Markdown 変換（見出し・太字・コード・箇条書き・番号つき・表・段落）。DOM と textContent だけで組む。
// リンクは文字のまま（要素にしない）。ctx.onCite があれば、［出典 Sn］を押せるボタンにする。
function inline(parent, text, ctx) {
  text.split(/(\*\*[^*]+\*\*|`[^`]+`|［出典\s*[^］]*］)/).forEach(part => {
    if (!part) return;
    if (part.length > 4 && part.startsWith("**") && part.endsWith("**")) parent.appendChild(el("strong", "", part.slice(2, -2)));
    else if (part.length > 2 && part.startsWith("`") && part.endsWith("`")) parent.appendChild(el("code", "", part.slice(1, -1)));
    else if (ctx && ctx.onCite && /^［出典\s*[^］]*］$/.test(part)) {
      const b = el("button", "cite-btn", part);
      b.type = "button";
      b.onclick = () => ctx.onCite(part.match(/S\d+/g) || [], b);
      parent.appendChild(b);
    } else parent.appendChild(document.createTextNode(part));
  });
}

function cells(line) {
  return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map(c => c.trim());
}

function renderMarkdown(text, ctx) {
  const root = el("div", "md");
  const lines = text.split("\n");
  let i = 0;
  const isBullet = l => /^\s*[-*]\s+/.test(l);
  const isNumber = l => /^\s*\d+[.)]\s+/.test(l);
  const isBlock = l => !l.trim() || /^(#{1,4})\s+/.test(l) || /^\s*```/.test(l) || /^\s*\|/.test(l) || isBullet(l) || isNumber(l);
  while (i < lines.length) {
    const line = lines[i];
    if (/^\s*```/.test(line)) {
      const buf = [];
      i++;
      while (i < lines.length && !/^\s*```/.test(lines[i])) { buf.push(lines[i]); i++; }
      i++;
      root.appendChild(el("pre", "codeblock", buf.join("\n")));
      continue;
    }
    const h = /^(#{1,4})\s+(.*)$/.exec(line);
    if (h) { const e = el("h" + h[1].length); inline(e, h[2], ctx); root.appendChild(e); i++; continue; }
    if (/^\s*\|/.test(line) && i + 1 < lines.length && /^\s*\|[\s:|-]+\|?\s*$/.test(lines[i + 1])) {
      const t = el("table");
      const hr = el("tr");
      cells(line).forEach(c => { const th = el("th"); inline(th, c, ctx); hr.appendChild(th); });
      t.appendChild(hr);
      i += 2;
      while (i < lines.length && /^\s*\|/.test(lines[i])) {
        const tr = el("tr");
        cells(lines[i]).forEach(c => { const td = el("td"); inline(td, c, ctx); tr.appendChild(td); });
        t.appendChild(tr);
        i++;
      }
      root.appendChild(t);
      continue;
    }
    if (isBullet(line) || isNumber(line)) {
      const test = isBullet(line) ? isBullet : isNumber;
      const strip = isBullet(line) ? /^\s*[-*]\s+/ : /^\s*\d+[.)]\s+/;
      const list = el(isBullet(line) ? "ul" : "ol");
      while (i < lines.length && test(lines[i])) {
        const li = el("li");
        inline(li, lines[i].replace(strip, ""), ctx);
        list.appendChild(li);
        i++;
      }
      root.appendChild(list);
      continue;
    }
    if (line.trim()) {
      const p = el("p");
      let first = true;
      while (i < lines.length && (first || !isBlock(lines[i]))) {   // 最初の行は必ず入れる（「|」で始まるが表でない行が消えないように）
        if (!first) p.appendChild(el("br"));
        inline(p, lines[i].replace(/^>\s?/, ""), ctx);
        first = false;
        i++;
      }
      root.appendChild(p);
      continue;
    }
    i++;
  }
  return root;
}

// 返事の出典は、その返事の行に残した資料（pack.sources）で引く。最新のパックでは引かない。
const citeOpen = {};   // "会話 id:seq" → 開いている出典の印（15 秒の取り直しで消えないように覚える）

function sourceLine(src, current) {
  const box = el("div", "src");
  box.appendChild(el("div", "", src.id + "　" + src.path + "（" + (src.title || "") + "）"));
  box.appendChild(el("div", "who", "sha256 " + String(src.sha256 || "").slice(0, 8) + "　更新日 " + (src.updated || "不明") +
    "　確認日 " + (src.verified || "なし")));
  if (current && Object.prototype.hasOwnProperty.call(current, src.path)) {
    const now = current[src.path];
    if (now === null) box.appendChild(el("div", "warn", "今の資料は読めない"));
    else if (now !== src.sha256) box.appendChild(el("div", "warn", "この返事のあとで資料が変わった（今の sha256 " + now.slice(0, 8) + "）"));
  }
  return box;
}

function fillCite(panel, sids, m, current) {
  clear(panel);
  sids.forEach(sid => {
    const src = (m.sources || []).find(x => x.id === sid);
    if (src) panel.appendChild(sourceLine(src, current));
    else panel.appendChild(el("div", "warn", sid + "：この返事のパックに無い印"));
  });
}

function renderMessage(m, current, sid) {
  const ck = sid + ":" + m.seq;
  const box = el("div", "msg " + (m.model ? "ruka" : "user"));   // 返事（るか）は左・自分（つーちゃ）の発言は右
  box.appendChild(el("div", "who", m.speaker + (m.model ? "（" + m.model + "）" : "") + "  " + m.time));
  const panel = el("div", "cite-panel");
  if (m.model) {
    // 本線の会話：返事の中の「作業の依頼案：」の段落は、はじめは畳んでおく（読むのは会話。依頼の中身は開けば見える）
    let body = m.text, req = "";
    const at = currentIsMain ? m.text.search(/(^|\n)作業の依頼案\s*[:：]/) : -1;
    if (at >= 0) { body = m.text.slice(0, at); req = m.text.slice(at).trim(); }
    box.appendChild(renderMarkdown(body, { onCite: (sids) => {
      citeOpen[ck] = sids;
      fillCite(panel, sids, m, current);
    } }));
    if (req) {
      const k = "req:" + ck;
      const det = el("details", "req-fold");
      det.open = !!citeOpen[k];
      det.addEventListener("toggle", () => { citeOpen[k] = det.open; });
      det.appendChild(el("summary", "", "作業の依頼案（開く）"));
      det.appendChild(el("pre", "", req));
      box.appendChild(det);
    }
  } else box.appendChild(el("pre", "", m.text));
  if (citeOpen[ck]) fillCite(panel, citeOpen[ck], m, current);
  box.appendChild(panel);
  if (m.citations) box.appendChild(el("div", "who cite", "出典 " + m.citations + " 件" +
    (m.unknown_sources && m.unknown_sources.length ? "（パックに無い印：" + m.unknown_sources.join("・") + "）" : "")));
  if (m.sources && m.sources.length) {
    const body = el("div");
    m.sources.forEach(src => body.appendChild(sourceLine(src, current)));
    box.appendChild(details("出典（この返事のときの資料 " + m.sources.length + " 件）", body));
  }
  return box;
}

async function renderProject() {
  const detail = document.getElementById("detail");
  const p = await get("/ruka-console/api/project");
  if (view !== "project") return;
  clear(detail);
  detail.appendChild(el("h2", "", "プロジェクト：Ruka Core"));
  detail.appendChild(el("p", "meta", "確認日（verified） " + (p.verified || "なし") + "　／　更新日 " + (p.last_updated || "不明")));
  if (p.blocked) detail.appendChild(el("p", "note", p.message));
  else detail.appendChild(renderMarkdown(p.text));
}

// スマホでは、会話を開いているあいだ一覧を畳む（開いている会話を読みやすくする）。「会話を選ぶ」で開閉
let pickerOpen = false;

function syncPicker() {
  const on = (view === "chats" || view === "council") && !!current;
  const btn = document.getElementById("pick-toggle");
  btn.hidden = !on;
  btn.textContent = (view === "chats" ? "会話を選ぶ " : "議題を選ぶ ") + (pickerOpen ? "▴" : "▾");
  document.body.classList.toggle("pick-collapsed", on && !pickerOpen);
}

document.getElementById("pick-toggle").onclick = () => { pickerOpen = !pickerOpen; syncPicker(); };

async function renderList() {
  const list = document.getElementById("list");
  const detail = document.getElementById("detail");
  const v = view;
  document.body.dataset.view = view;
  try {
    if (view === "project" || view === "status") detail.dataset.key = "";   // 会話の画面ではなくなる
    if (view === "project") {
      clear(list);
      await renderProject();
      return;
    }
    if (view === "status") {
      clear(list);
      const s = await get("/ruka-console/api/status");
      if (view !== v) return;
      clear(detail);
      detail.appendChild(el("h2", "", "状態"));
      detail.appendChild(block("起動中のコード（起動した時の HEAD）", s.running_commit));
      detail.appendChild(block("今の HEAD", s.head));
      if (s.running_commit && s.head && s.running_commit !== s.head)
        detail.appendChild(el("p", "note warn", "起動中のコードと今の HEAD が違う。Console を起動し直す（console/README.md）"));
      const g = s.merge_gate;
      detail.appendChild(block("マージの関所（最後の行）",
        g ? g.time + "  終了コード " + g.exit_code + "  テスト " + g.tests + " 本" : ""));
      const t = el("table");
      const hr = el("tr");
      ["送り先", "enabled", "verified", "isolation_verified"].forEach(h => hr.appendChild(el("th", "", h)));
      t.appendChild(hr);
      Object.keys(s.targets).sort().forEach(name => {
        const tr = el("tr");
        tr.appendChild(el("td", "", name));
        ["enabled", "verified", "isolation_verified"].forEach(k =>
          tr.appendChild(el("td", s.targets[name][k] ? "on" : "off", s.targets[name][k] ? "true" : "false")));
        t.appendChild(tr);
      });
      detail.appendChild(t);
      return;
    }
    const rows = await get(view === "chats" ? "/ruka-console/api/chats" : "/ruka-console/api/council");
    if (view !== v) return;                                      // 取得のあいだにタブが替わったら捨てる
    const cur = current || (view === "chats" && rows.length ? rows[0].id : null);   // まだ決まっていなければ、あとで選ぶ会話
    const lsig = JSON.stringify([view, cur, pickerOpen, rows]);
    if (lsig === lastListSig) {                                  // 一覧が前と同じなら、一覧には触らない（ちらつかせない）
      if (current) renderDetail();
      return;
    }
    lastListSig = lsig;
    clear(list);
    if (!rows.length) list.appendChild(el("p", "empty", "見せるものはありません（許可リストが空）"));
    rows.forEach(r => {
      const sub = view === "chats"
        ? [r.role, r.tier, "→" + r.target, r.messages + " 発言", r.last_time].join(" ・ ")
        : ["残り " + r.open_count, "回 " + r.rounds.join(","), r.yen.toFixed(2) + " 円", r.stop ? "STOP" : ""]
            .filter(Boolean).join(" ・ ");
      const title = view === "chats" ? r.id : r.question;
      const b = item(title, sub, () => { current = r.id; pickerOpen = false; renderList(); }, current === r.id);
      if (view === "council") {
        b.insertBefore(el("div", "card-head", "結論：" + (r.conclusion ? r.conclusion + (r.conclusion_approved ? "（承認済み）" : "（未承認）") : "まだ無い")),
          b.children[1]);
        const info = el("div", "sub", [r.approval, r.assurance || "-", "呼出 " + r.calls, r.id].join(" ・ "));
        b.appendChild(info);
      }
      list.appendChild(b);
    });
    if (!current && view === "chats" && rows.length) current = rows[0].id;
    if (current) renderDetail();
    updateCompose();
    syncPicker();
  } catch (e) {
    if (e.message === "401") return;                             // showUnregistered が出している
    clear(list);
    list.appendChild(el("p", "empty", "読み込めませんでした（" + e.message + "）"));
  }
}

// 15 秒ごとの取り直し（toEnd を渡さない呼び方）では、中身が前と同じなら画面に触らない（ちらつかせない）。
// 変わったときも、読んでいる位置を保つ（いちばん下にいたら下のまま）。文字を選んでいる間は、その回は描き直さない
const lastSig = {};
let lastListSig = null;
async function renderDetail(toEnd) {
  const periodic = toEnd === undefined;
  const detail = document.getElementById("detail");
  updateCompose();
  if (view === "status" || view === "project" || !current) return;
  const sid = current, v = view;                                  // 取得を始めたときの会話・タブ。切り替えたあとに届いた応答は捨てる
  try {
    const d = await get((v === "chats" ? "/ruka-console/api/chats/" : "/ruka-console/api/council/") + encodeURIComponent(sid));
    let extra = {};
    if (v === "chats" && d.kind === "main") {                       // シェル・話題・記憶も先に取ってから、一度に描く（あとから差し込まない）
      const base = "/ruka-console/api/chats/" + encodeURIComponent(sid);
      const [ts, tps, mem] = await Promise.all([get(base + "/targets").catch(() => null), get(base + "/topics").catch(() => null),
        d.has_memory ? get(base + "/memory").catch(() => null) : Promise.resolve(null)]);
      extra = { ts: ts, tps: tps, mem: mem };
    }
    if (current !== sid || view !== v) return;
    const sig = JSON.stringify([d, extra, sentView[sid] || null, pendings[sid] || null]);
    const key = v + ":" + sid;
    if (periodic) {
      if (lastSig[key] === sig && detail.dataset.key === key) return;     // 同じ会話が同じ中身で出ている
      const sel = window.getSelection();
      if (sel && !sel.isCollapsed && detail.contains(sel.anchorNode)) return;   // 文字を選んでいる。次の回に回す
    }
    lastSig[key] = sig;
    const sameView = detail.dataset.key === key;
    detail.dataset.key = key;
    const atBottom = detail.scrollHeight - detail.scrollTop - detail.clientHeight < 40;
    const keepTop = detail.scrollTop;
    clear(detail);
    detail.appendChild(el("h2", "", d.id));
    if (view === "chats") {
      currentTarget = d.target;
      currentIsMain = d.kind === "main";
      document.getElementById("say-text").placeholder = currentIsMain ? "るかと話す（シェルを替えても、同じ会話の続き）"
        : (d.trial ? "るかと話す（試験の会話）" : "るかに相談する（資料は Ruka Core のプロジェクトの分だけ送られる）");
      const strip = el("div", "strip");
      strip.appendChild(el("span", "", "今のモデル：" + (d.last_model || "（まだ返事なし）") + " → " + d.target));
      if (d.updated_newest || d.verified_oldest || d.verified_missing) {
        strip.appendChild(el("span", "", "資料の確認日（いちばん古い）：" + (d.verified_oldest || "なし") +
          (d.verified_missing ? "（確認日なし " + d.verified_missing + " 件）" : "")));
        strip.appendChild(el("span", "", "更新日（いちばん新しい）：" + (d.updated_newest || "不明")));
      }
      detail.appendChild(strip);
      detail.appendChild(el("p", "meta", d.drafts));
      const handed = new Map((d.handed || []).map(x => [x[0] + ":" + x[1], x[2] || ""]));
      const perSeq = {};
      (currentIsMain ? [] : (d.proposals || [])).forEach(pr => {   // 本線の会話には案の一覧を出さない（依頼は会話で頼むと自動で渡り、番号は送信の結果に出る）
        const box = el("div", "proposal");
        const idx = pr.seq == null ? -1 : (perSeq[pr.seq] = (perSeq[pr.seq] === undefined ? 0 : perSeq[pr.seq] + 1));
        const mainReq = currentIsMain && pr.kind === "作業の依頼案";
        box.appendChild(el("h3", "", (pr.kind === "作業の依頼案" ? "作業の依頼案" : "案") + (mainReq ? "" : "（未決定）") + (pr.time ? "  " + pr.time : "")));
        box.appendChild(el("pre", "", pr.text));
        if (mainReq && idx >= 0) {                                  // 手で渡すボタンは置かない（会話で「頼んで」と言ったときに自動で渡る）
          const no = handed.get(pr.seq + ":" + idx);
          box.appendChild(el("div", "meta", no !== undefined ? (no || "依頼") + " として作業のるかに渡した"
            : "まだ渡していない（頼むときは、会話で「作業のるかに頼んで」「直してほしい」などと言う）"));
        }
        detail.appendChild(box);
      });
      if (d.summary) detail.appendChild(block("承認済みの要約（#" + d.summary.covers_from + "〜#" + d.summary.covers_until + "・" + d.summary.approved_by + "）", d.summary.text));
      if (currentIsMain) detail.appendChild(shellBar(d, extra));
      if (currentIsMain && d.has_memory) detail.appendChild(memoryPanel(d.id, extra.mem));
      const sw = (d.switches || []).slice();
      d.messages_list.forEach(m => {
        while (sw.length && m.seq > sw[0].after_seq) detail.appendChild(switchMark(sw.shift()));
        detail.appendChild(renderMessage(m, d.current_sha256 || {}, d.id));
      });
      sw.forEach(s => detail.appendChild(switchMark(s)));
      syncBubble(toEnd);
      if (!toEnd && sameView) detail.scrollTop = atBottom ? detail.scrollHeight : keepTop;   // 同じ会話の描き直しは、読んでいた位置を保つ
    } else {
      detail.appendChild(el("p", "note", "承認は Suzune で（この画面からはできません）"));
      detail.appendChild(block("問い", d.question));
      detail.appendChild(block("参加者", d.participants.map(p => p.name + "（" + p.target + "・" + p.role + "）").join("\n")));
      detail.appendChild(block("決めごとの案", d.decisions));
      detail.appendChild(block("割れたまま", d.open));
      const more = el("div");
      more.appendChild(block("上限", JSON.stringify(d.limits)));
      more.appendChild(block("議事録", d.transcript));
      Object.keys(d.answers).forEach(rd =>
        Object.keys(d.answers[rd]).forEach(who => more.appendChild(block(rd + " " + who, d.answers[rd][who]))));
      detail.appendChild(details("詳細（上限・議事録・各回の答え）", more));
      if (sameView) detail.scrollTop = keepTop;
    }
  } catch (e) {
    if (current !== sid || view !== v || e.message === "401") return;
    clear(detail);
    detail.appendChild(el("p", "empty", "読み込めませんでした（" + e.message + "）"));
  }
}

// ---- 会話から話す ----
// 送信の待ちは、会話（sid）ごとの辞書 {sid: {sid, key, text, unknown}} にして sessionStorage に入れる。
// 完了・失敗（モデルを呼んでいないと確定）になるまで残す。別の会話の送信は、ほかの会話の待ちを上書きしない。
// 保存に成功してから POST する。開き直したとき、待ちのある会話を開いたら 1 回だけ、読むだけの照会
// （GET /api/chats/{sid}/say/{key}。モデルは呼ばない）で状態を確かめる。15 秒ごとの更新では照会しない。
const PENDING_KEY = "ruka-console-pendings";

function loadPendings() {
  const out = {};
  try {
    const v = JSON.parse(sessionStorage.getItem(PENDING_KEY));
    if (v && typeof v === "object" && !Array.isArray(v)) {
      Object.keys(v).forEach(sid => {
        const p = v[sid];
        if (p && typeof p.key === "string" && typeof p.text === "string")
          out[sid] = { sid: sid, key: p.key, text: p.text, unknown: p.unknown === true };
      });
    }
  } catch (e) { /* 読めなければ空 */ }
  return out;
}

function savePendings() {
  try {
    sessionStorage.setItem(PENDING_KEY, JSON.stringify(pendings));
    return true;
  } catch (e) { return false; }
}

let pendings = loadPendings();
let busy = false;
let openInquiryDone = false;   // 開いた直後の照会は 1 回だけ（自動で繰り返さない）
let composeSid = null;

function dropPending(p) {
  if (pendings[p.sid] === p) {
    delete pendings[p.sid];
    savePendings();
  }
}

// 送った直後の自分の発言（記録に載るまでの仮の吹き出し）。会話（sid）ごとに 1 つ：{text, state: "sending"|"waiting"|"unknown"|"failed"}
// 待ち（pendings）だけ残っていて開き直した場合も、待ちから作る
const BUBBLE_NOTE = { sending: "送信中…", waiting: "返事待ち", unknown: "成否不明", failed: "送信失敗（下の欄に戻した）" };
const sentView = {};

function setSent(p, state) { sentView[p.sid] = { text: p.text, state: state }; syncBubble(true); }

function syncBubble(toEnd) {
  const detail = document.getElementById("detail");
  const old = document.getElementById("sent-bubble");
  if (old) old.remove();
  if (view !== "chats" || !current) return;
  const p = pendings[current];
  const s = sentView[current] || (p ? { text: p.text, state: p.unknown ? "unknown" : "waiting" } : null);
  if (s) {
    const box = el("div", "msg user sent " + s.state);
    box.id = "sent-bubble";
    box.appendChild(el("div", "who", "つーちゃ  " + BUBBLE_NOTE[s.state]));
    box.appendChild(el("pre", "", s.text));
    detail.appendChild(box);
  }
  if (toEnd) detail.scrollTop = detail.scrollHeight;
}

// 返事が来ていないとき、送った文を入力欄に戻す（欄に別の文があれば触らない）。失敗しても文が消えない
function restoreText(p) {
  const box = document.getElementById("say-text");
  if (current === p.sid && !box.value) box.value = p.text;
}

function updateCompose() {
  const on = view === "chats" && current;
  document.getElementById("compose").hidden = !on;
  if (composeSid !== current) { document.getElementById("say-label").hidden = true; document.getElementById("say-fold").hidden = true; }   // 別の会話に移ったら、確かめの案内は消す
  showUnknown();
  if (!on) return;
  const p = pendings[current];
  const box = document.getElementById("say-text");
  const back = p ? p.text : (sentView[current] && sentView[current].state === "failed" ? sentView[current].text : "");
  if (back && composeSid !== current && !box.value) box.value = back;
  composeSid = current;
  if (!openInquiryDone) {
    openInquiryDone = true;
    if (p) inquire(p);
  }
}

function sayStatus(t) { document.getElementById("say-status").textContent = t; }

// 成否が「不明」のあいだ残る表示。自動では消えない・自動では再送しない。その会話に戻ったら必ず出る
function showUnknown() {
  const bar = document.getElementById("say-unknown");
  const p = view === "chats" && current ? pendings[current] : null;
  const on = !!(p && p.unknown);
  if (bar.hidden !== !on) bar.hidden = !on;                      // 変わるときだけ書く（15 秒ごとの取り直しで画面に触らない）
  const t = on ? "モデルを呼んだかどうか分からない（キー " + p.key + "）。会話の記録を確かめてから、必要なら送り直す" : "";
  const span = document.getElementById("say-unknown-text");
  if (span.textContent !== t) span.textContent = t;
}

// 確定（完了・失敗）したら true を返す。それ以外（処理中・不明・通信の失敗・5xx・受付記録なし）は待ちを残す
async function handleResult(p, r, j, fromInquiry) {
  const live = pendings[p.sid] === p;
  let settled = false;
  if (r.status === 202) {
    setSent(p, "waiting");
    sayStatus("処理中。少し待ってから「記録を確かめた」か送信を押すと、同じキーで確かめる（二重には送らない）");
  } else if (j.status === "完了") {
    if (live) dropPending(p);
    delete sentView[p.sid];
    settled = true;
    sayStatus("返事が来た" + (j.handed && j.handed.length ? "。" + j.handed.join("・") + " として作業のるかに渡した" : ""));
    await renderDetail(true);
  } else if (j.status === "不明") {
    setSent(p, "unknown");
    if (live) {
      p.unknown = true;   // 自動では再送しない・キーも替えない。人が記録を確かめて押したときに新しいキー
      savePendings();
    }
    sayStatus(j.message || "モデルを呼んだかどうか分からない。");
  } else if (j.status === "失敗") {
    setSent(p, "failed");
    if (live) dropPending(p);   // モデルは呼んでいない。直して押せば新しいキーで送る
    restoreText(p);             // 送らなかった文は入力欄に戻す（消さない）
    settled = true;
    if (currentIsMain && j.message === CONTEXT_FULL) {
      foldReset();
      document.getElementById("say-fold").hidden = false;
      sayStatus("まだ送っていない。上で古いところを要約にたたむと送れる");
    } else if (currentIsMain && j.message === NEEDS_LABEL) {
      document.getElementById("say-label").hidden = false;
      sayStatus("まだ送っていない。下の「確かめて送る」で送れる");
    } else sayStatus("送らなかった。" + (j.message || "") + "（直して押すと新しいキーで送る" + (currentIsMain ? "。上でシェルを替えて送り直してもいい" : "") + "）");
  } else if (j.status === "処理中あり") {
    setSent(p, "failed");
    if (live) dropPending(p);   // このキーは受け付けられていない（モデルは呼んでいない）
    restoreText(p);
    sayStatus((j.message || "この会話で処理中の送信がある") + "。終わってからもう一度送る");
  } else if (fromInquiry && r.status === 404) {
    setSent(p, "failed");
    sayStatus(j.status === "会話なし" ? (j.message || "この会話は無い")
      : (j.message || "受付の記録が無い") + "。同じ内容で押すと、同じキーで送る");
  } else {
    setSent(p, "failed");
    sayStatus((fromInquiry ? "照会できなかった（" : "送れなかった（") + r.status + (j.detail ? "：" + j.detail : "") +
      "）。同じ内容でもう一度押すと、同じキーで確かめる");
  }
  if (!settled) restoreText(p);   // 完了以外は、送った文を欄に戻す（同じ内容で押せば同じキーで確かめる）
  showUnknown();
  return settled;
}

// 読むだけの照会。応答があれば {r, j}、通信できなければ null
async function lookup(p) {
  try {
    const r = await fetch("/ruka-console/api/chats/" + encodeURIComponent(p.sid) + "/say/" + encodeURIComponent(p.key), { cache: "no-store" });
    let j = {};
    try { j = await r.json(); } catch (e) { j = {}; }
    return { r: r, j: j };
  } catch (e) { return null; }
}

async function inquire(p) {
  if (!p || busy) return;
  busy = true;
  sayStatus("記録を照会中…");
  try {
    const res = await lookup(p);
    if (!res) sayStatus("通信できなかった。もう一度「記録を確かめた」を押す");
    else if (pendings[p.sid] === p) await handleResult(p, res.r, res.j, true);
  } finally {
    busy = false;
  }
}

async function sendSay() {
  const box = document.getElementById("say-text");
  const btn = document.getElementById("say-send");
  const text = box.value.trim();
  const sid = current;
  if (busy || !text || !sid) return;
  busy = true;
  btn.disabled = true;
  try {
    const cur = pendings[sid];
    let p = cur;
    if (cur && (cur.unknown || cur.text !== text || (cur.target && cur.target !== currentTarget))) {
      // シェルを替えたあとの送り直しも、ここを通る（前の送り先で届いたかを同じキーで照会し、分からなければ人に確かめる）
      // この会話に確定していない前の送信がある。同じキーで照会してから、まだ確定しなければ、人に確かめる
      sayStatus("前の送信を、同じキーで照会中…");
      const res = await lookup(cur);
      const settled = res ? await handleResult(cur, res.r, res.j, true) : false;
      if (!settled) {
        if (!confirm("前の送信の結果が分からない。記録を確かめてから送る。新しいキーで送りますか？")) {
          sayStatus("送らなかった。会話の記録を確かめてから送る");
          return;
        }
      }
      p = null;
    }
    if (!p) {
      const old = pendings[sid];
      p = { sid: sid, key: crypto.randomUUID(), text: text, unknown: false, target: currentTarget };
      pendings[sid] = p;
      if (!savePendings()) {            // 保存できないなら送らない（開き直したあとに、同じキーで確かめられなくなる）
        if (old) pendings[sid] = old; else delete pendings[sid];
        sayStatus("送信の記録をブラウザに保存できなかったので、送らなかった");
        showUnknown();
        return;
      }
    }
    box.value = "";                     // 送った文は欄から消し、会話に「送信中」として出す。失敗したら欄に戻す
    setSent(p, "sending");
    showUnknown();
    sayStatus("送信中…");
    try {
      const r = await fetch("/ruka-console/api/chats/" + encodeURIComponent(p.sid) + "/say", {
        method: "POST", cache: "no-store",
        headers: { "Content-Type": "application/json", "X-Ruka-Console": "1" },
        body: JSON.stringify({ text: p.text, key: p.key }),
      });
      let j = {};
      try { j = await r.json(); } catch (e) { j = {}; }
      await handleResult(p, r, j, false);
    } catch (e) {
      setSent(p, "failed");
      restoreText(p);
      sayStatus("通信できなかった。同じ内容でもう一度押すと、同じキーで再送する");
    }
  } finally {
    busy = false;
    btn.disabled = false;
  }
}

document.getElementById("say-recheck").onclick = () => inquire(current ? pendings[current] : null);

document.getElementById("say-send").onclick = sendSay;

// Mac は ⌘＋Enter、Windows などは Ctrl＋Enter で送る。ふつうの Enter は改行。変換中・押しっぱなし・送信中は送らない
document.getElementById("say-text").addEventListener("keydown", (e) => {
  if (e.key !== "Enter" || e.isComposing || e.keyCode === 229 || e.repeat) return;
  const mac = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);
  if (!(mac ? e.metaKey && !e.ctrlKey : e.ctrlKey && !e.metaKey) || e.altKey || e.shiftKey) return;
  e.preventDefault();
  if (!busy) sendSay();
});

// 本線の会話：ほかのシェルと話した部分の確かめが要ると止まったら、入力欄の上で確かめて、そのまま送り直す
const NEEDS_LABEL = "ほかのシェルと話した部分の確かめが要る";
document.getElementById("say-label-send").onclick = async () => {
  const sid = current;
  if (!sid || busy) return;
  if (!confirm("ここまでの会話に、S1 を超える話（秘密・人の個人情報など）は無い？\n確かめたら、今のシェルにも送る。")) return;
  const res = await postJSON("/ruka-console/api/chats/" + encodeURIComponent(sid) + "/label", { sensitivity: "S1" });
  if (!res.r.ok) { sayStatus(res.j.message || "確かめの印を付けられなかった（" + res.r.status + "）"); return; }
  document.getElementById("say-label").hidden = true;
  await sendSay();
};

// 入力欄にフォーカスしたら見える位置に（キーボードが出るのを待ってから）
// 入力中に会話（や一覧）の部分をタップしたら、入力をやめてキーボードを閉じる（iPhone Safari は入力欄の外を触っても閉じない）
for (const id of ["detail", "list", "pick-toggle"]) {
  document.getElementById(id).addEventListener("pointerdown", () => {
    const box = document.getElementById("say-text");
    if (document.activeElement === box) box.blur();
  }, { passive: true });
}
// キーボードを閉じたら（入力欄から外れたら）、ふつうの画面に戻す。iPhone は閉じる動きのあとで見えている範囲が戻るので、少し待って 2 回合わせる
document.getElementById("say-text").addEventListener("blur", () => {
  for (const ms of [100, 450]) {
    setTimeout(() => {
      if (document.activeElement && document.activeElement.id === "say-text") return;   // もう一度入力を始めていたら触らない
      window.scrollTo(0, 0);
      syncViewport();
    }, ms);
  }
});
document.getElementById("say-text").addEventListener("focus", () => {
  setTimeout(() => document.getElementById("say-text").scrollIntoView({ block: "nearest" }), 300);
});

document.querySelectorAll("#tabs button").forEach(b => {
  b.onclick = () => {
    document.querySelectorAll("#tabs button").forEach(x => x.classList.toggle("active", x === b));
    view = b.dataset.view;
    current = null;
    clear(document.getElementById("detail"));
    renderList();
  };
});

renderList();
setInterval(() => { renderList(); }, 15000);

// 本線の会話：文脈の上限で止まったら、古いところを要約にたたむ（今のシェルが下書き → つーちゃが読んで承認 → 送り直す）
const CONTEXT_FULL = "文脈の上限";
let foldDraft = null;
function foldReset() {
  foldDraft = null;
  document.getElementById("say-fold-make").hidden = false;
  document.getElementById("say-fold-make").disabled = false;
  for (const id of ["say-fold-draft", "say-fold-ok", "say-fold-no"]) document.getElementById(id).hidden = true;
}
document.getElementById("say-fold-make").onclick = async () => {
  const sid = current;
  if (!sid || busy) return;
  const b = document.getElementById("say-fold-make");
  b.disabled = true;
  sayStatus("要約の下書きを作ってもらってる…");
  const res = await postJSON("/ruka-console/api/chats/" + encodeURIComponent(sid) + "/summarize", {});
  if (current !== sid) return;
  if (!res.r.ok) { b.disabled = false; sayStatus(res.j.message || "下書きを作れなかった（" + res.r.status + "）"); return; }
  foldDraft = res.j.draft_id;
  const pre = document.getElementById("say-fold-draft");
  pre.textContent = "#" + res.j.covers_from + "〜#" + res.j.covers_until + " の要約（下書き）\n" + res.j.text;
  pre.hidden = false;
  b.hidden = true;
  document.getElementById("say-fold-ok").hidden = false;
  document.getElementById("say-fold-no").hidden = false;
  sayStatus("下書きを読んで、よければ「この要約でたたんで送る」");
};
document.getElementById("say-fold-no").onclick = () => { foldReset(); document.getElementById("say-fold").hidden = true; sayStatus("たたまなかった（送ってもいない）"); };
document.getElementById("say-fold-ok").onclick = async () => {
  const sid = current;
  if (!sid || !foldDraft || busy) return;
  const res = await postJSON("/ruka-console/api/chats/" + encodeURIComponent(sid) + "/summary/approve", { draft_id: foldDraft });
  if (!res.r.ok) { sayStatus(res.j.message || "承認できなかった（" + res.r.status + "）"); return; }
  foldReset();
  document.getElementById("say-fold").hidden = true;
  await sendSay();
};
