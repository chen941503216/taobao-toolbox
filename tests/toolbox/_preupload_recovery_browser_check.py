"""Explicit offline DOM check for DUPLICATE_IMAGES_JS, VALIDATION_TEXT_JS, and auto-create folder DOM."""
import asyncio
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from playwright.async_api import async_playwright
from toolbox.drivers.preupload_adapter import DUPLICATE_IMAGES_JS, FOLDER_NAME, _SucaiUploader
from toolbox.drivers.real import VALIDATION_TEXT_JS

HTML = Path(__file__).with_name('fixtures').joinpath('library-empty-observed.html').read_text(encoding='utf-8-sig')


def _auto_create_fixture_html(parent_combobox: bool) -> str:
    parent_role = ' role="combobox"' if parent_combobox else ''
    return f"""
    <div>
      <button id="open-upload" type="button" class="next-btn">上传文件</button>
    </div>
    <script>(() => {{
      window.__log = {{tooltipClicks: 0, newBtnClicks: 0, parentValues: []}};
      const state = {{hasFolder: false, selected: '全部图片', open: false}};
      function renderSelectMenu() {{
        document.querySelectorAll('.folder-select-menu').forEach(el => el.remove());
        const wrap = document.createElement('div');
        wrap.className = 'next-overlay-wrapper opened folder-select-menu';
        wrap.style.cssText = 'position:fixed;left:300px;top:140px;width:220px;height:260px;overflow-y:auto;background:#fff;border:1px solid #ccc;z-index:20;';
        const spacer = document.createElement('div');
        spacer.style.height = '30000px';
        const li1 = document.createElement('li');
        li1.setAttribute('role', 'option');
        li1.innerHTML = '<span class="next-menu-item-text">全部图片</span>';
        wrap.appendChild(li1);
        wrap.appendChild(spacer);
        if (state.hasFolder) {{
          const li2 = document.createElement('li');
          li2.setAttribute('role', 'option');
          li2.style.cssText = 'height:24px;line-height:24px;cursor:pointer;';
          li2.innerHTML = '<span class="next-menu-item-text">{FOLDER_NAME}</span>';
          li2.addEventListener('click', () => {{
            state.selected = '{FOLDER_NAME}';
            const em = document.querySelector('#selected-folder-em');
            if (em) em.textContent = '{FOLDER_NAME}';
            wrap.remove();
          }});
          wrap.appendChild(li2);
        }}
        document.body.appendChild(wrap);
      }}
      function openCreateModal() {{
        const modal = document.createElement('div');
        modal.className = 'next-dialog next-closeable next-dialog-v2';
        modal.style.cssText = 'position:fixed;left:220px;top:120px;width:360px;padding:16px;background:#fff;border:1px solid #999;z-index:30;';
        modal.innerHTML = `
          <div>新建文件夹</div>
          <div>所属上级文件夹 全部图片 <input id="parent-input"{parent_role} value=""></div>
          <div>新文件夹名称0/20 <input id="name-input" value=""></div>
          <button id="confirm-create" type="button">确定</button>
          <button id="cancel-create" type="button">取消</button>
        `;
        modal.querySelector('#parent-input').addEventListener('input', e => window.__log.parentValues.push(e.target.value));
        modal.querySelector('#confirm-create').addEventListener('click', () => {{
          const val = modal.querySelector('#name-input').value.trim();
          if (val === '{FOLDER_NAME}') state.hasFolder = true;
          modal.remove();
        }});
        document.body.appendChild(modal);
      }}
      document.querySelector('#open-upload').addEventListener('click', () => {{
        const tip = document.createElement('div');
        tip.className = 'next-overlay-wrapper v2 opened';
        tip.textContent = '这里可以新建文件夹';
        tip.addEventListener('click', () => {{ window.__log.tooltipClicks += 1; }});
        document.body.appendChild(tip);

        const dlg = document.createElement('div');
        dlg.className = 'next-dialog';
        dlg.style.cssText = 'position:fixed;left:180px;top:80px;width:480px;padding:16px;background:#fff;border:1px solid #666;z-index:10;';
        dlg.innerHTML = `
          <div>上传素材\\n上传至\\n<span class="next-select"><em id="selected-folder-em">全部图片</em><input role="combobox" value=""></span>\\n<button id="new-folder-btn" type="button">新建文件夹</button></div>
          <input type="file">
        `;
        dlg.querySelector('.next-select').addEventListener('click', renderSelectMenu);
        dlg.querySelector('#new-folder-btn').addEventListener('click', () => {{
          window.__log.newBtnClicks += 1;
          openCreateModal();
        }});
        document.body.appendChild(dlg);
      }});
      document.addEventListener('keydown', e => {{
        if (e.key === 'Escape') document.querySelectorAll('.folder-select-menu').forEach(el => el.remove());
      }});
    }})();</script>
    """


async def check_auto_create_folder_dom(page) -> None:
    async def fast_sleep(_seconds: float) -> None:
        await asyncio.sleep(0)

    with tempfile.TemporaryDirectory() as tmp:
        for parent_combobox in (False, True):
            await page.set_content(_auto_create_fixture_html(parent_combobox))
            up = _SucaiUploader(page, Path(tmp), lambda _m: None, sleep=fast_sleep)
            try:
                dlg = await up._open_upload_dialog()
                assert await up._ensure_upload_folder(dlg)
                head = await up._dialog_head(dlg)
                assert FOLDER_NAME in head, (parent_combobox, head)
                state = await page.evaluate("() => ({log: window.__log, tipExists: !!document.querySelector('.next-overlay-wrapper.v2.opened')})")
                assert state['log']['tooltipClicks'] == 0, state
                assert state['log']['newBtnClicks'] == 1, state
                assert state['log']['parentValues'] == [], state
            finally:
                up.detach()
            print('PASS auto-create-folder-dom combobox=' + str(parent_combobox))


async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel='msedge' if sys.platform == 'win32' else 'chrome', headless=True)
        context = await browser.new_context()
        await context.route('**/*', lambda route: route.abort())
        page = await context.new_page()
        filename = '123456_abcdef_m34_01.jpg'
        card = '<div>' + filename + '<img style="width:40px;height:40px" src="https://img.alicdn.com/imgextra/i1/O1CN01old_!!123.jpg"></div>'
        scoped_cases = [
            ('empty-with-sidebar-old-key', '<aside>' + card + '</aside>' + HTML),
            ('empty-with-hidden-old-key', HTML.replace('<div class="Empty_empty__', '<div style="display:none">' + card + '</div><div class="Empty_empty__')),
        ]
        for name, markup in scoped_cases:
            await page.set_content(markup)
            rows = await page.evaluate(DUPLICATE_IMAGES_JS, {'prefix': '123456_abcdef_m34_', 'names': [filename], 'searchScoped': True})
            assert rows == [], (name, rows)
            print('PASS', name)
        await page.set_content(
            '<div id="sell-field-descRepublicOfSell"><p>填写错误包退</p><input value="必填项未填"></div>'
            '<div class="sell-component-info-wrapper-wrap"><div class="sell-component-info-wrapper-label">*3:4主图</div><div>必填项未填</div></div>'
            '<div><div>品牌</div><div>必填项未填</div></div>'
            '<div style="display:none">隐藏：必填项未填</div>'
        )
        text = await page.evaluate(
            VALIDATION_TEXT_JS,
            {'excludeSelectors': ['#sell-field-descRepublicOfSell'], 'excludeCardLabels': ['3:4主图']},
        )
        assert '填写错误包退' not in text
        assert '3:4主图' not in text
        assert '隐藏' not in text
        assert '品牌' in text and '必填项未填' in text
        print('PASS validation-text-js')
        await check_auto_create_folder_dom(page)
        await browser.close()
    print(str(len(scoped_cases) + 3) + ' offline DOM cases passed')


if __name__ == '__main__':
    asyncio.run(main())
