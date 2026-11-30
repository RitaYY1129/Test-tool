from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from testpilot.contracts.runner import ContractError
from testpilot.engines import ui_runner


def _manifest(artifacts: Path, selected: str = "tests/test_search.py") -> dict:
    return {
        "schema_version": "1.0", "run_id": "ui_001", "project_id": "baidu",
        "runner": {"name": "baidu-ui-runner", "version": "0.1.0"},
        "environment_id": "public", "selection": {"paths": [selected]},
        "policy": {"allow_mutation": False, "timeout_seconds": 30},
        "artifacts_dir": str(artifacts), "metadata": {"kind": "ui", "base_url": "http://example.test"},
    }


def test_ui_runner_writes_result_v1_and_evidence(tmp_path, monkeypatch) -> None:
    assets = tmp_path / "assets"
    tests = assets / "tests"
    tests.mkdir(parents=True)
    (tests / "test_search.py").write_text("def test_search(): pass\n", encoding="utf-8")
    artifacts = tmp_path / "artifacts" / "ui_001"

    def fake_pytest(*_args, **_kwargs):
        artifacts.mkdir(parents=True, exist_ok=True)
        (artifacts / "junit.xml").write_text(
            '<testsuite><testcase name="test_search[chromium-BAIDU-SEARCH-001]" time="1.2"/></testsuite>',
            encoding="utf-8",
        )
        (artifacts / "report.html").write_text("<h1>passed</h1>", encoding="utf-8")
        return subprocess.CompletedProcess([], 0, "1 passed", "")

    monkeypatch.setattr(ui_runner.subprocess, "run", fake_pytest)
    result = ui_runner.run_ui_manifest(_manifest(artifacts), assets)
    assert result["status"] == "passed"
    assert result["summary"]["passed"] == 1
    assert result["cases"][0]["case_id"] == "BAIDU-SEARCH-001"
    assert (artifacts / "platform-manifest.json").is_file()
    assert (artifacts / "result.json").is_file()
    assert result["metadata"]["asset_sha256"]


def test_ui_runner_rejects_path_outside_test_assets(tmp_path) -> None:
    assets = tmp_path / "assets"
    (assets / "tests").mkdir(parents=True)
    (tmp_path / "outside.py").write_text("", encoding="utf-8")
    with pytest.raises(ContractError, match="相对路径"):
        ui_runner.run_ui_manifest(_manifest(tmp_path / "artifacts", "../outside.py"), assets)


def test_ui_runner_marks_baidu_challenge_as_blocked(tmp_path) -> None:
    junit = tmp_path / "junit.xml"
    junit.write_text(
        '<testsuite><testcase name="test_search[chromium-BAIDU-SEARCH-001]" time="0.5">'
        '<skipped message="百度安全验证阻断"/></testcase></testsuite>', encoding="utf-8",
    )
    cases, summary = ui_runner._read_junit(junit)
    assert cases[0]["status"] == "blocked"
    assert summary["skipped"] == 1


def test_ui_runner_cancels_owned_process(tmp_path) -> None:
    import os
    import sys
    import threading
    import time

    cancel_file = tmp_path / "cancel.request"
    def request_cancel():
        time.sleep(0.7)
        cancel_file.write_text("cancel", encoding="utf-8")

    thread = threading.Thread(target=request_cancel, daemon=True)
    thread.start()
    with pytest.raises(ui_runner._RunCancelled):
        ui_runner._run_cancellable(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            assets_root=tmp_path, environment=os.environ.copy(), timeout=10,
            cancel_file=cancel_file,
        )
    thread.join(timeout=2)


def test_ui_runner_requires_cleanup_evidence_for_mutation(tmp_path, monkeypatch) -> None:
    assets = tmp_path / "assets"
    tests = assets / "tests"
    tests.mkdir(parents=True)
    (tests / "test_write.py").write_text("def test_write(): pass\n", encoding="utf-8")
    artifacts = tmp_path / "artifacts" / "write_001"
    payload = _manifest(artifacts, "tests/test_write.py")
    payload["run_id"] = "write_001"
    payload["policy"]["allow_mutation"] = True
    with pytest.raises(ContractError, match="清理方案"):
        ui_runner.run_ui_manifest(payload, assets)
    payload["metadata"]["cleanup_plan"] = [{"case_id": "UI-WRITE-001", "plan": "删除本次创建记录"}]

    def fake_pytest(*_args, **_kwargs):
        artifacts.mkdir(parents=True, exist_ok=True)
        (artifacts / "junit.xml").write_text(
            '<testsuite><testcase name="test_write[UI-WRITE-001]" time="1"/></testsuite>',
            encoding="utf-8",
        )
        (artifacts / "report.html").write_text("<h1>passed</h1>", encoding="utf-8")
        return subprocess.CompletedProcess([], 0, "1 passed", "")

    monkeypatch.setattr(ui_runner.subprocess, "run", fake_pytest)
    result = ui_runner.run_ui_manifest(payload, assets)
    assert result["status"] == "failed"
    assert result["cases"][-1]["case_id"] == "cleanup"
    assert result["error"]


def test_ui_runner_accepts_per_case_cleanup_ledgers(tmp_path, monkeypatch) -> None:
    assets = tmp_path / "assets"
    tests = assets / "tests"
    tests.mkdir(parents=True)
    (tests / "test_write.py").write_text("def test_write(): pass\n", encoding="utf-8")
    artifacts = tmp_path / "artifacts" / "write_002"
    payload = _manifest(artifacts, "tests/test_write.py")
    payload["run_id"] = "write_002"
    payload["policy"]["allow_mutation"] = True
    payload["metadata"]["cleanup_plan"] = [{"case_id": "UI-WRITE-002", "plan": "删除本次创建记录"}]

    def fake_pytest(*_args, **_kwargs):
        artifacts.mkdir(parents=True, exist_ok=True)
        (artifacts / "junit.xml").write_text(
            '<testsuite><testcase name="test_write[UI-WRITE-002]" time="1"/></testsuite>',
            encoding="utf-8",
        )
        (artifacts / "report.html").write_text("<h1>passed</h1>", encoding="utf-8")
        ledger = artifacts / "resource_ledger" / "UI-WRITE-002.json"
        ledger.parent.mkdir()
        ledger.write_text(json.dumps({"resources": [{"id": "ROW-1", "cleaned": True}]}), encoding="utf-8")
        return subprocess.CompletedProcess([], 0, "1 passed", "")

    monkeypatch.setattr(ui_runner.subprocess, "run", fake_pytest)
    result = ui_runner.run_ui_manifest(payload, assets)
    assert result["status"] == "passed"
    assert result["artifacts"]["resource_ledger"] == "resource_ledger"


def test_ui_runner_retries_readonly_failure_and_preserves_first_attempt(tmp_path, monkeypatch) -> None:
    assets = tmp_path / "assets"
    tests = assets / "tests"
    tests.mkdir(parents=True)
    (tests / "test_retry.py").write_text("def test_retry(): pass\n", encoding="utf-8")
    artifacts = tmp_path / "artifacts" / "retry_001"
    payload = _manifest(artifacts, "tests/test_retry.py")
    payload["run_id"] = "retry_001"
    payload["metadata"]["retry"] = 1
    calls = []

    def fake_pytest(*_args, **_kwargs):
        calls.append(True)
        artifacts.mkdir(parents=True, exist_ok=True)
        failure = '<failure>first attempt failed</failure>' if len(calls) == 1 else ''
        (artifacts / "junit.xml").write_text(
            '<testsuite><testcase name="test_retry[UI-RETRY-001]" time="1">' + failure + '</testcase></testsuite>',
            encoding="utf-8",
        )
        (artifacts / "report.html").write_text("<h1>report</h1>", encoding="utf-8")
        return subprocess.CompletedProcess([], 1 if failure else 0, "done", "")

    monkeypatch.setattr(ui_runner.subprocess, "run", fake_pytest)
    result = ui_runner.run_ui_manifest(payload, assets)
    assert result["status"] == "passed"
    assert result["metadata"]["attempts"] == 2
    assert (artifacts / "attempts" / "1" / "junit.xml").is_file()
    assert "first attempt failed" in (artifacts / "attempts" / "1" / "junit.xml").read_text(encoding="utf-8")
    assert result["artifacts"]["attempts"] == "attempts"


def test_ui_runner_uses_two_workers_for_readonly_cases(tmp_path) -> None:
    pytest.importorskip("xdist")
    assets = tmp_path / "assets"
    tests = assets / "tests"
    tests.mkdir(parents=True)
    (tests / "test_parallel.py").write_text(
        "import pytest\n"
        "@pytest.mark.parametrize('case_id', ['UI-PAR-001', 'UI-PAR-002'], ids=str)\n"
        "def test_parallel(case_id):\n    assert case_id.startswith('UI-PAR')\n",
        encoding="utf-8",
    )
    artifacts = tmp_path / "artifacts" / "parallel_001"
    payload = _manifest(artifacts, "tests/test_parallel.py")
    payload["run_id"] = "parallel_001"
    payload["metadata"].update(case_ids=["UI-PAR-001", "UI-PAR-002"], workers=2)
    result = ui_runner.run_ui_manifest(payload, assets)
    assert result["status"] == "passed", result.get("error")
    assert result["summary"]["passed"] == 2
    assert "bringing up nodes" in (artifacts / "runner.log").read_text(encoding="utf-8")
    assert result["metadata"]["workers"] == 2


def test_ui_runner_crud_accepts_only_final_delete_ledger(tmp_path, monkeypatch) -> None:
    assets = tmp_path / "assets"
    tests = assets / "tests"
    tests.mkdir(parents=True)
    ids = ["UI-CRUD-001", "UI-CRUD-002", "UI-CRUD-003", "UI-CRUD-004"]
    paths = []
    for index, case_id in enumerate(ids):
        name = f"tests/test_step_{index}.py"
        (assets / name).write_text(f"def test_step(): pass\n", encoding="utf-8")
        paths.append(name)
    artifacts = tmp_path / "artifacts" / "crud_001"
    payload = _manifest(artifacts, paths[0])
    payload["run_id"] = "crud_001"
    payload["selection"]["paths"] = paths
    payload["policy"]["allow_mutation"] = True
    payload["metadata"].update(case_ids=ids, test_type="crud", flow_data="ROW-1",
                               cleanup_plan=[{"case_id": ids[-1], "plan": "删除共享记录"}])

    def fake_pytest(command, *_args, **_kwargs):
        if "--collect-only" in command:
            lines = [f"{name}::test_step[chromium-{case_id}]" for name, case_id in zip(paths, ids)]
            return subprocess.CompletedProcess(command, 0, "\n".join(lines), "")
        artifacts.mkdir(parents=True, exist_ok=True)
        junit = "<testsuite>" + "".join(
            f'<testcase name="test_step[chromium-{case_id}]" time="1"/>' for case_id in ids
        ) + "</testsuite>"
        (artifacts / "junit.xml").write_text(junit, encoding="utf-8")
        (artifacts / "report.html").write_text("<h1>report</h1>", encoding="utf-8")
        ledger = artifacts / "resource_ledger" / (ids[-1] + ".json")
        ledger.parent.mkdir(exist_ok=True)
        ledger.write_text(json.dumps({"resources": [{"id": "ROW-1", "cleaned": True}]}), encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "4 passed", "")

    monkeypatch.setattr(ui_runner.subprocess, "run", fake_pytest)
    result = ui_runner.run_ui_manifest(payload, assets)
    assert result["status"] == "passed"
    assert result["summary"]["passed"] == 4
