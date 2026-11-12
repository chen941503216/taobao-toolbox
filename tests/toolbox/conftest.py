"""仅为需要真实符号链接的测试检查本机能力。"""
import pytest


@pytest.fixture
def make_symlink():
    def create(link, target, *, target_is_directory=False):
        try:
            link.symlink_to(target, target_is_directory=target_is_directory)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                pytest.skip("本机没有创建 Windows 符号链接的权限；需在具备权限的环境验证")
            raise
    return create
