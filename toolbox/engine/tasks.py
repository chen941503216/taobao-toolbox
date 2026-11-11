"""任务写入入口；阶段 3 应在常驻引擎线程调用。"""
from toolbox.core.validation import validate_item_id


def register_tasks(store, tasks):
    """只登记合法任务；所有任务验证通过后才开始写入。"""
    tasks = list(tasks)
    seen = set()
    for task in tasks:
        validate_item_id(task.item_id, store.min_item_id_digits)
        if task.item_id in seen:
            raise ValueError("同一次导入出现重复宝贝ID：{}".format(task.item_id))
        seen.add(task.item_id)
        if not task.material_dir.is_dir():
            raise ValueError("素材目录不存在：{}".format(task.material_dir))
    for task in tasks:
        store.upsert_task(task)
    return len(tasks)
