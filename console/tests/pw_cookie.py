"""Playwright の運転手その 5：Cookie ruka_device は Path=/ruka-console で、同じホストの別の道（443 番の別のサービスの道）には送られない。
引数：Console の URL（http://127.0.0.1:ポート）・同じホストの別のポートの待ち受けの URL・利用者名・登録コード。結果を JSON で標準出力に出す。discover の対象ではない。"""
import json
import sys

from playwright.sync_api import sync_playwright

console, other, owner, code = sys.argv[1:5]

with sync_playwright() as p:
    browser = p.chromium.launch()
    ctx = browser.new_context(extra_http_headers={"Tailscale-User-Login": owner})
    page = ctx.new_page()
    page.goto(console + "/ruka-console/register")
    page.fill("#code", code)
    page.click("#go")
    page.wait_for_url(console + "/ruka-console/")
    page.wait_for_selector("#list")
    out = {"cookies": [{"name": c["name"], "path": c["path"], "httpOnly": c["httpOnly"]} for c in ctx.cookies()]}
    # 同じホスト名・別のポートの待ち受けに、道を変えて要求する（Cookie はポートで分かれないので、道だけが歯止め）
    for path in ["/acct/x", "/imagegen/", "/roadbook/", "/roadbook-mock/", "/roadbook-preview/", "/", "/ruka-console-evil/", "/ruka-console/ctl"]:
        page.goto(other + path)
    browser.close()
print(json.dumps(out, ensure_ascii=False))
