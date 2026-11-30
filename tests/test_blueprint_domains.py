import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import httpx

from testpilot.engines.browser_checks import browser_targets
from testpilot.engines.openapi_mock import OpenApiMock
from testpilot.storage.database import Database
from testpilot.storage.ui_automation import UIAutomationStore
from testpilot.web import Workspace


def wait_for_task(workspace, project, payload, *, wait_timeout=90):
    run = workspace.project_action(project, "tasks", payload)["task_id"]
    with workspace.lock:
        job = workspace.jobs.get(run)
    if job:
        job[1].join(wait_timeout)
        assert not job[1].is_alive()
    return workspace.project_action(project, f"tasks/{run}", None)


@pytest.mark.skipif(os.getenv("TESTPILOT_RECORDING_TEST") != "1", reason="requires installed Chromium")
def test_recorded_actions_generate_and_replay_individual_data_rows(tmp_path):
    from playwright.sync_api import sync_playwright
    from testpilot.engines.recording import Recorder
    from testpilot.engines.scenario import validate_locator

    page_html = (b'<input name="part" id="el-id-100-1"><input type="password" id="password"><output></output>'
                 b'<button id="save" onclick="fetch(\'/seen?\'+document.querySelector(\'input\').value)'
                 b'.then(()=>document.querySelector(\'output\').textContent=\'Saved\')">Save</button>')
    seen = []

    class Target(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/seen?"):
                seen.append(self.path.partition("?")[2])
                self.send_response(204)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(page_html)

        def log_message(self, *_):
            pass

    db = Database(tmp_path / "recorded.db")
    workspace = Workspace(db)
    project = db.create_project("UI recording")
    with ThreadingHTTPServer(("127.0.0.1", 0), Target) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            origin = f"http://127.0.0.1:{server.server_port}"
            recorder = Recorder(project, origin, "/", validate_locator, retain_inputs=True)
            with sync_playwright() as playwright, playwright.chromium.launch() as browser:
                context = browser.new_context()
                context.expose_binding("testpilotCapture", recorder._capture)
                context.add_init_script(recorder.init_script)
                page = context.new_page()
                page.goto(origin)
                page.locator('input[name="part"]').press_sequentially("PART-008")
                page.locator("#password").fill("isolated-secret")
                with page.expect_response(lambda response: "/seen?" in response.url):
                    page.locator("#save").click()
                page.reload()
                page.evaluate("() => window.testpilotCapture('flush', null)")

            steps = recorder.snapshot()["steps"]
            assert [step["action"] for step in steps] == ["goto", "fill", "fill", "click", "reload"]
            assert steps[1]["value"] == "PART-008" and steps[1]["locator"]["value"] == 'input[name="part"]'
            assert steps[2]["value"] == "${TEST_PASSWORD}"
            assert "isolated-secret" not in json.dumps(steps)
            generated = workspace.project_action(project, "web-cases/data-variants", {"count": 3, "fields": [steps[1]]})
            steps[1]["data_variants"] = generated["variants"][0]
            assert steps[1]["data_variants"] == ["PART-009", "PART-010"]
            steps.insert(-1, {"kind": "ui", "action": "expect_text", "name": "已保存",
                              "locator": {"by": "css", "value": "output"}, "value": "Saved"})
            workspace.project_action(project, "environment", {"name": "local", "base_url": origin, "authorized": True,
                                                              "variables": {"TEST_PASSWORD": "isolated-secret"}})
            case_id = workspace.project_action(project, "web-cases", {"name": "录制测试", "steps": steps})["id"]
            saved = workspace.project_action(project, f"web-cases/{case_id}", None)
            assert saved["steps"] == steps
            result = wait_for_task(workspace, project, {"kind": "scenario", "scenario_id": case_id,
                                                       "environment": "local", "allow_write": True}, wait_timeout=180)
            assert [(item["data_row"], item["status"]) for item in result["results"]] == [(1, "passed"), (2, "passed"), (3, "passed")], result["results"]
            assert seen == ["PART-008", "PART-008", "PART-009", "PART-010"]
            assert all(item["steps"][-1]["action"] == "reload" for item in result["results"])
            assert db.list_reports(project)[0]["report_type"] == "UI 自动化报告"
        finally:
            server.shutdown()
            worker.join(5)


def test_coverage_uses_real_run_evidence_and_distinguishes_releases(tmp_path):
    db = Database(tmp_path / "project.db")
    workspace = Workspace(db)
    project = db.create_project("release tracking")
    workspace.project_action(project, "import", {"name": "openapi.json", "content": json.dumps({
        "openapi": "3.0.0", "info": {"title": "Orders", "version": "1"},
        "paths": {"/orders/{id}": {"get": {"responses": {"200": {"description": "ok"}}}},
                  "/ledger": {"get": {"responses": {"200": {"description": "ok"}}}}},
    })})
    case_id = db.save_test_cases(project, [{"name": "Inspect order"}])[0]
    scenario = db.save_scenario_case(project, "Browser check", [])
    for version in ("v1", "v2"):
        run = db.create_run(project, planned_total=1)
        db.save_result(run, case_id, {"name": "Inspect order", "status": "failed", "status_code": 500,
                                      "request": {"method": "GET", "path": "/orders/44"},
                                      "assertions": [{"type": "status_code", "passed": False}]})
        db.finish_run(run, {"environment_version": version})
    browser_run = db.create_run(project, planned_total=1)
    db.save_result(browser_run, None, {"name": "Browser check", "status": "passed",
                                      "steps": [{"status": "passed", "page_path": "/orders"}]})
    db.finish_run(browser_run, {"environment_version": "v2", "scenario_id": scenario})
    v2 = workspace.project_action(project, "coverage", {
        "release": "v2",
        "requirements": [{"id": "ORD-1", "title": "Inspect order", "cases": [f"api:{case_id}"]},
                         {"id": "ORD-2", "title": "Export ledger", "owner": "QA"}],
        "pages": [{"id": "Page1", "title": "Orders list", "path": "/orders"}],
        "defects": [{"id": "BUG-1", "title": "Render failure", "cases": [f"scenario:{scenario}"]}],
        "coverage_report": {"format": "jacoco", "content": '<report><counter type="LINE" missed="2" covered="8"/></report>'},
    })
    assert [metric["percent"] for metric in v2["metrics"].values()] == [50, 50, 100, 80]
    assert v2["combined_percent"] == 67
    assert v2["requirements"][0]["links"][0]["latest"]["status"] == "failed"
    assert v2["defects"][0]["links"][0]["latest"]["run_id"] == browser_run
    assert v2["untested_endpoints"] == [{"method": "GET", "path": "/ledger"}]
    assert v2["uncovered_requirements"][0]["owner"] == "QA"
    assert v2["failure_clusters"][0]["count"] == 1
    assert workspace.project_action(project, "coverage", None)["failure_clusters"][0]["count"] == 2
    with pytest.raises(ValueError, match="不存在"):
        workspace.project_action(project, "coverage", {
            "release": "v3", "requirements": [{"id": "ORD-3", "title": "Cross project", "cases": ["api:9876"]}],
        })


def test_financial_reconciliation_and_interlock_simulation(tmp_path):
    db = Database(tmp_path / "app.db")
    project = db.create_project("domain checks")
    workspace = Workspace(db)
    workspace.project_action(project, "environment", {"name": "isolated", "base_url": "http://127.0.0.1:1",
                                                     "authorized": True, "version": "v3", "owner": "QA"})
    target = Database(tmp_path / "fixture.sqlite")
    with target.connect() as connection:
        connection.execute("CREATE TABLE ledger(amount TEXT)")
        connection.execute("INSERT INTO ledger VALUES('10.02')")
    database_id = db.save_db_connection(project, "isolated ledger", str(target.path))
    case_id = workspace.project_action(project, "scenarios", {"name": "Mixed verification", "steps": [
        {"kind": "sql", "name": "Reconcile ledger", "query": "SELECT amount FROM ledger",
         "decimal": {"expected": "10.00", "tolerance": "0.02"}},
        {"kind": "simulation", "name": "Verify power loss", "required_signals": ["gate", "ready"], "frames": [
            {"at_ms": 0, "signals": {"gate": True, "ready": True}, "expect_enabled": True},
            {"at_ms": 100, "signals": {"powered": False}, "expect_enabled": False},
            {"at_ms": 200, "signals": {"powered": True}, "expect_enabled": False},
            {"at_ms": 300, "signals": {"gate": True, "ready": True}, "expect_enabled": True},
        ]},
    ]})["id"]
    result = wait_for_task(workspace, project, {"kind": "scenario", "scenario_id": case_id,
                           "database_id": database_id, "environment": "isolated"})
    assert result["task"]["environment_version"] == "v3"
    assert result["results"][0]["status"] == "passed"
    assert result["results"][0]["steps"][0]["difference"] == "0.02"
    assert [frame["enabled"] for frame in result["results"][0]["steps"][1]["frames"]] == [True, False, False, True]
    with pytest.raises(ValueError, match="重复"):
        browser_targets([{"browser": "webkit", "width": 800, "height": 600}] * 2)


def test_openapi_mock_prefers_exact_routes_and_uses_examples(tmp_path):
    db = Database(tmp_path / "mock.db")
    project = db.create_project("Mock")
    Workspace(db).project_action(project, "import", {"name": "openapi.json", "content": json.dumps({
        "openapi": "3.0.0", "info": {"title": "Mock", "version": "1"},
        "paths": {
            "/orders/{id}": {"get": {"responses": {"200": {"description": "ok", "content": {
                "application/json": {"schema": {"type": "object", "properties": {"amount": {"type": "integer"}}}},
            }}}}},
            "/orders/current": {"get": {"responses": {"200": {"description": "ok", "content": {
                "application/json": {"example": {"id": "latest"}},
            }}}}},
        },
    })})
    mock = OpenApiMock(db.list_endpoints(project))
    assert mock.response("GET", "/orders/current") == (200, {"id": "latest"})
    assert mock.response("GET", "/orders/42") == (200, {"amount": 0})
    assert mock.response("DELETE", "/orders/42")[0] == 404


def test_module_catalogs_and_template_factory_are_project_scoped(tmp_path):
    db = Database(tmp_path / "workspace.db")
    workspace = Workspace(db)
    first = db.create_project("First")
    other = db.create_project("Other")
    web = workspace.project_action(first, "web-cases", {"name": "Portal", "steps": [
        {"kind": "ui", "name": "Verify title", "action": "expect_title", "value": "Portal"},
    ]})["id"]
    assert workspace.project_action(first, "web-cases", None)["cases"][0]["step_count"] == 1
    assert workspace.project_action(first, "erp-cases", None)["cases"] == []
    assert workspace.project_action(other, "web-cases", None)["cases"] == []
    with pytest.raises(LookupError):
        workspace.project_action(other, f"web-cases/{web}", None)
    with pytest.raises(LookupError):
        workspace.project_action(other, f"web-cases/{web}/delete", {"confirmed": True})
    with pytest.raises(ValueError, match="不一致"):
        workspace.project_action(first, "erp-cases", {"name": "Wrong category",
                                 "steps": [{"kind": "ui", "name": "Open", "action": "goto", "path": "/"}]})
    with pytest.raises(ValueError, match="GET"):
        workspace.project_action(first, "performance-cases", {"name": "Write route", "steps": [
            {"kind": "performance", "name": "Write", "request": {"method": "POST", "path": "/"},
             "samples": 5, "max_p95_ms": 200},
        ]})
    data = {"preset": "orders", "count": 3, "seed": "release"}
    rows = workspace.project_action(first, "data-factory", {**data, "save_as": "Orders"})["rows"]
    assert workspace.project_action(first, "data-factory", data)["rows"] == rows
    assert workspace.project_action(other, "data-factory", data)["rows"] != rows
    assert workspace.overview(other)["templates"] == []
    assert workspace.overview(first)["templates"] == ["Orders"]
    assert workspace.project_action(first, "project-settings", {"name": "Renamed"})["name"] == "Renamed"
    assert workspace.project(other)["name"] == "Other"

    ui = UIAutomationStore(db)
    store = ui.load()
    store["projects"] = [{"id": "one", "name": "Old assets"}]
    store["cases"] = [{"id": "UI-QA-001", "name": "Old test", "project": "one", "path": "/",
                       "stepsJson": [{"action": "expect_visible", "by": "testid", "value": "ready"}]}]
    ui.save(store)
    imported = workspace.project_action(first, "web-cases/legacy", {"project": "one", "case_id": "UI-QA-001"})
    assert [step["action"] for step in imported["steps"]] == ["goto", "expect_visible"]
    assert len(workspace.project_action(first, "web-cases", None)["cases"]) == 1
    recording = workspace.project_action(first, "web-cases/codegen", {
        "path": "/login", "source": 'page.get_by_label("Password").fill("must-not-copy")\n'
        'page.get_by_role("button", name="Log in").click()',
    })
    assert [step["action"] for step in recording["steps"]] == ["goto", "fill", "click"]
    assert recording["steps"][1]["value"] == "${TEST_PASSWORD}"
    assert recording["warnings"] and "must-not-copy" not in json.dumps(recording)


def test_suite_preserves_scope_and_aggregates_mixed_results(tmp_path, monkeypatch, capsys):
    from testpilot.cli import main

    db = Database(tmp_path / "suite.db")
    workspace = Workspace(db)
    project, other = db.create_project("Suite"), db.create_project("Other")
    workspace.project_action(project, "environment", {
        "name": "Isolated", "base_url": "http://example.test", "authorized": True, "version": "release-1",
    })
    api_case = db.save_test_cases(project, [{"name": "health", "review_status": "confirmed",
                                          "request": {"method": "GET", "path": "/health"}}])[0]
    case = db.save_scenario_case(project, "Check interlock", [{
        "kind": "simulation", "name": "Expected power off", "required_signals": ["ready"],
        "frames": [{"at_ms": 0, "signals": {"powered": False}, "expect_enabled": True}],
    }])
    invalid = db.save_scenario_case(other, "Wrong project", [])
    with pytest.raises(ValueError, match="不存在"):
        workspace.project_action(project, "suites", {"name": "Incorrect", "scenario_ids": [invalid]})
    suite = workspace.project_action(project, "suites", {"name": "Combined regression",
                                    "api_ids": [api_case], "scenario_ids": [case]})["id"]
    with pytest.raises(LookupError):
        workspace.project_action(other, f"suites/{suite}/delete", {"confirmed": True})
    monkeypatch.setattr(httpx, "request", lambda *args, **kwargs: httpx.Response(200, json={"ok": True}))
    result = wait_for_task(workspace, project, {"kind": "suite", "suite_id": suite, "environment": "Isolated",
                           "browser_targets": [{"browser": name, "width": 800, "height": 600}
                                               for name in ("chromium", "firefox", "webkit")]})
    assert result["task"]["domain"] == "suite" and result["task"]["suite_id"] == suite
    assert result["task"]["progress"]["recorded"] == 2
    assert [item["status"] for item in result["results"]] == ["passed", "failed"]
    assert result["results"][1]["scenario_id"] == case
    assert result["gate"]["state"] == "blocked"
    assert len(db.list_reports(project)) == 1 and not db.list_reports(other)
    junit = tmp_path / "suite.xml"
    html = tmp_path / "suite.html"
    assert main(["--db", str(db.path), "suite-run", "--project", str(project), "--environment", "Isolated",
                 "--suite", str(suite), "--junit", str(junit), "--html", str(html)]) == 2
    assert json.loads(capsys.readouterr().out)["summary"]["passed"] == 1
    assert 'failures="1"' in junit.read_text(encoding="utf-8")
    assert "Expected power off" in html.read_text(encoding="utf-8")


def test_project_element_references_are_live_and_cannot_be_deleted_while_used(tmp_path):
    db = Database(tmp_path / "elements.db")
    workspace = Workspace(db)
    project, other = db.create_project("First"), db.create_project("Other")
    locator = {"name": "Order button", "locator": {"by": "testid", "value": "order-v1"}}
    element = workspace.project_action(project, "web-elements", locator)["id"]
    assert workspace.project_action(other, "web-elements", None) == {"elements": []}
    steps = [{"kind": "ui", "name": "Check button", "action": "expect_visible", "element_id": element}]
    with pytest.raises(ValueError, match="当前项目"):
        workspace.project_action(other, "web-cases", {"name": "Foreign", "steps": steps})
    case = workspace.project_action(project, "web-cases", {"name": "Orders", "steps": steps})["id"]
    with pytest.raises(ValueError, match="仍引用"):
        workspace.project_action(project, f"web-elements/{element}/delete", {"confirmed": True})
    with pytest.raises(LookupError):
        workspace.project_action(other, f"web-elements/{element}", locator)
    workspace.project_action(project, f"web-elements/{element}", {
        **locator, "locator": {"by": "css", "value": "#order-v2"},
    })
    stored = workspace.project_action(project, f"web-cases/{case}", None)["steps"]
    assert stored == steps
    assert workspace.resolve_web_elements(project, stored)[0]["locator"] == {"by": "css", "value": "#order-v2"}


@pytest.mark.skipif(os.getenv("TESTPILOT_BROWSER_MATRIX_TEST") != "1", reason="requires three installed browser engines")
def test_three_browser_engines_visual_diff_and_accessibility(tmp_path):
    from playwright.sync_api import sync_playwright
    from testpilot.engines.recording import Recorder, _RECORD_EVENTS
    from testpilot.engines.scenario import validate_locator

    class Target(BaseHTTPRequestHandler):
        modified = False
        repaired = False

        def do_GET(self):
            color = "black" if self.modified else "white"
            if self.path == "/broken":
                body = (b'<html lang="en"><head><title>Fixed</title></head><body><main><label>Name <input></label></main></body></html>'
                        if self.repaired else b"<html><body><input><img src='data:,'></body></html>")
            elif self.path == "/record":
                body = (b'<input type="password" data-testid="entry"><button data-testid="save">Save</button>'
                        b'<select data-testid="option"><option value="off">Off</option><option value="on">On</option></select>')
            else:
                body = f'<html lang="en"><head><title>Dashboard</title></head><body style="background:{color}"></body></html>'.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    db = Database(tmp_path / "matrix.db")
    project = db.create_project("Matrix")
    workspace = Workspace(db)
    with ThreadingHTTPServer(("127.0.0.1", 0), Target) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base_url = f"http://127.0.0.1:{server.server_port}"
            recorder = Recorder(project, base_url + "/record", "/record", validate_locator)
            with sync_playwright() as playwright, playwright.chromium.launch() as browser:
                context = browser.new_context()
                context.expose_binding("testpilotCapture", recorder._capture)
                context.add_init_script(_RECORD_EVENTS)
                page = context.new_page()
                page.goto(base_url + "/record")
                page.get_by_test_id("entry").fill("synthetic-credential")
                page.get_by_test_id("save").click()
                page.get_by_test_id("option").press("ArrowDown")
                page.get_by_test_id("entry").press("Enter")
                page.evaluate("() => window.testpilotCapture('flush', {})")
            captured = recorder.snapshot()["steps"]
            assert [step["action"] for step in captured][:3] == ["goto", "fill", "click"]
            assert {step["action"] for step in captured[3:]} >= {"select", "press_enter"}
            assert next(step for step in captured if step["action"] == "select")["value"] == ""
            assert captured[1]["locator"] == {"by": "testid", "value": "entry"}
            assert captured[1]["value"] == ""

            workspace.project_action(project, "environment", {"name": "isolated",
                                     "base_url": base_url, "authorized": True})
            steps = [
                {"kind": "ui", "action": "goto", "name": "Open dashboard", "path": "/"},
                {"kind": "ui", "action": "accessibility", "name": "Check semantics"},
                {"kind": "ui", "action": "visual", "name": "Compare screenshot", "key": "dashboard"},
            ]
            case_id = workspace.project_action(project, "scenarios", {"name": "Browser coverage", "steps": steps})["id"]
            payload = {"kind": "scenario", "scenario_id": case_id, "environment": "isolated", "browser_targets": [
                {"browser": browser, "width": width, "height": 600}
                for browser, width in (("chromium", 800), ("firefox", 1024), ("webkit", 1280))
            ]}
            recorded = wait_for_task(workspace, project, {**payload, "capture_baselines": True})
            assert [item["status"] for item in recorded["results"]] == ["passed"] * 3, recorded["results"]
            assert recorded["gate"]["state"] == "pending"
            same = wait_for_task(workspace, project, payload)
            assert [item["steps"][-1]["actual"] for item in same["results"]] == [0, 0, 0]
            Target.modified = True
            changed = wait_for_task(workspace, project, payload)
            assert [item["status"] for item in changed["results"]] == ["failed"] * 3
            for index, result in enumerate(changed["results"], 1):
                assert result["steps"][-1]["actual"] > 0.9
                evidence = workspace.task_artifact(project, changed["task"]["id"], f"target-{index}-visual-3-diff.png")
                assert evidence.read_bytes().startswith(b"\x89PNG")
            rows = workspace.project_action(project, "browser-evidence", None)
            item = rows["visual"][0]
            assert len(item["images"]) == 3
            assert workspace.project_action(project, "visual-review", {
                "id": item["id"], "decision": "approved", "confirmed": True,
            })["decision"] == "approved"
            with pytest.raises(ValueError, match="已审核"):
                workspace.project_action(project, "visual-review", {
                    "id": item["id"], "decision": "rejected", "confirmed": True,
                })
            baselines = workspace.project_action(project, "visual-baselines", None)["baselines"]
            assert len(baselines) == 3 and sum(row["versions"] for row in baselines) == 1
            steps[0]["path"] = "/broken"
            workspace.project_action(project, f"scenarios/{case_id}", {"name": "Browser coverage", "steps": steps})
            broken = wait_for_task(workspace, project, {**payload, "browser_targets": payload["browser_targets"][:1]})
            assert {item["rule"] for item in broken["results"][0]["steps"][1]["issues"]} == {
                "document-language", "document-title", "image-alt", "control-label",
            }
            steps = steps[:2]
            steps[1]["axe_profile"] = "wcag22aa"
            workspace.project_action(project, f"scenarios/{case_id}", {"name": "Browser coverage", "steps": steps})
            wcag = wait_for_task(workspace, project, {**payload, "browser_targets": payload["browser_targets"][:1]})
            scan = wcag["results"][0]["steps"][1]
            assert scan["axe_profile"] == "wcag22aa" and scan["issue_count"] > 0
            initial = workspace.project_action(project, "browser-evidence", None)["findings"]
            finding = next(item for item in initial if item["rule"] == "label" and item["profile"] == "wcag22aa")
            workspace.project_action(project, "accessibility-triage", {"id": finding["id"], "state": "ready", "owner": "QA"})
            Target.repaired = True
            fixed = wait_for_task(workspace, project, {**payload, "browser_targets": payload["browser_targets"][:1]})
            assert fixed["results"][0]["steps"][1]["issue_count"] == 0
            current = workspace.project_action(project, "browser-evidence", None)["findings"]
            assert next(item for item in current if item["id"] == finding["id"])["state"] == "verified"
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.skipif(os.getenv("TESTPILOT_BROWSER_MATRIX_TEST") != "1", reason="requires installed Chromium")
def test_reliability_records_browser_fault_and_real_http_recovery(tmp_path):
    from time import sleep

    class Target(BaseHTTPRequestHandler):
        health_calls = 0
        dependency_calls = 0

        def do_GET(self):
            cls = type(self)
            status = 200
            if self.path == "/fixture":
                body = (b'<span id="state">waiting</span><span id="recovery">waiting</span><script>'
                        b'fetch("/dependency").then(r => { document.querySelector("#state").textContent = String(r.status);'
                        b'setTimeout(() => fetch("/dependency").then(r => document.querySelector("#recovery").textContent = String(r.status)), 2700); });'
                        b'</script>')
            elif self.path == "/dependency":
                cls.dependency_calls += 1
                body = b"reachable"
            else:
                cls.health_calls += 1
                status = 503 if cls.health_calls == 1 else 200
                body = b"health"
            self.send_response(status)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body)

    db = Database(tmp_path / "reliability.db")
    workspace = Workspace(db)
    project = db.create_project("Reliability")
    other = db.create_project("Other")
    with ThreadingHTTPServer(("127.0.0.1", 0), Target) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            workspace.project_action(project, "environment", {"name": "isolated", "base_url": base, "authorized": True})
            case = workspace.project_action(project, "web-cases", {"name": "处理服务不可用", "steps": [
                {"kind": "ui", "name": "访问示例", "action": "goto", "path": "/fixture"},
                {"kind": "ui", "name": "校验错误反馈", "action": "expect_text",
                 "locator": {"by": "css", "value": "#state"}, "value": "503"},
                {"kind": "ui", "name": "校验自动解除", "action": "expect_text",
                 "locator": {"by": "css", "value": "#recovery"}, "value": "200"},
            ]})["id"]
            seed = {"confirmed": True, "environment": "isolated"}
            fault = workspace.project_action(project, "fault-injection", {
                **seed, "scenario_id": case, "path": "/dependency", "effect": "unavailable", "seconds": 2,
            })["run_id"]

            def wait(run_id):
                for _ in range(600):
                    item = workspace.project_action(project, f"tasks/{run_id}", None)
                    if item["task"]["state"] in ("completed", "failed"):
                        return item
                    sleep(.05)
                pytest.fail("可靠性任务未及时结束")

            fault_result = wait(fault)["results"][0]
            assert fault_result["status"] == "passed", fault_result
            assert fault_result["fault_injection"]["hits"] == 1
            assert Target.dependency_calls == 1
            assert workspace.project_action(other, "fault-injection", None)["runs"] == []

            probe = workspace.project_action(project, "reliability-runs", {
                **seed, "path": "/health", "mode": "recovery", "samples": 3, "interval": 1,
            })["run_id"]
            report = wait(probe)
            assert [row["status_code"] for row in report["results"]] == [503, 200]
            assert report["run"]["summary"]["passed"] == 1
            assert report["run"]["summary"]["recovery_ms"] >= 900
            assert report["results"][1]["sampled_at"]
        finally:
            workspace.shutdown()
            server.shutdown()
            thread.join()


@pytest.mark.skipif(os.getenv("TESTPILOT_K6_TEST") != "1", reason="requires installed k6")
def test_k6_case_records_real_samples_and_blocks_failed_threshold(tmp_path):
    class Target(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(503 if self.path == "/unhealthy" else 200)
            self.end_headers()

    db = Database(tmp_path / "perf.db")
    workspace = Workspace(db)
    project = db.create_project("Performance")
    with ThreadingHTTPServer(("127.0.0.1", 0), Target) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            workspace.project_action(project, "environment", {"name": "isolated",
                                     "base_url": f"http://127.0.0.1:{server.server_port}", "authorized": True})
            passed_case = None
            for route, expected, code in (("/health", "passed", 200), ("/unhealthy", "failed", 503)):
                load = {"mode": "stepped", "vus": 2} if expected == "passed" else {"vus": 1}
                case = workspace.project_action(project, "performance-cases", {"name": route, "steps": [
                    {"kind": "performance", "name": "k6", "request": {"method": "GET", "path": route},
                     "max_p95_ms": 5000, "k6": {**load, "duration": 2, "p99_ms": 5000, "error_percent": 0}},
                ]})["id"]
                report = wait_for_task(workspace, project, {"kind": "scenario", "scenario_id": case, "environment": "isolated"})
                step = report["results"][0]["steps"][0]
                assert step["status"] == expected, step
                assert {point["status_code"] for point in step["observations"]} == {code}
                assert step["performance"]["error_percent"] == (0 if code == 200 else 100)
                assert report["gate"]["state"] == ("passed" if code == 200 else "blocked")
                baseline_route = f"performance-baseline/{report['run']['id']}"
                if expected == "passed":
                    stages = step["performance"]["stages"]
                    assert [stage["vus"] for stage in stages] == [1, 2]
                    assert all(stage["requests"] > 0 and stage["error_percent"] == 0 and stage["p99_ms"] <= 5000
                               for stage in stages)
                    passed_case = case
                    assert workspace.project_action(project, baseline_route, {})["run_id"] == report["run"]["id"]
                    assert workspace.project_action(project, baseline_route, None)["run_id"] == report["run"]["id"]
                else:
                    with pytest.raises(ValueError, match="通过"):
                        workspace.project_action(project, baseline_route, {})
            suite = workspace.project_action(project, "suites", {"name": "性能回归", "scenario_ids": [passed_case]})["id"]
            suite_report = wait_for_task(workspace, project, {"kind": "suite", "suite_id": suite, "environment": "isolated"})
            assert suite_report["results"][0]["steps"][0]["performance"]["max_p99_ms"] == 5000
            assert suite_report["gate"]["state"] == "passed"
        finally:
            workspace.shutdown()
            server.shutdown()
            thread.join()
