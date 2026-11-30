from time import monotonic

from pymodbus.client import ModbusTcpClient
from pymodbus.exceptions import ModbusException


def register_request(payload):
    values = {}
    for name, lower, upper in (("port", 1, 65535), ("unit", 1, 247), ("address", 0, 65535), ("count", 1, 32)):
        value = payload.get(name)
        if type(value) is not int or not lower <= value <= upper:
            raise ValueError(f"{name} 必须为 {lower}–{upper} 的整数。")
        values[name] = value
    if values["address"] + values["count"] > 65536:
        raise ValueError("寄存器范围越界。")
    expected = payload.get("expected")
    if not isinstance(expected, list) or (expected and len(expected) != values["count"]) or any(
        type(value) is not int or not 0 <= value <= 65535 for value in expected
    ):
        raise ValueError("期望值须为空或为与读取数量相同的无符号 16 位整数列表。")
    return values | {"expected": expected}


def read_registers(host, config, task):
    began = monotonic()
    name = "读取 Modbus TCP 输入寄存器"
    client = ModbusTcpClient(host, port=config["port"], timeout=min(3, task.remaining()), retries=0)
    step = {"name": name, "kind": "simulation", "status": "error", "expected": config["expected"]}
    try:
        if not client.connect():
            step["message"] = "无法连接已授权环境的 Modbus TCP 端口。"
        else:
            task.remaining()
            response = client.read_input_registers(config["address"], count=config["count"], device_id=config["unit"])
            if response.isError() or len(response.registers) != config["count"]:
                step["message"] = "设备拒绝读取或响应数量无效。"
            else:
                step["actual"] = response.registers
                step["status"] = "passed" if not config["expected"] or response.registers == config["expected"] else "failed"
    except (OSError, ModbusException):
        step["message"] = "读取寄存器失败，请检查设备地址、端口和站号。"
    finally:
        client.close()
    elapsed = round((monotonic() - began) * 1000)
    step["elapsed_ms"] = elapsed
    return {"case_id": None, "name": name, "status": step["status"], "elapsed_ms": elapsed, "steps": [step],
            "request": {"protocol": "modbus-tcp", "function": "read_input_registers", **config},
            "error": step.get("message", "")}
