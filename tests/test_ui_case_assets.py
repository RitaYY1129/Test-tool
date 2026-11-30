from __future__ import annotations

import json
import subprocess
import sys

import pytest

from testpilot.engines.ui_case_assets import generate_ai_case_drafts, parse_case_data, parse_codegen_steps, preview_case_assets, publish_case_assets


def _case() -> dict:
    return {
        "id": "UI-GENERATED-001", "path": "/", "dataText": '{"data_id":"ROW-1","title":"Ready"}',
        "stepsJson": json.dumps([
            {"action": "expect_visible", "by": "role", "role": "heading", "name": "Ready"},
            {"action": "expect_text", "by": "role", "role": "heading", "name": "Ready",
             "data_key": "title"},
        ]),
    }


def test_generated_case_is_deterministic_collectable_and_never_overwrites(tmp_path) -> None:
    case = _case()
    first = preview_case_assets(tmp_path, case)
    assert first == preview_case_assets(tmp_path, case)
    assert "test_ui_generated_001.py" in first["test_path"]
    selected = publish_case_assets(tmp_path, case)
    collected = subprocess.run(
        [sys.executable, "-m", "pytest", selected, "--collect-only", "-q"],
        cwd=tmp_path, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=30, check=False,
    )
    assert collected.returncode == 0, collected.stderr
    assert "UI-GENERATED-001" in collected.stdout
    assert preview_case_assets(tmp_path, case)["test_path_exists"]
    with pytest.raises(FileExistsError):
        publish_case_assets(tmp_path, case)


def test_generated_case_requires_business_assertion_and_keeps_secrets_out(tmp_path) -> None:
    case = _case()
    case["stepsJson"] = '[{"action":"click","by":"testid","value":"submit"}]'
    with pytest.raises(ValueError, match="断言"):
        preview_case_assets(tmp_path, case)
    case = _case()
    case["dataText"] = '{"data_id":"ROW-1","password":"should-not-save"}'
    with pytest.raises(ValueError, match="凭据"):
        preview_case_assets(tmp_path, case)
    case = _case()
    case["stepsJson"] = json.dumps([
        {"action": "fill", "by": "label", "value": "密码", "text": "plain-pass"},
        {"action": "expect_visible", "by": "role", "role": "heading", "name": "Ready"},
    ])
    with pytest.raises(ValueError, match="env_key"):
        preview_case_assets(tmp_path, case)


def test_codegen_imports_only_supported_steps_and_omits_sensitive_input() -> None:
    source = (
        "def test_recorded(page):\n"
        "    page.goto(\"http://127.0.0.1:5110/\")\n"
        "    page.get_by_role(\"textbox\", name=\"用户名\").fill(\"demo\")\n"
        "    page.get_by_role(\"textbox\", name=\"密码\").fill(\"sensitive\")\n"
        "    page.get_by_role(\"button\", name=\"登录\").click()\n"
        "    expect(page.get_by_role(\"heading\", name=\"驾驶舱\")).to_be_visible()\n"
    )
    result = parse_codegen_steps(source)
    assert [step["action"] for step in result["steps"]] == ["fill", "click", "expect_visible"]
    assert "sensitive" not in json.dumps(result, ensure_ascii=False)
    assert result["warnings"]


def test_generated_mutation_case_records_cleanup_result(tmp_path) -> None:
    case = _case()
    case.update(risk="mutation", cleanupPlan="清理当前数据")
    case["stepsJson"] = json.dumps([
        {"action": "click", "by": "testid", "value": "create"},
        {"action": "expect_visible", "by": "testid", "value": "record"},
        {"phase": "cleanup", "action": "click", "by": "testid", "value": "delete"},
        {"phase": "cleanup", "action": "expect_hidden", "by": "testid", "value": "record"},
    ])
    generated = preview_case_assets(tmp_path, case)
    compile(generated["script"], generated["test_path"], "exec")
    assert "finally:" in generated["script"]
    assert "resource_ledger" in generated["script"]
    case["cleanupPlan"] = ""
    with pytest.raises(ValueError, match="清理方案"):
        preview_case_assets(tmp_path, case)


def test_generated_mutation_executes_cleanup_and_writes_ledger(tmp_path, monkeypatch) -> None:
    import runpy

    case = _case()
    case.update(risk="mutation", cleanupPlan="删除创建的记录")
    case["stepsJson"] = json.dumps([
        {"action": "click", "by": "testid", "value": "create"},
        {"action": "expect_visible", "by": "testid", "value": "record"},
        {"phase": "cleanup", "action": "click", "by": "testid", "value": "delete"},
        {"phase": "cleanup", "action": "expect_hidden", "by": "testid", "value": "record"},
    ])
    selected = publish_case_assets(tmp_path, case)
    artifacts = tmp_path / "artifacts"
    monkeypatch.setenv("TESTPILOT_UI_BASE_URL", "http://127.0.0.1:5110")
    monkeypatch.setenv("TESTPILOT_UI_ARTIFACTS_DIR", str(artifacts))

    class Locator:
        def __init__(self, page, name):
            self.page, self.name = page, name

        def click(self):
            self.page.visible = self.name == "create"

    class Page:
        visible = False

        def goto(self, *_args, **_kwargs):
            pass

        def get_by_test_id(self, name):
            return Locator(self, name)

    class Expectation:
        def __init__(self, locator):
            self.locator = locator

        def to_be_visible(self):
            assert self.locator.page.visible

        def to_be_hidden(self):
            assert not self.locator.page.visible

    namespace = runpy.run_path(str(tmp_path / selected))
    namespace["test_ui_generated_001"].__globals__["expect"] = Expectation
    page = Page()
    namespace["test_ui_generated_001"](page, {"data_id": "ROW-1"})
    ledger = json.loads((artifacts / "resource_ledger" / "UI-GENERATED-001.json").read_text(encoding="utf-8"))
    assert ledger["resources"] == [{"id": "ROW-1", "cleaned": True}]
    assert not page.visible


def test_generated_deferred_mutation_requires_crud_task(tmp_path) -> None:
    case = _case()
    case.update(risk="mutation", operation="create", cleanupMode="deferred",
                cleanupPlan="由任务末尾的删除用例清理")
    generated = preview_case_assets(tmp_path, case)
    assert "TESTPILOT_UI_TEST_TYPE" in generated["script"]
    compile(generated["script"], generated["test_path"], "exec")
    case["operation"] = "delete"
    with pytest.raises(ValueError, match="延后清理"):
        preview_case_assets(tmp_path, case)


def test_csv_rows_preserve_values_and_generate_multiple_collectable_instances(tmp_path):
    case = _case()
    case.update(dataFormat="CSV", dataText='data_id,title\nROW-1," Ready, one "\nROW-2,"Ready "\n')
    rows = parse_case_data(case["dataText"], "CSV")
    assert rows[0]["title"] == " Ready, one "
    assert rows[1]["title"] == "Ready "
    selected = publish_case_assets(tmp_path, case)
    generated = preview_case_assets(tmp_path, case)
    assert json.loads(generated["data"]) == rows
    collected = subprocess.run([sys.executable, "-m", "pytest", selected, "--collect-only", "-q"],
                               cwd=tmp_path, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert collected.returncode == 0, collected.stderr
    assert "UI-GENERATED-001__ROW_1" in collected.stdout
    assert "UI-GENERATED-001__ROW_2" in collected.stdout


@pytest.mark.parametrize("text,format,match", [
    ('data_id,title,title\nROW-1,a,b', 'CSV', '表头'),
    ('data_id,title\nROW-1', 'CSV', '列数'),
    ('data_id,title\nROW-1,"unfinished', 'CSV', '格式'),
    ('[{"data_id":"same"},{"data_id":"same"}]', 'JSON', '重复'),
    ('[{"data_id":"one"},{"title":"missing"}]', 'JSON', 'data_id'),
])
def test_data_rows_reject_invalid_csv_or_json(text, format, match):
    with pytest.raises(ValueError, match=match):
        parse_case_data(text, format)


def test_all_rows_must_supply_step_fields_and_revisions_keep_old_assets(tmp_path):
    case = _case()
    case["dataText"] = '[{"data_id":"one","title":"Ready"},{"data_id":"two"}]'
    with pytest.raises(ValueError, match='缺少字段'):
        preview_case_assets(tmp_path, case)
    case = _case()
    original = publish_case_assets(tmp_path, case)
    original_source = (tmp_path / original).read_text(encoding='utf-8')
    case.update(assetRevision=1, dataText='{"data_id":"ROW-2","title":"Changed"}')
    revised = publish_case_assets(tmp_path, case)
    assert revised != original
    assert (tmp_path / original).read_text(encoding='utf-8') == original_source
    assert 'Changed' in (tmp_path / preview_case_assets(tmp_path, case)['data_path']).read_text(encoding='utf-8')


def test_ai_generation_uses_provider_and_keeps_missing_information_visible():
    calls = []
    class Provider:
        def generate_structured(self, system, prompt, schema):
            calls.append((system, json.loads(prompt), schema))
            return {'cases': [{'pointId': 'point1', 'scenario': 'negative', 'name': '空关键词不应提交',
                              'precondition': '', 'steps': ['清空关键词', '点击搜索'],
                              'expected': '显示关键词不能为空', 'path': '/', 'stepsJson': '[]',
                              'dataText': '{"data_id":"EMPTY-1","keyword":""}',
                              'missing': ['请提供搜索按钮与校验提示的真实定位']} ]}
    result = generate_ai_case_drafts(Provider(), {'points': [{'id': 'point1'}], 'modes': ['negative'],
                                                 'instruction': '搜索关键词不能为空'})
    assert len(calls) == 1
    assert result[0]['expected'] == '显示关键词不能为空'
    assert result[0]['missing']
    assert result[0]['stepsJson'] == '[]'
    with pytest.raises(ValueError, match='未选择'):
        generate_ai_case_drafts(Provider(), {'points': [{'id': 'another'}], 'modes': ['negative']})
