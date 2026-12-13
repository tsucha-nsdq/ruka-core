"""Playwright の運転手その 2：成否「不明」の表示が残り、開き直しても同じキーで、再送されないこと。
引数：URL・利用者名。結果を JSON で標準出力に出す。discover の対象ではない。"""
import json
import sys

from playwright.sync_api import sync_playwright

url, owner = sys.argv[1], sys.argv[2]

with sync_playwright() as p:
    browser = p.chromium.launch()
    ctx = browser.new_context(extra_http_headers={"Tailscale-User-Login": owner})
    page = ctx.new_page()
    page.on("dialog", lambda d: d.dismiss())
    page.goto(url)
    page.wait_for_selector("#compose:not([hidden])")
    page.fill("#say-text", "どう思う？")
    page.click("#say-send")
    page.wait_for_selector("#say-unknown:not([hidden])")
    out = {"banner1": page.inner_text("#say-unknown-text")}
    out["stored1"] = page.evaluate("sessionStorage.getItem('ruka-console-pendings')")
    page.reload()                                           # 開き直しても、同じ待ち・同じキー・表示が残る
    page.wait_for_selector("#compose:not([hidden])")
    page.wait_for_timeout(800)
    out["banner2"] = page.inner_text("#say-unknown-text")
    out["banner2_visible"] = page.is_visible("#say-unknown")
    out["stored2"] = page.evaluate("sessionStorage.getItem('ruka-console-pendings')")
    out["textbox"] = page.input_value("#say-text")
    page.click("#say-recheck")                              # 記録を確かめた：照会の口でもう一度見る（自動で消えない）
    page.wait_for_timeout(800)
    out["banner3_visible"] = page.is_visible("#say-unknown")
    out["status3"] = page.inner_text("#say-status")
    out["stored3"] = page.evaluate("sessionStorage.getItem('ruka-console-pendings')")
    browser.close()
print(json.dumps(out, ensure_ascii=False))
