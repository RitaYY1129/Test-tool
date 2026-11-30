from hashlib import sha256
import json
from pathlib import Path
import re

from testpilot.engines.browser_checks import BROWSERS, VISUAL_KEY, browser_targets, write_baseline


def baseline_file(db, project_id, case_id, target, key):
    if type(case_id) is not int or case_id < 1 or not isinstance(key, str) or not VISUAL_KEY.fullmatch(key):
        raise ValueError("视觉基线标识无效。")
    checked = browser_targets([target])[0]
    root = (db.path.parent / "visual-baselines" / str(project_id)).resolve()
    file = (root / str(case_id) / checked["browser"] / f"{checked['width']}x{checked['height']}" / (key + ".png")).resolve()
    if not file.is_relative_to(root):
        raise ValueError("视觉基线路径越界。")
    return file


def list_baselines(db, project_id):
    root = (db.path.parent / "visual-baselines" / str(project_id)).resolve()
    names = {row["id"]: row["name"] for row in db.list_scenario_cases(project_id)}
    rows = []
    for file in sorted(root.glob("*/*/*/*.png")):
        case, browser, viewport, _ = file.relative_to(root).parts
        if not case.isdecimal() or browser not in BROWSERS or not re.fullmatch(r"\d+x\d+", viewport) or not VISUAL_KEY.fullmatch(file.stem):
            continue
        if not file.resolve().is_relative_to(root) or not file.is_file():
            continue
        width, height = map(int, viewport.split("x"))
        history = file.parent / "history" / file.stem
        rows.append({"case_id": int(case), "case": names.get(int(case), f"用例 #{case}"), "key": file.stem,
                     "target": {"browser": browser, "width": width, "height": height},
                     "versions": sum(1 for item in history.glob("*.png") if item.resolve().is_relative_to(root))})
    return rows


def review_id(run_id, result_index, step_index):
    return f"{run_id}:{result_index}:{step_index}"


def evidence_rows(workspace, project_id):
    visual, accessibility = [], []
    for run in workspace.db.list_runs(project_id)[:30]:
        if run["status"] == "running":
            continue
        for result_index, result in enumerate(workspace.run_results(run["id"])):
            target = result.get("browser_target")
            for step_index, step in enumerate(result.get("steps", [])):
                identifier = review_id(run["id"], result_index, step_index)
                base = {"id": identifier, "run_id": run["id"], "case": result.get("name") or "未命名用例",
                        "step": step.get("name") or "浏览器检查", "target": target,
                        "status": step.get("status", "error"), "environment": run["environment"]}
                if step.get("visual_key") and not step.get("baseline_recorded"):
                    decision = workspace.db.get_setting(f"visual-review:{project_id}:{identifier}", "")
                    visual.append({**base, "decision": decision, "images": step.get("visual_images", []),
                                   "ratio": step.get("actual"), "key": step["visual_key"]})
                if "issues" in step:
                    accessibility.append({**base, "issues": step["issues"], "truncated": step.get("issues_truncated", False),
                                          "count": step.get("issue_count", len(step["issues"])), "manual": step.get("manual_count", 0),
                                          "profile": step.get("axe_profile", "basic"), "path": step.get("page_path", ""),
                                          "case_id": result.get("scenario_id"), "step_index": step_index})
    return {"visual": visual, "accessibility": accessibility, "findings": accessibility_findings(workspace, project_id, accessibility)}


def accessibility_findings(workspace, project_id, scans):
    def scope(row):
        return json.dumps([row[key] for key in ("case_id", "step_index", "environment", "target", "profile", "path")], sort_keys=True)

    latest = {}
    findings = {}
    for scan in scans:
        group = scope(scan)
        latest.setdefault(group, scan)
        for issue in scan["issues"]:
            identifier = sha256(json.dumps([group, issue.get("rule"), issue.get("locator") or issue.get("element")],
                                           ensure_ascii=False).encode()).hexdigest()
            if identifier in findings:
                continue
            note = json.loads(workspace.db.get_setting(f"a11y:{project_id}:{identifier}", "{}"))
            followup = latest[group]
            verified = (note.get("state") == "ready" and scan["profile"] != "basic" and not issue.get("manual")
                        and not followup["truncated"] and followup["run_id"] > max(scan["run_id"], note.get("run_id", 0))
                        and not any(item.get("rule") == issue.get("rule")
                                    and (item.get("locator") or item.get("element")) == (issue.get("locator") or issue.get("element"))
                                    for item in followup["issues"]))
            findings[identifier] = {**issue, "id": identifier, "case": scan["case"], "run_id": scan["run_id"],
                                    "profile": scan["profile"], "state": "verified" if verified else note.get("state", "open"),
                                    "owner": note.get("owner", ""), "verified_run": followup["run_id"] if verified else None}
    return list(findings.values())


def triage_accessibility(workspace, project_id, payload):
    identifier = payload.get("id")
    state = payload.get("state")
    owner = payload.get("owner")
    if (not isinstance(identifier, str) or not re.fullmatch(r"[a-f0-9]{64}", identifier)
            or state not in ("open", "fixing", "ready") or not isinstance(owner, str) or len(owner) > 120):
        raise ValueError("无障碍问题的分派信息无效。")
    with workspace.lock:
        finding = next((row for row in evidence_rows(workspace, project_id)["findings"] if row["id"] == identifier), None)
        if not finding:
            raise LookupError("无障碍问题不存在。")
        workspace.db.set_setting(f"a11y:{project_id}:{identifier}", json.dumps(
            {"state": state, "owner": owner.strip(), "run_id": finding["run_id"]}, ensure_ascii=False))
    return {"saved": True}


def decide_visual(workspace, project_id, identifier, decision):
    if not isinstance(identifier, str) or not re.fullmatch(r"[1-9]\d*:\d+:\d+", identifier) or decision not in {"approved", "rejected"}:
        raise ValueError("审核记录无效。")
    run_id, result_index, step_index = map(int, identifier.split(":"))
    with workspace.lock:
        run = workspace.db.get_project_run(project_id, run_id)
        if not run or run["status"] == "running":
            raise LookupError("视觉审核记录不存在。")
        if workspace.jobs:
            raise ValueError("请等待正在执行的任务结束后再审核。")
        records = workspace.run_results(run_id)
        try:
            record = records[result_index]
            step = record["steps"][step_index]
        except (IndexError, KeyError):
            raise LookupError("视觉审核记录不存在。") from None
        setting = f"visual-review:{project_id}:{identifier}"
        if not step.get("visual_key") or step.get("baseline_recorded") or step["status"] not in {"failed", "error"}:
            raise ValueError("此记录没有待审核的视觉差异。")
        if workspace.db.get_setting(setting, ""):
            raise ValueError("该差异已审核，请刷新列表。")
        if decision == "approved":
            baseline = baseline_file(workspace.db, project_id, record.get("scenario_id"), record.get("browser_target"), step["visual_key"])
            current = next((name for name in step.get("visual_images", []) if name.endswith("-current.png")), "")
            candidate = workspace.task_artifact(project_id, run_id, current)
            digest = sha256(baseline.read_bytes()).hexdigest() if baseline.is_file() else None
            if digest != step.get("baseline_digest"):
                raise ValueError("基线在本次执行后已变更，请重新比较。")
            write_baseline(baseline, candidate.read_bytes())
        workspace.db.set_setting(setting, decision)
        workspace.db.audit(project_id, "visual_review", {"run_id": run_id, "record": identifier, "decision": decision})
    return {"decision": decision}
