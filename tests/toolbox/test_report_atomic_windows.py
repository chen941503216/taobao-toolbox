"""原生文件同步与原子替换；在 Windows 实际执行 fsync，不用替身。"""
from toolbox.report.artifacts import atomic_target


def test_completed_report_replaces_previous_file_after_native_sync(tmp_path):
    target = tmp_path / 'report.xlsx'
    target.write_bytes(b'previous report')
    with atomic_target(target) as temporary:
        temporary.write_bytes(b'completed report')
        assert target.read_bytes() == b'previous report'
    assert target.read_bytes() == b'completed report'
    assert list(tmp_path.iterdir()) == [target]
