"""创建 TestPilot UI 项目并运行 SteelMill 测试环境登录用例。"""

import json
import os
import subprocess
import sys
import uuid
from datetime import datetime
from pathlib import Path

from testpilot.engines.external_runner import complete_external_run, queue_external_run, validate_local_runner_artifacts
from testpilot.storage.database import Database


root = Path(__file__).resolve().parents[1]
process_environment = os.environ.copy()
if not process_environment.get("STEELMILL_UI_USERNAME") or not process_environment.get("STEELMILL_UI_PASSWORD"):
    raise RuntimeError("请通过环境变量提供 SteelMill UI 测试账号和密码")
db = Database(Path(os.environ["LOCALAPPDATA"]) / "TestPilotAI" / "testpilot.db")
name = "SteelMill UI 登录链路测试"
project = next((row for row in db.list_projects() if row["name"] == name), None)
project_id = int(project["id"]) if project else db.create_project(name, mode="ui_automation")
db.save_project_adapter(project_id, "steelmill_ui", {})
db.save_environment(project_id, "本机 UI 测试", "http://192.168.32.87:8848/#/login", {}, capabilities={"allow_mutation": False})
db.save_runner(project_id, "steelmill-ui-runner", kind="ui", command=sys.executable,
               working_directory=str(root), version="0.1.0")
run_id = f"steelmill_ui_login_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:6]}"
artifacts = root / "reports" / "requested_chain_20261009" / run_id
artifacts.mkdir(parents=True, exist_ok=False)
payload = {
    "schema_version": "1.0", "run_id": run_id, "project_id": "steelmill_ui",
    "runner": {"name": "steelmill-ui-runner", "version": "0.1.0"},
    "environment_id": "本机 UI 测试",
    "selection": {"paths": ["tests/test_login.py"]},
    "policy": {"allow_mutation": False, "timeout_seconds": 120},
    "artifacts_dir": str(artifacts),
    "metadata": {"kind": "ui", "suite": "steelmill-login", "base_url": "http://192.168.32.87:8848/#/login"},
}
manifest = artifacts / "platform-manifest.json"
manifest.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
platform_id = queue_external_run(db, payload)
db.start_runner_run(platform_id)
completed = subprocess.run(
    [sys.executable, "-m", "testpilot.engines.ui_runner", "--manifest", str(manifest),
     "--assets-root", str(root / "ui_assets" / "steelmill_login")],
    cwd=root, env=process_environment, capture_output=True, text=True,
    encoding="utf-8", errors="replace", timeout=150,
)
result_file = artifacts / "result.json"
if not result_file.is_file():
    raise RuntimeError(f"UI Runner 未生成结果；退出码 {completed.returncode}")
result = json.loads(result_file.read_text(encoding="utf-8"))
if (artifacts / "login-success.png").is_file():
    result["artifacts"]["login_screenshot"] = "login-success.png"
    result_file.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
validate_local_runner_artifacts(artifacts, result)
complete_external_run(db, platform_id, result)
print(json.dumps({"project_id": project_id, "platform_id": platform_id,
                  "run_id": run_id, "status": result["status"],
                  "summary": result["summary"], "exit_code": completed.returncode,
                  "result": str(result_file)}, ensure_ascii=False))
if result["status"] != "passed":
    raise SystemExit(2)
