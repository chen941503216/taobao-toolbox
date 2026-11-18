"""只读补充探查：同一链接，只读取，不点击、不上传、不提交。"""
import asyncio, json, sys
from types import SimpleNamespace
from toolbox.compat import setup_legacy_paths
from toolbox.core.browser import BrowserSession, BrowserSettings
from toolbox.drivers.real import wait_publish_ready
setup_legacy_paths()
from task_runner.executors.taobao_list_real import EDIT_URL, RealPublisher, guard_page
from uploader.verification import FORM_READER, product_id

async def main(item_id):
    s = BrowserSession(BrowserSettings(connection="cdp", cdp_url="http://127.0.0.1:19222"))
    out = {}
    try:
        page = await s.new_page()
        await page.goto(EDIT_URL.format(item_id=item_id), wait_until="domcontentloaded", timeout=30000)
        await guard_page(page); await wait_publish_ready(page)
        assert product_id(page.url) == item_id
        await page.locator("button.upload-button").wait_for(state="visible", timeout=60000)
        await guard_page(page)
        u = page.url
        out["final_url_shape"] = u.split("?")[0] + "?" + "&".join(k.split("=")[0] + "=…" for k in u.split("?", 1)[1].split("&")) if "?" in u else u
        out["title"] = await page.title()
        out["size_chart_snapshot"] = await page.evaluate(FORM_READER)
        out["size_chart_dom"] = await page.evaluate(r"""() => {
            const btn = document.querySelector('button.upload-button'); let box = btn;
            for (let i = 0; i < 8 && box; i++, box = box.parentElement) { if (box.querySelectorAll('thead th').length && box.querySelectorAll('tbody tr').length) break; }
            if (!box) return null;
            const ths = [...box.querySelectorAll('thead th')].map(th => ({text: th.innerText.trim(), checkbox: !!th.querySelector('input[type=checkbox]'), checked: !!(th.querySelector('input[type=checkbox]') || {}).checked}));
            const rows = [...box.querySelectorAll('tbody tr')].slice(0, 2).map(tr => [...tr.querySelectorAll('td')].map(td => ({
                text: td.innerText.trim().slice(0, 20), inputs: [...td.querySelectorAll('input')].map(i => ({type: i.type, value: i.value, visible: !!i.getClientRects().length, placeholder: i.placeholder})),
                links: [...td.querySelectorAll('a,button,span[role=button]')].map(a => a.innerText.trim()).filter(Boolean)})));
            const around = (box.innerText || '').replace(/\s+/g, ' ').slice(0, 200);
            return {ths, rows, around, buttons: [...box.querySelectorAll('button')].map(b => b.innerText.trim()).filter(Boolean).slice(0, 12)};
        }""")
        reader = SimpleNamespace(page=page)
        out["card_srcs"] = {}
        for label in ("3:4主图", "1:1主图", "宝贝长图"):
            t = await RealPublisher._card_tile_srcs(reader, label)
            out["card_srcs"][label] = [(x or "")[:120] for x in (t or [])][:6]
        out["extra"] = await page.evaluate(r"""() => {
            const vis = e => !!e.offsetParent;
            const txt = e => (e.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 60);
            const cardImgs = label => { for (const w of document.querySelectorAll('.sell-component-info-wrapper-wrap')) {
                if (!vis(w)) continue; const lab = w.querySelector('.sell-component-info-wrapper-label');
                const t = lab ? (lab.textContent || '').replace(/[*\s]/g, '') : ''; if (t !== label) continue;
                return [...w.querySelectorAll('.drag-item img')].slice(0, 2).map(i => ({alt: i.alt, title: i.title, attrs: [...i.attributes].map(a => a.name).join(','), parentTitle: (i.closest('[title]') || {}).title || ''}));
            } return null; };
            const overlays = [...document.querySelectorAll('.next-overlay-wrapper.opened')].map(e => txt(e));
            const nickLike = [...document.querySelectorAll('[class*="nick"],[class*="Nick"],[class*="shop-name"],[class*="shopName"],[class*="user-name"],[class*="userName"],[class*="account"]')]
                .filter(vis).map(e => ({cls: String(e.className).slice(0, 50), text: txt(e)})).filter(x => x.text).slice(0, 8);
            const detailImgs = [...document.querySelectorAll('#sell-field-descRepublicOfSell img')].filter(i => !/\.svg/i.test(i.src)).slice(0, 2).map(i => i.src.slice(0, 110));
            const sku = [...document.querySelectorAll('.sell-color-option-image-entry')].filter(vis).slice(0, 3).map(e => ({text: txt(e.closest('li, tr, [class*="option"]') || e), img: ((e.querySelector('img') || {}).src || '').slice(0, 100)}));
            const video = document.querySelector('#sell-field-auctionVideos'); 
            const submit = [...document.querySelectorAll('button')].filter(vis).map(b => txt(b)).filter(t => /提交|保存|放入仓库|上架/.test(t));
            const moduleLabels = [...document.querySelectorAll('.sell-component-info-wrapper-label')].filter(vis).map(e => (e.textContent || '').replace(/[*\s]/g, '')).slice(0, 60);
            return {overlays, nickLike, detailImgs, sku, videoText: video ? txt(video) : null, submitButtons: submit,
                    cardImgMeta: {'3:4主图': cardImgs('3:4主图'), '宝贝长图': cardImgs('宝贝长图')}, moduleLabels};
        }""")
    except Exception as e:
        out["error"] = type(e).__name__ + ": " + str(e)[:300]
    finally:
        await s.close()
    print(json.dumps(out, ensure_ascii=False, indent=1))
asyncio.run(main(sys.argv[1]))
