"""Playwright の運転手その 4：iPhone の幅で送信ボタンがタブに隠れないこと・キーボード（高さ 360）でも押せること・送信して返事が出ること。
Gen3 の幅では、ページ全体はスクロールせず、列ごとに別々にスクロールする形であること。
引数：URL・利用者名。結果を JSON で標準出力に出す。discover の対象ではない。"""
import json
import sys

from playwright.sync_api import sync_playwright

url, owner = sys.argv[1], sys.argv[2]

# 送信ボタンの中心で、いちばん上にあるのがボタン（かその子）か。範囲も返す
HIT = """() => {
  const b = document.getElementById('say-send');
  const r = b.getBoundingClientRect();
  const x = r.left + r.width / 2, y = r.top + r.height / 2;
  const top = document.elementFromPoint(x, y);
  const nav = document.getElementById('tabs').getBoundingClientRect();
  return {hit: !!top && (top === b || b.contains(top)), top: r.top, bottom: r.bottom, left: r.left, right: r.right,
          inside: r.top >= 0 && r.bottom <= window.innerHeight && r.left >= 0 && r.right <= window.innerWidth,
          navTop: nav.top, navBottom: nav.bottom, vh: window.innerHeight,
          pageScroll: document.documentElement.scrollHeight - window.innerHeight};
}"""

DESKTOP = """() => {
  const css = id => getComputedStyle(document.getElementById(id)).overflowY;
  const c = document.getElementById('compose').getBoundingClientRect();
  return {pageScroll: document.documentElement.scrollHeight - window.innerHeight, list: css('list'), detail: css('detail'),
          composeInside: c.bottom <= window.innerHeight + 1};
}"""

out = {}
with sync_playwright() as p:
    browser = p.chromium.launch()

    ctx = browser.new_context(**p.devices["iPhone 15 Pro"], extra_http_headers={"Tailscale-User-Login": owner})
    page = ctx.new_page()
    page.goto(url)
    page.wait_for_selector("#compose:not([hidden])")
    page.wait_for_selector(".msg")
    page.wait_for_timeout(300)
    out["viewport"] = page.viewport_size
    out["initial"] = page.evaluate(HIT)                                   # ① タブに隠れていない

    page.click("#say-text")                                               # ② フォーカスしてから、画面の高さを 360 に（キーボードの代わり）
    w = page.viewport_size["width"]
    page.set_viewport_size({"width": w, "height": 360})
    page.wait_for_timeout(500)
    out["keyboard"] = page.evaluate(HIT)

    before = page.locator(".msg").count()                                 # ③ 文字を入れて送信し、返事が出る
    page.fill("#say-text", "キーボードが出ている状態で送る")
    page.click("#say-send")
    page.wait_for_function("n => document.querySelectorAll('.msg').length >= n + 2", arg=before, timeout=20000)
    out["msgs_before"], out["msgs_after"] = before, page.locator(".msg").count()
    out["status"] = page.inner_text("#say-status")
    out["last_who"] = page.locator(".msg .who").last.inner_text()
    out["after_send"] = page.evaluate(HIT)
    ctx.close()

    ctx = browser.new_context(viewport={"width": 1280, "height": 720}, extra_http_headers={"Tailscale-User-Login": owner})
    page = ctx.new_page()
    page.goto(url)
    page.wait_for_selector("#compose:not([hidden])")
    page.wait_for_selector(".msg")
    out["desktop"] = page.evaluate(DESKTOP)
    ctx.close()
    browser.close()
print(json.dumps(out, ensure_ascii=False))
