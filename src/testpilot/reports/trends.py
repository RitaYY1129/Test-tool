from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json


def analyze_trends(db, project_id: int, days: int) -> dict:
    local_zone = timezone(timedelta(hours=8))
    midnight = datetime.now(local_zone).replace(hour=0, minute=0, second=0, microsecond=0)
    since = (midnight - timedelta(days=days - 1)).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    daily = {}
    histories = defaultdict(dict)
    labels = {}
    for row in db.list_coverage_evidence(project_id, "", since=since):
        summary = json.loads(row["summary_json"] or "{}")
        if summary.get("baseline_capture") or summary.get("stopped") or row["status"] not in {"passed", "failed", "error"}:
            continue
        date = (datetime.fromisoformat(row["finished_at"]).replace(tzinfo=timezone.utc)
                .astimezone(local_zone).date().isoformat())
        day = daily.setdefault(date, {"day": date, "runs": set(), "passed": 0, "failed": 0, "durations": []})
        day["runs"].add(row["run_id"])
        status = "passed" if row["status"] == "passed" else "failed"
        day[status] += 1
        day["durations"].append(row["elapsed_ms"])
        record = json.loads(row["result_json"])
        identifier = record.get("scenario_id") or summary.get("scenario_id")
        ref = f"api:{row['case_id']}" if row["case_id"] is not None else f"scenario:{identifier}" if identifier else None
        if not ref:
            continue
        target = record.get("browser_target") or {}
        variant = (target.get("browser"), target.get("width"), target.get("height"))
        key = (ref, row["environment"], summary.get("environment_version", ""), variant)
        labels.setdefault(key, record.get("name") or ref)
        histories[key].setdefault(row["run_id"], set()).add(status)
    points = []
    for day in sorted(daily.values(), key=lambda item: item["day"]):
        samples = sorted(day.pop("durations"))
        points.append({**day, "runs": len(day["runs"]), "p95_ms": samples[(95 * len(samples) + 99) // 100 - 1]})
    flaky = []
    for key, runs in histories.items():
        passed = sum(value == {"passed"} for value in runs.values())
        failed = sum(value == {"failed"} for value in runs.values())
        if passed and failed:
            ref, environment, version, (browser, width, height) = key
            flaky.append({"name": labels[key], "ref": ref, "environment": environment, "version": version,
                          "target": f"{browser} {width}×{height}" if browser else "", "passed": passed,
                          "failed": failed, "run_id": next(iter(runs))})
    flaky.sort(key=lambda item: (-item["failed"], -item["run_id"]))
    return {"days": days, "points": points, "flaky": flaky[:50]}
