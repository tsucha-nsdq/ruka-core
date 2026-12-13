"use strict";
// 端末の登録：コードを 1 つ送るだけ。合言葉は Cookie（HttpOnly）で端末に渡り、ここの JS からは見えない。
const msg = document.getElementById("msg");
document.getElementById("go").onclick = async () => {
  const code = document.getElementById("code").value.trim();
  if (!code) return;
  msg.textContent = "確かめ中…";
  try {
    const r = await fetch("/ruka-console/api/devices/register", {
      method: "POST", cache: "no-store",
      headers: { "Content-Type": "application/json", "X-Ruka-Console": "1" },
      body: JSON.stringify({ code: code }),
    });
    if (r.ok) { location.href = "/ruka-console/"; return; }
    let j = {};
    try { j = await r.json(); } catch (e) { j = {}; }
    msg.textContent = (j.message || j.detail || "登録できなかった") + "（" + r.status + "）";
  } catch (e) {
    msg.textContent = "通信できなかった";
  }
};
