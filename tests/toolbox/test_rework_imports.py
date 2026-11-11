"""审核 4、7：所有任务入口拒绝模糊 ID，兼容 Windows Excel 导出。"""
import csv
import io

import pytest
from openpyxl import Workbook

from toolbox.engine.tasks import register_tasks
from toolbox.materials.scan import import_tasks, scan_root
from toolbox.models import Task
from toolbox.state import StateStore


def test_rework4_scan_requires_id_boundary_and_minimum_digits(tmp_path):
    rejected = ["2024新款连衣裙", "12", "1095390295310春款", "１２３４５６７８９"]
    accepted = ["1095390295310", "1095390295311_春款"]
    for name in rejected + accepted:
        (tmp_path / name).mkdir()
    result = scan_root(tmp_path)
    assert [task.item_id for task in result.tasks] == ["1095390295310", "1095390295311"]
    assert {str(tmp_path / name) for name in rejected} == set(result.unrecognized)
    assert any("最少 9 位" in error and "12" in error for error in result.errors)
    assert any("下划线" in error and "1095390295310春款" in error for error in result.errors)
    assert result.tasks[1].note == "春款"


def test_rework4_import_rejects_short_non_ascii_or_decorated_ids(tmp_path):
    path = tmp_path / "tasks.csv"
    path.write_text("宝贝ID,素材目录\n12,.\n１２３４５６７８９,.\n1095390295310春款,.\n1095390295310,.\n", encoding="utf-8")
    result = import_tasks(path)
    assert [task.item_id for task in result.tasks] == ["1095390295310"]
    assert len(result.errors) == 3
    assert "最少 9 位" in result.errors[0]


def test_rework4_register_validates_all_tasks_before_any_write(tmp_path):
    with StateStore(tmp_path / "state.sqlite3") as store:
        with pytest.raises(ValueError, match="最少 9 位"):
            register_tasks(store, [Task("1095390295310", tmp_path), Task("12", tmp_path)])
        assert store.list_tasks() == []


@pytest.mark.parametrize("item_id", ["12345678", "１２３４５６７８９", "123456789_备注", " 123456789", 123456789, True])
def test_rework4_direct_state_write_uses_the_same_strict_id_rule(tmp_path, item_id):
    with StateStore(tmp_path / "state.sqlite3") as store:
        with pytest.raises(ValueError, match="宝贝ID"):
            store.upsert_task(Task(item_id, tmp_path))
        assert store.list_tasks() == []
        store.upsert_task(Task("123456789", tmp_path))
        assert store.list_tasks()[0].item_id == "123456789"


def test_rework4_minimum_digits_setting_is_shared_by_scan_import_register_and_store(tmp_path):
    folder = tmp_path / "12345_备注"
    folder.mkdir()
    table = tmp_path / "tasks.csv"
    table.write_text("宝贝ID,素材目录\n12345,12345_备注\n", encoding="utf-8")
    scanned = scan_root(tmp_path, min_item_id_digits=5)
    imported = import_tasks(table, min_item_id_digits=5)
    assert scanned.tasks[0].item_id == imported.tasks[0].item_id == "12345"
    with StateStore(tmp_path / "custom.sqlite3", min_item_id_digits=5) as store:
        assert register_tasks(store, imported.tasks) == 1
        store.upsert_task(Task("12346", folder))
        with pytest.raises(ValueError, match="最少 5 位"):
            store.upsert_task(Task("1234", folder))
        assert [task.item_id for task in store.list_tasks()] == ["12345", "12346"]


@pytest.mark.parametrize("encoding", ["utf-8-sig", "gb18030"])
def test_rework7_csv_encodings_and_blank_trailing_cells(tmp_path, encoding):
    folder = tmp_path / "中文素材"
    folder.mkdir()
    table = tmp_path / "tasks.csv"
    source = io.StringIO(newline="")
    csv.writer(source).writerows([
        ["宝贝ID", "素材目录", " ", ""],
        ["1095390295310", "中文素材", "\t", ""],
        [" ", "", "  "],
    ])
    table.write_bytes(source.getvalue().encode(encoding))
    result = import_tasks(table)
    assert result.errors == []
    assert result.tasks == [Task("1095390295310", folder)]


def test_rework7_xlsx_ignores_blank_tail_but_rejects_extra_content(tmp_path):
    table = tmp_path / "tasks.xlsx"
    book = Workbook()
    book.active.append(["宝贝ID", "素材目录", " ", None])
    book.active.append(["1095390295310", ".", None, "\t"])
    book.active.append(["1095390295311", ".", "不能忽略"])
    book.save(table)
    result = import_tasks(table)
    assert result.tasks == [Task("1095390295310", tmp_path)]
    assert len(result.errors) == 1 and "第 3 行" in result.errors[0]
    book.active.cell(1, 3).value = "额外表头"
    book.save(table)
    result = import_tasks(table)
    assert result.tasks == [] and "表头" in result.errors[0]


def test_rework7_missing_directory_does_not_disappear_when_trimming_tail(tmp_path):
    table = tmp_path / "tasks.csv"
    table.write_text("宝贝ID,素材目录,,\n1095390295310, , ,\n", encoding="utf-8")
    result = import_tasks(table)
    assert result.tasks == []
    assert result.errors == ["第 2 行素材目录不能为空"]
