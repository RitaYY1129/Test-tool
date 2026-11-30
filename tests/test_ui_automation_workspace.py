from __future__ import annotations

import json
import os
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

import pytest

from testpilot.storage.database import Database
from testpilot.storage.ui_automation import EMPTY_WORKSPACE, UIAutomationStore


_APP = None
_BRIDGES = []


def test_fresh_ui_workspace_has_no_example_project(tmp_path) -> None:
    state = UIAutomationStore(Database(tmp_path / "platform.db")).load()
    assert state == EMPTY_WORKSPACE


def test_recording_uses_current_target_and_project_browser_resources(tmp_path, monkeypatch):
    pytest.importorskip('PySide6')
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtWidgets import QApplication
    from testpilot.ui import ui_automation_workspace as workspace

    global _APP
    _APP = QApplication.instance() or QApplication([])
    assets = tmp_path / 'assets'
    assets.mkdir()
    bridge = workspace.UIAutomationBridge(Database(tmp_path / 'platform.db'))
    _BRIDGES.append(bridge)
    bridge.store.save({**EMPTY_WORKSPACE, 'projects': [{'id': 'sample', 'repo': str(assets),
                                                     'baseUrl': 'http://old.example.test'}],
                       'cases': [{'id': 'UI-RECORD-001', 'project': 'sample', 'path': '/search'}]})
    started = []
    monkeypatch.setattr(workspace.QProcess, 'start', lambda process: started.append(process))
    try:
        reply = json.loads(bridge.start_recording(json.dumps({'project': 'sample', 'case': 'UI-RECORD-001',
                                                             'baseUrl': 'http://127.0.0.1:5010'})))
        assert reply['status'] == 'recording'
        assert started[0].arguments()[-1] == 'http://127.0.0.1:5010/search'
        browsers = Path(workspace.__file__).resolve().parents[3] / '.playwright-browsers'
        if browsers.is_dir():
            assert started[0].processEnvironment().value('PLAYWRIGHT_BROWSERS_PATH') == str(browsers)
    finally:
        bridge._schedule_timer.stop()
        bridge._recording_process = None


def test_ui_workspace_state_survives_reopen(tmp_path) -> None:
    database = Database(tmp_path / "platform.db")
    store = UIAutomationStore(database)
    state = {**EMPTY_WORKSPACE, "projects": [{"id": "sample", "name": "示例项目"}]}
    store.save(state)
    assert UIAutomationStore(database).load()["projects"] == state["projects"]


def test_ui_workbench_runs_selected_browser_case_and_archives_result(tmp_path) -> None:
    pytest.importorskip("PySide6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from testpilot.ui.ui_automation_workspace import UIAutomationBridge

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"<h1>Ready</h1>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        assets = tmp_path / "assets"
        tests = assets / "tests"
        tests.mkdir(parents=True)
        (tests / "test_smoke.py").write_text(
            "import os\nimport pytest\nfrom playwright.sync_api import expect\n"
            "@pytest.mark.parametrize('case_id', ['UI-SMOKE-001'], ids=str)\n"
            "def test_smoke(page, case_id):\n"
            "    page.goto(os.environ['TESTPILOT_UI_BASE_URL'])\n"
            "    expect(page.get_by_role('heading', name='Ready')).to_be_visible()\n",
            encoding="utf-8",
        )
        (assets / "pytest.ini").write_text("[pytest]\nmarkers = ui: browser case\n", encoding="utf-8")
        database = Database(tmp_path / "platform.db")
        bridge = UIAutomationBridge(database)
        _BRIDGES.append(bridge)
        state = {**EMPTY_WORKSPACE,
                 "projects": [{"id": "sample", "name": "示例项目", "repo": str(assets)}],
                 "cases": [{"id": "UI-SMOKE-001", "project": "sample", "risk": "readonly",
                            "assetPath": "tests/test_smoke.py"}]}
        bridge.store.save(state)
        task = {"id": "task_1", "project": "sample",
                "config": {"baseUrl": f"http://127.0.0.1:{server.server_port}/",
                           "entryPath": "/#/login",
                           "env": "本机测试", "timeout": "90", "headless": True},
                "snapshots": state["cases"]}
        global _APP
        _APP = QApplication.instance() or QApplication([])
        updates = []
        bridge.run_updated.connect(lambda raw: updates.append(json.loads(raw)))
        started = json.loads(bridge.start_run(json.dumps(task, ensure_ascii=False)))
        assert "error" not in started, started
        deadline = time.monotonic() + 150
        while not updates and time.monotonic() < deadline:
            _APP.processEvents()
            time.sleep(0.01)
        assert updates, "真实 UI Runner 未返回结果"
        assert updates[0]["status"] == "passed", updates[0].get("message") or updates[0]
        assert updates[0]["snapshots"][0]["result"] == "passed"
        stored = database.get_runner_run(started["platform_id"])
        assert stored["status"] == "passed"
        assert (tmp_path / "ui-runs" / started["run_id"] / "report.html").is_file()
        assert stored["manifest"]["metadata"]["base_url"].endswith("/#/login")
        assert "report.html" in json.loads(bridge.list_artifacts(started["run_id"]))["files"]
        assert json.loads(bridge.compare_run(started["platform_id"]))["baseline"] is None
        assert "1 passed" in json.loads(bridge.read_log(started["run_id"]))["log"]
        script = json.loads(bridge.read_case_script(json.dumps({"project": "sample", "case": "UI-SMOKE-001"})))
        assert "def test_smoke" in script["script"]
        later_manifest = {**stored["manifest"], "run_id": "ui_next_run"}
        later_id = database.create_runner_run(stored["project_id"], stored["runner_id"], later_manifest)
        later_result = {**stored["result"], "run_id": "ui_next_run", "status": "failed",
                        "cases": [{**stored["result"]["cases"][0], "status": "failed"}]}
        database.finish_runner_run(later_id, later_result)
        assert json.loads(bridge.compare_run(later_id))["new_failures"] == ["UI-SMOKE-001"]
    finally:
        if "bridge" in locals():
            bridge._schedule_timer.stop()
        server.shutdown()
        thread.join(timeout=5)


def test_ui_daily_plan_starts_only_once_per_day(tmp_path, monkeypatch) -> None:
    pytest.importorskip("PySide6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from testpilot.ui.ui_automation_workspace import UIAutomationBridge

    global _APP
    _APP = QApplication.instance() or QApplication([])
    database = Database(tmp_path / "platform.db")
    bridge = UIAutomationBridge(database)
    _BRIDGES.append(bridge)
    state = {**EMPTY_WORKSPACE,
             "cases": [{"id": "UI-SCHEDULE-001", "project": "sample", "risk": "readonly"}],
             "plans": [{"id": "plan_1", "project": "sample", "name": "每日冒烟",
                        "caseIds": ["UI-SCHEDULE-001"], "enabled": True,
                        "config": {"time": "00:00"}}]}
    bridge.store.save(state)
    started = []
    monkeypatch.setattr(bridge, "start_run", lambda payload: (started.append(json.loads(payload)) or
                                                      json.dumps({"error": "测试环境尚未就绪"})))
    bridge._run_due_plans()
    bridge._run_due_plans()
    saved = bridge.store.load()
    assert len(started) == 1
    assert len(saved["tasks"]) == 1
    assert saved["tasks"][0]["status"] == "error"
    assert saved["plans"][0]["lastRunDate"]
    bridge._schedule_timer.stop()


def test_steelmill_ui_reads_saved_test_credentials_without_persisting_them(tmp_path) -> None:
    pytest.importorskip("PySide6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from testpilot.common.security import SecretStore
    from testpilot.ui.ui_automation_workspace import UIAutomationBridge

    assets = tmp_path / "assets"
    tests = assets / "tests"
    tests.mkdir(parents=True)
    (tests / "test_login.py").write_text(
        "import os\nimport pytest\n"
        "@pytest.mark.parametrize('case_id', ['UI-AUTH-001'], ids=str)\n"
        "def test_login(case_id):\n"
        "    assert os.environ['STEELMILL_UI_USERNAME'] == 'sample-user'\n"
        "    assert os.environ['STEELMILL_UI_PASSWORD'] == 'sample-pass'\n",
        encoding="utf-8",
    )
    database = Database(tmp_path / "platform.db")
    source_id = database.create_project("SteelMill", "api")
    database.save_project_adapter(source_id, "steelmill", {})
    secret_store = SecretStore(tmp_path / "config" / "master.key")
    database.save_environment(source_id, "测试环境", "http://127.0.0.1:5010", {},
                              secrets_encrypted=secret_store.encrypt_dict(
                                  {"TEST_USERNAME": "sample-user", "TEST_PASSWORD": "sample-pass"}))
    global _APP
    _APP = QApplication.instance() or QApplication([])
    bridge = UIAutomationBridge(database)
    _BRIDGES.append(bridge)
    state = {**EMPTY_WORKSPACE,
             "projects": [{"id": "steelmill_ui", "name": "SteelMill UI", "repo": str(assets)}],
             "cases": [{"id": "UI-AUTH-001", "project": "steelmill_ui", "risk": "readonly",
                        "assetPath": "tests/test_login.py"}]}
    bridge.store.save(state)
    task = {"id": "login_1", "project": "steelmill_ui",
            "config": {"baseUrl": "http://127.0.0.1:5110", "env": "本机 UI 测试",
                       "timeout": "30", "headless": True},
            "snapshots": state["cases"]}
    updates = []
    bridge.run_updated.connect(lambda raw: updates.append(json.loads(raw)))
    started = json.loads(bridge.start_run(json.dumps(task, ensure_ascii=False)))
    assert "error" not in started, started
    deadline = time.monotonic() + 30
    while not updates and time.monotonic() < deadline:
        _APP.processEvents()
        time.sleep(0.01)
    assert updates and updates[0]["status"] == "passed", updates
    manifest = (tmp_path / "ui-runs" / started["run_id"] / "platform-manifest.json").read_text(encoding="utf-8")
    assert "sample-pass" not in manifest
    assert "sample-pass" not in json.dumps(bridge.store.load(), ensure_ascii=False)
    bridge._schedule_timer.stop()


def test_ui_report_history_includes_archived_runner_outside_workspace(tmp_path) -> None:
    pytest.importorskip("PySide6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from testpilot.ui.ui_automation_workspace import UIAutomationBridge

    global _APP
    _APP = QApplication.instance() or QApplication([])
    database = Database(tmp_path / "platform.db")
    bridge = UIAutomationBridge(database)
    _BRIDGES.append(bridge)
    project_id = database.create_project("SteelMill UI 登录", mode="ui_automation")
    bridge.store.save({**EMPTY_WORKSPACE, "projects": [{"id": "steelmill_ui", "name": "SteelMill UI 登录"}]})
    database.save_project_adapter(project_id, "steelmill_ui", {})
    database.save_environment(project_id, "测试环境", "http://example.test", {})
    runner_id = database.save_runner(project_id, "ui-runner", kind="ui")
    artifacts = tmp_path / "external-reports" / "login-001"
    artifacts.mkdir(parents=True)
    (artifacts / "runner.log").write_text("登录断言失败", encoding="utf-8")
    (artifacts / "report.html").write_text("<h1>登录报告</h1>", encoding="utf-8")
    manifest = {"run_id": "login-001", "environment_id": "测试环境",
                "artifacts_dir": str(artifacts), "selection": {"paths": ["tests/test_login.py"]},
                "policy": {"timeout_seconds": 120},
                "metadata": {"kind": "ui", "base_url": "http://example.test/#/login"}}
    platform_id = database.create_runner_run(project_id, runner_id, manifest)
    database.finish_runner_run(platform_id, {
        "status": "failed", "error": "仍停留在登录页",
        "cases": [{"case_id": "UI-AUTH-001", "name": "登录判断", "status": "failed",
                   "error": "仍停留在登录页"}],
        "artifacts": {"root": str(artifacts)},
    })
    try:
        history = json.loads(bridge.list_report_history("steelmill_ui"))["runs"]
        assert len(history) == 1
        assert history[0]["snapshots"][0]["id"] == "UI-AUTH-001"
        assert history[0]["snapshots"][0]["message"] == "仍停留在登录页"
        assert "runner.log" in json.loads(bridge.list_artifacts("login-001"))["files"]
        assert "登录断言失败" in json.loads(bridge.read_log("login-001"))["log"]
    finally:
        bridge._schedule_timer.stop()


def test_ui_batch_delete_keeps_api_project_and_unselected_run(tmp_path) -> None:
    database = Database(tmp_path / "platform.db")
    store = UIAutomationStore(database)
    api_project = database.create_project("接口项目")
    ui_project = database.create_project("UI 项目", mode="ui_automation")
    store.bind_project("ui_one", ui_project)
    runner_id = database.save_runner(ui_project, "ui-runner", kind="ui")
    manifest = {"run_id": "ui-run-1", "environment_id": "测试环境",
                "metadata": {"kind": "ui"}}
    deleted_run = database.create_runner_run(ui_project, runner_id, manifest)
    kept_run = database.create_runner_run(ui_project, runner_id, {**manifest, "run_id": "ui-run-2"})
    for run_id in (deleted_run, kept_run):
        database.finish_runner_run(run_id, {"status": "passed"})
        database.save_evidence_report(ui_project, "UI 报告", "", "",
                                      {"platform_run_id": run_id}, route="ui_automation")
    state = {**EMPTY_WORKSPACE, "projects": [{"id": "ui_one", "name": "UI 项目"}],
             "tasks": [{"id": "task_1", "project": "ui_one", "run_id": "ui-run-1", "status": "passed"},
                       {"id": "task_2", "project": "ui_one", "status": "passed"}]}
    store.save(state)

    result = store.delete_runs("ui_one", ["task_1"], [])
    assert [task["id"] for task in result["tasks"]] == ["task_2"]
    assert database.get_runner_run(deleted_run) is None
    assert database.get_runner_run(kept_run) is not None
    assert [report["id"] for report in database.list_evidence_reports(ui_project)]
    assert len(database.list_evidence_reports(ui_project)) == 1

    result = store.delete_projects(["ui_one"])
    assert result["projects"] == []
    assert result["tasks"] == []
    assert database.get_runner_run(kept_run) is None
    assert {project["id"] for project in database.list_projects()} == {api_project}

    fallback_project = database.create_project("旧版 UI 项目", mode="ui_automation")
    database.save_project_adapter(fallback_project, "ui_legacy", {})
    store.save({**EMPTY_WORKSPACE, "projects": [{"id": "legacy", "name": "旧版 UI 项目"}]})
    store.delete_projects(["legacy"])
    assert {project["id"] for project in database.list_projects()} == {api_project}


def test_ui_project_delete_preserves_legacy_shared_api_records(tmp_path) -> None:
    database = Database(tmp_path / "platform.db")
    store = UIAutomationStore(database)
    project_id = database.create_project("旧版混合项目")
    database.save_project_adapter(project_id, "ui_legacy", {})
    runner_id = database.save_runner(project_id, "shared-runner")
    ui_run = database.create_runner_run(project_id, runner_id, {"run_id": "ui-run", "metadata": {"kind": "ui"}})
    api_run = database.create_runner_run(project_id, runner_id, {"run_id": "api-run", "metadata": {"kind": "api"}})
    database.finish_runner_run(ui_run, {"status": "passed"})
    database.save_evidence_report(project_id, "UI 报告", "", "", {}, route="ui_automation")
    api_report = database.save_evidence_report(project_id, "接口报告", "", "", {}, route="external_runner")
    store.save({**EMPTY_WORKSPACE, "projects": [{"id": "legacy", "name": "旧版 UI"}]})

    store.delete_projects(["legacy"])
    assert database.get_runner_run(ui_run) is None
    assert database.get_runner_run(api_run) is not None
    assert [report["id"] for report in database.list_evidence_reports(project_id)] == [api_report]
    assert database.list_projects()[0]["id"] == project_id


