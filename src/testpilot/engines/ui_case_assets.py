"""Generate reviewed, deterministic Playwright cases from structured UI steps."""

from __future__ import annotations

import ast
import csv
import difflib
import io
import json
from pathlib import Path
import re


_CASE_ID = re.compile(r"^UI-[A-Z0-9-]*[0-9]$")
_ENV_KEY = re.compile(r"^[A-Z][A-Z0-9_]*$")
_SECRET_KEY = re.compile(r"password|passwd|token|secret|authorization|cookie|密码|口令|令牌", re.I)
_ACTIONS = {"click", "fill", "expect_visible", "expect_hidden", "expect_text"}


def parse_case_data(text: str, data_format: str = "JSON") -> list[dict]:
    if not isinstance(text, str) or len(text) > 5 * 1024 * 1024:
        raise ValueError("测试数据必须是文本，且不能超过 5 MB")
    text = text.lstrip("\ufeff")
    if data_format.upper() == "CSV":
        reader = csv.DictReader(io.StringIO(text), strict=True)
        columns = [column.strip() for column in (reader.fieldnames or [])]
        if not columns or any(not column.strip() for column in columns) or len(set(columns)) != len(columns):
            raise ValueError("CSV 表头不能为空或重复")
        reader.fieldnames = columns
        try:
            rows = list(reader)
        except csv.Error as exc:
            raise ValueError(f"CSV 格式错误：{exc}") from exc
        if any(None in row or any(value is None for value in row.values()) for row in rows):
            raise ValueError("CSV 数据列数与表头不一致")
    elif data_format.upper() == "JSON":
        value = json.loads(text)
        rows = value if isinstance(value, list) else [value]
    else:
        raise ValueError("测试数据格式只支持 CSV 或 JSON")
    if not rows or len(rows) > 500:
        raise ValueError("测试数据须包含 1–500 行")
    ids = set()
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict) or not isinstance(row.get("data_id"), str) or not row["data_id"].strip():
            raise ValueError(f"第 {index} 行测试数据必须包含非空字符串 data_id")
        if row["data_id"] in ids:
            raise ValueError(f"测试数据 data_id 重复：{row['data_id']}")
        ids.add(row["data_id"])
        if any(_SECRET_KEY.search(str(key)) for key in row):
            raise ValueError("测试数据不能保存凭据；请在步骤中使用 env_key")
    return rows


def _locator(step: dict) -> str:
    by = step.get("by")
    if by == "role":
        role, name = step.get("role"), step.get("name")
        if not isinstance(role, str) or not role or not isinstance(name, str) or not name:
            raise ValueError("role 定位需要 role 和 name")
        return f"page.get_by_role({role!r}, name={name!r})"
    if by in {"label", "testid"}:
        value = step.get("value")
        if not isinstance(value, str) or not value:
            raise ValueError("label/testid 定位需要 value")
        method = "get_by_label" if by == "label" else "get_by_test_id"
        return f"page.{method}({value!r})"
    raise ValueError("定位方式只支持 role、label、testid")


def _value(step: dict, data: dict) -> str:
    choices = [key for key in ("text", "data_key", "env_key") if key in step]
    if len(choices) != 1:
        raise ValueError("输入值需要且只能选择 text、data_key 或 env_key")
    key = choices[0]
    if key == "text":
        value = step[key]
        if not isinstance(value, str):
            raise ValueError("text 必须是字符串")
        return repr(value)
    if key == "data_key":
        field = step[key]
        if not isinstance(field, str) or field not in data:
            raise ValueError(f"测试数据缺少字段：{field}")
        return f"str(row[{field!r}])"
    env_key = step[key]
    if not isinstance(env_key, str) or not _ENV_KEY.fullmatch(env_key):
        raise ValueError("env_key 必须是大写环境变量名")
    return f"os.environ[{env_key!r}]"


def render_case_assets(case: dict) -> dict[str, str]:
    case_id = str(case.get("id") or "")
    if not _CASE_ID.fullmatch(case_id):
        raise ValueError("用例 ID 应为 UI- 开头且以数字结尾的稳定 ID")
    raw_data = case.get("dataText") or "{}"
    rows = parse_case_data(raw_data, case.get("dataFormat") or "JSON")
    data = rows[0]
    raw_steps = case.get("stepsJson") or "[]"
    steps = json.loads(raw_steps) if isinstance(raw_steps, str) else raw_steps
    if not isinstance(steps, list) or not steps or len(steps) > 100:
        raise ValueError("可执行步骤须为 1–100 条 JSON 数组")
    path = case.get("path") or "/"
    if not isinstance(path, str) or not path.startswith("/") or path.startswith("//") or ".." in path.split("/"):
        raise ValueError("页面路径必须是安全的站内相对路径")
    stem = case_id.lower().replace("-", "_")
    revision = case.get("assetRevision", 0)
    if not isinstance(revision, int) or isinstance(revision, bool) or not 0 <= revision <= 999:
        raise ValueError("脚本版本号无效")
    if revision:
        stem += f"_v{revision}"
    test_path = f"tests/test_{stem}.py"
    data_path = f"data/{stem}.json"
    risk = case.get("risk") or "readonly"
    if risk not in {"readonly", "mutation"}:
        raise ValueError("用例风险类型无效")
    main_steps, cleanup_steps = [], []
    for index, step in enumerate(steps, 1):
        if not isinstance(step, dict) or step.get("action") not in _ACTIONS:
            raise ValueError(f"第 {index} 步动作不受支持")
        if step["action"] == "fill" and "text" in step and _SECRET_KEY.search(
            " ".join(str(step.get(key) or "") for key in ("name", "value", "role"))
        ):
            raise ValueError("敏感输入必须引用 env_key，不能写入脚本明文")
        phase = step.get("phase", "main")
        if phase == "main":
            main_steps.append(step)
        elif phase == "cleanup":
            cleanup_steps.append(step)
        else:
            raise ValueError(f"第 {index} 步 phase 只支持 main 或 cleanup")
    cleanup_mode = case.get("cleanupMode") or "immediate"
    if cleanup_mode not in {"immediate", "deferred"}:
        raise ValueError("清理方式无效")
    deferred = risk == "mutation" and cleanup_mode == "deferred"
    if deferred and (case.get("operation") not in {"create", "update"} or cleanup_steps):
        raise ValueError("延后清理仅适用于 CRUD 新增/修改用例，且不能包含立即清理步骤")
    if risk == "mutation" and not str(case.get("cleanupPlan") or "").strip():
        raise ValueError("写入用例必须配置清理方案")
    if risk == "mutation" and not deferred and not cleanup_steps:
        raise ValueError("写入用例必须配置 cleanup 步骤")
    if not any(step["action"].startswith("expect_") for step in main_steps):
        raise ValueError("至少需要一条用户可见的业务断言")
    for step in steps:
        if step["action"] in {"fill", "expect_text"}:
            for row in rows:
                _value(step, row)
    if deferred and len(rows) > 1:
        raise ValueError("延后清理的 CRUD 用例每次只能绑定一行流程数据")
    lines = [
        '"""由 TestPilot 结构化 UI 用例生成；请评审后执行。"""',
        "import json", "import os", "from pathlib import Path", "import pytest",
        "from playwright.sync_api import expect", "",
        f"CASE_ID = {case_id!r}",
        f"DATA = json.loads((Path(__file__).resolve().parents[1] / {data_path!r}).read_text(encoding='utf-8'))",
        "", "ROWS = DATA if isinstance(DATA, list) else [DATA]",
        "@pytest.mark.parametrize('row', ROWS, ids=[CASE_ID + '__ROW_' + str(i + 1) for i in range(len(ROWS))])",
        f"def test_{stem}(page, row):",
        "    base_url = os.environ['TESTPILOT_UI_BASE_URL'].rstrip('/')",
        f"    page.goto(base_url + {path!r}, wait_until='domcontentloaded')",
    ]
    if deferred:
        lines.extend([
            "    if os.environ.get('TESTPILOT_UI_TEST_TYPE') != 'crud':",
            "        pytest.fail('延后清理用例只能由完整 CRUD 任务执行')",
        ])
    def emit(step: dict, indent: str) -> None:
        action = step["action"]
        locator = _locator(step)
        if action == "click":
            lines.append(f"{indent}{locator}.click()")
        elif action == "fill":
            lines.append(f"{indent}{locator}.fill({_value(step, data)})")
        elif action == "expect_visible":
            lines.append(f"{indent}expect({locator}).to_be_visible()")
        elif action == "expect_hidden":
            lines.append(f"{indent}expect({locator}).to_be_hidden()")
        elif action == "expect_text":
            lines.append(f"{indent}expect({locator}).to_have_text({_value(step, data)})")
    if cleanup_steps:
        if risk == "mutation":
            lines.append("    cleaned = False")
        lines.append("    try:")
        for step in main_steps:
            emit(step, "        ")
        lines.append("    finally:")
        if risk == "mutation":
            lines.append("        try:")
            for step in cleanup_steps:
                emit(step, "            ")
            lines += [
                "            cleaned = True",
                "        finally:",
                "            ledger_dir = Path(os.environ['TESTPILOT_UI_ARTIFACTS_DIR']) / 'resource_ledger'",
                "            ledger_dir.mkdir(parents=True, exist_ok=True)",
                "            payload = {'resources': [{'id': str(row['data_id']), 'cleaned': cleaned}]}",
                "            ledger_path = ledger_dir / (CASE_ID + '.json')",
                "            earlier = json.loads(ledger_path.read_text(encoding='utf-8')) if ledger_path.is_file() else {'resources': []}",
                "            earlier['resources'].extend(payload['resources'])",
                "            ledger_path.write_text(json.dumps(earlier), encoding='utf-8')",
            ]
        else:
            for step in cleanup_steps:
                emit(step, "        ")
    else:
        for step in main_steps:
            emit(step, "    ")
    script = "\n".join(lines) + "\n"
    ast.parse(script)
    return {"test_path": test_path, "data_path": data_path,
            "script": script, "data": json.dumps(rows if len(rows) > 1 else data, ensure_ascii=False, sort_keys=True, indent=2) + "\n"}


def preview_case_assets(assets_root: Path, case: dict) -> dict[str, str]:
    generated = render_case_assets(case)
    root = assets_root.resolve(strict=True)
    for name, content_key in (("test_path", "script"), ("data_path", "data")):
        target = (root / generated[name]).resolve()
        if not target.is_relative_to(root):
            raise ValueError("生成路径超出测试资产目录")
        original = target.read_text(encoding="utf-8") if target.is_file() else ""
        generated[name + "_diff"] = "".join(difflib.unified_diff(
            original.splitlines(keepends=True), generated[content_key].splitlines(keepends=True),
            fromfile=str(target), tofile="生成预览"))
        generated[name + "_exists"] = target.is_file()
    return generated


def publish_case_assets(assets_root: Path, case: dict) -> str:
    generated = preview_case_assets(assets_root, case)
    if generated["test_path_exists"] or generated["data_path_exists"]:
        raise FileExistsError("目标测试文件或数据文件已存在，请先评审差异并手工合并")
    root = assets_root.resolve(strict=True)
    test_file = root / generated["test_path"]
    data_file = root / generated["data_path"]
    test_file.parent.mkdir(parents=True, exist_ok=True)
    data_file.parent.mkdir(parents=True, exist_ok=True)
    test_file.write_text(generated["script"], encoding="utf-8")
    data_file.write_text(generated["data"], encoding="utf-8")
    return generated["test_path"]


def generate_ai_case_drafts(provider, request: dict) -> list[dict]:
    properties = {key: {"type": "string"} for key in (
        "pointId", "scenario", "name", "precondition", "expected", "path", "stepsJson", "dataText",
    )}
    properties.update(steps={"type": "array", "items": {"type": "string"}},
                      missing={"type": "array", "items": {"type": "string"}})
    schema = {"type": "object", "additionalProperties": False, "required": ["cases"],
              "properties": {"cases": {"type": "array", "items": {
                  "type": "object", "additionalProperties": False,
                  "required": list(properties), "properties": properties}}}}
    points = request.get("points")
    modes = request.get("modes")
    if not isinstance(points, list) or not 1 <= len(points) <= 50 or not modes:
        raise ValueError("请选择 1–50 个测试点和生成场景")
    response = provider.generate_structured(
        "你是 UI 自动化测试设计器。根据测试点、业务规则、真实定位和数据设计不同场景；"
        "禁止用通用四句话冒充业务用例，禁止执行测试。每条返回 pointId 和 scenario（与输入一致）。"
        "steps 是具体中文操作步骤，expected 是该场景可核实的预期结果。"
        "stepsJson 是 JSON 字符串，仅支持 click/fill/expect_visible/expect_hidden/expect_text，"
        "定位仅支持 role/label/testid，输入值使用 text/data_key/env_key。至少需要业务断言。"
        "dataText 为含 data_id 的 JSON 对象或对象数组，禁止明文凭据。"
        "不得编造没有依据的定位器、页面路径、业务约束。依据不足时 stepsJson 返回 []，"
        "在 missing 列出需补充的信息，仍可生成待完善的业务草稿。",
        json.dumps(request, ensure_ascii=False), schema,
    )
    drafts = response.get("cases") if isinstance(response, dict) else None
    if not isinstance(drafts, list) or not 1 <= len(drafts) <= 200:
        raise ValueError("AI 未返回有效的用例列表（1–200 条）")
    known = {point["id"]: point for point in points}
    for index, draft in enumerate(drafts, 1):
        if not isinstance(draft, dict) or draft.get("pointId") not in known or draft.get("scenario") not in modes:
            raise ValueError(f"AI 第 {index} 条用例关联了未选择的测试点或场景")
        if any(not isinstance(draft.get(key), str) or not draft[key].strip()
               for key in ("name", "expected", "stepsJson", "dataText")):
            raise ValueError(f"AI 第 {index} 条缺少名称、预期结果、步骤或数据")
        if not isinstance(draft.get("steps"), list) or not draft["steps"] or any(
                not isinstance(step, str) or not step.strip() for step in draft["steps"]):
            raise ValueError(f"AI 第 {index} 条缺少具体业务操作步骤")
        missing = draft.get("missing")
        if not isinstance(missing, list) or any(not isinstance(item, str) for item in missing):
            raise ValueError(f"AI 第 {index} 条缺少有效的待补信息")
        parse_case_data(draft["dataText"])
        executable = json.loads(draft["stepsJson"])
        if not isinstance(executable, list):
            raise ValueError(f"AI 第 {index} 条可执行步骤不是数组")
        if executable:
            point = known[draft["pointId"]]
            try:
                render_case_assets({**point, **draft, "id": "UI-AI-001", "risk": point.get("risk", "readonly")})
            except ValueError as exc:
                missing.append(str(exc))
        elif not missing:
            missing.append("请补充真实页面定位与业务断言")
    return drafts


def _codegen_locator(node: ast.AST, *, allow_css: bool = False) -> dict | None:
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
        return None
    if not isinstance(node.func.value, ast.Name) or node.func.value.id != "page":
        return None
    method = node.func.attr
    if allow_css and method == "locator" and node.args and isinstance(node.args[0], ast.Constant):
        selector = node.args[0].value
        if isinstance(selector, str):
            return {"by": "css", "value": selector.removeprefix("css=")}
    if method == "get_by_role" and node.args and isinstance(node.args[0], ast.Constant):
        role = node.args[0].value
        name = next((kw.value.value for kw in node.keywords if kw.arg == "name"
                     and isinstance(kw.value, ast.Constant)), None)
        if isinstance(role, str) and isinstance(name, str):
            return {"by": "role", "role": role, "name": name}
    if method in {"get_by_label", "get_by_test_id"} and node.args and isinstance(node.args[0], ast.Constant):
        value = node.args[0].value
        if isinstance(value, str):
            return {"by": "label" if method == "get_by_label" else "testid", "value": value}
    return None


def parse_codegen_steps(source: str, *, environment_credentials: bool = False) -> dict:
    if len(source) > 200_000:
        raise ValueError("录制脚本不能超过 200 KB")
    tree = ast.parse(source)
    steps: list[dict] = []
    warnings: list[str] = []
    calls = (node for node in ast.walk(tree) if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call))
    for node in sorted(calls, key=lambda item: (item.lineno, item.col_offset)):
        call = node.value
        if not isinstance(call.func, ast.Attribute):
            continue
        method = call.func.attr
        if method in {"goto", "reload"} and isinstance(call.func.value, ast.Name) and call.func.value.id == "page":
            if method == "reload":
                if environment_credentials:
                    steps.append({"action": "reload", "name": "刷新页面"})
                else:
                    warnings.append(f"第 {node.lineno} 行：旧版用例暂不支持刷新")
            continue
        locator = _codegen_locator(call.func.value, allow_css=environment_credentials)
        actions = {"click": "click", "fill": "fill"}
        if environment_credentials:
            actions.update(select_option="select", press="press_enter")
        action = actions.get(method)
        if locator and action:
            step = {"action": action, **locator}
            if action in {"fill", "select", "press_enter"}:
                if not call.args or not isinstance(call.args[0], ast.Constant) or not isinstance(call.args[0].value, str):
                    warnings.append(f"第 {node.lineno} 行：动态参数需在用例中手动设置")
                    continue
                argument = call.args[0].value
                if action == "press_enter":
                    if argument != "Enter":
                        warnings.append(f"第 {node.lineno} 行：只支持导入 Enter 键")
                        continue
                else:
                    label = str(locator.get("name") or locator.get("value") or "")
                    if _SECRET_KEY.search(label) or re.search(r"otp|verification.?code|验证码|密钥", label, re.I):
                        if not environment_credentials:
                            warnings.append(f"第 {node.lineno} 行：敏感输入已省略，请使用 env_key")
                            continue
                        if re.search(r"password|passwd|密码|口令", label, re.I):
                            warnings.append(f"第 {node.lineno} 行：密码已改用运行环境引用")
                            argument = "${TEST_PASSWORD}"
                        else:
                            warnings.append(f"第 {node.lineno} 行：敏感输入已留空，请填写环境变量引用")
                            argument = ""
                    elif environment_credentials and re.search(r"user.?name|login.?name|用户名|登录账号", label, re.I):
                        argument = "${TEST_USERNAME}"
                    step["text"] = argument
            steps.append(step)
            continue
        if method in {"to_be_visible", "to_have_text"} and isinstance(call.func.value, ast.Call):
            expectation = call.func.value
            if isinstance(expectation.func, ast.Name) and expectation.func.id == "expect" and expectation.args:
                locator = _codegen_locator(expectation.args[0], allow_css=environment_credentials)
                if locator:
                    step = {"action": "expect_visible" if method == "to_be_visible" else "expect_text", **locator}
                    if method == "to_have_text":
                        if not call.args or not isinstance(call.args[0], ast.Constant) or not isinstance(call.args[0].value, str):
                            warnings.append(f"第 {node.lineno} 行：文本断言需人工补全")
                            continue
                        step["text"] = call.args[0].value
                    steps.append(step)
                    continue
        if "page" in ast.unparse(call) or "expect" in ast.unparse(call):
            warnings.append(f"第 {node.lineno} 行：不支持的录制语句，需人工转换")
    return {"steps": steps, "warnings": warnings}
