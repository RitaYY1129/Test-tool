import json
from base64 import b64encode
from contextlib import closing
from io import BytesIO
from pathlib import Path
import sqlite3
from threading import Event
from xml.etree import ElementTree

import httpx
import pytest

import testpilot.engines.task_control as task_control
from testpilot.storage.database import Database
from testpilot.storage.ui_automation import UIAutomationStore
from testpilot.web import Workspace
from testpilot.storage.recovery import recover_backup, write_backup
from testpilot.reports import ci_feedback


def test_create_project_with_optional_environment(tmp_path):
    db = Database(tmp_path / "platform.db")
    workspace = Workspace(db)
    default_id = workspace.create_project({"name": "默认项目"})["id"]
    assert db.list_environments(default_id)[0]["name"] == "测试环境"
    assert not workspace.authorized(default_id, "测试环境")

    environment = {"name": "联调环境", "base_url": "http://127.0.0.1:5110", "authorized": True}
    release = {"version": "V1.0", "name": "首次发布", "owner": "测试组"}
    project_id = workspace.create_project({"name": "联调项目", "environment": environment, "release": release})["id"]
    assert len(db.list_environments(project_id)) == 1
    assert workspace.overview(project_id)["environments"][0]["base_url"] == environment["base_url"]
    assert workspace.authorized(project_id, "联调环境")
    assert workspace.release_catalog(project_id)["releases"] == [{**release, "environment": "联调环境", "status": "draft"}]
    with pytest.raises(ValueError, match="基线环境"):
        workspace.project_action(project_id, "project-settings", {"name": "不应保存", "release": {**release, "environment": "另一环境", "editing": True}})
    workspace.project_action(project_id, "project-settings", {
        "name": "联调项目", "environment": {**environment, "base_url": "http://127.0.0.1:5111"},
        "release": {**release, "name": "更名版本", "environment": "联调环境", "editing": True},
    })
    assert workspace.overview(project_id)["environments"][0]["base_url"] == "http://127.0.0.1:5111"
    assert workspace.release_catalog(project_id)["releases"][0]["name"] == "更名版本"

    with pytest.raises(ValueError, match="HTTP 或 HTTPS"):
        workspace.create_project({"name": "无效项目", "environment": {**environment, "base_url": "file:///tmp"}})
    assert {item["name"] for item in db.list_projects()} == {"默认项目", "联调项目"}

    run = db.create_run(project_id)
    with pytest.raises(ValueError, match="运行中的任务"):
        workspace.project_action(project_id, "delete", {"name": "联调项目"})
    db.finish_run(run, {})
    with pytest.raises(ValueError, match="名称已变化"):
        workspace.project_action(project_id, "delete", {"name": "默认项目"})
    workspace.project_action(project_id, "delete", {"name": "联调项目"})
    assert [item["id"] for item in db.list_projects()] == [default_id]
    assert not db.list_coverage_releases(project_id)


def test_api_case_batch_generation_uses_schema_and_deduplicates(tmp_path):
    db = Database(tmp_path / "platform.db")
    workspace = Workspace(db)
    project = db.create_project("批量生成")
    schema = {"openapi": "3.0.0", "info": {"title": "批量", "version": "1"}, "paths": {
        "/orders": {"get": {"tags": ["订单"], "summary": "查询订单", "parameters": [
            {"name": "limit", "in": "query", "required": True, "schema": {"type": "integer", "minimum": 1, "maximum": 20}},
        ], "responses": {"200": {"description": "OK"}}}},
        "/health": {"get": {"tags": ["健康"], "responses": {"200": {"description": "OK"}}}},
    }}
    workspace.project_action(project, "import", {"name": "api.json", "content": json.dumps(schema)})
    payload = {"module": "订单", "profile": "functional"}
    result = workspace.project_action(project, "cases/generate", payload)
    assert result["endpoints"] == 1 and result["saved"] > 1
    records = db.list_test_cases(project)
    assert len(records) == result["saved"] and all(row["review_status"] == "draft" for row in records)
    assert all(json.loads(row["definition_json"])["request"]["path"] == "/orders" for row in records)
    repeated = workspace.project_action(project, "cases/generate", payload)
    assert repeated == {"endpoints": 1, "saved": 0, "duplicates": result["saved"]}
    with pytest.raises(ValueError, match="生成范围"):
        workspace.project_action(project, "cases/generate", {"profile": "unknown"})
    assert workspace.project_action(project, "cases/generate", {"profile": "positive"})["endpoints"] == 2


def test_api_case_batch_generation_filters_scenarios_and_limits_drafts(tmp_path):
    db = Database(tmp_path / "platform.db")
    workspace = Workspace(db)
    project = db.create_project("场景生成")
    schema = {"openapi": "3.0.0", "info": {"title": "场景生成", "version": "1"}, "paths": {
        "/orders": {"get": {"parameters": [
            {"name": "limit", "in": "query", "required": True, "schema": {"type": "integer", "minimum": 1, "maximum": 20}},
        ], "responses": {"200": {"description": "OK"}}}},
    }}
    workspace.project_action(project, "import", {"name": "api.json", "content": json.dumps(schema)})
    result = workspace.project_action(project, "cases/generate", {"scenarios": ["negative", "boundary"], "limit": 2})
    assert result == {"endpoints": 1, "saved": 2, "duplicates": 0}
    assert {json.loads(row["definition_json"])["tags"][0] for row in db.list_test_cases(project)} == {"负向", "边界值"}
    default = workspace.project_action(project, "cases/generate", {"scenarios": ["boundary"]})
    assert default["saved"] > 0 and default["duplicates"] == 1
    for payload in ({"scenarios": []}, {"scenarios": ["unsupported"]}, {"limit": True}, {"limit": 0}):
        with pytest.raises(ValueError):
            workspace.project_action(project, "cases/generate", payload)


def test_environment_creation_registers_account_without_exposing_password(tmp_path):
    from testpilot.engines.authentication import load_environment

    db = Database(tmp_path / "platform.db")
    workspace = Workspace(db)
    project = db.create_project("环境验收")
    workspace.project_action(project, "environment", {
        "name": "联调环境", "base_url": "http://127.0.0.1:5110", "authorized": True, "create": True,
        "variables": {"TEST_USERNAME": "qa", "TEST_PASSWORD": "fixture-password"},
    })
    overview = workspace.overview(project)["environments"][1]
    assert overview["test_username"] == "qa" and overview["authorized"]
    assert "fixture-password" not in json.dumps(overview)
    stored = db.list_environments(project)[1]
    assert "fixture-password" not in stored["variables_json"] + stored["secrets_encrypted"]
    assert load_environment(db, project, "联调环境")["variables"]["TEST_PASSWORD"] == "fixture-password"


def test_ui_path_builds_editable_steps_using_project_environment(tmp_path):
    db = Database(tmp_path / "platform.db")
    workspace = Workspace(db)
    project = db.create_project("表单回归")
    other = db.create_project("另一项目")
    workspace.project_action(project, "environment", {
        "name": "本机样例", "base_url": "http://127.0.0.1:5100", "authorized": True, "create": True,
        "variables": {"TEST_USERNAME": "example", "TEST_PASSWORD": "fixture-only"},
    })
    payload = {
        "environment": "本机样例", "path": "http://127.0.0.1:5100/login?source=test#form",
        "instructions": "填写 #user | ${TEST_USERNAME}\n填写 label=密码 | ${TEST_PASSWORD}\n点击 testid=login\n校验可见 #welcome",
    }
    result = workspace.project_action(project, "web-cases/from-path", payload)
    steps = result["steps"]
    assert [step["action"] for step in steps] == ["goto", "fill", "fill", "click", "expect_visible"]
    assert steps[0]["path"] == "/login?source=test#form" and steps[2]["value"] == "${TEST_PASSWORD}"
    assert "fixture-only" not in json.dumps(steps)
    assert workspace.project_action(project, "web-cases", None)["cases"] == []
    case_id = workspace.project_action(project, "web-cases", {"name": "登录回归", "steps": steps})["id"]
    assert workspace.project_action(project, f"web-cases/{case_id}", None)["steps"] == steps
    with pytest.raises(ValueError, match="填写相应信息"):
        workspace.prepare_scenario(project, {"scenario_id": case_id, "allow_write": True}, {"variables": {}}, None)
    with pytest.raises(ValueError, match="当前项目"):
        workspace.project_action(other, "web-cases/from-path", payload)
    with pytest.raises(ValueError, match="第 2 行"):
        workspace.project_action(project, "web-cases/from-path", {
            **payload, "instructions": "点击 #login\n打开 https://example.com/login\n校验标题 测试",
        })
    with pytest.raises(ValueError, match="预期结果"):
        workspace.project_action(project, "web-cases/from-path", {**payload, "instructions": "点击 #login"})


def test_requirement_word_import_preserves_body_and_version_scope(tmp_path):
    from docx import Document

    workspace = Workspace(Database(tmp_path / "platform.db"))
    release = {"version": "V1.0", "name": "发布", "owner": "测试组"}
    project = workspace.create_project({"name": "需求验收", "release": release})["id"]
    other = workspace.create_project({"name": "另一项目", "release": release})["id"]
    document = Document()
    document.add_paragraph("登录页面应提示必填字段。")
    document.add_table(rows=1, cols=1).cell(0, 0).text = "验收条件"
    content = BytesIO()
    document.save(content)
    draft = workspace.project_action(project, "coverage/requirements/document", {
        "name": "登录需求.docx", "content": b64encode(content.getvalue()).decode("ascii"),
    })
    assert draft == {"title": "登录需求", "description": "登录页面应提示必填字段。\n验收条件", "source": "登录需求.docx"}
    entry = {**draft, "id": "REQ-1", "owner": "测试组", "cases": []}
    result = workspace.project_action(project, "coverage/requirements/entry", {"release": "V1.0", "entry": entry})
    assert result["requirements"][0]["description"] == draft["description"]
    assert not workspace.project_action(other, "coverage/query", {"release": "V1.0"})["requirements"]
    with pytest.raises(ValueError, match="已有追溯"):
        workspace.release_action(project, {"action": "delete", "version": "V1.0", "confirmed": True})
    workspace.project_action(project, "coverage/requirements/delete", {"release": "V1.0", "id": "REQ-1", "confirmed": True})
    assert not workspace.release_action(project, {"action": "delete", "version": "V1.0", "confirmed": True})["releases"]


def test_backup_recovers_database_and_attachments_into_copy(tmp_path):
    db = Database(tmp_path / "platform.db")
    project = db.create_project("原工作区")
    asset = tmp_path / "visual-baselines" / "fixture.png"
    asset.parent.mkdir()
    asset.write_bytes(b"fixture-image")
    archive = tmp_path / "backup.zip"
    write_backup(db, archive)
    assert recover_backup(db, archive.read_bytes()) == {"projects": 1, "cases": 0, "runs": 0, "attachments": 1}
    db.rename_project(project, "修改后")
    restored = recover_backup(db, archive.read_bytes(), restore=True)
    recovered = Path(restored["database"])
    assert recovered != db.path and (recovered.parent / "visual-baselines" / "fixture.png").read_bytes() == b"fixture-image"
    assert Database(recovered).list_projects()[0]["name"] == "原工作区"
    assert db.list_projects()[0]["name"] == "修改后"


def test_ci_feedback_tokens_scope_and_replay(tmp_path):
    db = Database(tmp_path / "platform.db")
    project, other = (db.create_project(name) for name in ("项目一", "项目二"))
    token = ci_feedback.configure(db, project, rotate=True)["token"]
    assert ci_feedback.authorized(db, project, "Bearer " + token)
    assert not ci_feedback.authorized(db, other, "Bearer " + token)
    data = {"key": "pipeline:1", "gate": "passed", "passed": 4, "environment": "测试环境"}
    assert ci_feedback.accept(db, project, data)["new"]
    assert not ci_feedback.accept(db, project, data)["new"]
    with pytest.raises(ValueError, match="另一份"):
        ci_feedback.accept(db, project, {**data, "passed": 9})
    assert len(ci_feedback.configure(db, project)["runs"]) == 1
    ci_feedback.configure(db, project, rotate=True)
    assert not ci_feedback.authorized(db, project, "Bearer " + token)


def test_reconciliation_is_read_only_and_scoped(tmp_path):
    db = Database(tmp_path / "platform.db")
    first, second = (db.create_project(name) for name in ("项目一", "项目二"))
    ids = []
    for index, rows in enumerate([[(1, 4.12), (2, 9)], [(1, 4.13), (3, 8)]]):
        path = tmp_path / f"ledger{index}.db"
        with closing(sqlite3.connect(path)) as connection:
            connection.execute("CREATE TABLE ledger(id INTEGER, amount REAL)")
            connection.executemany("INSERT INTO ledger VALUES (?,?)", rows)
            connection.commit()
        ids.append(db.save_db_connection(first, f"测试库{index}", str(path)))
    workspace = Workspace(db)
    params = {"left": ids[0], "right": ids[1], "left_query": "SELECT * FROM ledger", "right_query": "SELECT * FROM ledger",
              "keys": ["id"], "amount_fields": ["amount"], "tolerance": "0.01"}
    initial = workspace.project_action(first, "data-reconcile", params)
    assert initial["counts"] == {"left_only": 1, "right_only": 1, "changed": 0, "matched": 1}
    repeated = workspace.project_action(first, "data-reconcile", {**params, "label": "月末对账"})
    assert repeated["previous"]["id"] == initial["id"]
    assert repeated["previous"]["differences"] == repeated["differences"]
    rows = workspace.project_action(first, "data-reconcile", None)["history"]
    assert [row["label"] for row in rows][:1] == ["月末对账"]
    detail = f"data-reconcile/{repeated['id']}"
    assert workspace.project_action(first, detail, None) == repeated
    with pytest.raises(LookupError):
        workspace.project_action(second, detail, None)
    tight = workspace.project_action(first, "data-reconcile", {**params, "tolerance": "0"})
    assert tight["previous"] is None
    assert tight["differences"][0]["changes"][0]["delta"] == "0.01"
    with pytest.raises(ValueError, match="读"):
        workspace.project_action(second, "data-reconcile", params)
    with pytest.raises(ValueError, match="SELECT"):
        workspace.project_action(first, "data-reconcile", {**params, "left_query": "DELETE FROM ledger"})


def test_reconciliation_gate_tracks_latest_matching_configuration(tmp_path):
    from testpilot.reports.quality_gate import evaluate_gate, project_policy

    db = Database(tmp_path / "testpilot.db")
    project = db.create_project("对账门禁")
    other = db.create_project("隔离")
    workspace = Workspace(db)
    first = db.save_reconciliation(project, "selected", "采购对账", {"counts": {"changed": 2, "left_only": 1, "right_only": 0}})
    workspace.project_action(project, "data-reconcile/gate", {"run_id": first})
    db.save_reconciliation(project, "unrelated", "其他对账", {"counts": {"changed": 0, "left_only": 0, "right_only": 0}})
    with pytest.raises(LookupError):
        workspace.project_action(other, "data-reconcile/gate", {"run_id": first})
    run = {"status": "completed", "planned_total": 1}
    results = [{"status": "passed", "status_code": 200, "elapsed_ms": 10}]
    assert evaluate_gate(run, results, project_policy(db, project))["state"] == "blocked"
    latest = db.save_reconciliation(project, "selected", "采购对账", {"counts": {"changed": 0, "left_only": 0, "right_only": 0}})
    verdict = evaluate_gate(run, results, project_policy(db, project))
    assert verdict["state"] == "passed" and verdict["checks"][-1]["evidence_id"] == latest


def test_offline_contract_presets_and_imported_security_reports_are_scoped(tmp_path):
    from testpilot.reports import validation_tools

    db = Database(tmp_path / "testpilot.db")
    project = db.create_project("验证")
    other = db.create_project("隔离")
    work = Workspace(db)
    schema = {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]}
    work.project_action(project, "contract-check", {"action": "register", "id": "order", "name": "订单", "schema": schema})
    status = work.project_action(project, "contract-check", {"preset": "order", "samples": [{"id": 1}, {"id": "1"}]})
    assert status["passed"] == 1
    assert status["results"][1]["issues"] == [{"path": "/id", "rule": "type"}]
    variants = work.project_action(project, "contract-check", {"action": "boundaries", "preset": "order", "samples": [{"id": 1}]})
    assert variants["samples"] == [{"id": 1}, {}, {"id": None}]
    with pytest.raises(LookupError):
        work.project_action(other, "contract-check", {"preset": "order", "samples": [{}]})
    with pytest.raises(ValueError, match="文档内"):
        work.project_action(project, "contract-check", {"schema": {"$ref": "https://example.invalid/x"}, "samples": [{}]})
    document = {"site": [{"@name": "https://test.example", "alerts": [{"pluginid": "10001",
                 "alert": "示例发现", "riskcode": "3"}]}]}
    data = work.project_action(project, "security-evidence", {"version": "1.0", "report": document})
    item = data["findings"][0]
    assert item["severity"] == "high"
    with pytest.raises(ValueError, match="理由"):
        work.project_action(project, "security-evidence", {"action": "triage", "id": item["id"], "state": "accepted"})
    work.project_action(project, "security-evidence", {"action": "triage", "id": item["id"], "state": "ready", "owner": "QA"})
    updated = work.project_action(project, "security-evidence", {"version": "1.0", "report": document})
    assert updated["findings"][0]["state"] == "open"
    assert work.project_action(other, "security-evidence", None)["findings"] == []
    token = work.project_action(project, "public-api-token", {"rotate": True})["token"]
    assert validation_tools.public_authorized(db, project, "Bearer " + token)
    assert not validation_tools.public_authorized(db, other, "Bearer " + token)


def test_ci_https_destination_keeps_authentication_scoped(monkeypatch):
    from testpilot.reports import ci_feedback

    seen = {}

    class Client:
        def __init__(self, **options):
            assert options["trust_env"] is False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, **options):
            seen.update(url=url, **options)
            return httpx.Response(200, request=httpx.Request("POST", url))

    monkeypatch.setattr(ci_feedback.httpx, "Client", Client)
    monkeypatch.setenv("TESTPILOT_CI_ORIGIN", "https://ci.example.invalid")
    monkeypatch.setenv("TESTPILOT_CI_TOKEN", "fixture-token")
    monkeypatch.setenv("TESTPILOT_CI_RUN_KEY", "fixture")
    ci_feedback.send(1, "test", {"passed": 1}, {"state": "passed"})
    assert seen["url"] == "https://ci.example.invalid/api/ci/projects/1/feedback"
    assert seen["headers"]["Authorization"] == "Bearer fixture-token"
    monkeypatch.setenv("TESTPILOT_CI_ORIGIN", "http://ci.example.invalid")
    with pytest.raises(ValueError, match="HTTPS"):
        ci_feedback.send(1, "test", {}, {"state": "passed"})


def test_project_notifications_share_encrypted_channel(tmp_path, monkeypatch):
    from testpilot import notifications

    db = Database(tmp_path / "platform.db")
    project = db.create_project("通知验收")
    other = db.create_project("隔离")
    workspace = Workspace(db)
    address = "https://notify.example.invalid/hook?token=fixture"
    assert workspace.project_action(project, "notification-channel", {"url": address}) == {"configured": True}
    assert address not in db.get_setting(f"project_notification:{project}")
    assert workspace.project_action(other, "notification-channel", None) == {"configured": False}
    sent = []
    monkeypatch.setattr(notifications, "notify", lambda config, project, summary: sent.append((config, summary)))
    notifications.notify_project(db, project, "通知验收", {"gate": "passed"})
    notifications.notify_project(db, project, "通知验收", {"gate": "blocked", "failed": 0})
    assert sent == [({"kind": "webhook", "url": address}, {"gate": "blocked", "failed": 0})]


def test_seven_day_probe_configuration_is_bounded():
    from testpilot.engines.reliability import PROBE_MAX_SPAN, probe_configuration

    data = {"path": "/health", "mode": "stability", "samples": 169, "interval": 3600}
    _, _, samples, interval = probe_configuration(data)
    assert (samples - 1) * interval == PROBE_MAX_SPAN
    with pytest.raises(ValueError, match="7 天"):
        probe_configuration(data | {"samples": 170})


def test_industrial_read_uses_input_registers_and_archives_values(tmp_path):
    import socketserver
    import struct
    from threading import Thread
    from time import monotonic, sleep

    class Device(socketserver.StreamRequestHandler):
        seen = []

        def handle(self):
            transaction, protocol, size, unit = struct.unpack(">HHHB", self.rfile.read(7))
            function, address, count = struct.unpack(">BHH", self.rfile.read(size - 1))
            self.seen.append((unit, function, address, count))
            response = bytes((4, 4)) + struct.pack(">HH", 10, 20)
            self.wfile.write(struct.pack(">HHHB", transaction, protocol, len(response) + 1, unit) + response)

    db = Database(tmp_path / "testpilot.db")
    workspace = Workspace(db)
    project = db.create_project("工控协议验收")
    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Device) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            workspace.project_action(project, "environment", {"name": "fixture", "base_url": "http://127.0.0.1",
                                                               "authorized": True})
            parameters = {"environment": "fixture", "port": server.server_address[1], "unit": 1,
                          "address": 3, "count": 2, "expected": [10, 20]}
            with pytest.raises(ValueError, match="授权"):
                workspace.project_action(project, "industrial-read", parameters)
            run = workspace.project_action(project, "industrial-read", parameters | {"confirmed": True})["run_id"]
            deadline = monotonic() + 10
            while monotonic() < deadline:
                detail = workspace.project_action(project, f"tasks/{run}", None)
                if detail["task"]["state"] == "completed":
                    break
                sleep(.05)
            result = detail["results"][0]["steps"][0]
            assert result["status"] == "passed" and result["actual"] == [10, 20]
            assert Device.seen == [(1, 4, 3, 2)]
        finally:
            workspace.shutdown()
            server.shutdown()
            thread.join()


def test_editor_and_unified_catalog_preserve_project_and_review_boundaries(tmp_path):
    db = Database(tmp_path / "catalog.db")
    workspace = Workspace(db)
    project = db.create_project("采购")
    other = db.create_project("库存")
    asset = db.add_manual_endpoint(project, {"method": "GET", "path": "/health", "summary": "探活"})
    saved = workspace.project_action(project, f"endpoints/{asset}/save", {"cases": [{"name": "状态核对"}]})
    identifier = saved["ids"][0]
    route = f"cases/{identifier}/editor"
    db.update_case_status(identifier, "confirmed")
    draft = workspace.project_action(project, route, None)["case"]
    assert workspace.project_action(project, route, {**draft, "name": "接口核对"}) == {"id": identifier}
    assert db.get_test_case(project, identifier)["review_status"] == "draft"
    with pytest.raises(LookupError):
        workspace.project_action(other, route, None)
    with pytest.raises(ValueError, match="已关联"):
        workspace.project_action(project, route, {**draft, "request": {**draft["request"], "path": "/changed"}})

    store = UIAutomationStore(db)
    state = store.load()
    state["projects"] = [{"id": "legacy-one", "name": "旧项目"}]
    state["cases"] = [{"id": "historic", "project": "legacy-one", "name": "历史用例"}]
    store.save(state)
    store.bind_project("legacy-one", project)
    db.save_scenario_case(project, "UI 校验", [{"kind": "ui", "action": "goto", "path": "/health"}])
    named = {(item["name"], item["type"]) for item in workspace.project_action(project, "case-catalog", None)["cases"]}
    assert named == {("接口核对", "api"), ("UI 校验", "web"), ("历史用例", "legacy")}
    assert not workspace.project_action(other, "case-catalog", None)["cases"]


def test_release_requires_passing_evidence_and_locks_associations(tmp_path):
    db = Database(tmp_path / "releases.db")
    workspace = Workspace(db)
    project = db.create_project("采购")
    case_id = db.save_test_cases(project, [{"name": "探活"}])[0]
    workspace.project_action(project, "releases", {"action": "create", "version": "v3", "name": "交付", "owner": "QA",
                                                   "environment": "测试环境"})
    progress = {"action": "advance", "version": "v3", "confirmed": True}
    assert workspace.project_action(project, "releases", {**progress, "status": "draft"})["releases"][0]["status"] == "testing"
    with pytest.raises(ValueError, match="需求"):
        workspace.project_action(project, "releases", {**progress, "status": "testing"})
    entry = {"id": "REQ-5", "title": "检测状态", "cases": [f"api:{case_id}"]}
    workspace.project_action(project, "coverage/requirements/entry", {"release": "v3", "entry": entry})
    for status in ("failed", "passed"):
        run_id = db.create_run(project, planned_total=1, environment="测试环境")
        db.save_result(run_id, case_id, {"name": "探活", "status": status, "status_code": 200, "elapsed_ms": 10})
        db.finish_run(run_id, {"environment_version": "v3"})
    release = workspace.project_action(project, "releases", {**progress, "status": "testing"})["releases"][0]
    assert release["status"] == "published" and release["run_id"] == run_id
    with pytest.raises(ValueError, match="锁定"):
        workspace.project_action(project, "coverage/requirements/entry", {"release": "v3", "entry": entry, "edit": True})
    assert workspace.project_action(project, "trends", None)["flaky"][0]["name"] == "探活"


def test_workbench_and_search_use_real_project_records(tmp_path):
    db = Database(tmp_path / "workbench.db")
    workspace = Workspace(db)
    orders = db.create_project("采购")
    warehouse = db.create_project("仓储")
    endpoint = db.add_manual_endpoint(orders, {"method": "GET", "path": "/orders", "summary": "采购单"})
    db.save_scenario_case(orders, "采购单浏览器", [{"kind": "ui", "action": "goto", "path": "/orders"}])
    case = db.save_test_cases(warehouse, [{"name": "仓储用例", "review_status": "draft"}])[0]
    run = db.create_run(warehouse, label="库存回归")
    db.finish_run(db.create_run(orders, label="采购回归"), {"passed": 1})

    data = workspace.workbench()
    assert [item["project_id"] for item in data["recent"]] == [orders, warehouse]
    assert data["recent"][-1]["id"] == run
    assert data["active"] == {warehouse: 1}
    assert data["reviews"] == [{"project_id": warehouse, "project_name": "仓储", "count": 1}]
    assert workspace.project_action(orders, "search", {"query": "get /orders"})["results"][0]["id"] == endpoint
    assert workspace.project_action(orders, "search", {"query": "采购单浏览器"})["results"][0]["kind"] == "web"
    assert not workspace.project_action(orders, "search", {"query": "仓储用例"})["results"]

    workspace.project_action(warehouse, "coverage", {"release": "v1", "create": True})
    entry = {"id": "REQ-1", "title": "仓储需求", "cases": [f"api:{case}"]}
    assert workspace.project_action(warehouse, "coverage/requirements/entry", {
        "release": "v1", "entry": entry,
    })["requirements"][0]["links"][0]["id"] == f"api:{case}"
    with pytest.raises(ValueError, match="条目已变化"):
        workspace.project_action(warehouse, "coverage/requirements/entry", {"release": "v1", "entry": entry})
    assert workspace.project_action(warehouse, "search", {"query": "REQ-1"})["results"][0]["detail"] == "v1"
    with pytest.raises(LookupError):
        workspace.project_action(orders, "coverage/requirements/entry", {"release": "v1", "entry": entry})


def test_account_update_preserves_environment_identity(tmp_path):
    db = Database(tmp_path / "accounts.db")
    project = db.create_project("测试项目")
    workspace = Workspace(db)
    environment = {"name": "集成", "base_url": "http://example.test", "version": "v2", "authorized": True, "create": True}
    workspace.project_action(project, "environment", environment)
    with pytest.raises(ValueError, match="同名环境"):
        workspace.project_action(project, "environment", environment)
    updated = workspace.project_action(project, "environment/accounts", {
        "name": "集成", "variables": {"TEST_PASSWORD": "temporary-example-password"},
    })
    assert updated["version"] == "v2"
    assert updated["base_url"] == "http://example.test"
    assert updated["authorized"]
    assert "temporary-example-password" not in json.dumps(db.list_environments(project))


def test_environment_variables_and_compatibility_matrix_are_isolated(tmp_path):
    db = Database(tmp_path / "workspace.db")
    project, other = db.create_project("采购"), db.create_project("库存")
    workspace = Workspace(db)
    variables = "environment/variables"
    saved = workspace.project_action(project, variables, {
        "environment": "测试环境", "action": "save", "key": "REPORT_TOKEN", "value": "fixture-only", "secret": True,
    })
    assert saved["variables"] == [{"key": "REPORT_TOKEN", "secret": True, "value": None}]
    assert workspace.project_action(other, variables, {"environment": "测试环境"})["variables"] == []
    assert "fixture-only" not in json.dumps(db.list_environments(project))
    target = {"browser": "firefox", "width": 800, "height": 600}
    assert workspace.project_action(project, "compatibility", {"targets": [target]})["targets"] == [target]
    assert workspace.project_action(other, "compatibility", None)["targets"][0]["browser"] == "chromium"
    with pytest.raises(ValueError, match="重复"):
        workspace.project_action(project, "compatibility", {"targets": [target, target]})


def test_due_suite_schedule_claims_once_and_runs_in_project(tmp_path, monkeypatch):
    db = Database(tmp_path / "scheduled.db")
    project, other = db.create_project("采购"), db.create_project("仓储")
    workspace = Workspace(db)
    workspace.project_action(project, "environment", {"name": "测试环境", "base_url": "http://fixture.test", "authorized": True})
    case = db.save_test_cases(project, [{"name": "探活", "review_status": "confirmed",
        "request": {"method": "GET", "path": "/health"}, "assertions": [{"type": "status_code", "expected": 200}]}])[0]
    suite = workspace.project_action(project, "suites", {"name": "冒烟", "api_ids": [case], "scenario_ids": []})["id"]
    route = "suite-schedules"
    rows = workspace.project_action(project, route, {"action": "create", "suite_id": suite, "environment": "测试环境", "interval": 15})
    schedule = rows["schedules"][0]
    assert not schedule["enabled"]
    assert db.claim_due_suite_schedule() is None
    with pytest.raises(LookupError):
        workspace.project_action(other, route, {"action": "toggle", "id": schedule["id"], "enabled": True})
    workspace.project_action(project, route, {"action": "toggle", "id": schedule["id"], "enabled": True})
    with db.connect() as connection:
        connection.execute("UPDATE suite_schedules SET next_run_at=CURRENT_TIMESTAMP WHERE id=?", (schedule["id"],))
    monkeypatch.setattr(httpx, "request", lambda method, url, **kwargs: httpx.Response(200, json={"ok": True}))
    workspace.run_due_suite_schedule()
    with workspace.lock:
        threads = [job[1] for job in workspace.jobs.values()]
    for thread in threads:
        thread.join(10)
    current = workspace.project_action(project, route, None)["schedules"][0]
    assert current["last_run_id"] and current["last_status"] == "completed"
    assert db.claim_due_suite_schedule() is None
    assert not workspace.project_action(other, route, None)["schedules"]


def test_web_workspace_preserves_existing_project_and_runs_saved_cases(tmp_path, monkeypatch):
    db = Database(tmp_path / "existing.db")
    project_id = db.create_project("已有项目")
    db.save_environment(project_id, "测试环境", "http://example.test", {"X-Project": "existing"})
    endpoint_id = db.add_manual_endpoint(project_id, {
        "method": "GET", "path": "/health", "summary": "健康检查",
    })
    workspace = Workspace(db)
    route = f"endpoints/{endpoint_id}"
    payload = {"environment": "测试环境"}
    responses = []

    def request(method, url, **options):
        responses.append((method, url, options["headers"]))
        return httpx.Response(200, json={"status": "healthy"})

    monkeypatch.setattr(httpx, "request", request)
    with pytest.raises(ValueError, match="授权"):
        workspace.project_action(project_id, route + "/send", payload)
    assert not responses

    workspace.project_action(project_id, "environment", {
        "name": "测试环境", "base_url": "http://example.test", "authorized": True,
    })
    assert workspace.overview(project_id)["environments"][0]["authorized"]
    baseline = workspace.project_action(project_id, route, None)
    checks = [{"type": "json_path", "path": "$.status", "expected": "healthy"}]
    sent = workspace.project_action(project_id, route + "/send", {**payload, "assertions": checks})
    assert sent["assertions"][0]["passed"]
    assert responses == [("GET", "http://example.test/health", {"X-Project": "existing"})]

    saved = {"cases": [{"name": "健康检查", "request": baseline["request"], "assertions": checks}]}
    assert workspace.project_action(project_id, route + "/save", saved)["saved"] == 1
    assert workspace.project_action(project_id, route + "/save", saved)["duplicates"] == 1
    case_id = db.list_test_cases(project_id)[0]["id"]
    workspace.project_action(project_id, "cases/confirm", {"ids": [case_id]})
    started = workspace.project_action(project_id, "runs", {**payload, "ids": [case_id]})
    run_id = started["run_id"]
    with workspace.lock:
        job = workspace.jobs.get(run_id)
    if job:
        job[1].join(10)
        assert not job[1].is_alive()
    result = workspace.project_action(project_id, f"runs/{run_id}", None)
    assert result["run"]["summary"]["passed"] == 1
    assert result["results"][0]["assertions"][0]["passed"]
    history = workspace.project_action(project_id, "runs", None)
    assert history["runs"][0]["case_names"] == ["健康检查"]
    report = workspace.report(project_id, history["runs"][0]["report_id"])
    assert json.loads(report.read_text(encoding="utf-8"))["summary"]["passed"] == 1
    task = workspace.project_action(project_id, f"tasks/{run_id}", None)
    assert task["gate"]["state"] == "passed"
    xml = ElementTree.fromstring(workspace.task_junit(project_id, run_id))
    assert xml.attrib["tests"] == "1"
    assert xml.attrib["failures"] == "0"


@pytest.mark.parametrize(("stop_reason", "final_state"), [("cancel", "cancelled"), ("deadline", "timed_out")])
def test_tasks_report_progress_and_stop_without_starting_more_requests(tmp_path, monkeypatch, stop_reason, final_state):
    db = Database(tmp_path / "tasks.db")
    project = db.create_project("接口项目")
    other_project = db.create_project("另一个项目")
    workspace = Workspace(db)
    workspace.project_action(project, "environment", {
        "name": "测试环境", "base_url": "http://example.test", "authorized": True,
    })
    ids = db.save_test_cases(project, [
        {"name": name, "request": {"method": "GET", "path": path}, "review_status": "confirmed"}
        for name, path in (("已完成", "/fast"), ("执行中", "/held"), ("未开始", "/next"))
    ])
    clock = [100.0]
    monkeypatch.setattr(task_control, "monotonic", lambda: clock[0])
    entered, release = Event(), Event()
    requests = []

    def request(method, url, **options):
        requests.append(url)
        assert 0 < options["timeout"] <= 3
        if url.endswith("/held"):
            entered.set()
            assert release.wait(5)
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(httpx, "request", request)
    payload = {"ids": ids, "environment": "测试环境", "environment_version": "v2.1", "timeout_seconds": 3}
    with pytest.raises(ValueError, match="超时"):
        workspace.project_action(project, "tasks", {**payload, "timeout_seconds": True})
    started = workspace.project_action(project, "tasks", payload)
    assert started["schema_version"] == 1
    route = f"tasks/{started['task_id']}"
    try:
        assert entered.wait(5)
        pending = workspace.project_action(project, route, None)
        assert pending["task"]["heartbeat_at"]
        assert pending["task"]["progress"] == {"recorded": 1, "skipped": 0, "total": 3}
        assert pending["results"][0]["steps"][0]["kind"] == "api"
        with pytest.raises(LookupError):
            workspace.project_action(other_project, route, None)
        if stop_reason == "cancel":
            assert workspace.project_action(project, route + "/cancel", {})["state"] == "stopping"
        else:
            clock[0] += 3
        stopping = workspace.project_action(project, route, None)["task"]
        assert stopping["state"] == "stopping"
        assert stopping["stop_reason"] == final_state
        assert not stopping["can_cancel"]
    finally:
        release.set()
        with workspace.lock:
            job = workspace.jobs.get(started["task_id"])
        if job:
            job[1].join(5)
    complete = workspace.project_action(project, route, None)
    assert complete["task"]["state"] == final_state
    assert complete["gate"]["state"] == "pending"
    assert complete["task"]["heartbeat_at"] is None
    assert complete["task"]["environment_version"] == "v2.1"
    assert complete["task"]["progress"] == {"recorded": 3, "skipped": 1, "total": 3}
    assert complete["results"][-1]["status"] == "skipped"
    assert len(requests) == 2
    assert workspace.project_action(project, route + "/cancel", {})["state"] == final_state


def test_project_gate_shares_thresholds_with_cli_and_exports_junit(tmp_path, capsys):
    from testpilot.cli import main

    db = Database(tmp_path / "gate.db")
    project = db.create_project("门禁项目")
    other = db.create_project("其他项目")
    workspace = Workspace(db)
    with db.connect() as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    with pytest.raises(ValueError):
        workspace.project_action(project, "quality-gate", {"min_pass_rate": True, "max_p95_ms": 100})
    workspace.project_action(project, "quality-gate", {"min_pass_rate": 90, "max_p95_ms": 120})
    assert workspace.project_action(other, "quality-gate", None)["policy"]["max_p95_ms"] == 800
    run_id = db.create_run(project, planned_total=2)
    db.save_result(run_id, None, {"name": "快 & <响应>", "status": "passed", "elapsed_ms": 50, "status_code": 200})
    db.save_result(run_id, None, {"name": "慢响应", "status": "passed", "elapsed_ms": 150, "status_code": 200})
    db.finish_run(run_id, {"total": 2, "passed": 2})
    gate = workspace.project_action(project, f"tasks/{run_id}", None)["gate"]
    assert gate["state"] == "blocked"
    assert gate["checks"][1]["actual"] == 150
    xml_file = tmp_path / "junit.xml"
    assert main(["--db", str(db.path), "quality-gate", "--project", str(project), "--run-id", str(run_id),
                 "--junit", str(xml_file)]) == 2
    assert json.loads(capsys.readouterr().out) == gate
    assert ElementTree.parse(xml_file).find("testcase").attrib["name"] == "快 & <响应>"


def test_web_templates_and_batch_delete_remain_project_scoped(tmp_path):
    db = Database(tmp_path / "projects.db")
    project_id = db.create_project("目标项目")
    another = db.create_project("另一个项目")
    ids = db.save_test_cases(another, [{"name": "另一个项目的用例"}])
    workspace = Workspace(db)
    templates = [{"name": "现有数据", "rows": [{"data_id": "sample", "limit": 3}]}]
    assert workspace.project_action(project_id, "templates", {"templates": templates})["templates"] == templates
    assert workspace.project_action(another, "templates", None)["templates"] == []
    with pytest.raises(ValueError, match="有变动"):
        workspace.project_action(project_id, "cases/delete", {"ids": ids, "confirmed": True})
    assert len(db.list_test_cases(another)) == 1
def test_historical_browser_reports_use_archived_check_evidence(tmp_path):
    db = Database(tmp_path / "legacy-reports.db")
    workspace = Workspace(db)
    project = db.create_project("Browser reports")
    second = db.create_project("Other reports")
    for name, checks, metadata, scope in (
        ("visual", {"visual_key": "dashboard"}, {}, project),
        ("accessibility", {"issues": []}, {}, project),
        ("mixed", {"visual_key": "dashboard", "issues": []}, {}, project),
        ("compatibility", {"visual_key": "dashboard"}, {"compatibility": True}, project),
        ("other", {"visual_key": "dashboard"}, {}, second),
    ):
        run = db.create_run(scope, label=name)
        db.save_result(run, None, {"name": name, "status": "passed", "steps": [{"kind": "ui", "status": "passed", **checks}]})
        db.finish_run(run, {"domain": "web", **metadata})
    runs = workspace.project_action(project, "tasks", None)["runs"]
    assert {row["label"]: row["summary"].get("report_kind") for row in runs} == {
        "visual": "visual", "accessibility": "accessibility", "mixed": None, "compatibility": None,
    }
    visual = next(row for row in runs if row["label"] == "visual")
    detail = workspace.project_action(project, f"tasks/{visual['id']}", None)
    assert detail["run"]["summary"]["report_kind"] == "visual"
