"use strict";
// 見るだけ。表示はすべて textContent（LLM の出力・議事録をそのまま HTML にしない）。15 秒ごとに取り直す。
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

async function renderList() {
  const list = document.getElementById("list");
  const detail = document.getElementById("detail");
  document.body.dataset.view = view;
  try {
    if (view === "status") {
      clear(list);
      const s = await get("/api/status");
      clear(detail);
      detail.appendChild(el("h2", "", "状態"));
      detail.appendChild(block("ruka-core の HEAD", s.head));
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
        : [r.approval, r.assurance || "-", "回 " + r.rounds.join(","), "呼出 " + r.calls, r.yen + " 円", r.stop ? "STOP" : ""]
            .filter(Boolean).join(" ・ ");
      const title = view === "chats" ? r.id : r.id + "  " + r.question;
      list.appendChild(item(title, sub, () => { current = r.id; renderDetail(); }, current === r.id));
    });
    if (current) renderDetail();
  } catch (e) {
    clear(list);
    list.appendChild(el("p", "empty", "読み込めませんでした（" + e.message + "）"));
  }
}

async function renderDetail() {
  const detail = document.getElementById("detail");
  if (view === "status" || !current) return;
  try {
    const d = await get((view === "chats" ? "/api/chats/" : "/api/council/") + encodeURIComponent(current));
    clear(detail);
    detail.appendChild(el("h2", "", d.id));
    if (view === "chats") {
      detail.appendChild(el("p", "meta", d.drafts));
      if (d.summary) detail.appendChild(block("承認済みの要約（#" + d.summary.covers_from + "〜#" + d.summary.covers_until + "・" + d.summary.approved_by + "）", d.summary.text));
      d.messages_list.forEach(m => {
        const box = el("div", "msg");
        box.appendChild(el("div", "who", m.speaker + (m.model ? "（" + m.model + "）" : "") + "  " + m.time));
        box.appendChild(el("pre", "", m.text));
        detail.appendChild(box);
      });
    } else {
      detail.appendChild(el("p", "note", "承認は Suzune で（この画面からはできません）"));
      detail.appendChild(block("問い", d.question));
      detail.appendChild(block("参加者", d.participants.map(p => p.name + "（" + p.target + "・" + p.role + "）").join("\n")));
      detail.appendChild(block("上限", JSON.stringify(d.limits)));
      detail.appendChild(block("議事録", d.transcript));
      Object.keys(d.answers).forEach(rd =>
        Object.keys(d.answers[rd]).forEach(who => detail.appendChild(block(rd + " " + who, d.answers[rd][who]))));
      detail.appendChild(block("決めごとの案", d.decisions));
      detail.appendChild(block("割れたまま", d.open));
    }
  } catch (e) {
    clear(detail);
    detail.appendChild(el("p", "empty", "読み込めませんでした（" + e.message + "）"));
  }
}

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
