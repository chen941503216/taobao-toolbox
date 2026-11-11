# -*- coding: utf-8 -*-
"""上传状态与异常分类。"""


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
