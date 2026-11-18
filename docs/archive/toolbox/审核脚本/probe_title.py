"""只读：读取宝贝标题和销售规格里的颜色、尺码名，用来找到对应的现有素材目录。不点击、不提交。"""
import asyncio, json, sys
from toolbox.compat import setup_legacy_paths
from toolbox.core.browser import BrowserSession, BrowserSettings
from toolbox.drivers.real import wait_publish_ready
setup_legacy_paths()
from task_runner.executors.taobao_list_real import EDIT_URL, guard_page
from uploader.verification import product_id
async def main(item_id, out):
    s = BrowserSession(BrowserSettings(connection="cdp", cdp_url="http://127.0.0.1:19222")); r = {}
    try:
        page = await s.new_page()
        await page.goto(EDIT_URL.format(item_id=item_id), wait_until="domcontentloaded", timeout=30000)
        await guard_page(page); await wait_publish_ready(page); assert product_id(page.url) == item_id
        await page.locator("button.upload-button").wait_for(state="visible", timeout=60000); await guard_page(page)
        r = await page.evaluate(r"""() => {
            const vis = e => !!e.offsetParent; const norm = t => (t || '').replace(/[*\s]/g, '');
            const field = label => { for (const w of document.querySelectorAll('.sell-component-info-wrapper-wrap')) { if (!vis(w)) continue;
                const lab = w.querySelector('.sell-component-info-wrapper-label'); if (lab && norm(lab.textContent) === label) return w; } return null; };
            const t = field('宝贝标题'); const g = field('导购标题'); const code = field('商家编码');
            const val = w => w ? [...w.querySelectorAll('input, textarea')].map(i => i.value).filter(Boolean).slice(0, 2) : null;
            const sale = field('销售规格') || field('销售属性');
            return {title: val(t), guide: val(g), merchant_code: val(code),
                    sale_text: sale ? (sale.innerText || '').replace(/\s+/g, ' ').slice(0, 400) : null,
                    sku_entries: [...document.querySelectorAll('.sell-color-option-image-entry')].filter(vis).map(e => { let p = e; for (let i = 0; i < 4 && p.parentElement; i++) p = p.parentElement; return [...p.querySelectorAll('input')].map(i => i.value).filter(Boolean).slice(0, 3).join('|') || (p.innerText || '').replace(/\s+/g, ' ').slice(0, 40); })};
        }""")
    except Exception as e: r["error"] = type(e).__name__ + ": " + str(e)[:200]
    finally: await s.close()
    open(out, "w", encoding="utf-8").write(json.dumps(r, ensure_ascii=False, indent=1)); print(json.dumps(r, ensure_ascii=False, indent=1))
asyncio.run(main(sys.argv[1], sys.argv[2]))
