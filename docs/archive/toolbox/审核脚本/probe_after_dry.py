"""只读：① 素材中心按名字前缀搜索，看同名图片有几份；② 重新打开编辑页，看 1:1 主图现在是哪些图、有没有草稿提示。不点击保存类按钮。"""
import asyncio, json, sys
from types import SimpleNamespace
from toolbox.compat import setup_legacy_paths
from toolbox.core.browser import BrowserSession, BrowserSettings
from toolbox.drivers.real import wait_publish_ready
from toolbox.drivers.image_adapter import image_file_key
from toolbox.drivers.preupload_adapter import load_preupload_module
setup_legacy_paths()
from task_runner.executors.taobao_list_real import EDIT_URL, RealPublisher, guard_page
from uploader.verification import product_id

async def main(item_id, prefix, out):
    s = BrowserSession(BrowserSettings(connection="cdp", cdp_url="http://127.0.0.1:19222")); r = {}
    try:
        # ① 素材中心搜索（用 preupload.py 原有的 open_home / search_names）
        pre = load_preupload_module(out + ".ledger-unused.jsonl", out + ".staging")
        page = await s.new_page()
        up = pre.Uploader(page, lambda m: None)
        await up.open_home()
        text = await up.search_names(prefix)
        r["search_names_found"] = sorted(set(pre.names_in_text(text, prefix.rstrip("_"))))
        r["search_cards"] = await page.evaluate(r"""(prefix) => {
            const out = [];
            for (const img of document.querySelectorAll('img')) {
                let box = img; let title = '';
                for (let i = 0; i < 6 && box; i++, box = box.parentElement) { const t = (box.innerText || '').trim(); if (t.includes(prefix)) { title = t.replace(/\s+/g, ' ').slice(0, 90); break; } }
                if (title) out.push({title, src: (img.currentSrc || img.src || '').slice(0, 130)});
            } return out; }""", prefix)
        await page.close()
        # ② 编辑页
        page = await s.new_page()
        await page.goto(EDIT_URL.format(item_id=item_id), wait_until="domcontentloaded", timeout=30000)
        await guard_page(page); await wait_publish_ready(page); assert product_id(page.url) == item_id
        await page.locator("button.upload-button").wait_for(state="visible", timeout=60000); await guard_page(page)
        await page.wait_for_timeout(3000)
        tiles = await RealPublisher._card_tile_srcs(SimpleNamespace(page=page), "1:1主图")
        r["tiles_11_keys_now"] = [image_file_key(t) for t in (tiles or []) if t]
        r["draft_texts"] = await page.evaluate(r"""() => { const hits = new Set();
            for (const e of document.querySelectorAll('body *')) { if (e.children.length) continue; const t = (e.innerText || e.textContent || '').trim();
                if (t && t.length < 80 && /草稿|最后保存|恢复|未提交/.test(t) && e.getClientRects().length) hits.add(t); }
            return [...hits].slice(0, 12); }""")
        r["dialogs"] = await page.evaluate("() => [...document.querySelectorAll('.next-dialog, .next-overlay-wrapper.opened')].filter(x => x.getClientRects().length).map(x => (x.innerText || '').replace(/\\s+/g, ' ').slice(0, 160))")
    except Exception as e: r["error"] = type(e).__name__ + ": " + str(e)[:300]
    finally: await s.close()
    open(out, "w", encoding="utf-8").write(json.dumps(r, ensure_ascii=False, indent=1)); print(json.dumps(r, ensure_ascii=False, indent=1))
asyncio.run(main(sys.argv[1], sys.argv[2], sys.argv[3]))
