"""模板配置和分发目录定位的离线检查，不创建页面。"""
import asyncio
from pathlib import Path

import pytest

from toolbox.core import paths
from toolbox.drivers.real import RealDriver
from toolbox.engine.driver import DriverError


class NoPageSession:
    async def new_page(self):
        raise AssertionError('模板缺失时禁止打开页面')


def test_default_template_path_does_not_depend_on_working_directory(tmp_path, monkeypatch):
    expected = Path(__file__).resolve().parents[2] / 'toolbox/assets/尺码模板.xls'
    monkeypatch.chdir(tmp_path)
    assert paths.size_chart_template_path() == expected
    assert RealDriver(NoPageSession()).template_path == expected


def test_template_is_found_in_relocated_distribution(tmp_path, monkeypatch):
    content = paths.size_chart_template_path().read_bytes()
    package = tmp_path / 'distribution/toolbox'
    module = package / 'core/paths.py'
    module.parent.mkdir(parents=True)
    module.write_text('', encoding='utf-8')
    template = package / 'assets/尺码模板.xls'
    template.parent.mkdir()
    template.write_bytes(content)
    monkeypatch.setattr(paths, '__file__', str(module))
    monkeypatch.chdir(tmp_path)
    assert paths.size_chart_template_path() == template
    assert paths.size_chart_template_path().read_bytes() == content


def test_configured_relative_template_is_resolved_once(tmp_path, monkeypatch):
    template = tmp_path / 'custom.xls'
    template.write_bytes(paths.size_chart_template_path().read_bytes())
    monkeypatch.chdir(tmp_path)
    driver = RealDriver(NoPageSession(), template_path='custom.xls')
    monkeypatch.chdir(tmp_path.parent)
    assert driver.template_path == template
    assert paths.size_chart_template_path(driver.template_path) == template


@pytest.mark.parametrize('is_directory', [False, True])
def test_missing_or_directory_template_is_rejected_before_page(tmp_path, is_directory):
    template = tmp_path / 'missing.xls'
    if is_directory:
        template.mkdir()
    with pytest.raises(ValueError, match='尺寸表模板文件不存在或不是文件'):
        RealDriver(NoPageSession(), template_path=template)


def test_missing_default_distribution_resource_is_rejected_before_page(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, '__file__', str(tmp_path / 'toolbox/core/paths.py'))
    with pytest.raises(ValueError, match='尺寸表模板文件不存在或不是文件'):
        RealDriver(NoPageSession())


def test_template_removed_after_construction_is_rejected_before_page(tmp_path):
    template = tmp_path / 'custom.xls'
    template.write_bytes(paths.size_chart_template_path().read_bytes())
    driver = RealDriver(NoPageSession(), template_path=template)
    template.unlink()
    with pytest.raises(DriverError, match='尺寸表模板文件不存在或不是文件'):
        asyncio.run(driver.open('1234567890123'))
    assert driver.page is None
