"""所有任务入口共用的宝贝 ID 规则。"""
import re


DEFAULT_MIN_ITEM_ID_DIGITS = 9


def validate_min_item_id_digits(value):
    if type(value) is not int or value < 1:
        raise ValueError("宝贝ID 最少位数必须是正整数")
    return value


def validate_item_id(item_id, min_item_id_digits=DEFAULT_MIN_ITEM_ID_DIGITS):
    """严格接受 ASCII 数字文本；不截取前缀、不去空格、不转换数值。"""
    validate_min_item_id_digits(min_item_id_digits)
    if not isinstance(item_id, str) or not re.fullmatch(r"[0-9]+", item_id):
        raise ValueError("宝贝ID 必须是 ASCII 纯数字文本：{}".format(item_id))
    if len(item_id) < min_item_id_digits:
        raise ValueError("宝贝ID 最少 {} 位，当前 {} 位：{}".format(
            min_item_id_digits, len(item_id), item_id))
    return item_id
