"""Run a versioned UI test asset with the external Runner result contract."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

from testpilot.contracts.runner import ContractError, RunManifest, RunResult
from testpilot.engines.external_runner import write_runner_error_evidence


_RUN_ID = re.compile(r"^[A-Za-z0-9_-]+$")


def _test_paths(assets_root: Path, manifest: RunManifest) -> list[Path]:
    if manifest.policy.allow_mutation and not manifest.metadata.get("cleanup_plan"):
        raise ContractError("写入用例必须提供清理方案")
    if manifest.selection.markers or manifest.selection.case_ids:
        raise ContractError("UI 试点目前只支持按已登记测试文件选择")
    selected = []
    tests_root = (assets_root / "tests").resolve()
    for raw in manifest.selection.paths:
        relative = Path(raw)
        if relative.is_absolute() or ".." in relative.parts:
            raise ContractError("UI 测试文件必须是资产目录中的相对路径")
        candidate = (assets_root / relative).resolve()
        try:
            candidate.relative_to(tests_root)
        except ValueError as exc:
            raise ContractError("UI 测试文件必须位于 tests 目录") from exc
        if candidate.suffix != ".py" or not candidate.is_file():
            raise ContractError(f"UI 测试文件不存在：{raw}")
        selected.append(candidate)
    return selected


def _asset_hash(assets_root: Path, paths: list[Path]) -> str:
    digest = sha256()
    data_files = sorted((assets_root / "data").glob("*.json"))
    for file in sorted(paths + data_files):
        digest.update(file.relative_to(assets_root).as_posix().encode("utf-8"))
        digest.update(file.read_bytes())
    return digest.hexdigest()


def _read_junit(path: Path) -> tuple[list[dict], dict[str, int]]:
    cases = []
    counts = {key: 0 for key in ("total", "passed", "failed", "error", "skipped")}
    for item in ET.parse(path).iter("testcase"):
        failure = item.find("failure")
        error = item.find("error")
        skipped = item.find("skipped")
        blocked = skipped is not None and "百度安全验证" in (skipped.get("message") or skipped.text or "")
        status = "failed" if failure is not None else "error" if error is not None else "blocked" if blocked else "skipped" if skipped is not None else "passed"
        name = item.get("name", "")
        detail = failure if failure is not None else error if error is not None else skipped
        stable_id = re.search(r"(?:UI|BAIDU)-[A-Z0-9-]*\d+", name)
        case = {"case_id": stable_id.group() if stable_id else name.rsplit("[", 1)[-1].rstrip("]") if "[" in name else name,
                "name": name, "status": status, "duration_seconds": float(item.get("time", "0"))}
        data_row = re.search(r"__ROW_(\d+)", name)
        if data_row:
            case["data_row"] = int(data_row.group(1))
        if detail is not None:
            case["error"] = (detail.text or detail.get("message") or "").strip()
        cases.append(case)
        counts["total"] += 1
        counts["skipped" if blocked else status] += 1
    return cases, counts


class _RunCancelled(RuntimeError):
    pass


def _run_cancellable(command: list[str], *, assets_root: Path, environment: dict,
                     timeout: int, cancel_file: Path) -> subprocess.CompletedProcess:
    process = subprocess.Popen(
        command, cwd=assets_root, env=environment, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
    )
    deadline = time.monotonic() + timeout
    while True:
        try:
            stdout, stderr = process.communicate(timeout=0.5)
            return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
        except subprocess.TimeoutExpired:
            if cancel_file.is_file() or time.monotonic() >= deadline:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                   capture_output=True, check=False)
                if process.poll() is None:
                    process.kill()
                process.communicate()
                if cancel_file.is_file():
                    raise _RunCancelled("用户取消了 UI 测试任务")
                raise RuntimeError("UI 测试任务运行超时")


def run_ui_manifest(manifest_payload: dict, assets_root: Path) -> dict:
    manifest = RunManifest.from_dict(manifest_payload)
    if not _RUN_ID.fullmatch(manifest.run_id):
        raise ContractError("run_id 只能包含字母、数字、下划线和连字符")
    assets_root = assets_root.resolve()
    paths = _test_paths(assets_root, manifest)
    artifacts = Path(manifest.artifacts_dir).resolve()
    artifacts.mkdir(parents=True, exist_ok=True)
    if (artifacts / "result.json").exists():
        raise ContractError("该 run_id 已有结果，不能覆盖")
    (artifacts / "platform-manifest.json").write_text(
        json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    started_at = datetime.now(UTC).isoformat(timespec="seconds")
    command = [
        sys.executable, "-m", "pytest", "-p", "testpilot.engines.ui_pytest_plugin", *map(str, paths), "-q",
        "--junitxml", str(artifacts / "junit.xml"),
        "--html", str(artifacts / "report.html"), "--self-contained-html",
        "--tracing", "on" if manifest.metadata.get("evidence") == "all" else "retain-on-failure",
        "--screenshot", "on" if manifest.metadata.get("evidence") == "all" else "only-on-failure",
        "--output", str(artifacts / "playwright"),
    ]
    browsers = manifest.metadata.get("browsers") or ["chromium"]
    if not isinstance(browsers, list) or not browsers or any(browser not in {"chromium", "firefox", "webkit"} for browser in browsers):
        raise ContractError("浏览器选择只支持 Chromium、Firefox、WebKit")
    browser_options = [part for browser in dict.fromkeys(browsers) for part in ("--browser", browser)]
    command.extend(browser_options)
    workers = int(manifest.metadata.get("workers") or 1)
    if workers not in {1, 2, 4} or (manifest.policy.allow_mutation and workers != 1):
        raise ContractError("写入用例必须串行；只读用例并发数只支持 1、2、4")
    if workers > 1:
        command.extend(["-n", str(workers)])
    if manifest.metadata.get("headed") is True:
        command.append("--headed")
    environment = dict(os.environ)
    viewport = manifest.metadata.get("viewport")
    if viewport:
        match = re.fullmatch(r"(\d+)\s*[x×]\s*(\d+)", str(viewport))
        if not match or not all(100 <= int(value) <= 10000 for value in match.groups()):
            raise ContractError("视口尺寸必须是有效的宽 × 高")
        environment["TESTPILOT_UI_VIEWPORT"] = "x".join(match.groups())
    if manifest.metadata.get("test_type") == "crud":
        environment["TESTPILOT_UI_TEST_TYPE"] = "crud"
        environment["TESTPILOT_UI_FLOW_DATA"] = str(manifest.metadata["flow_data"])
    environment["TESTPILOT_UI_ARTIFACTS_DIR"] = str(artifacts)
    base_url = manifest.metadata.get("base_url")
    if not isinstance(base_url, str) or not base_url.strip():
        raise ContractError("UI Runner 缺少目标网址")
    environment["TESTPILOT_UI_BASE_URL"] = base_url
    local_browsers = Path(__file__).resolve().parents[3] / ".playwright-browsers"
    if local_browsers.is_dir():
        environment["PLAYWRIGHT_BROWSERS_PATH"] = str(local_browsers)
    try:
        requested = manifest.metadata.get("case_ids") or []
        if requested:
            if not isinstance(requested, list) or not all(isinstance(item, str) and item for item in requested):
                raise RuntimeError("metadata.case_ids 必须是用例 ID 数组")
            try:
                collected = subprocess.run(
                    [sys.executable, "-m", "pytest", *map(str, paths), *browser_options, "--collect-only", "-q"],
                    cwd=assets_root, env=environment, capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=manifest.policy.timeout_seconds, check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError(f"收集 UI 用例超时（{manifest.policy.timeout_seconds} 秒），浏览器尚未开始执行。") from exc
            found = [match.group() for line in collected.stdout.splitlines() if "::" in line
                     if (match := re.search(r"(?:UI|BAIDU)-[A-Z0-9-]*\d+", line))]
            data_counts = manifest.metadata.get("case_data_counts") or {}
            if not isinstance(data_counts, dict) or any(
                    not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= 500
                    for count in data_counts.values()):
                raise RuntimeError("case_data_counts 必须是 1–500 的数据行数")
            expected = [case_id for _browser in dict.fromkeys(browsers) for case_id in requested
                        for _ in range(data_counts.get(case_id, 1))]
            ordered = manifest.metadata.get("test_type") == "crud"
            if collected.returncode or (found != expected if ordered else sorted(found) != sorted(expected)):
                raise RuntimeError("收集用例与任务冻结清单不一致：" +
                                   f"期望 {expected}，实际 {found}；{collected.stderr[-400:]}")
        cancel_file = artifacts / "cancel.request"
        if manifest.metadata.get("cancel_file") and Path(str(manifest.metadata["cancel_file"])).resolve() != cancel_file:
            raise RuntimeError("取消请求文件必须位于本次 Run 产物目录")
        retry = int(manifest.metadata.get("retry") or 0)
        if retry not in {0, 1, 2} or (manifest.policy.allow_mutation and retry):
            raise RuntimeError("只读用例最多重试两次，写入用例不得自动重试")
        logs = []
        for attempt in range(retry + 1):
            if cancel_file.is_file():
                raise _RunCancelled("用户取消了 UI 测试任务")
            if manifest.metadata.get("cancel_file"):
                completed = _run_cancellable(command, assets_root=assets_root, environment=environment,
                                             timeout=manifest.policy.timeout_seconds, cancel_file=cancel_file)
            else:
                completed = subprocess.run(
                    command, cwd=assets_root, env=environment, capture_output=True,
                    text=True, encoding="utf-8", errors="replace",
                    timeout=manifest.policy.timeout_seconds, check=False,
                )
            log = completed.stdout + "\n" + completed.stderr
            logs.append(f"[ATTEMPT {attempt + 1}/{retry + 1}]\n" + log)
            (artifacts / "runner.log").write_text("\n".join(logs), encoding="utf-8")
            if not (artifacts / "junit.xml").is_file() or not (artifacts / "report.html").is_file():
                raise RuntimeError(f"pytest 未生成完整产物，退出码 {completed.returncode}：{log[-1200:]}")
            cases, summary = _read_junit(artifacts / "junit.xml")
            data_ids = manifest.metadata.get("case_data_ids") or {}
            for case in cases:
                row_index = case.get("data_row", 0) - 1
                ids = data_ids.get(case["case_id"], [])
                if 0 <= row_index < len(ids):
                    case["data_id"] = ids[row_index]
            if not cases:
                raise RuntimeError(f"未收集到 UI 用例：{log[-1200:]}")
            if attempt >= retry or not (summary["failed"] or summary["error"] or completed.returncode):
                break
            previous = artifacts / "attempts" / str(attempt + 1)
            previous.mkdir(parents=True, exist_ok=True)
            for filename in ("junit.xml", "report.html"):
                shutil.copy2(artifacts / filename, previous / filename)
            if (artifacts / "playwright").is_dir():
                shutil.copytree(artifacts / "playwright", previous / "playwright")
        attempts = attempt + 1
        if summary["failed"] or summary["error"] or completed.returncode:
            status = "failed"
        elif any(case["status"] == "blocked" for case in cases):
            status = "blocked"
        else:
            status = "passed" if summary["passed"] and not summary["skipped"] else "blocked"
        cleanup_error = None
        if manifest.policy.allow_mutation and manifest.metadata.get("test_type") == "crud":
            plans = manifest.metadata.get("cleanup_plan")
            if not requested or not isinstance(plans, list) or len(plans) != 1 or not isinstance(plans[0], dict) or plans[0].get("case_id") != requested[-1]:
                cleanup_error = "CRUD 任务必须由最后的删除用例提交清理台账"
        if manifest.policy.allow_mutation and not cleanup_error:
            plans = manifest.metadata["cleanup_plan"]
            if not isinstance(plans, list) or not plans:
                cleanup_error = "写入用例的清理方案无效"
            else:
                for plan in plans:
                    case_id = plan.get("case_id") if isinstance(plan, dict) else None
                    if not isinstance(case_id, str) or not re.fullmatch(r"UI-[A-Z0-9-]*\d+", case_id):
                        cleanup_error = "写入用例的清理方案缺少有效用例 ID"
                        break
                    ledger_path = artifacts / "resource_ledger" / f"{case_id}.json"
                    try:
                        resources = json.loads(ledger_path.read_text(encoding="utf-8"))["resources"]
                        if not isinstance(resources, list) or not resources or any(
                            not isinstance(item, dict) or not item.get("id") or item.get("cleaned") is not True
                            for item in resources
                        ):
                            cleanup_error = f"{case_id} 的资源台账缺少已清理记录"
                    except (OSError, ValueError, KeyError, TypeError):
                        cleanup_error = f"{case_id} 未生成有效的资源清理台账"
                    if cleanup_error:
                        break
        if manifest.policy.allow_mutation and cleanup_error:
            cases.append({"case_id": "cleanup", "name": "资源清理", "status": "error",
                          "error": cleanup_error, "duration_seconds": 0.0})
            summary["total"] += 1
            summary["error"] += 1
            status = "failed"
        artifacts_index = {"root": str(artifacts), "junit": "junit.xml", "html": "report.html", "log": "runner.log"}
        if (artifacts / "attempts").is_dir():
            artifacts_index["attempts"] = "attempts"
        if (artifacts / "resource_ledger").is_dir():
            artifacts_index["resource_ledger"] = "resource_ledger"
        if (artifacts / "playwright").is_dir():
            artifacts_index["playwright"] = "playwright"
        for key, filename in (("search_screenshot", "search-results.png"),
                              ("result_screenshot", "result-page.png"), ("captcha_screenshot", "captcha.png")):
            if (artifacts / filename).is_file():
                artifacts_index[key] = filename
        result = RunResult(
            run_id=manifest.run_id, status=status, summary=summary,
            cases=tuple(cases), artifacts=artifacts_index, started_at=started_at,
            finished_at=datetime.now(UTC).isoformat(timespec="seconds"),
            metadata={**manifest.metadata, "asset_sha256": _asset_hash(assets_root, paths),
                      "runner_version": manifest.runner_version, "return_code": completed.returncode,
                      "attempts": attempts},
            error=cleanup_error,
        ).to_dict()
        RunResult.from_dict(result)
        (artifacts / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result
    except _RunCancelled as exc:
        result = write_runner_error_evidence(artifacts, manifest.run_id, str(exc))
        result["status"] = "cancelled"
        result["summary"] = {"total": 0, "passed": 0, "failed": 0, "error": 0, "skipped": 1}
        result["metadata"]["failure_phase"] = "cancelled"
        (artifacts / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result
    except (OSError, subprocess.TimeoutExpired, RuntimeError, ET.ParseError) as exc:
        return write_runner_error_evidence(artifacts, manifest.run_id, str(exc))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="执行受控 UI Runner 并输出 Result v1")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--assets-root", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        payload = json.loads(args.manifest.read_text(encoding="utf-8"))
        result = run_ui_manifest(payload, args.assets_root)
    except (OSError, ValueError, ContractError, json.JSONDecodeError) as exc:
        parser.exit(2, f"UI Runner 无法启动：{exc}\n")
    print(json.dumps({"run_id": result["run_id"], "status": result["status"],
                      "result": str(Path(payload["artifacts_dir"]) / "result.json")}, ensure_ascii=False))
    return 0 if result["status"] == "passed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
