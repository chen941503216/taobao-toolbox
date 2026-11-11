# -*- coding: utf-8 -*-
"""上传模块对外接口。

uploader_ready(): 千牛流程是否已固化
upload(product, xls_path=None, chart=None, out_dir=None, dry_run=False,
       submit=False, status_cb=None)

推荐传 chart（识别结果）：上传前自动下载该商品类目的官方模板，
按类目允许的列重新生成文件（每类目列不同，多列会被平台拒收）。
"""
from pathlib import Path
from typing import Callable, Optional
from .states import UploadError, UploadResult


def uploader_ready() -> bool:
    from .taobao_flow import LIST_URL  # noqa: F401 — 能导入即已固化
    return True


def upload(product: str, xls_path: Path = None, chart=None, out_dir: Path = None,
           dry_run: bool = False, submit: bool = False,
           status_cb: Optional[Callable[[str], None]] = None) -> UploadResult:
    from .taobao_flow import upload as _upload
    return _upload(product, xls_path=xls_path, chart=chart, out_dir=out_dir,
                   dry_run=dry_run, submit=submit, status_cb=status_cb)


def confirm_saved(result: UploadResult) -> UploadResult:
    """检查本次人工提交的保存证据，不点击提交按钮。"""
    from .verification import confirm_saved as _confirm_saved
    return _confirm_saved(result)
