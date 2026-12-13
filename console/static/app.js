"use strict";
// 見る画面と、会話の下の入力欄（POST は say の 1 つだけ）。表示はすべて textContent（LLM の出力・議事録をそのまま HTML にしない）。15 秒ごとに取り直す。
let view = "chats";
let current = null;

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = String(text);
  return e;
}

async function get(path) {
  const r = await fetch(path, { cache: "no-store" });
  if (!r.ok) throw new Error(r.status);
  return r.json();
}

function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }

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
      while (i < lines.length && !isBlock(lines[i])) {
        if (!first) p.appendChild(el("br"));
        inline(p, lines[i].replace(/^>\s?/, ""), ctx);
        first = false;
        i++;
      }
      if (first) i++;
      root.appendChild(p);
      continue;
    }
    i++;
  }
  return root;
}

// 返事の出典は、その返事の行に残した資料（pack.sources）で引く。最新のパックでは引かない。
const citeOpen = {};   // seq → 開いている出典の印（15 秒の取り直しで消えないように覚える）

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

function renderMessage(m, current) {
  const box = el("div", "msg");
  box.appendChild(el("div", "who", m.speaker + (m.model ? "（" + m.model + "）" : "") + "  " + m.time));
  const panel = el("div", "cite-panel");
  if (m.model) {
    box.appendChild(renderMarkdown(m.text, { onCite: (sids) => {
      citeOpen[m.seq] = sids;
      fillCite(panel, sids, m, current);
    } }));
  } else box.appendChild(el("pre", "", m.text));
  if (citeOpen[m.seq]) fillCite(panel, citeOpen[m.seq], m, current);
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
  const p = await get("/api/project");
  clear(detail);
  detail.appendChild(el("h2", "", "プロジェクト：Ruka Core"));
  detail.appendChild(el("p", "meta", "確認日（verified） " + (p.verified || "なし") + "　／　更新日 " + (p.last_updated || "不明")));
  if (p.blocked) detail.appendChild(el("p", "note", p.message));
  else detail.appendChild(renderMarkdown(p.text));
}

async function renderList() {
  const list = document.getElementById("list");
  const detail = document.getElementById("detail");
  document.body.dataset.view = view;
  try {
    if (view === "project") {
      clear(list);
      await renderProject();
      return;
    }
    if (view === "status") {
      clear(list);
      const s = await get("/api/status");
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
    const rows = await get(view === "chats" ? "/api/chats" : "/api/council");
    clear(list);
    if (!rows.length) list.appendChild(el("p", "empty", "見せるものはありません（許可リストが空）"));
    rows.forEach(r => {
      const sub = view === "chats"
        ? [r.role, r.tier, "→" + r.target, r.messages + " 発言", r.last_time].join(" ・ ")
        : ["残り " + r.open_count, "回 " + r.rounds.join(","), r.yen.toFixed(2) + " 円", r.stop ? "STOP" : ""]
            .filter(Boolean).join(" ・ ");
      const title = view === "chats" ? r.id : r.question;
      const b = item(title, sub, () => { current = r.id; renderList(); }, current === r.id);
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
  } catch (e) {
    clear(list);
    list.appendChild(el("p", "empty", "読み込めませんでした（" + e.message + "）"));
  }
}

async function renderDetail() {
  const detail = document.getElementById("detail");
  updateCompose();
  if (view === "status" || view === "project" || !current) return;
  try {
    const d = await get((view === "chats" ? "/api/chats/" : "/api/council/") + encodeURIComponent(current));
    clear(detail);
    detail.appendChild(el("h2", "", d.id));
    if (view === "chats") {
      const strip = el("div", "strip");
      strip.appendChild(el("span", "", "今のモデル：" + (d.last_model || "（まだ返事なし）") + " → " + d.target));
      if (d.updated_newest || d.verified_oldest || d.verified_missing) {
        strip.appendChild(el("span", "", "資料の確認日（いちばん古い）：" + (d.verified_oldest || "なし") +
          (d.verified_missing ? "（確認日なし " + d.verified_missing + " 件）" : "")));
        strip.appendChild(el("span", "", "更新日（いちばん新しい）：" + (d.updated_newest || "不明")));
      }
      detail.appendChild(strip);
      detail.appendChild(el("p", "meta", d.drafts));
      (d.proposals || []).forEach(pr => {
        const box = el("div", "proposal");
        box.appendChild(el("h3", "", "案（未決定）" + (pr.time ? "  " + pr.time : "")));
        box.appendChild(el("pre", "", pr.text));
        detail.appendChild(box);
      });
      if (d.summary) detail.appendChild(block("承認済みの要約（#" + d.summary.covers_from + "〜#" + d.summary.covers_until + "・" + d.summary.approved_by + "）", d.summary.text));
      d.messages_list.forEach(m => detail.appendChild(renderMessage(m, d.current_sha256 || {})));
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
    }
  } catch (e) {
    clear(detail);
    detail.appendChild(el("p", "empty", "読み込めませんでした（" + e.message + "）"));
  }
}

// ---- 会話から話す ----
// 送信の待ち {sid, key, text, unknown?} は sessionStorage に入れる。画面を開き直しても同じキーを使い、
// 開いたときに待ちがあれば、読むだけの照会（GET /api/chats/{sid}/say/{key}。モデルは呼ばない）で状態を確かめる。
const PENDING_KEY = "ruka-console-pending";

function loadPending() {
  try {
    const v = JSON.parse(sessionStorage.getItem(PENDING_KEY));
    return v && typeof v.sid === "string" && typeof v.key === "string" && typeof v.text === "string" ? v : null;
  } catch (e) { return null; }
}

function savePending() {
  try {
    if (pending) sessionStorage.setItem(PENDING_KEY, JSON.stringify(pending));
    else sessionStorage.removeItem(PENDING_KEY);
  } catch (e) { /* 保存できなくても送信は止めない */ }
}

let pending = loadPending();
let busy = false;
let inquired = false;   // 開き直したあとの照会は 1 回だけ（自動で繰り返さない）

function updateCompose() {
  document.getElementById("compose").hidden = !(view === "chats" && current);
  showUnknown();
  if (view === "chats" && current && pending && pending.sid === current && !inquired) {
    inquired = true;
    const box = document.getElementById("say-text");
    if (!box.value) box.value = pending.text;
    inquire();
  }
}

function sayStatus(t) { document.getElementById("say-status").textContent = t; }

// 成否が「不明」のあいだ残る表示。自動では消えない・自動では再送しない
function showUnknown() {
  const bar = document.getElementById("say-unknown");
  const on = view === "chats" && current && pending && pending.unknown && pending.sid === current;
  bar.hidden = !on;
  document.getElementById("say-unknown-text").textContent = on
    ? "モデルを呼んだかどうか分からない（キー " + pending.key + "）。会話の記録を確かめてから、必要なら送り直す" : "";
}

async function handleResult(p, r, j, fromInquiry) {
  const box = document.getElementById("say-text");
  if (r.status === 202) {
    sayStatus("処理中。少し待ってから「記録を確かめた」か送信を押すと、同じキーで確かめる（二重には送らない）");
  } else if (j.status === "完了") {
    if (box.value.trim() === p.text) box.value = "";
    pending = null;
    savePending();
    sayStatus("返事が来た");
    await renderDetail();
  } else if (j.status === "不明") {
    p.unknown = true;   // 自動では再送しない・キーも替えない。人が記録を確かめて押したときに新しいキー
    savePending();
    sayStatus(j.message || "モデルを呼んだかどうか分からない。");
  } else if (j.status === "失敗") {
    pending = null;   // モデルは呼んでいない。直して押せば新しいキーで送る
    savePending();
    sayStatus("送らなかった。" + (j.message || "") + "（直して押すと新しいキーで送る）");
  } else if (fromInquiry && r.status === 404) {
    sayStatus("この送信は受け付けられていない（モデルは呼ばれていない）。同じ内容で押すと、同じキーで送る");
  } else {
    sayStatus((fromInquiry ? "照会できなかった（" : "送れなかった（") + r.status + (j.detail ? "：" + j.detail : "") +
      "）。同じ内容でもう一度押すと、同じキーで確かめる");
  }
  showUnknown();
}

async function inquire() {
  const p = pending;
  if (!p || busy) return;
  busy = true;
  sayStatus("記録を照会中…");
  try {
    const r = await fetch("/api/chats/" + encodeURIComponent(p.sid) + "/say/" + encodeURIComponent(p.key), { cache: "no-store" });
    let j = {};
    try { j = await r.json(); } catch (e) { j = {}; }
    if (pending === p) await handleResult(p, r, j, true);
  } catch (e) {
    sayStatus("通信できなかった。もう一度「記録を確かめた」を押す");
  } finally {
    busy = false;
  }
}

async function sendSay() {
  const box = document.getElementById("say-text");
  const btn = document.getElementById("say-send");
  const text = box.value.trim();
  if (busy || !text || !current) return;
  if (pending && pending.unknown) {
    // 成否が「不明」だった送信のあとは、人が確かめたうえで送るときだけ新しいキーにする（自動では替えない）
    if (!confirm("モデルを呼んだかどうか分からなかった。会話の記録を確かめましたか？ 新しいキーで送ります。")) return;
    pending = null;
  }
  if (!pending || pending.sid !== current || pending.text !== text)
    pending = { sid: current, key: crypto.randomUUID(), text: text };
  savePending();
  const p = pending;
  busy = true;
  btn.disabled = true;
  showUnknown();
  sayStatus("送信中…");
  try {
    const r = await fetch("/api/chats/" + encodeURIComponent(p.sid) + "/say", {
      method: "POST", cache: "no-store",
      headers: { "Content-Type": "application/json", "X-Ruka-Console": "1" },
      body: JSON.stringify({ text: p.text, key: p.key }),
    });
    let j = {};
    try { j = await r.json(); } catch (e) { j = {}; }
    await handleResult(p, r, j, false);
  } catch (e) {
    sayStatus("通信できなかった。同じ内容でもう一度押すと、同じキーで再送する");
  } finally {
    busy = false;
    btn.disabled = false;
  }
}

document.getElementById("say-recheck").onclick = inquire;

document.getElementById("say-send").onclick = sendSay;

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
