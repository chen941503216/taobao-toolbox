# -*- coding: utf-8 -*-
"""验证：类目模板+自定义追加列（7列）能否被平台受理。"""
import sys, time
from pathlib import Path
TOOL = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOL))
from uploader import browser
from uploader.taobao_flow import _find_product_and_open, _enable_range_mode
from sizechart.parse_chart import Chart

def log(m): print(time.strftime('[%H:%M:%S]') + ' ' + m, flush=True)

def main():
    page = browser.ensure_session(log)
    browser.close_stray_tabs()
    edit = _find_product_and_open(page, 'HERLAND崔婶儿【屏风】复古优雅头层真皮半裙女秋季高腰气质A字裙', log)
    edit.locator('button.upload-button').wait_for(state='visible', timeout=60000)
    chart = Chart(headers=['尺寸','身高','体重','腰围','臀围','摆围','裙长'],
                  rows=[['XS','150-155','40-45','64','100','111','89'],
                        ['S','155-160','45-50','66','102','113','89.5']])
    _enable_range_mode(edit, chart)
    edit.locator('button.upload-button').scroll_into_view_if_needed()
    edit.locator('button.upload-button').click(force=True)
    dlg = edit.locator('.next-dialog')
    dlg.wait_for(state='visible', timeout=15000)
    fi = dlg.locator('input[type=file][accept=".xls,.xlsx"]')
    fi.set_input_files(str(TOOL / 'tests' / 'out' / '加列测试.xls'))
    log('7列文件已提交，等待平台反应…')
    deadline = time.time() + 60
    verdict = None
    while time.time() < deadline:
        if edit.get_by_text('上传文件不符合模板').count() > 0:
            verdict = 'REJECTED'; break
        if edit.get_by_text('快马加鞭').count() > 0 or edit.get_by_text('上传成功').count() > 0:
            verdict = 'ACCEPTED'; break
        time.sleep(2)
    if verdict == 'ACCEPTED':
        log('平台受理 ✓ —— 模板通用，自定义加列有效')
        ok = dlg.get_by_role('button', name='确定')
        if ok.count() >= 1: ok.first.click(force=True)
        time.sleep(3)
        vals = edit.evaluate('''() => { const btn=document.querySelector('button.upload-button'); let b=btn; for(let i=0;i<8;i++){ if(b.querySelectorAll('input').length>6) break; b=b.parentElement;} return [...b.querySelectorAll('input')].map(i=>i.value).filter(v=>v!==''); }''')
        log('表单值: ' + str(vals))
    elif verdict == 'REJECTED':
        log('拒收 —— 列数受类目限制，保留裁剪逻辑')
    else:
        log('60秒无响应')
    try: edit.close()
    except Exception: pass
    browser.save_state()
    log('完成（未提交，商品无改动）')


if __name__ == "__main__":
    main()
