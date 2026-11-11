"""阶段 3 返工：日志和批次结论的纯展示回归，不创建 Tk 或访问店铺。"""
from datetime import datetime

import pytest

from toolbox.gui.presentation import (
    ACTION_LABELS, EVENT_LABELS, EventLogFormatter, batch_result_text, event_text,
    format_time, recent_event_lines, run_status_text, status_text,
)
from toolbox.models import MODULE_LABELS, MODULE_ORDER


def event(kind="module_result", **fields):
    return dict(type=kind, time="2026-11-12T00:09:41.832448", run_id="run1",
                item_id="1095390295310", **fields)


@pytest.mark.parametrize("value,expected", [
    ("2026-11-12T00:09:41.832448", "00:09:41"),
    ("2026-11-12T09:09:41+08:00", "09:09:41"),
    ("2026-11-12T00:09:41Z", "00:09:41"),
    (datetime(2026, 11, 12, 9, 2, 3, 999), "09:02:03"),
    ("09:02:03.000", "09:02:03"), ("25:00:00", ""),
    ("raw_invalid_time", ""), (None, ""),
])
def test_log_time_is_only_valid_hours_minutes_seconds(value, expected):
    assert format_time(value) == expected


@pytest.mark.parametrize("kind", list(EVENT_LABELS))
def test_every_known_event_name_is_translated(kind):
    text = event_text(event(kind, result="running"))
    assert kind not in text
    assert "running" not in text
    assert text.startswith("00:09:41  1095390295310")
    assert "2026-11-12" not in text
    assert ".832448" not in text


@pytest.mark.parametrize("action,label", list(ACTION_LABELS.items()))
def test_recent_event_action_labels(action, label):
    text = event_text(event(action=action, result="pending", module="images_11"))
    assert label in text
    assert "待办" in text
    assert action not in text
    assert "pending" not in text


def test_unknown_event_action_module_status_do_not_leak_internal_identifiers():
    text = event_text(event("future_event", action="future_action", module="future_module", result="future_status"))
    assert "future" not in text
    assert "其他运行记录" in text
    assert "其他操作" in text
    assert "相关模块" in text
    assert "状态待确认" in text
    assert status_text({"status": "running"}) == "状态待确认"


def test_historical_action_without_type_still_uses_readable_action():
    text = event_text({"time": "2026-11-12T00:09:41.832448", "action": "read_current", "result": "pending"})
    assert text == "00:09:41  其他运行记录  读取现有内容；待办"


def test_wait_boundaries_translate_reason_without_repeating_it():
    text = event_text(event("wait_start", action="item_gap", reason="item_gap", result="waiting", total_seconds=90.0))
    assert "开始等待" in text
    assert text.count("链接间隔") == 1
    assert "90 秒" in text
    assert "item_gap" not in text and "waiting" not in text


def test_completed_wait_does_not_claim_the_batch_is_finished():
    text = event_text(event("wait_end", action="batch_gap", reason="batch_gap", result="completed"))
    assert "等待结束" in text and "批次间隔" in text
    assert "批次结束" not in text and "本批结束" not in text


def test_module_start_and_result_name_the_module_and_preserve_reason():
    started = event_text(event("module_start", action="read_current", module="images_11"))
    result = event_text(event(module="images_11", action="verify", result="pending", message="提交前核对通过，等待统一提交"))
    assert "开始处理1:1 主图" in started
    assert "1:1 主图的结果" in result
    assert "提交前核对通过，等待统一提交" in result


def test_missing_material_is_one_line_per_link_even_when_invalid_is_interleaved():
    formatter = EventLogFormatter()
    lines = formatter.feed(event("item_start", result="running"))
    for index, module in enumerate(MODULE_ORDER):
        if index == 3:
            lines += formatter.feed(event(module="long_image", action="precheck", result="invalid", reason="长图比例不合格"))
        lines += formatter.feed(event(module=module, action="precheck", result="no_material", reason="无素材，跳过"))
    lines += formatter.feed(event("module_start", module="images_11", action="read_current"))
    groups = [line for line in lines if "无素材跳过" in line]
    assert len(groups) == 1
    assert all(label in groups[0] for label in MODULE_LABELS.values())
    assert sum("长图比例不合格" in line for line in lines) == 1
    assert not formatter.flush()


def test_missing_material_buffers_flush_at_link_and_run_boundaries_and_end():
    formatter = EventLogFormatter()
    empty = event(module="video", result="no_material")
    assert formatter.feed(empty) == []
    assert formatter.feed(empty) == []  # 重复通知不刷第二遍模块名。
    following = dict(empty, item_id="1096941974745")
    lines = formatter.feed(following)
    assert len(lines) == 1 and "1095390295310" in lines[0]
    assert lines[0].count("主图视频") == 1
    lines = formatter.feed(dict(following, run_id="run2"))
    assert len(lines) == 1 and "1096941974745" in lines[0]
    ending = formatter.feed(event("batch_end", result="completed"))
    assert len(ending) == 2 and "无素材跳过" in ending[0] and "本批结束" in ending[1]
    assert formatter.flush() == []


def test_recent_events_are_aggregated_and_still_show_latest_event_first():
    chronological = [event("item_start", result="running"),
                     event(module="video", action="precheck", result="no_material"),
                     event(module="sku_images", action="precheck", result="no_material"),
                     event("module_start", module="images_11", action="read_current")]
    lines = recent_event_lines(list(reversed(chronological)))
    assert len(lines) == 3
    assert "开始处理1:1 主图" in lines[0]
    assert "无素材跳过：主图视频、SKU 图片" in lines[1]
    assert "开始处理链接" in lines[2]


def test_waiting_ticks_are_not_logged_and_no_raw_result_structure_is_rendered():
    formatter = EventLogFormatter()
    assert formatter.feed(event("waiting", action="item_gap", remaining_seconds=12)) == []
    text = event_text(event("run_finished", result={"status": "completed", "items": [{"status": "done"}],
                                                   "secret": "must_not_show"}))
    assert "完成 1 个" in text
    assert "must_not_show" not in text and "{'" not in text


@pytest.mark.parametrize("status,item_status,expected", [
    ("completed", "done", "本批结束：完成 2 个。"),
    ("completed", "dry", "本批结束：演练通过（未提交） 2 个。"),
    ("completed", "skipped", "本批结束：已跳过 2 个。"),
    ("failed", "invalid", "本批结束：素材不合格未处理 2 个。"),
    ("failed", "failed", "本批结束：处理失败 2 个。"),
    ("failed", "attention", "本批结束：需要人工核查 2 个。"),
])
def test_uninterrupted_endings_are_counted_without_calling_whole_batch_failed(status, item_status, expected):
    assert batch_result_text({"status": status, "items": [{"status": item_status}] * 2}) == expected


def test_mixed_done_and_invalid_matches_review_example():
    result = {"status": "failed", "items": [{"status": "invalid"}] * 2 + [{"status": "done"}] * 2}
    assert batch_result_text(result) == "本批结束：完成 2 个；素材不合格未处理 2 个。"
    assert "失败" not in event_text(event("batch_end", result="failed"))
    assert "0" not in event_text({"type": "batch_end", "result": "failed"})


@pytest.mark.parametrize("status,reason", [
    ("attention", "请先完成验证码"),
    ("attention", "部分模块回读未通过"),
    ("stopped", "连续失败达到上限，已停止整批"),
    ("stopped", "已达到每日链接上限"),
    ("stopped", "用户停止"),
    ("stopped", "用户停止或页面关闭异常"),
])
def test_interrupted_batches_explain_actual_reason_first(status, reason):
    text = batch_result_text({"status": status, "reason": reason, "items": [{"status": "done"}, {"status": "pending"}]})
    assert text == "本批中途停止（{}）：完成 1 个；待办未完成 1 个。".format(reason)
    assert "本批中途停止" in event_text(event("batch_end", result=status, message=reason))


def test_held_links_are_not_misrepresented_as_new_interruption():
    result = {"status": "failed", "items": [{"status": "attention", "unprocessed": True}, {"status": "done"}]}
    assert batch_result_text(result) == "本批结束：完成 1 个；待人工未处理 1 个。"


def test_empty_unknown_and_historical_results_have_safe_labels():
    assert batch_result_text({"status": "completed", "items": []}) == "本批结束：没有处理链接。"
    assert batch_result_text({"status": "future_status", "items": [{"status": "future_item"}]}) == "本批结束：结果待确认 1 个。"
    assert batch_result_text({"status": "stopped", "stopped_reason": "用户停止", "items": []}).startswith("本批中途停止（用户停止）")
    text = batch_result_text({"status": "failed", "reason": "报告整理异常", "items": [{"status": "done"}]})
    assert text == "本批结束：完成 1 个；说明：报告整理异常。"


def test_unfinished_historical_run_is_not_reported_as_finished():
    text = batch_result_text({"status": "running", "items": [{"status": "done"}]})
    assert text == "本批尚无结束记录：完成 1 个。"


@pytest.mark.parametrize("kind,expected", [
    ("run_started", "本批模拟运行已开始。"), ("paused", "已暂停，等待继续。"),
    ("resumed", "已继续模拟运行。"), ("confirmation", "等待逐品确认，请核对后提交或跳过。"),
    ("wait_start", "正在等待链接间隔。"), ("wait_end", "等待结束，准备继续处理。"),
    ("batch_end", "本批处理已结束，正在整理报告。"),
])
def test_status_bar_tracks_runtime_states(kind, expected):
    assert run_status_text(event(kind, action="item_gap")) == expected


@pytest.mark.parametrize("kind,label", [("attention", "需要人工处理"), ("save_unknown", "保存结果待核查"), ("close_failed", "关闭编辑页失败")])
def test_status_bar_keeps_actionable_alert_reason(kind, label):
    assert run_status_text(event(kind, message="请核查保存结果")) == label + "：请核查保存结果"


def test_status_bar_finished_uses_same_summary_and_module_events_do_not_clear_it():
    result = {"status": "completed", "items": [{"status": "done"}]}
    assert run_status_text(event("run_finished", result=result)) == batch_result_text(result)
    assert run_status_text(event(result="pending")) is None
