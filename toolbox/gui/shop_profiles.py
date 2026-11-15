"""真实店铺注册表。所有读改写由持有机器锁的服务线程串行调用。"""
import copy
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from toolbox.gui.data_layout import atomic_json, checked_path


def checked_shop_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", value):
        raise ValueError("店铺 ID 仅允许安全小写字母、数字、连字符或下划线")
    if value.split(".")[0].upper() in {"CON", "PRN", "AUX", "NUL"}.union(
            {"COM" + str(i) for i in range(1, 10)}, {"LPT" + str(i) for i in range(1, 10)}):
        raise ValueError("店铺 ID 不能为 Windows 保留文件名")
    return value


def _name(value):
    if not isinstance(value, str) or not value.strip() or any(ord(c) < 32 for c in value):
        raise ValueError("店铺显示名不能为空或包含控制字符")
    return value.strip()


class ShopProfiles:
    def __init__(self, root):
        self.root = Path(root)
        self.path = self.root / "real" / "shops.json"

    def directory(self, shop_id):
        path = self.root / "real" / "shops" / checked_shop_id(shop_id)
        return checked_path(self.root, path, directory=True)

    def list(self):
        checked_path(self.root, self.path)
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            raise ValueError("店铺注册表无法读取，请人工核查") from None
        if (not isinstance(data, dict) or type(data.get("schema_version")) is not int
                or data.get("schema_version") != 1 or not isinstance(data.get("shops"), list)):
            raise ValueError("店铺注册表格式不合格")
        ids, names, bound = set(), set(), set()
        for row in data["shops"]:
            if not isinstance(row, dict) or set(row) != {"shop_id", "display_name", "bound_shop_name", "created_at", "updated_at"}:
                raise ValueError("店铺注册表字段不合格")
            key, name, binding = checked_shop_id(row["shop_id"]), _name(row["display_name"]), row["bound_shop_name"]
            if name != row["display_name"]:
                raise ValueError("店铺显示名不能包含首尾空白")
            if not isinstance(binding, str) or binding != binding.strip() or any(ord(c) < 32 for c in binding):
                raise ValueError("绑定店铺名必须为精确非控制字符文字")
            if key in ids or name in names or (binding and binding in bound):
                raise ValueError("店铺 ID、显示名或绑定店铺重复")
            for field in ("created_at", "updated_at"):
                try:
                    datetime.fromisoformat(row[field])
                except (ValueError, TypeError):
                    raise ValueError("店铺时间字段不合格") from None
            self.directory(key)
            ids.add(key)
            names.add(name)
            if binding:
                bound.add(binding)
        return copy.deepcopy(data["shops"])

    def get(self, shop_id):
        checked_shop_id(shop_id)
        for row in self.list():
            if row["shop_id"] == shop_id:
                return row
        raise ValueError("店铺空间不存在")

    def _write(self, rows):
        atomic_json(self.path, {"schema_version": 1, "shops": rows})

    def ensure_default(self):
        if not any(row["shop_id"] == "default" for row in self.list()):
            self.create("默认店铺", "default")

    def create(self, display_name, shop_id=None):
        rows = self.list()
        name, key = _name(display_name), checked_shop_id(shop_id if shop_id is not None else "shop_" + uuid.uuid4().hex[:12])
        if any(row["display_name"] == name or row["shop_id"] == key for row in rows):
            raise ValueError("店铺 ID 或显示名重复")
        target = self.directory(key)
        # 默认目录可以由迁移先创建；其他已有未知目录不自动接管。
        if key != "default" and target.exists():
            raise ValueError("店铺目录已存在，不能自动接管")
        now = datetime.now(timezone.utc).isoformat()
        row = {"shop_id": key, "display_name": name, "bound_shop_name": "", "created_at": now, "updated_at": now}
        created = not target.exists()
        target.mkdir(parents=True, exist_ok=True)
        try:
            self._write(rows + [row])
        except BaseException:
            if created:
                try:
                    target.rmdir()
                except OSError:
                    pass
            raise
        return copy.deepcopy(row)

    def rename(self, shop_id, display_name):
        name = _name(display_name)
        rows = self.list()
        self.get(shop_id)
        if any(row["shop_id"] != shop_id and row["display_name"] == name for row in rows):
            raise ValueError("店铺显示名重复")
        for row in rows:
            if row["shop_id"] == shop_id:
                row.update(display_name=name, updated_at=datetime.now(timezone.utc).isoformat())
        self._write(rows)
        return self.get(shop_id)

    def check_binding(self, shop_id, shop_name):
        if (not isinstance(shop_name, str) or not shop_name.strip() or shop_name != shop_name.strip()
                or any(ord(c) < 32 for c in shop_name)):
            raise ValueError("没有精确淘宝店铺名，不能绑定")
        current = self.get(shop_id)
        if current["bound_shop_name"] and current["bound_shop_name"] != shop_name:
            raise ValueError("空间绑定店铺与实际登录店铺不一致")
        if any(row["shop_id"] != shop_id and row["bound_shop_name"] == shop_name for row in self.list()):
            raise ValueError("淘宝店铺已绑定其他空间，不能重复绑定")
        return current

    def bind(self, shop_id, shop_name):
        self.check_binding(shop_id, shop_name)
        rows = self.list()
        for row in rows:
            if row["shop_id"] == shop_id:
                row.update(bound_shop_name=shop_name, updated_at=datetime.now(timezone.utc).isoformat())
        self._write(rows)
        return self.get(shop_id)
