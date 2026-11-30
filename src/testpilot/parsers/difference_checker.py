from __future__ import annotations

import re

from testpilot.domain.api import ApiDocument, ApiEndpoint
from testpilot.parsers.har_parser import json_field_path


def compare_documents(left: ApiDocument, right: ApiDocument) -> dict:
    left_map = {x.key: x for x in left.endpoints}
    right_map = {x.key: x for x in right.endpoints}
    shared = {(key, key) for key in left_map.keys() & right_map.keys()}
    for captured, contract, capture_on_left in ((left_map, right_map, True), (right_map, left_map, False)):
        for key in captured.keys() - contract.keys():
            endpoint = captured[key]
            if endpoint.source != "har":
                continue
            candidates = [item.key for item in contract.values() if _matches_route(item, endpoint)]
            if len(candidates) == 1:
                pair = (key, candidates[0]) if capture_on_left else (candidates[0], key)
                shared.add(pair)
    differences = []
    for left_key, right_key in sorted(shared):
        a, b = left_map[left_key], right_map[right_key]
        a_params = {(x.name, x.location, x.required) for x in a.parameters}
        b_params = {(x.name, x.location, x.required) for x in b.parameters}
        fields = _compare_fields(a, b)
        if a_params != b_params or bool(a.security) != bool(b.security) or fields:
            differences.append({
                "endpoint": right_key if a.source == "har" else left_key,
                "left_only_parameters": sorted(a_params - b_params),
                "right_only_parameters": sorted(b_params - a_params),
                "security_mismatch": bool(a.security) != bool(b.security),
                "field_differences": fields,
                "left_evidence": a.source_location,
                "right_evidence": b.source_location,
            })
    return {
        "left_only_endpoints": sorted(left_map.keys() - {left_key for left_key, _ in shared}),
        "right_only_endpoints": sorted(right_map.keys() - {right_key for _, right_key in shared}),
        "shared_count": len(shared),
        "differences": differences,
    }


def _matches_route(contract: ApiEndpoint, capture: ApiEndpoint) -> bool:
    if contract.source == "har" or contract.method.upper() != capture.method.upper() or "{" not in contract.path:
        return False
    parts = re.split(r"(\{[^{}*/]+\})", contract.path)
    pattern = "".join(re.escape(part) if index % 2 == 0 else r"[^/]+" for index, part in enumerate(parts))
    return len(parts) > 1 and re.fullmatch(pattern, capture.path) is not None


def _compare_fields(left: ApiEndpoint, right: ApiEndpoint) -> list[dict]:
    differences = []
    if left.source != "har" and right.source != "har":
        left_parameters = {(item.location, item.name): item for item in left.parameters}
        right_parameters = {(item.location, item.name): item for item in right.parameters}
        for location, name in sorted(left_parameters.keys() & right_parameters.keys()):
            key = (location, name)
            _append_differences(differences, f"parameter:{location}:{name}",
                                _schema_fields(left_parameters[key].schema), _schema_fields(right_parameters[key].schema))

    bodies = [("request", left.request_body, right.request_body)]
    bodies.extend((f"response:{status}", left.responses[status], right.responses[status])
                  for status in sorted(left.responses.keys() & right.responses.keys()))
    for scope, left_body, right_body in bodies:
        left_media, right_media = _media_types(left_body), _media_types(right_body)
        for media in sorted(left_media.keys() & right_media.keys()):
            left_content, right_content = left_media[media], right_media[media]
            left_observed = left_content.get("observed_fields")
            right_observed = right_content.get("observed_fields")
            left_fields = _schema_fields(left_content.get("schema")) if left_observed is None else left_observed
            right_fields = _schema_fields(right_content.get("schema")) if right_observed is None else right_observed
            _append_differences(differences, scope, left_fields, right_fields, media=media,
                                left_observed=left_observed is not None, right_observed=right_observed is not None)
    return differences


def _media_types(body):
    if not isinstance(body, dict):
        return {}
    content = body.get("content")
    media_types = {key.split(";", 1)[0].strip().lower(): value
                   for key, value in content.items() if isinstance(key, str) and isinstance(value, dict)
                   } if isinstance(content, dict) else {}
    if "schema" in body:  # Swagger 2 响应直接声明 schema。
        media_types.setdefault("application/json", body)
    return media_types


def _schema_fields(schema, path="$", required=None):
    if not isinstance(schema, dict) or not schema:
        return {}
    if any(key in schema for key in ("$ref", "oneOf", "anyOf", "allOf")):
        return {path: {"types": [], "required": required}}
    kind = schema.get("type")
    if kind is None:
        kind = "object" if "properties" in schema else "array" if "items" in schema else []
    types = [kind] if isinstance(kind, str) else list(kind) if isinstance(kind, list) else []
    if types and schema.get("nullable") and "null" not in types:
        types.append("null")
    fields = {path: {"types": sorted(types), "required": required}}
    required_keys = schema.get("required")
    required_keys = required_keys if isinstance(required_keys, list) else []
    properties = schema.get("properties")
    for key, child in properties.items() if isinstance(properties, dict) else ():
        child_path = json_field_path(path, key)
        fields.update(_schema_fields(child, child_path, key in required_keys)
                      or {child_path: {"types": [], "required": key in required_keys}})
    fields.update(_schema_fields(schema.get("items"), path + "[*]"))
    return fields


def _append_differences(output, scope, left, right, *, media=None, left_observed=False, right_observed=False):
    if not left or not right:
        return
    for path in sorted(left.keys() | right.keys()):
        a, b = left.get(path), right.get(path)
        if (left_observed and a is None) or (right_observed and b is None):
            # 单条样本中未出现的字段可能由数据或分支决定，保留为观测缺口。
            declared = b if left_observed else a
            if left_observed == right_observed or not declared["required"]:
                continue
            change = "required_not_observed"
        elif a is None or b is None:
            if left_observed or right_observed:
                change = "observed_only"
            else:
                change = "left_only" if b is None else "right_only"
        else:
            a_types = a if left_observed else a["types"]
            b_types = b if right_observed else b["types"]
            if left_observed != right_observed:
                observed, declared = (a_types, b_types) if left_observed else (b_types, a_types)
                accepted = set(declared)
                if "number" in accepted:
                    accepted.add("integer")
                mismatch = accepted and set(observed) - accepted
            else:
                mismatch = a_types and b_types and a_types != b_types
            if mismatch:
                change = "type_mismatch"
            elif not (left_observed or right_observed) and a["required"] != b["required"]:
                change = "required_mismatch"
            else:
                continue
        output.append({"scope": scope, "media_type": media, "path": path, "change": change,
                       "left": a, "right": b})

