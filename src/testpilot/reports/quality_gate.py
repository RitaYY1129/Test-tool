from __future__ import annotations

from collections import Counter
import json
from math import ceil, isfinite
import re
from xml.etree import ElementTree as ET

from testpilot.storage.database import Database

DEFAULT_POLICY = {"min_pass_rate": 98, "max_p95_ms": 800}
_STATUSES = {"passed", "failed", "error", "skipped"}
_XML_INVALID = re.compile(r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def _number(value) -> bool:
    return type(value) in (int, float) and abs(value) <= 1_000_000_000 and isfinite(value)


def validate_policy(policy: dict) -> dict:
    rate = policy.get("min_pass_rate")
    latency = policy.get("max_p95_ms")
    if not _number(rate) or not 0 <= rate <= 100:
        raise ValueError("最低通过率须介于 0% 和 100% 之间。")
    if not _number(latency) or latency <= 0:
        raise ValueError("接口 P95 上限须为正数。")
    rules = {"min_pass_rate": rate, "max_p95_ms": latency}
    accessibility = policy.get("max_accessibility_issues")
    if accessibility is not None:
        if type(accessibility) is not int or not 0 <= accessibility < 200:
            raise ValueError("基础无障碍问题上限须为 0–199 的整数。")
        rules["max_accessibility_issues"] = accessibility
    return rules


def project_policy(db: Database, project_id: int) -> dict:
    rules = json.loads(db.get_setting(f"quality_gate:{project_id}", json.dumps(DEFAULT_POLICY)))
    if (reconciliation := db.reconciliation_gate(project_id)) is not None:
        rules["reconciliation"] = reconciliation
    return rules


def save_policy(db: Database, project_id: int, policy: dict) -> dict:
    rules = validate_policy(policy)
    db.set_setting(f"quality_gate:{project_id}", json.dumps(rules))
    return rules


def evaluate_gate(run: dict, results: list[dict], policy: dict) -> dict:
    summary = json.loads(run.get("summary_json") or "{}")
    total = run.get("planned_total") or summary.get("total") or len(results)
    counts = Counter(item.get("status") for item in results)
    complete = (run["status"] == "completed" and not summary.get("stopped") and not summary.get("baseline_capture") and total > 0
                and total == len(results) and counts.keys() <= _STATUSES and counts["skipped"] < total)
    pass_rate = counts["passed"] * 100 / total if complete else None
    http_results = (observation for result in results for step in result.get("steps", [result])
                    for observation in step.get("observations", [step])
                    if type(observation.get("status_code")) is int and observation.get("kind", "api") == "api")
    samples = sorted(elapsed for step in http_results
                     if _number(elapsed := step.get("http_elapsed_ms", step.get("elapsed_ms"))) and elapsed >= 0)
    p95 = samples[ceil(len(samples) * 0.95) - 1] if complete and samples else None
    checks = [
        _check("pass_rate", pass_rate, policy["min_pass_rate"], ">="),
        _check("p95_ms", p95, policy["max_p95_ms"], "<="),
    ]
    if "max_accessibility_issues" in policy:
        findings = [step.get("issue_count", len(step["issues"])) for result in results for step in result.get("steps", [])
                    if isinstance(step.get("issues"), list)]
        count = sum(findings) if complete and findings else None
        checks.append(_check("accessibility_issues", count, policy["max_accessibility_issues"], "<="))
    if "reconciliation" in policy:
        evidence = policy["reconciliation"]
        checks.append(_check("reconciliation_differences", evidence["count"], 0, "<=")
                      | {"evidence_id": evidence["id"]})
    states = {rule["state"] for rule in checks}
    return {
        "state": "blocked" if "blocked" in states else "pending" if "pending" in states else "passed",
        "checks": checks, "http_samples": len(samples),
    }


def _check(metric, actual, threshold, operator) -> dict:
    if actual is None:
        state = "pending"
    elif (operator == ">=" and actual >= threshold) or (operator == "<=" and actual <= threshold):
        state = "passed"
    else:
        state = "blocked"
    return {"metric": metric, "actual": actual, "operator": operator, "threshold": threshold, "state": state}


def junit_report(run: dict, results: list[dict]) -> bytes:
    records = list(results)
    summary = json.loads(run.get("summary_json") or "{}")
    total = run.get("planned_total") or summary.get("total") or len(records)
    if run["status"] != "completed" or summary.get("stopped") or len(records) != total or not records:
        records.append({"name": "执行完整性", "status": "error"})
    statuses = Counter(item.get("status") if item.get("status") in _STATUSES else "error" for item in records)
    suite = ET.Element("testsuite", name=f"TestPilot #{run['id']}", tests=str(len(records)),
                       failures=str(statuses["failed"]), errors=str(statuses["error"]), skipped=str(statuses["skipped"]))
    for item in records:
        elapsed = item.get("elapsed_ms")
        seconds = elapsed / 1000 if _number(elapsed) and elapsed >= 0 else 0
        name = _XML_INVALID.sub("", str(item.get("name") or "未命名用例"))
        case = ET.SubElement(suite, "testcase", name=name, classname="TestPilot", time=f"{seconds:.3f}")
        status = item.get("status")
        element = {"failed": "failure", "skipped": "skipped"}.get(status, "error")
        if status != "passed":
            ET.SubElement(case, element, message={"failure": "断言失败", "skipped": "用例跳过", "error": "执行错误"}[element])
    return ET.tostring(suite, encoding="utf-8", xml_declaration=True)
