from datetime import datetime, timezone
from hashlib import sha256
from hmac import compare_digest
from itertools import islice
from secrets import token_urlsafe
from urllib.parse import urlsplit
import json
import re

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry
from referencing.exceptions import Unresolvable


def _load(db, project_id, section):
    return json.loads(db.get_setting(f"validation:{project_id}:{section}", "{}"))


def _save(db, project_id, section, data):
    db.set_setting(f"validation:{project_id}:{section}", json.dumps(data, ensure_ascii=False))


def _text(value, limit=120):
    return value.strip()[:limit] if isinstance(value, str) else ""


def _validator(schema):
    if not isinstance(schema, (dict, bool)):
        raise ValueError("请选择有效的 JSON Schema 2020-12 文件。")
    if len(json.dumps(schema)) > 64_000:
        raise ValueError("Schema 最大为 64 KB。")
    nodes = [schema]
    while nodes:
        value = nodes.pop()
        if isinstance(value, dict):
            for key in ("$ref", "$dynamicRef"):
                if key in value and (not isinstance(value[key], str) or not value[key].startswith("#")):
                    raise ValueError("契约检查只接受文档内引用。")
            nodes.extend(value.values())
        elif isinstance(value, list):
            nodes.extend(value)
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as error:
        raise ValueError("JSON Schema 定义无效。") from error
    return Draft202012Validator(schema, registry=Registry())


def contract(db, project_id, payload):
    presets = _load(db, project_id, "presets")
    if payload is None:
        return {"presets": [{"id": identifier, "name": data["name"]} for identifier, data in presets.items()]}
    if payload.get("action") == "register":
        identifier, title = _text(payload.get("id"), 48), _text(payload.get("name"))
        if not re.fullmatch(r"[a-z][a-z0-9-]{1,47}", identifier) or not title:
            raise ValueError("校验规则需要名称和英文编号。")
        if identifier not in presets and len(presets) >= 30:
            raise ValueError("当前项目最多登记 30 套规则。")
        schema = payload.get("schema")
        _validator(schema)
        presets[identifier] = {"name": title, "schema": schema}
        _save(db, project_id, "presets", presets)
        return {"id": identifier}
    preset = payload.get("preset")
    schema = presets.get(preset, {}).get("schema") if isinstance(preset, str) and preset else payload.get("schema")
    if preset and schema is None:
        raise LookupError("规则不存在。")
    samples = payload.get("samples")
    if not isinstance(samples, list) or not 1 <= len(samples) <= 100 or len(json.dumps(samples)) > 300_000:
        raise ValueError("请提供 1–100 条已有样本，总大小不超过 300 KB。")
    validator = _validator(schema)
    if payload.get("action") == "boundaries":
        seed = samples[0]
        variants = [seed]
        if isinstance(seed, dict) and isinstance(schema, dict):
            required = schema.get("required", [])
            for key in required[:20]:
                if key in seed:
                    variants.append({name: value for name, value in seed.items() if name != key})
            for key, rules in islice(schema.get("properties", {}).items(), 15):
                if not isinstance(rules, dict):
                    continue
                variants.append({**seed, key: None})
                for limit, direction in (("minimum", -1), ("maximum", 1)):
                    if type(bound := rules.get(limit)) in (int, float) and abs(bound) <= 1_000_000:
                        variants.append({**seed, key: bound + direction})
        return {"samples": variants[:50]}
    rows = []
    try:
        for index, sample in enumerate(samples, 1):
            errors = [{"path": "/" + "/".join(str(key).replace("~", "~0").replace("/", "~1") for key in error.absolute_path),
                       "rule": str(error.validator)} for error in islice(validator.iter_errors(sample), 10)]
            rows.append({"sample": index, "passed": not errors, "issues": errors})
    except (RuntimeError, Unresolvable) as error:
        raise ValueError("无法校验，请检查 Schema 引用和嵌套深度。") from error
    return {"results": rows, "passed": sum(row["passed"] for row in rows), "total": len(rows)}


def securities(db, project_id, payload):
    findings = _load(db, project_id, "findings")
    if payload is None:
        return {"findings": list(findings.values())}
    if payload.get("action") == "triage":
        identifier, state = payload.get("id"), payload.get("state")
        owner, reason = _text(payload.get("owner")), _text(payload.get("reason"), 300)
        if not isinstance(identifier, str) or identifier not in findings:
            raise LookupError("安全发现不存在。")
        if state not in ("open", "fixing", "ready", "accepted") or (state == "accepted" and not reason):
            raise ValueError("接受风险时需要填写理由。")
        item = findings[identifier]
        item.update(state=state, owner=owner, reason=reason)
        _save(db, project_id, "findings", findings)
        db.audit(project_id, "security_finding_triage", {"id": identifier, "state": state, "owner": owner, "reason": reason})
        return {"findings": list(findings.values())}
    version = _text(payload.get("version"))
    document = payload.get("report")
    sites = document.get("site") if isinstance(document, dict) else None
    if not version or not isinstance(sites, list) or not sites or len(sites) > 50:
        raise ValueError("请选择 ZAP JSON 报告并填写被测版本。")
    imported = 0
    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for site in sites:
        if not isinstance(site, dict) or not isinstance(site.get("alerts"), list):
            raise ValueError("ZAP 报告缺少发现列表。")
        target = urlsplit(_text(site.get("@name"), 240))
        if target.scheme not in ("http", "https") or not target.hostname:
            raise ValueError("ZAP 报告包含无效的站点。")
        for alert in site["alerts"]:
            if not isinstance(alert, dict):
                raise ValueError("ZAP 发现格式无效。")
            rule, title = _text(str(alert.get("pluginid") or "")), _text(alert.get("alert"), 180)
            severity = {"3": "high", "2": "medium", "1": "low", "0": "info"}.get(str(alert.get("riskcode")))
            if not rule or not title or severity is None:
                raise ValueError("ZAP 发现缺少规则或风险等级。")
            site_label = target.hostname
            identifier = sha256(json.dumps([version, site_label, target.port, rule]).encode()).hexdigest()[:24]
            if identifier not in findings and len(findings) >= 500:
                raise ValueError("当前项目的安全台账已达 500 条上限。")
            item = findings.get(identifier, {"id": identifier, "state": "open", "owner": "",
                                             "reason": "", "first_seen": timestamp})
            if item["state"] == "ready":
                item["state"] = "open"
            item.update(title=title, severity=severity, rule=rule, target=site_label, version=version, last_seen=timestamp)
            findings[identifier] = item
            imported += 1
    _save(db, project_id, "findings", findings)
    db.audit(project_id, "security_report_import", {"version": version, "findings": imported})
    return {"imported": imported, "findings": list(findings.values())}


def rotate_token(db, project_id):
    token = token_urlsafe(32)
    db.set_setting(f"validation_api:{project_id}", sha256(token.encode()).hexdigest())
    return {"token": token}


def public_authorized(db, project_id, header):
    if not header.startswith("Bearer ") or len(header) > 120:
        return False
    expected = db.get_setting(f"validation_api:{project_id}")
    return bool(expected) and compare_digest(expected, sha256(header[7:].encode()).hexdigest())


def public_summary(db, project_id):
    findings = _load(db, project_id, "findings").values()
    return {"contract": contract(db, project_id, None), "reconciliation": db.reconciliation_gate(project_id),
            "security": {severity: sum(row["severity"] == severity for row in findings)
                         for severity in ("high", "medium", "low", "info")}}
