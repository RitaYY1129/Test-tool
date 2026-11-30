from __future__ import annotations

from random import Random
from uuid import NAMESPACE_URL, uuid5


def generate_rows(project_id: int, payload: dict) -> list[dict]:
    count, seed, preset = payload.get("count"), payload.get("seed"), payload.get("preset")
    if type(count) is not int or not 1 <= count <= 500:
        raise ValueError("数据行数须为 1–500 的整数。")
    if not isinstance(seed, str) or not seed.strip() or len(seed) > 80:
        raise ValueError("批次标识须为 1–80 字。")
    if preset not in ("orders", "signals"):
        raise ValueError("请选择采购订单或工业信号模板。")
    namespace = uuid5(NAMESPACE_URL, f"testpilot:{project_id}:{preset}:{seed.strip()}")
    random = Random(namespace.int)
    rows = []
    for position in range(1, count + 1):
        data_id = uuid5(namespace, str(position)).hex
        if preset == "orders":
            quantity, unit_cents = random.randint(1, 20), random.randint(100, 10000)
            total = quantity * unit_cents
            result = {"order_id": "QA-" + data_id[:14].upper(), "sku": f"SKU-{random.randint(1, 50):03d}",
                      "quantity": quantity, "unit_amount": f"{unit_cents // 100}.{unit_cents % 100:02d}",
                      "total_amount": f"{total // 100}.{total % 100:02d}", "status": "draft"}
        else:
            result = {"sequence": position, "powered": True,
                      "ready": bool(random.getrandbits(1)), "gate_closed": bool(random.getrandbits(1))}
        rows.append({"data_id": data_id, **result})
    return rows
