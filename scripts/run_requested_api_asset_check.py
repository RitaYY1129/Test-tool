"""验证现有接口资产到调试、用例执行及报告归档的只读链路。"""

import json
import os
from pathlib import Path

from testpilot.engines.batch_runner import run_cases
from testpilot.engines.http_engine import execute_request
from testpilot.reports.generator import generate_report
from testpilot.storage.database import Database


db = Database(Path(os.environ["LOCALAPPDATA"]) / "TestPilotAI" / "testpilot.db")
project_id = 11
environment = next(row for row in db.list_environments(project_id)
                   if row["base_url"] == "http://127.0.0.1:5010")
endpoint = next(row for row in db.list_endpoints(project_id)
                if row["method"] == "GET" and row["path"] == "/health")
response = execute_request("GET", environment["base_url"], endpoint["path"], {}, None)
if response.status_code != 200 or not isinstance(response.body, dict) or response.body.get("isSuccess") is not True:
    raise RuntimeError(f"资产调试失败：HTTP {response.status_code}")

definition = {
    "endpoint_id": endpoint["id"],
    "name": "GET /health 平台接口资产链路核验",
    "priority": "P1", "module": endpoint["module"], "source": "request_debug",
    "review_status": "draft", "risk": "low",
    "request": {"method": "GET", "path": endpoint["path"], "query": {},
                "headers": {}, "body": None, "content_type": "application/json"},
    "assertions": [
        {"type": "status_code", "expected": 200},
        {"type": "json_path", "path": "$.isSuccess", "expected": True},
        {"type": "json_path", "path": "$.data.service", "expected": "SteelMill.TansuApi"},
    ],
}
case_id = db.save_test_cases(project_id, [definition])[0]
db.update_case_status(case_id, "confirmed")
case = next(item for item in db.list_test_cases(project_id) if item["id"] == case_id)
run_id = db.create_run(project_id, label="接口资产只读链路核验", environment=environment["name"], planned_total=1)
results, summary = run_cases([case], environment["base_url"])
for result in results:
    db.save_result(run_id, result.get("case_id"), result)
db.finish_run(run_id, summary)
project_name = next(item["name"] for item in db.list_projects() if item["id"] == project_id)
html, report_json = generate_report(
    Path(__file__).resolve().parents[1] / "reports" / "requested_chain_20261009",
    project_name, results, summary, environment=environment["name"],
)
db.save_report(run_id, str(html), str(report_json), environment=environment["name"])
print(json.dumps({"endpoint_id": endpoint["id"], "debug_status": response.status_code,
                  "case_id": case_id, "run_id": run_id, "summary": summary,
                  "report": str(report_json)}, ensure_ascii=False))
if summary["passed"] != 1:
    raise SystemExit(2)
