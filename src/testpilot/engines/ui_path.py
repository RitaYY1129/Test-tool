import re
from urllib.parse import urlsplit, urlunsplit

from testpilot.engines.authentication import relative_path
from testpilot.engines.scenario import validate_locator


def environment_path(address: str, base_url: str) -> str:
    target = urlsplit(address)
    if not target.scheme and not target.netloc:
        return relative_path(address)
    base = urlsplit(base_url)
    ports = {"http": 80, "https": 443}
    if (
        target.scheme not in ports or target.username is not None or target.password is not None
        or (target.scheme, target.hostname, target.port or ports[target.scheme])
        != (base.scheme, base.hostname, base.port or ports.get(base.scheme))
    ):
        raise ValueError("页面地址必须属于当前测试环境。")
    return relative_path(urlunsplit(("", "", target.path or "/", target.query, target.fragment)))


def build_ui_path(start: str, instructions: str, base_url: str) -> list[dict]:
    steps = [{"kind": "ui", "name": "打开起始页面", "action": "goto", "path": environment_path(start, base_url)}]
    commands = {
        "打开": "goto", "点击": "click", "填写": "fill", "选择": "select", "回车": "press_enter",
        "校验可见": "expect_visible", "校验隐藏": "expect_hidden", "校验文本": "expect_text", "校验标题": "expect_title",
    }
    for line_number, line in enumerate(instructions.splitlines(), 1):
        fields = line.split(maxsplit=1)
        if not fields:
            continue
        try:
            if len(fields) != 2 or fields[0] not in commands:
                raise ValueError("请按示例填写动作和目标。")
            if len(steps) >= 50:
                raise ValueError("一个用例最多包含 50 步。")
            command, target = fields
            action = commands[command]
            step = {"kind": "ui", "name": command, "action": action}
            if action == "goto":
                step["path"] = environment_path(target, base_url)
            elif action == "expect_title":
                step["value"] = target.strip()
            else:
                if action in {"fill", "select", "expect_text"}:
                    target, separator, value = target.partition(" | ")
                    if not separator:
                        raise ValueError("目标与输入值之间请使用「 | 」。")
                    step["value"] = value
                specified = re.fullmatch(r"([a-z][a-z0-9_-]*)=(.+)", target, re.I)
                if specified:
                    method, locator = specified.group(1).lower(), specified.group(2)
                    if method not in {"testid", "label", "css"}:
                        raise ValueError("UI 定位方式须为 testid、label 或 CSS；元素角色请在生成后的步骤编辑器中设置。")
                else:
                    method, locator = "css", target
                step["locator"] = validate_locator({"by": method, "value": locator.strip()})
            steps.append(step)
        except ValueError as error:
            raise ValueError(f"第 {line_number} 行：{error}") from None
    if not any(step["action"].startswith("expect_") for step in steps):
        raise ValueError("请填写至少一条预期结果，例如「校验可见 #result」。")
    return steps
