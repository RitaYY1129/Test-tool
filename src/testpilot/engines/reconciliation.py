from contextlib import closing
from decimal import Decimal, InvalidOperation
from time import monotonic
import sqlite3

from testpilot.common.security import redact
from testpilot.engines.workflow_runner import SqliteTestDatabase


def _read(path, statement, keys):
    if not isinstance(statement, str) or not statement.strip() or len(statement) > 10000 or statement.split()[0].upper() not in ("SELECT", "WITH"):
        raise ValueError("只允许不超过 10000 字的 SELECT/WITH 查询。")
    end = monotonic() + 8
    try:
        with closing(SqliteTestDatabase(path).connect()) as connection:
            connection.execute("PRAGMA query_only=ON")
            connection.execute("PRAGMA trusted_schema=OFF")
            connection.set_progress_handler(lambda: int(monotonic() > end), 1000)
            cursor = connection.execute(statement)
            columns = [item[0] for item in cursor.description or ()]
            rows = cursor.fetchmany(5001)
    except (sqlite3.Error, OSError) as error:
        raise ValueError("对账查询失败，请检查测试库、查询字段及执行耗时。") from error
    if len(rows) > 5000 or len(columns) > 100 or len(set(columns)) != len(columns) or not set(keys) <= set(columns):
        raise ValueError("每侧最多 5000 行和 100 列，列名须唯一并包含全部关联键。")
    indexed = {}
    for row in rows:
        key = tuple(row[name] for name in keys)
        if any(item is None or isinstance(item, bytes) for item in key) or key in indexed:
            raise ValueError("关联键必须非空、唯一且不能为二进制。")
        indexed[key] = dict(row)
    return columns, indexed


def reconcile(left_path, right_path, payload):
    keys = payload.get("keys")
    if (not isinstance(keys, list) or not 1 <= len(keys) <= 10 or not all(isinstance(key, str) and key for key in keys)
            or len(set(keys)) != len(keys)):
        raise ValueError("请输入 1 至 10 个互不重复的关联键。")
    fields = payload.get("amount_fields", [])
    if not isinstance(fields, list) or not all(isinstance(field, str) and field and field not in keys for field in fields):
        raise ValueError("容差字段须为非关联键的列。")
    try:
        tolerance = Decimal(str(payload.get("tolerance", "0")))
        if not tolerance.is_finite() or not 0 <= tolerance <= Decimal("1e12"):
            raise InvalidOperation
    except InvalidOperation:
        raise ValueError("金额容差须为有效的非负数。") from None
    columns, left = _read(left_path, payload.get("left_query"), keys)
    right_columns, right = _read(right_path, payload.get("right_query"), keys)
    if set(columns) != set(right_columns) or not set(fields) <= set(columns):
        raise ValueError("两侧查询须返回相同列名，并包含配置的容差字段。")
    counts = {"left_only": 0, "right_only": 0, "changed": 0, "matched": 0}
    differences = []

    def safe(value):
        if isinstance(value, bytes):
            return value[:64].hex()
        if isinstance(value, str):
            return value[:500]
        if isinstance(value, float) and str(value) in ("inf", "-inf", "nan"):
            return str(value)
        return value

    for key in dict.fromkeys((*left, *right)):
        first, second = left.get(key), right.get(key)
        changes = []
        if first is None:
            status = "right_only"
        elif second is None:
            status = "left_only"
        else:
            for field in columns:
                a, b = first[field], second[field]
                if a == b:
                    continue
                difference = None
                if field in fields and a is not None and b is not None:
                    try:
                        delta = Decimal(str(b)) - Decimal(str(a))
                        if delta.is_finite():
                            if abs(delta) <= tolerance:
                                continue
                            difference = str(delta)
                    except InvalidOperation:
                        pass
                secrets = redact({"a": {field: safe(a)}, "b": {field: safe(b)}})
                before, after = secrets["a"][field], secrets["b"][field]
                changes.append({"field": field, "left": before, "right": after,
                                "delta": difference if before == safe(a) and after == safe(b) else None})
            status = "changed" if changes else "matched"
        counts[status] += 1
        if status != "matched" and len(differences) < 200:
            differences.append({"key": redact(dict(zip(keys, map(safe, key)))), "status": status, "changes": changes})
    return {"left_rows": len(left), "right_rows": len(right), "counts": counts, "differences": differences,
            "truncated": sum(counts.values()) - counts["matched"] > len(differences)}
