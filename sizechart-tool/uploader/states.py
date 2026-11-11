# -*- coding: utf-8 -*-
"""上传状态与异常分类。"""
from dataclasses import dataclass, field


@dataclass
class UploadResult:
    message: str
    saved: bool = False
    page: object = field(default=None, repr=False)
    path: str = ''
    expected_chart: object = field(default=None, repr=False)
    edit_url: str = ''
    product_id: str = ''
    verification_token: str = field(default='', repr=False)
    owner_thread: int = field(default=0, repr=False)


class UploadError(Exception):
    """上传失败基类。"""


class LoginExpiredError(UploadError):
    """登录态失效 — 需人工扫码重新登录。"""


class CaptchaBlockedError(UploadError):
    """被滑块/验证码拦截 — 需人工介入。"""


class ProductNotFoundError(UploadError):
    """后台按商品名搜索无结果。"""


class TemplateRejectedError(UploadError):
    """平台报「不符合模板」— 文件内容/格式被拒。"""
