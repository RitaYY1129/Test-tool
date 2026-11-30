from __future__ import annotations

from decimal import Decimal, InvalidOperation


def reconcile_amount(actual, rule: dict) -> dict:
    try:
        expected = Decimal(str(rule["expected"]))
        tolerance = Decimal(str(rule.get("tolerance", "0.00")))
        value = Decimal(str(actual))
        if not all(number.is_finite() and abs(number) <= Decimal("1e18") for number in (expected, tolerance, value)) or tolerance < 0:
            raise InvalidOperation
        difference = abs(value - expected)
    except (InvalidOperation, KeyError, ValueError):
        return {"status": "error", "failure_kind": "data", "message": "金额与容差须为有效的十进制数值。"}
    return {"status": "passed" if difference <= tolerance else "failed",
            "actual": str(value), "expected": str(expected), "difference": str(difference), "tolerance": str(tolerance)}


def validate_interlock(step: dict) -> None:
    required, frames = step.get("required_signals"), step.get("frames")
    if (not isinstance(required, list) or not 1 <= len(required) <= 32
            or any(not isinstance(name, str) or not name or name == "powered" for name in required)
            or len(set(required)) != len(required)):
        raise ValueError("联锁仿真须设置 1–32 个互不重复的前置布尔信号。")
    if not isinstance(frames, list) or not 1 <= len(frames) <= 1000:
        raise ValueError("联锁仿真须配置 1–1000 个时间帧。")
    previous = -1
    allowed = set(required) | {"powered"}
    for frame in frames:
        if not isinstance(frame, dict) or type(frame.get("at_ms")) is not int or not previous < frame["at_ms"] <= 604800000:
            raise ValueError("仿真时间帧须按毫秒递增，范围为 0–604800000。")
        signals = frame.get("signals", {})
        if not isinstance(signals, dict) or not signals.keys() <= allowed or any(type(value) is not bool for value in signals.values()):
            raise ValueError("仿真只接受已声明的布尔信号。")
        if type(frame.get("expect_enabled")) is not bool:
            raise ValueError("每个仿真时间帧须声明预期联锁状态。")
        previous = frame["at_ms"]


def simulate_interlock(step: dict, task) -> dict:
    required = step["required_signals"]
    signals = {"powered": True, **dict.fromkeys(required, False)}
    results = []
    for frame in step["frames"]:
        task.remaining()
        changes = frame.get("signals", {})
        if changes.get("powered") is False:
            signals = {"powered": False, **dict.fromkeys(required, False)}
        else:
            powered = changes.get("powered", signals["powered"])
            if powered:
                signals.update(changes)
        enabled = signals["powered"] and all(signals[name] for name in required)
        results.append({"at_ms": frame["at_ms"], "enabled": enabled, "expected": frame["expect_enabled"]})
    return {"status": "passed" if all(frame["enabled"] == frame["expected"] for frame in results) else "failed",
            "frames": results, "mode": "simulation"}
