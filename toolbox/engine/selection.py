"""预检与引擎共用的只读目标筛选；不改状态、不访问页面。"""
from dataclasses import dataclass

from toolbox.models import MODULE_ORDER


SCOPES = ("all", "selected", "failed", "unfinished")
FAILED_STATUSES = frozenset(("failed", "invalid", "attention"))


def fake_run_ids(store):
    conn = getattr(store, "connection", None) if store is not None else None
    if conn is None:
        return frozenset()
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runs'").fetchone() is None:
        return frozenset()
    return frozenset(
        row[0] for row in conn.execute(
            "SELECT run_id FROM runs WHERE json_extract(fields, '$.driver') = 'fake'"
        )
    )


def module_done(state, check, *, ignored_run_ids=()):
    """素材须仍合格且指纹一致，旧 done 不能掩盖策略变化后的不合格；真实驱动不继承假驱动 done。"""
    if ignored_run_ids and state.get("source_run_id") in ignored_run_ids:
        return False
    return (state["status"] == "done" and check.status == "ready"
            and state["fingerprint"] == check.fingerprint)


def project_modules_for_mode(modules, *, ignored_run_ids=()):
    """真实模式下将历史假驱动留下的 done 状态投影为待办 pending，不回写数据库。"""
    if not ignored_run_ids:
        return list(modules)
    projected = []
    for row in modules:
        if row.get("status") == "done" and row.get("source_run_id") in ignored_run_ids:
            projected.append(dict(row, status="pending", reason="历史模拟运行结果在真实模式下视为待办"))
        else:
            projected.append(row)
    return projected


@dataclass
class Selection:
    task: object
    checks: dict
    held: bool
    status: str
    reason: str


def select_tasks(store, tasks, plan, prechecker, scope="all", selected_ids=None, *, require_real=False):
    """返回本次报告/执行目标，包括待人工与无素材的跳过项。

    failed 使用同步指纹前的模块状态及最近运行项；attention 和未解决提交
    始终挂起。unfinished 将无素材模块视为无需执行，但不掩盖不合格素材。
    """
    if scope not in SCOPES:
        raise ValueError("范围必须是 all、selected、failed 或 unfinished")
    tasks = list(tasks)
    ids = {task.item_id for task in tasks}
    if len(ids) != len(tasks):
        raise ValueError("同一次运行不能包含重复宝贝ID")
    selected = set(selected_ids or [])
    if scope == "selected" and (not selected or selected - ids):
        raise ValueError("请先选择任务列表中的链接；指定的宝贝ID不在任务列表或选择为空")
    latest = store.latest_run_items()
    unresolved = store.unresolved_submissions()
    unknown_stage = store.unknown_stage_attentions()
    ignored_runs = fake_run_ids(store) if require_real else frozenset()
    active = [m for m in MODULE_ORDER if plan["modules"][m]["enabled"]]
    result = []
    for task in tasks:
        if scope == "selected" and task.item_id not in selected:
            continue
        states = {m: store.get_module(task.item_id, m) for m in active}
        held = (task.item_id in unresolved or task.item_id in unknown_stage
                or any(s["status"] == "attention" for s in states.values()))
        failed = (any(s["status"] in FAILED_STATUSES for s in states.values())
                  or latest.get(task.item_id, {}).get("status") in FAILED_STATUSES)
        if scope == "failed" and task.item_id not in unresolved and task.item_id not in unknown_stage and not failed:
            continue
        checks = prechecker(task)
        done = {m for m in active if module_done(states[m], checks[m], ignored_run_ids=ignored_runs)}
        complete = bool(active) and all(m in done or checks[m].status == "no_material" for m in active)
        if scope == "unfinished" and not held and complete:
            continue
        if held:
            if task.item_id in unresolved:
                status, reason = "skipped", "待人工，上次提交结果未确认；须先核对千牛并登记核查结论，不能直接重置，本次跳过"
            elif task.item_id in unknown_stage:
                status, reason = "skipped", "待人工，历史告警提交阶段未明；须先核对千牛并登记核查结论，不能直接重置，本次跳过"
            else:
                status, reason = "skipped", "待人工，须先登记核查结论或重置；本次跳过"
        elif any(checks[m].status == "invalid" for m in active):
            status, reason = "invalid", "启用模块素材不合格，不会打开编辑页"
        elif any(checks[m].status == "ready" and m not in done for m in active):
            status, reason = "runnable", "可以运行"
        else:
            status = "skipped"
            reason = "有素材的启用模块已完成，其余无素材" if done else "没有可更换的素材或未启用模块"
        result.append(Selection(task, checks, held, status, reason))
    return result
