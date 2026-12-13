"""Playwright の運転手（test_console.py の PlaywrightXssTest から、Playwright の入った別の Python で呼ばれる）。
引数：URL・利用者名。結果を JSON で標準出力に出す。discover の対象ではない（名前が test で始まらない）。"""
import json
import sys

from playwright.sync_api import sync_playwright

url, owner = sys.argv[1], sys.argv[2]

PROBE = """() => {
  const md = [...document.querySelectorAll('.msg .md')].pop();
  const bad = md.querySelectorAll('script,img,svg,a,iframe,object,embed,style,link,form,input');
  const onattr = [...md.querySelectorAll('*')].filter(e => [...e.attributes].some(a => a.name.startsWith('on')));
  return {bad: bad.length, onattr: onattr.length, text: md.textContent, xss: window.__xss === undefined ? null : window.__xss,
          bold: md.querySelectorAll('strong').length, ul: md.querySelectorAll('ul li').length, ol: md.querySelectorAll('ol li').length,
          table: md.querySelectorAll('table td').length, code: md.querySelectorAll('code').length,
          codeblock: md.querySelectorAll('pre.codeblock').length, h: md.querySelectorAll('h1,h2,h3').length,
          cite: md.querySelectorAll('.cite-btn').length};
}"""

with sync_playwright() as p:
    browser = p.chromium.launch()
    ctx = browser.new_context(extra_http_headers={"Tailscale-User-Login": owner})
    page = ctx.new_page()
    dialogs = []
    page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
    page.goto(url)
    page.wait_for_selector(".msg .md")
    page.wait_for_timeout(500)
    out = page.evaluate(PROBE)
    page.click(".msg .cite-btn")
    page.wait_for_selector(".cite-panel .src")
    out["panel"] = page.inner_text(".cite-panel:has(.src)")
    out["details"] = page.text_content(".msg details")
    out["dialogs"] = dialogs
    browser.close()
print(json.dumps(out, ensure_ascii=False))
