from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal


MAX_DATA_ROWS = 20
MAX_INPUT_LENGTH = 2000


def generate_input_variants(payload: dict) -> list[list[str]]:
    count, fields = _input_samples(payload)
    return [[_variant(value, input_type, row) for row in range(1, count)] for value, input_type in fields]


def _input_samples(payload: dict) -> tuple[int, list[tuple[str, str | None]]]:
    count, fields = payload.get("count"), payload.get("fields")
    if type(count) is not int or not 2 <= count <= MAX_DATA_ROWS:
        raise ValueError(f"测试数据总行数须为 2–{MAX_DATA_ROWS}。")
    if not isinstance(fields, list) or not 1 <= len(fields) <= 50:
        raise ValueError("请选择要生成测试数据的输入步骤。")
    samples = []
    for field in fields:
        if not isinstance(field, dict):
            raise ValueError("输入字段格式无效。")
        value = field.get("value")
        if (not isinstance(value, str) or not value.strip() or "${" in value
                or len(value) > MAX_INPUT_LENGTH - 8 or field.get("input_type") == "password"):
            raise ValueError("测试数据需要使用普通输入样例。")
        samples.append((value, field.get("input_type")))
    return count, samples


def generate_input_scenarios(payload: dict) -> dict:
    count, samples = _input_samples(payload)
    strategies = ("normal", "invalid", "boundary", "duplicate")
    requested = payload.get("scenarios")
    if (not isinstance(requested, list) or not requested or any(value not in strategies for value in requested)
            or len(requested) != len(set(requested)) or count <= len(requested)):
        raise ValueError("请至少选择一种场景，并为样例行和每种场景预留一行。")
    steps = [field.get("step") for field in payload["fields"]]
    if any(type(step) is not int or not 1 <= step <= 50 for step in steps):
        raise ValueError("输入步骤编号无效。")
    for value, input_type in samples:
        if input_type in ("number", "date"):
            _variant(value, input_type, 1)
    modes = [mode for mode in strategies if mode in requested]
    values = [[] for _ in samples]
    labels = []
    occurrences = dict.fromkeys(modes, 0)
    for row in range(count - 1):
        mode = modes[row % len(modes)]
        turn = occurrences[mode]
        occurrences[mode] += 1
        target = turn % len(samples)
        sample, input_type = samples[target]
        row_values = [value for value, _ in samples]
        if mode == "normal":
            row_values = [_variant(value, field_type, turn + 1) for value, field_type in samples]
            label = "正常 · 样例同格式"
        elif mode == "duplicate":
            label = "重复 · 重放第 1 行"
        else:
            if mode == "invalid":
                probe, description = ("invalid-email", "邮箱格式错误") if input_type == "email" else ("", "留空")
                label = f"异常 · 第 {steps[target]} 步{description}"
            else:
                probe, description = _boundary(sample, input_type, turn // len(samples))
                label = f"边界 · 第 {steps[target]} 步{description}"
            row_values[target] = probe
        for column, value in zip(values, row_values):
            column.append(value)
        labels.append(label)
    return {"variants": values, "labels": labels}


def _boundary(value: str, input_type: str | None, turn: int) -> tuple[str, str]:
    if input_type == "number":
        return ("-1", "输入负一") if turn % 2 or Decimal(value) == 0 else ("0", "输入零")
    if input_type == "date":
        return ("2024-02-29", "输入闰日") if value != "2024-02-29" else ("2024-02-28", "输入月末前一天")
    if input_type == "email" and re.fullmatch(r"[^@\s]+@[^@\s]+", value):
        user, domain = value.rsplit("@", 1)
        length = 64 if len(domain) <= MAX_INPUT_LENGTH - 65 and (turn % 2 or len(user) == 1) else 1
        return f"{'x' * length}@{domain}", f"输入 {length} 字符邮箱本地部分"
    if input_type == "url":
        return "https://a.test/", "输入短网址"
    if turn % 2 or len(value) == 1:
        return (value * 255)[:255], "输入 255 字符"
    return value[:1], "输入 1 字符"


def _variant(value: str, input_type: str | None, offset: int) -> str:
    if input_type == "date":
        try:
            original = date.fromisoformat(value)
            days = offset if (date.max - original).days >= MAX_DATA_ROWS else -offset
            return (original + timedelta(days=days)).isoformat()
        except ValueError:
            raise ValueError("日期样例须使用 YYYY-MM-DD 格式。") from None
    if input_type == "number":
        if not re.fullmatch(r"[+-]?\d{1,15}(?:\.\d{1,10})?", value):
            raise ValueError("数字样例须为十进制整数或小数。")
        precision = len(value.partition(".")[2])
        return f"{Decimal(value) + offset * Decimal(10) ** -precision:.{precision}f}"
    if input_type == "email" and re.fullmatch(r"[^@\s]+@[^@\s]+", value):
        username, domain = value.rsplit("@", 1)
        return f"{username}+qa{offset}@{domain}"
    suffix = re.search(r"[0-9]{1,15}$", value)
    if suffix:
        number = suffix.group()
        return value[:suffix.start()] + str(int(number) + offset).zfill(len(number))
    return f"{value}-{offset + 1:02d}"
