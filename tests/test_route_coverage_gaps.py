"""补齐此前没有自动化验证的平台路由与 HTTP 端点。

覆盖：web-recording、runner-overview、ci-feedback、accessibility-cases、
erp-cases/database、cases/editor、report-catalog、quality-gate，以及
/system/status、/system/backup、/system/restore、/workbench、
/api/public/v1/.../quality、CI 回流、报告下载、任务产物与 JUnit 导出。
"""

import json
import sqlite3
import threading
from contextlib import contextmanager
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
from xml.etree import ElementTree

import httpx
import pytest

from testpilot.reports import ci_feedback
from testpilot.storage.database import Database
from testpilot.storage.recovery import write_backup
from testpilot.web import Handler, Workspace


@pytest.fixture
def platform(tmp_path):
    db = Database(tmp_path / "platform.db")
    workspace = Workspace(db)
    project = workspace.create_project({"name": "缺口验证"})["id"]
    return db, workspace, project, tmp_path


@contextmanager
def serving(workspace, tmp_path):
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(Handler, workspace=workspace, assets=tmp_path)
    )
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        worker.join(5)


def test_web_recording_guards_authorization_and_ui_address(platform):
    db, workspace, project, _ = platform
    assert workspace.project_action(project, "web-recording", None) == {"state": "idle", "steps": []}
    with pytest.raises(ValueError, match="授权"):
        workspace.project_action(project, "web-recording", {"action": "start", "environment": "测试环境"})
    db.set_setting(f"environment_authorized:{project}:测试环境", "1")
    with pytest.raises(ValueError, match="UI 客户端地址"):
        workspace.project_action(project, "web-recording", {"action": "start", "environment": "测试环境"})
    assert workspace.project_action(project, "web-recording", {"action": "stop"})["state"] == "idle"


def test_runner_overview_reports_registered_runners_and_runs(platform):
    db, workspace, project, _ = platform
    assert workspace.project_action(project, "runner-overview", None) == {"runners": [], "runs": []}
    runner_id = db.save_runner(project, "steelmill-runner", kind="external", version="2.1.0")
    run_id = db.create_runner_run(project, runner_id, {"run_id": "external-7"})
    overview = workspace.project_action(project, "runner-overview", None)
    runner, = overview["runners"]
    assert (runner["name"], runner["kind"], runner["version"]) == ("steelmill-runner", "external", "2.1.0")
    assert runner["enabled"] is True
    queued, = overview["runs"]
    assert queued["run_key"] == "external-7" and queued["runner_name"] == "steelmill-runner"
    assert queued["status"] == "queued" and queued["finished_at"] is None
    db.start_runner_run(run_id)
    db.finish_runner_run(run_id, {"status": "completed"})
    completed, = workspace.project_action(project, "runner-overview", None)["runs"]
    assert completed["status"] == "completed" and completed["finished_at"]


def test_ci_feedback_route_and_http_acceptance(platform):
    db, workspace, project, tmp_path = platform
    assert workspace.project_action(project, "ci-feedback", None) == {"configured": False, "runs": []}
    with pytest.raises(ValueError, match="确认生成新的 CI 令牌"):
        workspace.project_action(project, "ci-feedback", {"rotate": False})
    token = workspace.project_action(project, "ci-feedback", {"rotate": True})["token"]
    assert ci_feedback.authorized(db, project, "Bearer " + token)

    payload = {"key": "ci:build-1", "environment": "测试环境", "version": "v1",
               "passed": 3, "failed": 0, "error": 0, "skipped": 1, "gate": "passed"}
    with serving(workspace, tmp_path) as url, httpx.Client(trust_env=False) as client:
        denied = client.post(f"{url}/api/ci/projects/{project}/feedback", json=payload)
        assert denied.status_code == 401
        malformed = client.post(
            f"{url}/api/ci/projects/{project}/feedback", content=b"{}",
            headers={"Content-Type": "text/plain", "Authorization": "Bearer " + token},
        )
        assert malformed.status_code == 400
        invalid = client.post(
            f"{url}/api/ci/projects/{project}/feedback",
            json={**payload, "gate": "bogus"}, headers={"Authorization": "Bearer " + token},
        )
        assert invalid.status_code == 400
        accepted = client.post(
            f"{url}/api/ci/projects/{project}/feedback",
            json=payload, headers={"Authorization": "Bearer " + token},
        )
        assert accepted.status_code == 200
        assert accepted.json() == {"received": True, "new": True}
        duplicate = client.post(
            f"{url}/api/ci/projects/{project}/feedback",
            json=payload, headers={"Authorization": "Bearer " + token},
        )
        assert duplicate.json() == {"received": True, "new": False}
    runs = workspace.project_action(project, "ci-feedback", None)["runs"]
    assert runs[0]["key"] == "ci:build-1" and runs[0]["gate"] == "passed"


def test_accessibility_cases_filters_web_scenarios_with_scan_step(platform):
    _, workspace, project, _ = platform
    scan_steps = [
        {"kind": "ui", "action": "goto", "name": "打开页面", "path": "/"},
        {"kind": "ui", "action": "accessibility", "name": "语义扫描"},
    ]
    case_id = workspace.project_action(project, "scenarios", {"name": "语义扫描", "steps": scan_steps})["id"]
    workspace.project_action(project, "scenarios", {
        "name": "仅导航", "steps": [{"kind": "ui", "action": "goto", "name": "打开页面", "path": "/"}],
    })
    cases = workspace.project_action(project, "accessibility-cases", None)["cases"]
    assert cases == [{"id": case_id, "name": "语义扫描"}]


def test_erp_database_registration_validates_sqlite_file(platform):
    db, workspace, project, tmp_path = platform
    business = tmp_path / "business.sqlite"
    with sqlite3.connect(business) as connection:
        connection.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY)")
    result = workspace.project_action(project, "erp-cases/database", {"name": "订单库", "path": str(business)})
    connections = db.list_db_connections(project)
    assert result["id"] == connections[0]["id"] and connections[0]["read_only"] == True
    with pytest.raises(ValueError, match="同名数据库"):
        workspace.project_action(project, "erp-cases/database", {"name": "订单库", "path": str(business)})
    with pytest.raises(ValueError, match="独立的 SQLite 测试数据库文件"):
        workspace.project_action(project, "erp-cases/database", {"name": "缺失库", "path": str(tmp_path / "none.db")})
    with pytest.raises(ValueError, match="独立的 SQLite 测试数据库文件"):
        workspace.project_action(project, "erp-cases/database", {"name": "平台库", "path": str(db.path)})
    text = tmp_path / "notes.txt"
    text.write_text("not a database", encoding="utf-8")
    with pytest.raises(ValueError, match="不是可读的 SQLite 数据库"):
        workspace.project_action(project, "erp-cases/database", {"name": "文本库", "path": str(text)})


def test_api_case_editor_creates_updates_and_validates(platform):
    db, workspace, project, _ = platform
    definition = {
        "name": "注册失败", "priority": "P1",
        "request": {"method": "POST", "path": "/register", "body": {"email": "user@example.test"}},
        "assertions": [{"type": "status_code", "expected": 400}],
    }
    case_id = workspace.project_action(project, "cases/editor", definition)["id"]
    row = db.get_test_case(project, case_id)
    assert row["review_status"] == "draft" and row["priority"] == "P1"
    assert json.loads(row["definition_json"])["risk"] == "high"
    fetched = workspace.project_action(project, f"cases/{case_id}", None)["case"]
    assert fetched["name"] == "注册失败"
    editor = workspace.project_action(project, f"cases/{case_id}/editor", None)["case"]
    assert (editor["name"], editor["priority"]) == ("注册失败", "P1")
    workspace.project_action(project, f"cases/{case_id}/editor", {
        **definition, "name": "注册失败（主链路）", "priority": "P0",
    })
    assert db.get_test_case(project, case_id)["priority"] == "P0"
    with pytest.raises(ValueError, match="有效优先级"):
        workspace.project_action(project, "cases/editor", {**definition, "priority": "P4"})
    with pytest.raises(LookupError, match="用例不存在"):
        workspace.project_action(project, "cases/99999/editor", definition)


def test_report_catalog_collects_workflow_evidence_and_runner(platform):
    db, workspace, project, tmp_path = platform
    assert workspace.project_action(project, "report-catalog", None) == {"reports": []}

    workflow_id = db.save_workflow(project, "下单流程", {
        "review_status": "confirmed",
        "steps": [{"kind": "http", "name": "下单", "request": {"method": "POST", "path": "/orders"}}],
    })
    workflow_run_id = db.create_workflow_run(project, workflow_id)
    db.finish_workflow_run(workflow_run_id, "completed", {"status": "completed"})
    db.save_workflow_report(workflow_run_id, str(tmp_path / "w.html"), str(tmp_path / "w.json"),
                            environment="测试环境")
    evidence_id = db.save_evidence_report(
        project, "可访问性报告", str(tmp_path / "e.html"), str(tmp_path / "e.json"),
        {"title": "门户可访问性", "status": "failed"}, environment="测试环境",
    )
    runner_id = db.save_runner(project, "external-runner")
    external_run = db.create_runner_run(project, runner_id, {"run_id": "run-9"})
    db.finish_runner_run(external_run, {"status": "completed"})
    ui_run = db.create_runner_run(project, runner_id, {"run_id": "ui-1", "metadata": {"kind": "ui"}})
    db.finish_runner_run(ui_run, {"status": "passed"})

    rows = workspace.project_action(project, "report-catalog", None)["reports"]
    reports = {row["source"]: row for row in rows}
    assert reports["workflow"]["title"] == "下单流程" and reports["workflow"]["status"] == "completed"
    assert reports["workflow"]["downloadable"] is True and reports["workflow"]["id"] > 0
    assert reports["evidence"]["title"] == "门户可访问性" and reports["evidence"]["status"] == "failed"
    assert reports["evidence"]["id"] == evidence_id
    runner_entries = [row for row in rows if row["source"] == "runner"]
    assert {row["type"] for row in runner_entries} == {"外部 Runner 报告", "UI 自动化报告"}
    assert all(row["downloadable"] for row in runner_entries)


def test_quality_gate_policy_round_trip(platform):
    _, workspace, project, _ = platform
    default = workspace.project_action(project, "quality-gate", None)["policy"]
    assert default["min_pass_rate"] == 98 and default["max_p95_ms"] == 800
    policy = {"min_pass_rate": 90, "max_p95_ms": 1200, "max_accessibility_issues": 5}
    assert workspace.project_action(project, "quality-gate", policy) == {"policy": policy}
    assert workspace.project_action(project, "quality-gate", None)["policy"] == policy
    with pytest.raises(ValueError, match="通过率"):
        workspace.project_action(project, "quality-gate", {**policy, "min_pass_rate": 101})
    with pytest.raises(ValueError, match="无障碍"):
        workspace.project_action(project, "quality-gate", {**policy, "max_accessibility_issues": 200})


def test_system_status_endpoint_and_request_guards(platform):
    _, workspace, project, tmp_path = platform
    db_path = tmp_path / "platform.db"
    with serving(workspace, tmp_path) as url, httpx.Client(trust_env=False) as client:
        status = client.get(f"{url}/api/system/status")
        assert status.status_code == 200
        body = status.json()
        assert body["engine_url"] == url
        assert body["storage"]["database"] == str(db_path.resolve())
        assert client.get(f"{url}/api/system/status", headers={"Host": "evil.example"}).status_code == 403
        assert client.get(f"{url}/api/system/status", headers={"Origin": "http://evil.example"}).status_code == 403


def test_system_backup_downloads_valid_zip(platform):
    _, workspace, project, tmp_path = platform
    with serving(workspace, tmp_path) as url, httpx.Client(trust_env=False) as client:
        backup = client.get(f"{url}/api/system/backup")
        assert backup.status_code == 200
        assert backup.headers["content-type"] == "application/zip"
        assert "attachment" in backup.headers["content-disposition"]
        assert backup.content.startswith(b"PK")


def test_system_restore_preview_recovers_and_rejects_bad_uploads(platform):
    db, workspace, project, tmp_path = platform
    archive = tmp_path / "backup.zip"
    write_backup(db, archive)
    content = archive.read_bytes()
    headers = {"X-TestPilot-Request": "1", "Content-Type": "application/zip"}
    with serving(workspace, tmp_path) as url, httpx.Client(trust_env=False) as client:
        preview = client.post(
            f"{url}/api/system/restore", content=content,
            headers={**headers, "X-TestPilot-Backup-Action": "preview"},
        )
        assert preview.status_code == 200
        summary = preview.json()
        assert summary["projects"] == 1 and summary["cases"] == 0 and summary["runs"] == 0
        assert client.post(f"{url}/api/system/restore", content=b"not a zip", headers=headers).status_code == 400
        assert client.post(
            f"{url}/api/system/restore", content=content, headers={
                **headers, "X-TestPilot-Backup-Action": "unsupported",
            },
        ).status_code == 400
        assert client.post(
            f"{url}/api/system/restore", content=content,
            headers={"X-TestPilot-Request": "1", "Content-Type": "application/json",
                     "X-TestPilot-Backup-Action": "preview"},
        ).status_code == 400
        restored = client.post(
            f"{url}/api/system/restore", content=content,
            headers={**headers, "X-TestPilot-Backup-Action": "restore"},
        )
        assert restored.status_code == 200
        assert Path(restored.json()["database"]).is_file()


def test_workbench_endpoint_serves_aggregate(platform):
    db, workspace, project, tmp_path = platform
    run_id = db.create_run(project, label="工作台回归", environment="测试环境")
    db.finish_run(run_id, {"total": 0, "passed": 0}, status="failed")
    with serving(workspace, tmp_path) as url, httpx.Client(trust_env=False) as client:
        body = client.get(f"{url}/api/workbench").raise_for_status().json()
        assert body["recent"][0]["project_id"] == project
        assert body["recent"][0]["label"] == "工作台回归"


def test_public_quality_endpoint_enforces_project_token(platform):
    db, workspace, project, tmp_path = platform
    other = db.create_project("另一项目")
    token = workspace.project_action(project, "public-api-token", {"rotate": True})["token"]
    with serving(workspace, tmp_path) as url, httpx.Client(trust_env=False) as client:
        assert client.get(f"{url}/api/public/v1/projects/{project}/quality").status_code == 401
        assert client.get(
            f"{url}/api/public/v1/projects/{other}/quality",
            headers={"Authorization": "Bearer " + token},
        ).status_code == 401
        summary = client.get(
            f"{url}/api/public/v1/projects/{project}/quality",
            headers={"Authorization": "Bearer " + token},
        )
        assert summary.status_code == 200
        assert set(summary.json()) == {"contract", "reconciliation", "security"}


def test_report_download_routes_serve_expected_files(platform):
    db, workspace, project, tmp_path = platform
    reports = tmp_path / "reports"
    reports.mkdir()
    run_id = db.create_run(project, label="下载回归")
    api_json = reports / "api.json"
    api_json.write_text(json.dumps({"summary": "ok"}), encoding="utf-8")
    db.save_report(run_id, str(reports / "api.html"), str(api_json))
    report_id = db.list_reports(project)[0]["id"]

    workflow_id = db.save_workflow(project, "流程下载", {"steps": []})
    workflow_run_id = db.create_workflow_run(project, workflow_id)
    db.finish_workflow_run(workflow_run_id, "completed", {"status": "completed"})
    workflow_json = reports / "workflow.json"
    workflow_json.write_text('{"kind": "workflow"}', encoding="utf-8")
    db.save_workflow_report(workflow_run_id, str(reports / "w.html"), str(workflow_json))
    workflow_report_id = db.list_workflow_reports(project)[0]["id"]

    runner_id = db.save_runner(project, "report-runner")
    runner_run_id = db.create_runner_run(project, runner_id, {"run_id": "report-1"})
    db.finish_runner_run(runner_run_id, {"status": "completed"})

    with serving(workspace, tmp_path) as url, httpx.Client(trust_env=False) as client:
        api = client.get(f"{url}/api/projects/{project}/reports/{report_id}")
        assert api.status_code == 200 and api.json() == {"summary": "ok"}
        assert api.headers["content-type"] == "application/json"
        assert f"report-{report_id}.json" in api.headers["content-disposition"]
        assert client.get(f"{url}/api/projects/{project}/reports/99999").status_code == 404
        workflow = client.get(f"{url}/api/projects/{project}/reports/workflow/{workflow_report_id}")
        assert workflow.status_code == 200 and workflow.json() == {"kind": "workflow"}
        runner = client.get(f"{url}/api/projects/{project}/reports/runner/{runner_run_id}")
        assert runner.status_code == 200 and runner.json()["status"] == "completed"
        assert client.get(f"{url}/api/projects/{project + 1}/reports/runner/{runner_run_id}").status_code == 404


def test_task_artifact_and_junit_routes(platform):
    db, workspace, project, tmp_path = platform
    run_id = db.create_run(project, label="产物回归")
    db.save_result(run_id, None, {"name": "登录", "status": "passed", "elapsed_ms": 5})
    db.finish_run(run_id, {"total": 1, "passed": 1})
    artifact = tmp_path / "reports" / "task-artifacts" / str(run_id) / "target-1-visual-1-diff.png"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"\x89PNG\r\n\x1a\nfailsafe-image")
    running = db.create_run(project, label="仍在运行")

    with serving(workspace, tmp_path) as url, httpx.Client(trust_env=False) as client:
        shot = client.get(f"{url}/api/projects/{project}/tasks/{run_id}/artifacts/target-1-visual-1-diff.png")
        assert shot.status_code == 200 and shot.headers["content-type"] == "image/png"
        assert shot.content == artifact.read_bytes()
        inline = client.get(f"{url}/api/projects/{project}/tasks/{run_id}/artifacts/target-1-visual-1-diff.png?preview=1")
        assert inline.status_code == 200 and "content-disposition" not in inline.headers
        assert client.get(
            f"{url}/api/projects/{project}/tasks/{run_id}/artifacts/shot.exe",
        ).status_code == 404
        junit = client.get(f"{url}/api/projects/{project}/tasks/{run_id}/junit")
        assert junit.status_code == 200 and junit.headers["content-type"] == "application/xml"
        suite = ElementTree.fromstring(junit.content)
        assert suite.tag == "testsuite" and suite.get("tests") == "1" and suite.get("failures") == "0"
        pending = client.get(f"{url}/api/projects/{project}/tasks/{running}/junit")
        assert pending.status_code == 400 and "等待任务结束" in pending.json()["error"]
