"""以平台契约执行 SteelMill 离线 Unit 与只读 Smoke 并归档。"""

import hashlib
import json
import os
import subprocess
import uuid
from datetime import datetime
from pathlib import Path

from testpilot.common.security import SecretStore
from testpilot.engines.external_runner import (
    complete_external_run,
    queue_external_run,
    validate_local_runner_artifacts,
)
from testpilot.storage.database import Database


ROOT = Path(__file__).resolve().parents[1]
DB = Database(Path(os.environ["LOCALAPPDATA"]) / "TestPilotAI" / "testpilot.db")
PROJECT_ID = 11
ENVIRONMENT = next(
    item for item in DB.list_environments(PROJECT_ID)
    if item["base_url"] == "http://127.0.0.1:5010"
)
RUNNER = DB.get_runner_by_name(PROJECT_ID, "steelmill-runner")
assert RUNNER and RUNNER["enabled"]
PYTHON = Path(RUNNER["command"])
WORKDIR = Path(RUNNER["working_directory"])
assert PYTHON.is_file() and WORKDIR.is_dir()
expected_hash = (RUNNER["capabilities"] or {}).get("python_sha256")
if expected_hash and hashlib.sha256(PYTHON.read_bytes()).hexdigest() != expected_hash:
    raise RuntimeError("已登记 Python 文件校验不通过")

values = json.loads(ENVIRONMENT.get("variables_json") or "{}")
values.update(SecretStore(DB.path.parent / "config" / "master.key").decrypt_dict(
    ENVIRONMENT.get("secrets_encrypted") or ""
))
process_environment = os.environ.copy()
process_environment["STEELMILL_BASE_URL"] = ENVIRONMENT["base_url"]
if values.get("TEST_USERNAME") or values.get("USERNAME"):
    process_environment["STEELMILL_USERNAME"] = str(values.get("TEST_USERNAME") or values["USERNAME"])
if values.get("TEST_PASSWORD") or values.get("PASSWORD"):
    process_environment["STEELMILL_PASSWORD"] = str(values.get("TEST_PASSWORD") or values["PASSWORD"])

for label, template_name in (
    ("unit", "run-manifest.unit.example.json"),
    ("readonly-smoke", "run-manifest.readonly-smoke.example.json"),
):
    payload = json.loads((WORKDIR / "examples" / template_name).read_text(encoding="utf-8"))
    run_id = f"steelmill_audit_{label.replace('-', '_')}_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:6]}"
    artifacts = ROOT / "reports" / "requested_chain_20261009" / run_id
    artifacts.mkdir(parents=True, exist_ok=False)
    payload["run_id"] = run_id
    payload["environment_id"] = ENVIRONMENT["name"]
    payload["artifacts_dir"] = str(artifacts)
    payload.setdefault("metadata", {})["test_name"] = f"2026-10-09 {label} 链路核验"
    manifest = artifacts / "platform-manifest.json"
    manifest.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    platform_id = queue_external_run(DB, payload)
    DB.start_runner_run(platform_id)
    print(json.dumps({"phase": "running", "suite": label, "platform_id": platform_id}, ensure_ascii=False), flush=True)
    completed = subprocess.run(
        [str(PYTHON), "-m", "runner", "run", "--manifest", str(manifest)],
        cwd=WORKDIR, env=process_environment, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
        timeout=int(payload["policy"]["timeout_seconds"]) + 30,
    )
    result_file = artifacts / "result.json"
    if not result_file.is_file():
        raise RuntimeError(f"{label} Runner 未生成 result.json；退出码 {completed.returncode}")
    result = json.loads(result_file.read_text(encoding="utf-8"))
    result.setdefault("artifacts", {}).setdefault("root", str(artifacts))
    validate_local_runner_artifacts(artifacts, result)
    complete_external_run(DB, platform_id, result)
    print(json.dumps({"phase": "completed", "suite": label, "platform_id": platform_id,
                      "status": result["status"], "summary": result["summary"],
                      "exit_code": completed.returncode, "result": str(result_file)}, ensure_ascii=False), flush=True)
