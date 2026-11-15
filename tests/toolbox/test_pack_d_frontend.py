"""无浏览器的真实前端脚本事件测试；Node 无第三方依赖。"""
import shutil
import subprocess
from pathlib import Path

import pytest


def test_native_js_drag_multiselect_preview_xss_and_save_contract():
    node=shutil.which('node')
    if not node:
        pytest.skip('Node 未安装，前端脚本离线交互测试需要 Node')
    root=Path(__file__).resolve().parents[2]
    script=Path(__file__).with_name('organizer_dom.cjs')
    assets=root/'toolbox/organizer/static'
    result=subprocess.run([node,str(script),str(assets/'app.js'),str(assets/'app.css')],capture_output=True,text=True,timeout=20)
    assert result.returncode==0,result.stdout+result.stderr
    assert 'DOM contract passed' in result.stdout
