"""空列实验（演练，不提交）：上传一份去掉「胸围」的尺码表，读取上传后的页面，然后关页不保存。"""
import asyncio, json, sys
from pathlib import Path
from toolbox.core.browser import BrowserSession, BrowserSettings
from toolbox.drivers.real import RealDriver
from toolbox.engine.driver import DriverError
from toolbox.models import Precheck
from toolbox.compat import setup_legacy_paths
setup_legacy_paths()
from uploader.verification import FORM_READER

async def main(item_id, out_dir, drop):
    full_h = ['尺寸','身高','体重','胸围','袖长','衣长']
    full_r = [['XS','150-155','40-45','118','74.5','102'],['S','155-160','45-50','120','75','103'],['M','160-165','50-57','122','75.5','104'],['L','165-170','57-65','124','76','105'],['XL','170-175','65-70','126','76.5','106'],['2XL','170-175','70-75','128','77','107']]
    keep = [i for i, h in enumerate(full_h) if h != drop]
    mat = Precheck("size_chart", "ready", payload={"headers": [full_h[i] for i in keep], "rows": [[r[i] for i in keep] for r in full_r]})
    session = BrowserSession(BrowserSettings(connection="cdp", cdp_url="http://127.0.0.1:19222"))
    d = RealDriver(session, output_dir=Path(out_dir), status_callback=lambda m: print("·", m, flush=True))
    out = {"uploaded_headers": mat.payload["headers"]}
    try:
        await d.open(item_id); await d.check_page()
        before = await d.read_current("size_chart"); out["before_headers"] = before["headers"]
        try:
            await d.add("size_chart", mat); out["add"] = "通过（上传后逐格核对一致）"
        except DriverError as e:
            out["add"] = "未通过：%s / %s" % (e.kind, str(e)[:160])
        snap = await d.page.evaluate(FORM_READER)
        out["after"] = snap
        out["after_dom"] = await d.page.evaluate(r"""() => {
            const btn = document.querySelector('button.upload-button'); let box = btn;
            for (let i = 0; i < 8 && box; i++, box = box.parentElement) { if (box.querySelectorAll('thead th').length && box.querySelectorAll('tbody tr').length) break; }
            if (!box) return null;
            return {ths: [...box.querySelectorAll('thead th')].map(th => ({text: th.innerText.trim().replace(/\s+/g, ' '), rangeChecked: !!(th.querySelector('input[type=checkbox]') || {}).checked})),
                    errors: [...box.querySelectorAll('.next-error, [class*="error"]')].map(e => (e.innerText || '').trim()).filter(Boolean).slice(0, 6),
                    dialogs: [...document.querySelectorAll('.next-dialog')].filter(x => x.getClientRects().length).map(x => (x.innerText || '').replace(/\s+/g, ' ').slice(0, 200)),
                    messages: [...document.querySelectorAll('[role=alert], .next-message, .next-feedback')].filter(x => x.getClientRects().length).map(x => (x.innerText || '').trim().slice(0, 120))};
        }""")
        dlg = d.page.locator(".next-dialog")
        out["dialog_visible_right_after"] = (await dlg.count() > 0) and await dlg.first.is_visible()
        await d.page.wait_for_timeout(6000)
        out["dialog_visible_after_6s"] = (await dlg.count() > 0) and await dlg.first.is_visible()
        if out["dialog_visible_after_6s"]:
            out["dialog_buttons"] = await d.page.evaluate("() => [...document.querySelectorAll('.next-dialog button, .next-dialog [role=button], .next-dialog .next-dialog-close')].filter(b => b.getClientRects().length).map(b => (b.innerText || b.className || '').trim().slice(0, 30))")
            await d.page.keyboard.press("Escape"); await d.page.wait_for_timeout(800)
            out["dialog_visible_after_escape"] = (await dlg.count() > 0) and await dlg.first.is_visible()
        out["table_after_dialog_closed"] = (await d.page.evaluate(FORM_READER) or {}).get("rows", [])[:2]
        out["messages_after"] = await d.page.evaluate("() => [...document.querySelectorAll('[role=alert], .next-message, .next-feedback')].filter(x => x.getClientRects().length).map(x => (x.innerText || '').trim().slice(0, 120))")
    except Exception as e:
        out["error"] = type(e).__name__ + ": " + str(e)[:300]
    finally:
        await d.close(); await session.close()   # 关页，不提交、不保存
    Path(sys.argv[4]).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8"); print("written")
asyncio.run(main(sys.argv[1], sys.argv[2], sys.argv[3]))
