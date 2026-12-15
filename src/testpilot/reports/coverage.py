from __future__ import annotations

from collections import defaultdict
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET
import json
import re


def _text(item, label, *, required=True, limit=200) -> str:
    if not isinstance(item, str) or len(item.strip()) > limit or required and not item.strip():
        raise ValueError(f"{label}格式错误。")
    return item.strip()


_ATTACHMENT_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
_ATTACHMENT_NAME = re.compile(r"[0-9a-f]{32}\.(?:png|jpg|gif|webp)")
_ATTACHMENT_LIMIT = 2 * 1024 * 1024
DEFECT_KINDS = ("接口", "UI", "性能", "无障碍", "兼容性", "视觉", "数据", "工业", "混编", "套件", "故障", "可靠性", "功能")


def _attachments(items) -> list[dict]:
    """缺陷图片附件只保存元数据，文件本体由附件接口落盘。"""
    if items in (None, ""):
        return []
    if not isinstance(items, list) or len(items) > 8:
        raise ValueError("每条记录最多附加 8 张图片。")
    rows, seen = [], set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("附件必须是对象。")
        identifier = item.get("id")
        if not isinstance(identifier, str) or not _ATTACHMENT_NAME.fullmatch(identifier):
            raise ValueError("附件标识无效，请重新上传。")
        if identifier in seen:
            continue
        seen.add(identifier)
        kind = item.get("type")
        if kind not in _ATTACHMENT_TYPES:
            raise ValueError("附件仅支持 PNG、JPEG、GIF 或 WebP 图片。")
        size = item.get("size")
        if type(size) is not int or not 0 < size <= _ATTACHMENT_LIMIT:
            raise ValueError("附件大小超出限制。")
        rows.append({"id": identifier, "name": _text(item.get("name", ""), "附件名称", required=False, limit=120),
                     "type": kind, "size": size})
    return rows


def _metric(covered: int, total: int) -> dict:
    return {"covered": covered, "total": total, "percent": round(covered * 100 / total, 2) if total else None}


def _code_coverage(source: dict) -> dict:
    kind, content = source.get("format"), source.get("content")
    if not isinstance(content, str) or not content or len(content) > 5_000_000:
        raise ValueError("覆盖率产物须为不超过 5 MB 的文本。")
    try:
        if kind == "istanbul":
            lines = json.loads(content)["total"]["lines"]
            covered, total = lines["covered"], lines["total"]
        else:
            if re.search(r"<!DOCTYPE|<!ENTITY", content, flags=re.I) and kind != "jacoco":
                raise ValueError("覆盖率 XML 不支持实体声明。")
            if re.search(r"<!ENTITY|\[\s*<!", content, flags=re.I):
                raise ValueError("覆盖率 XML 不支持实体声明。")
            root = ET.fromstring(content)
            if kind == "jacoco" and root.tag == "report":
                line = root.find("./counter[@type='LINE']")
                if line is None:
                    raise ValueError("JaCoCo 报告没有 LINE 计数。")
                covered = int(line.attrib["covered"])
                total = covered + int(line.attrib["missed"])
            elif kind == "cobertura" and root.tag == "coverage":
                covered, total = int(root.attrib["lines-covered"]), int(root.attrib["lines-valid"])
            else:
                raise ValueError("覆盖率格式须为 jacoco、cobertura 或 istanbul。")
    except (ET.ParseError, KeyError, TypeError, AttributeError):
        raise ValueError("覆盖率产物缺少有效的行覆盖计数。") from None
    if type(covered) is not int or type(total) is not int or not 0 <= covered <= total <= 1_000_000_000:
        raise ValueError("覆盖率计数无效。")
    return {"format": kind, **_metric(covered, total)}


def project_cases(db, project_id) -> dict:
    cases = {f"api:{row['id']}": row["name"] for row in db.list_test_cases(project_id)}
    cases.update({f"scenario:{row['id']}": row["name"] for row in db.list_scenario_cases(project_id)})
    return cases


def _catalog_entries(items, kind, cases) -> list:
    if not isinstance(items, list) or len(items) > 3000:
        raise ValueError(f"{kind}须为不超过 3000 条的列表。")
    ids, rows = set(), []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError(f"{kind}条目必须是对象。")
        key = _text(item.get("id"), "条目 ID", limit=80)
        if key in ids:
            raise ValueError(f"条目 ID 重复：{key}")
        ids.add(key)
        row = {"id": key, "title": _text(item.get("title"), "标题"),
               "owner": _text(item.get("owner", ""), "负责人", required=False)}
        if kind == "pages":
            path = _text(item.get("path"), "页面路径")
            if not path.startswith("/") or path.startswith("//") or "?" in path or "#" in path:
                raise ValueError("页面路径须为站内路径，不能包含查询参数或片段。")
            row["path"] = path
        else:
            refs = item.get("cases", [])
            if not isinstance(refs, list) or any(not isinstance(ref, str) or ref not in cases for ref in refs):
                raise ValueError(f"{key} 引用了当前项目中不存在的用例。")
            row["cases"] = list(dict.fromkeys(refs))
            for field, label, limit in (("description", "正文", 30_000), ("source", "来源文件", 240)):
                if field in item:
                    row[field] = _text(item[field], label, limit=limit, required=False)
            row["attachments"] = _attachments(item.get("attachments"))
            if kind == "defects":
                label = item.get("kind", "功能")
                if not isinstance(label, str) or label not in DEFECT_KINDS:
                    raise ValueError(f"{key} 的缺陷类型无效。")
                row["kind"] = label
        rows.append(row)
    return rows


def update_catalog(db, project_id, release, payload) -> dict:
    catalog = db.get_coverage_catalog(project_id, release)
    cases = project_cases(db, project_id)
    for kind in ("requirements", "pages", "defects"):
        if kind in payload:
            catalog[kind] = _catalog_entries(payload[kind], kind, cases)
    if "coverage_report" in payload:
        source = payload["coverage_report"]
        if not isinstance(source, dict):
            raise ValueError("覆盖率报告须为对象。")
        catalog["code"] = _code_coverage(source)
    db.save_coverage_catalog(project_id, release, catalog)
    return catalog


def analyze_coverage(db, project_id, release) -> dict:
    catalog = db.get_coverage_catalog(project_id, release)
    cases = project_cases(db, project_id)
    latest = {}
    requests, reached, clusters = set(), set(), defaultdict(list)
    for row in db.list_coverage_evidence(project_id, release):
        run = json.loads(row["summary_json"])
        if run.get("baseline_capture"):
            continue
        record = json.loads(row["result_json"])
        scenario_id = record.get("scenario_id") or run.get("scenario_id")
        ref = (f"api:{row['case_id']}" if row["case_id"] is not None else f"scenario:{scenario_id}" if scenario_id else None)
        if ref in cases:
            latest.setdefault(ref, {"run_id": row["run_id"], "status": row["status"], "finished_at": row["finished_at"]})
        steps = record.get("steps", [record])
        for step in steps:
            if step.get("page_path") and step["status"] == "passed":
                reached.add(step["page_path"])
            http = step.get("request") or {}
            received = type(step.get("status_code")) is int or any(
                type(item.get("status_code")) is int for item in step.get("observations", []))
            if received and isinstance(http.get("method"), str) and isinstance(http.get("path"), str):
                requests.add((http["method"], urlsplit(http["path"]).path))
            if step["status"] in {"failed", "error"}:
                checks = sorted(str(check.get("type", "")) for check in step.get("assertions", []) if not check.get("passed"))
                kind = step.get("failure_kind") or ("assertion" if step["status"] == "failed" else "engine")
                signature = (kind, http.get("method", ""), step.get("status_code") or 0,
                             tuple(checks), step.get("message", ""), str(step.get("error") or ""))
                clusters[signature].append({"run_id": row["run_id"], "case": record.get("name", ""),
                                            "step": step.get("name", record.get("name", ""))})
    endpoint_keys = {(item["method"], item["path"]) for item in db.list_endpoints(project_id)
                     if item["source_kind"] in {"openapi", "swagger"}}
    patterns = []
    for method, path in sorted(endpoint_keys):
        parts = re.split(r"\{[^{}]+\}", path)
        if len(parts) > 1:
            patterns.append((method, path, re.compile("[^/]+".join(map(re.escape, parts))), len(parts), sum(map(len, parts))))
    patterns.sort(key=lambda entry: (entry[3], -entry[4]))
    covered_endpoints = set()
    for method, path in requests:
        if (method, path) in endpoint_keys:
            covered_endpoints.add((method, path))
        elif matched := next((entry for entry in patterns if entry[0] == method and entry[2].fullmatch(path)), None):
            covered_endpoints.add((method, matched[1]))
    untested_endpoints = [{"method": method, "path": path} for method, path in sorted(endpoint_keys - covered_endpoints)]
    linked = set()

    def traced(kind):
        items = []
        for row in catalog.get(kind, []):
            refs = [{"id": ref, "name": cases[ref], "latest": latest.get(ref)} for ref in row["cases"] if ref in cases]
            if kind == "requirements":
                linked.update(item["id"] for item in refs)
            items.append({**row, "links": refs})
        return items

    requirements, defects = traced("requirements"), traced("defects")
    uncovered_requirements = [row for row in requirements if not row["links"]]
    pages = catalog.get("pages", [])
    uncovered_pages = [row for row in pages if row["path"] not in reached]
    metrics = {
        "requirements": _metric(len(requirements) - len(uncovered_requirements), len(requirements)),
        "api": _metric(len(endpoint_keys) - len(untested_endpoints), len(endpoint_keys)),
        "pages": _metric(len(pages) - len(uncovered_pages), len(pages)),
        "code": catalog.get("code") or _metric(0, 0),
    }
    weighted_rates = [(metrics[key]["percent"], weight) for key, weight in
                      (("requirements", .35), ("api", .25), ("pages", .25), ("code", .15))]
    return {
        "release": release, "releases": db.list_coverage_releases(project_id), "metrics": metrics, "catalog": catalog,
        "requirements": requirements, "defects": defects, "uncovered_requirements": uncovered_requirements,
        "available_cases": [{"id": identifier, "name": name} for identifier, name in cases.items()],
        "combined_percent": round(sum(rate * weight for rate, weight in weighted_rates), 2)
        if all(rate is not None for rate, _ in weighted_rates) else None,
        "untested_endpoints": untested_endpoints, "uncovered_pages": uncovered_pages,
        "orphan_cases": [{"id": ref, "name": name} for ref, name in cases.items() if ref not in linked],
        "unverified_defects": [row for row in defects if not any(link["latest"] for link in row["links"])],
        "failure_clusters": [{"kind": key[0], "status_code": key[2], "assertions": key[3], "reason": key[4] or key[5],
                              "count": len(items), "examples": items[:10]}
                             for key, items in sorted(clusters.items(), key=lambda pair: -len(pair[1]))[:50]],
    }
