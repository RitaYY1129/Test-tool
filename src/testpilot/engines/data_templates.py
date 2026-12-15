from __future__ import annotations

import copy
import json
import re
from datetime import datetime
from uuid import uuid4

import httpx

from testpilot.engines.assertions import evaluate
from testpilot.engines.authentication import AuthenticatedClient, load_environment, relative_path
from testpilot.engines.ui_case_assets import parse_case_data
from testpilot.engines.variables import VARIABLE, extract_values, resolve


_SECRET_FIELD = re.compile(r"password|passwd|token|secret|authorization|cookie|api.?key|密码|口令|令牌", re.I)


def _setting(project_id: int) -> str:
    return f"data_templates:{project_id}"


def list_data_templates(db, project_id: int) -> list[dict]:
    return json.loads(db.get_setting(_setting(project_id), "[]"))


def save_data_templates(db, project_id: int, templates: list[dict]) -> None:
    if not isinstance(templates, list):
        raise ValueError("测试数据模板必须是 JSON 数组。")
    names = set()
    for template in templates:
        if not isinstance(template, dict):
            raise ValueError("每个数据模板应为 JSON 对象。")
        name = template.get("name")
        if not isinstance(name, str) or not name.strip() or name in names:
            raise ValueError("每个数据模板需要有唯一名称。")
        names.add(name)
        module = template.get("module", "")
        if not isinstance(module, str) or len(module.strip()) > 40:
            raise ValueError(f"「{name}」的所属模块须为不超过 40 字的文本。")
        parse_case_data(json.dumps(template.get("rows"), ensure_ascii=False))
        lookups = template.get("lookups", [])
        if not isinstance(lookups, list):
            raise ValueError(f"「{name}」的 lookups 必须是数组。")
        for lookup in lookups:
            if not isinstance(lookup, dict) or not isinstance(lookup.get("path"), str):
                raise ValueError(f"「{name}」的每个取数步骤都需要配置 path。")
            relative_path(lookup["path"])
            if lookup.get("method", "GET") not in {"GET", "HEAD"}:
                raise ValueError(f"「{name}」的取数步骤需要使用 GET 或 HEAD。")
            if not isinstance(lookup.get("query", {}), dict):
                raise ValueError("取数步骤的 query 必须是 JSON 对象。")
            for rules, key in ((lookup.get("extract", []), "variable"), (lookup.get("assertions", []), "type")):
                if not isinstance(rules, list) or any(not isinstance(rule, dict) or not rule.get(key) for rule in rules):
                    raise ValueError(f"「{name}」的提取或断言规则格式有误。")
    db.set_setting(_setting(project_id), json.dumps(templates, ensure_ascii=False))


def template_summary(template: dict) -> dict:
    rows = template.get("rows")
    return {"name": template.get("name", ""), "module": template.get("module", ""),
            "preset": template.get("preset", ""), "seed": template.get("seed", ""),
            "rows": len(rows) if isinstance(rows, list) else 0,
            "lookups": len(template.get("lookups") or []),
            "updated_at": template.get("updated_at", "")}


def save_data_template(db, project_id: int, template: dict, *, create: bool) -> list[dict]:
    templates = list_data_templates(db, project_id)
    name = template.get("name")
    exists = any(item.get("name") == name for item in templates)
    if create and exists:
        raise ValueError("当前项目已有同名数据集，请换一个名称。")
    if not create and not exists:
        raise LookupError("数据集不存在。")
    stored = {**template, "updated_at": datetime.now().isoformat(timespec="seconds")}
    updated = [stored if item.get("name") == name else item for item in templates] if exists else [*templates, stored]
    save_data_templates(db, project_id, updated)
    return list_data_templates(db, project_id)


def delete_data_template(db, project_id: int, name: str) -> list[dict]:
    templates = list_data_templates(db, project_id)
    remaining = [item for item in templates if item.get("name") != name]
    if len(remaining) == len(templates):
        raise LookupError("数据集不存在。")
    save_data_templates(db, project_id, remaining)
    return remaining


def _public_fields(value):
    if isinstance(value, dict):
        return {key: _public_fields(item) for key, item in value.items() if not _SECRET_FIELD.search(str(key))}
    if isinstance(value, list):
        return [_public_fields(item) for item in value]
    return value


def prepare_data_rows(db, project_id: int, environment: str, name: str, *, runtime: dict | None = None,
                      authorized: bool | None = None) -> list[dict]:
    template = next((item for item in list_data_templates(db, project_id) if item["name"] == name), None)
    if template is None:
        raise ValueError(f"数据模板不存在：{name}")
    runtime = load_environment(db, project_id, environment) if runtime is None else runtime
    variables = {**_public_fields(runtime["variables"]), "UUID": str(uuid4())}
    lookups = template.get("lookups") or []
    if lookups:
        if authorized is None:
            authorized = db.get_setting(f"environment_authorized:{project_id}:{environment}") == "1"
        if not authorized:
            raise ValueError("请先确认取数使用的环境为授权测试环境。")
        client = AuthenticatedClient(runtime["base_url"], runtime["headers"], runtime["variables"], db.list_endpoints(project_id))
        for index, step in enumerate(lookups, 1):
            path = resolve(step["path"], variables)
            query = resolve(step.get("query", {}), variables)
            if VARIABLE.search(json.dumps([path, query])):
                raise ValueError(f"第 {index} 个取数步骤有未准备的变量。")
            try:
                result = client.request(step.get("method", "GET"), path, params=query)
            except httpx.HTTPError as exc:
                raise ValueError(f"第 {index} 个取数步骤连接失败（{type(exc).__name__}）。") from exc
            assertions = [evaluate(rule, result.status_code, result.elapsed_ms, result.body)
                          for rule in resolve(step.get("assertions", []), variables)]
            if not 200 <= result.status_code < 300 or any(not item["passed"] for item in assertions):
                raise ValueError(f"第 {index} 个取数步骤未满足数据条件（HTTP {result.status_code}）。")
            extracted = extract_values(result.body, {}, step.get("extract", []))
            required = {rule["variable"] for rule in step.get("extract", [])}
            if required - _public_fields(extracted).keys() or "***" in extracted.values():
                raise ValueError(f"第 {index} 个取数步骤缺少可用于数据模板的字段。")
            variables.update(_public_fields(extracted))
    rows = resolve(template["rows"], variables)
    if VARIABLE.search(json.dumps(rows)):
        raise ValueError("数据行有未准备的变量，请检查取数规则。")
    if _public_fields(rows) != rows:
        raise ValueError("测试数据行不能包含鉴权凭据。")
    return parse_case_data(json.dumps(rows, ensure_ascii=False))


def bind_request_data(request: dict, row: dict) -> dict:
    request = resolve(copy.deepcopy(request), row)
    for key in ("query", "body", "path_parameters"):
        values = request.get(key)
        if isinstance(values, dict):
            values.update({name: row[name] for name in values if name in row and name != "data_id"})
    return request
