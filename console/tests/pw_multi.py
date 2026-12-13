"""Playwright の運転手その 3：会話ごとの待ち・本文を直して送るときの照会→確認・保存失敗で送らない・切り替えの競合・自動の照会は開いた直後の 1 回だけ。
引数：URL・利用者名。結果を JSON で標準出力に出す。discover の対象ではない。"""
import json
import sys

from playwright.sync_api import sync_playwright

url, owner = sys.argv[1], sys.argv[2]
KEY = "ruka-console-pendings"

with sync_playwright() as p:
    browser = p.chromium.launch()
    ctx = browser.new_context(extra_http_headers={"Tailscale-User-Login": owner})
    page = ctx.new_page()
    dialogs = []
    answer = {"accept": False}
    page.on("dialog", lambda d: (dialogs.append(d.message), d.accept() if answer["accept"] else d.dismiss()))
    posts, inquiries = [], []

    def on_request(req):
        if req.method == "POST" and req.url.endswith("/say"):
            posts.append(req.url)
        elif req.method == "GET" and "/say/" in req.url:
            inquiries.append(req.url)
    page.on("request", on_request)

    def stored():
        return json.loads(page.evaluate(f"sessionStorage.getItem('{KEY}')") or "{}")

    def pick(sid):
        page.click(f"#list .item:has(.title:text-is('{sid}'))")
        page.wait_for_selector(f"#detail h2:text-is('{sid}')")

    def send(text):
        page.fill("#say-text", text)
        page.click("#say-send")

    out = {}
    page.goto(url)
    page.wait_for_selector("#compose:not([hidden])")
    page.wait_for_selector("#detail h2:text-is('unk')")
    send("どう思う？")                                                   # unk：成否「不明」
    page.wait_for_selector("#say-unknown:not([hidden])")
    out["key1"] = stored()["unk"]["key"]

    # 本文を直して送る：同じキーで照会 → まだ確定しないので確認が出る（キャンセル → 送らない）
    n_inq, n_post = len(inquiries), len(posts)
    send("言い直す")
    page.wait_for_timeout(800)
    out["dialogs_after_edit"] = list(dialogs)
    out["inquiries_after_edit"] = len(inquiries) - n_inq
    out["inquiry_key_ok"] = inquiries[-1].endswith("/say/" + out["key1"])
    out["posts_after_edit"] = len(posts) - n_post
    out["stored_key_after_cancel"] = stored()["unk"]["key"]

    # 別の会話で送っても、unk の待ちは残る
    pick("pj")
    send("別の会話の質問")
    page.wait_for_selector("#say-status:has-text('返事が来た')")
    out["unknown_hidden_in_pj"] = not page.is_visible("#say-unknown")
    st = stored()
    out["stored_sids"] = sorted(st)
    out["unk_still_unknown"] = st["unk"]["unknown"]
    # 保存に失敗したら送らない
    page.evaluate("() => { window.__origSet = Storage.prototype.setItem; Storage.prototype.setItem = function () { throw new Error('quota'); }; }")
    n_post = len(posts)
    send("保存できない")
    page.wait_for_timeout(500)
    out["posts_when_save_fails"] = len(posts) - n_post
    out["status_when_save_fails"] = page.inner_text("#say-status")
    page.evaluate("() => { Storage.prototype.setItem = window.__origSet; }")
    page.fill("#say-text", "")

    # unk に戻ると警告が必ず出る
    pick("unk")
    page.wait_for_timeout(300)
    out["unknown_back_in_unk"] = page.is_visible("#say-unknown")
    out["unknown_text_back"] = page.inner_text("#say-unknown-text")

    # 確認で OK → 新しいキーで送る
    answer["accept"] = True
    send("言い直す")
    page.wait_for_selector("#say-send:not([disabled])")
    page.wait_for_timeout(800)
    out["dialogs_total"] = len(dialogs)
    out["key2"] = stored()["unk"]["key"]
    out["posts_total"] = len(posts)

    # 開き直した直後の照会は 1 回だけ（15 秒の取り直しなど、ほかの更新では照会しない）
    page.reload()
    page.wait_for_selector("#compose:not([hidden])")
    page.wait_for_timeout(800)
    n_inq = len(inquiries)
    for _ in range(3):
        page.evaluate("renderList()")
        page.wait_for_timeout(300)
    out["inquiries_on_refresh"] = len(inquiries) - n_inq

    # 切り替えの競合：pj の取得を止めておき、unk に切り替えたあとで流す → 捨てられる
    held = []
    page.route("**/api/chats/pj", lambda route: held.append(route))
    page.click("#list .item:has(.title:text-is('pj'))")
    page.wait_for_timeout(500)
    page.click("#list .item:has(.title:text-is('unk'))")
    page.wait_for_selector("#detail h2:text-is('unk')")
    out["held"] = len(held)
    for r in held:
        r.continue_()
    page.wait_for_timeout(800)
    out["h2_after_race"] = page.inner_text("#detail h2")
    browser.close()
print(json.dumps(out, ensure_ascii=False))
