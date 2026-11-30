from __future__ import annotations

import json
from urllib.parse import urlparse

from testpilot.common.security import SecretStore
from testpilot.engines.authentication import AuthenticatedClient
from testpilot.engines.database_adapters import create_database_adapter
from testpilot.engines.runtime_trace import TraceCollector
from testpilot.engines.workflow_report import generate_workflow_report
from testpilot.engines.workflow_runner import run_workflow


def execute_saved_workflow(db, project_id: int, workflow_id: int, environment: str, runtime: dict,
                           *, authorized: bool, stop_event=None) -> dict:
    project = next((row for row in db.list_projects() if row["id"] == project_id), None)
    workflow = db.get_workflow(workflow_id)
    if project is None or workflow is None or workflow["project_id"] != project_id:
        raise ValueError("所选项目下没有该业务流程。")
    if not authorized:
        raise ValueError("请先确认目标为授权测试环境。")
    if workflow["review_status"] != "confirmed":
        raise ValueError("流程必须先人工确认。")

    definition = json.loads(workflow["definition_json"])
    base_url = runtime["base_url"].strip()
    common_headers = runtime["headers"]
    variables = runtime["variables"]
    if not isinstance(common_headers, dict) or not isinstance(variables, dict):
        raise ValueError("环境 Headers 和变量必须是 JSON 对象。")
    http_steps = any(step.get("kind", "http") in {"http", "side_effect_check"} for step in definition.get("steps", []))
    if http_steps:
        parsed = urlparse(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("业务流程有 HTTP 步骤，请先配置测试环境 Base URL。")
        variables = AuthenticatedClient(base_url, common_headers, variables, db.list_endpoints(project_id)).prepare()

    connections = db.list_db_connections(project_id)
    database = None
    connection_id = None
    if connections:
        connection = connections[-1]
        connection_id = connection["id"]
        settings = json.loads(connection.get("config_json") or "{}")
        if connection.get("secrets_encrypted"):
            settings.update(SecretStore(db.path.parent / "config" / "master.key").decrypt_dict(connection["secrets_encrypted"]))
        database = create_database_adapter(connection.get("backend", "sqlite"), connection["target_path"],
                                           bool(connection["read_only"]), settings)
    if definition.get("state_observations") and database is None:
        raise ValueError("流程包含数据库状态验证，请先配置测试数据库连接。")
    fixtures = [json.loads(row["definition_json"]) for row in db.list_fixtures(project_id, workflow_id)]
    run_id = db.create_workflow_run(project_id, workflow_id, connection_id)
    reports_dir = db.path.parent / "reports"
    trace = TraceCollector(capture_external=definition.get("capture_external_trace") is True)
    trace_row = None
    trace_saved = False
    try:
        if trace.capture_external:
            trace_row = db.save_workflow_trace(run_id, trace.to_dict(), "running")
        results, summary = run_workflow(
            {**definition, "review_status": "confirmed", "run_id": f"workflow_{run_id}"},
            base_url, common_headers, variables=variables, database=database, fixtures=fixtures,
            stop_event=stop_event, trace=trace,
            ledger_path=reports_dir / "workflow-artifacts" / str(run_id) / "resource_ledger.json",
        )
        for index, result in enumerate(results, 1):
            db.save_workflow_step_result(run_id, None, int(result.get("step_order", index)), result.get("status", "error"), result)
        summary = {**summary, "environment": environment}
        trace_row = db.save_workflow_trace(run_id, trace.to_dict(), summary["status"], trace_row_id=trace_row)
        trace_saved = True
        summary["trace_record"] = trace_row
        html, report_json = generate_workflow_report(
            reports_dir, project["name"], workflow["name"], results, summary, environment=environment,
        )
        db.save_workflow_report(run_id, str(html), str(report_json), environment=environment)
        db.finish_workflow_run(run_id, summary["status"], summary)
        db.audit_workflow(run_id, "workflow_completed", summary)
    except Exception as exc:
        db.finish_workflow_run(run_id, "failed", {"error": str(exc), "environment": environment})
        if trace_row is not None and not trace_saved:
            db.save_workflow_trace(run_id, trace.to_dict(), "failed", trace_row_id=trace_row)
        raise
    return {
        "run_id": run_id, "summary": summary, "results": results, "trace_record": trace_row,
        "html": str(html), "json": str(report_json),
    }
