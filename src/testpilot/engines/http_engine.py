from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin

from testpilot.common.security import redact
from testpilot.engines.assertions import json_path


@dataclass(slots=True)
class HttpResult:
    status_code: int
    elapsed_ms: int
    headers: dict[str, str]
    body: Any
    bearer_token: str = field(default="", repr=False)


def _find_bearer_token(payload: Any) -> str:
    if isinstance(payload, dict):
        for key in ("access_token", "accessToken", "token", "jwt"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip() and value != "***":
                return value.strip()
        values = payload.values()
    elif isinstance(payload, list):
        values = payload
    else:
        return ""
    for value in values:
        token = _find_bearer_token(value)
        if token:
            return token
    return ""


def execute_request(method: str, base_url: str, path: str, headers: dict | None = None, body: Any = None,
                    params: dict | None = None, content_type: str = "application/json", *,
                    capture_bearer_token: bool = False, bearer_token_path: str = "", timeout: float = 30) -> HttpResult:
    import httpx

    if not base_url.lower().startswith(("http://", "https://")):
        raise ValueError("Base URL 必须以 http:// 或 https:// 开头")
    url = urljoin(base_url.rstrip("/") + "/", path.lstrip("/"))
    started = time.perf_counter()
    # 测试流量直连目标环境：Windows 系统代理配置（含 NO_PROXY 的 IPv6 通配项）会让
    # httpx 在构建代理挂载表时崩溃，且代理不应拦截受控测试请求。
    request_options = {"headers": headers, "params": params, "timeout": timeout,
                       "follow_redirects": False, "trust_env": False}
    if body is not None:
        if content_type == "application/x-www-form-urlencoded":
            request_options["data"] = body
        elif content_type == "multipart/form-data":
            fields, files = {}, {}
            for key, value in (body or {}).items():
                if isinstance(value, dict) and value.get("file"):
                    files[key] = open(value["file"], "rb")
                else:
                    fields[key] = str(value)
            request_options.update({"data": fields, "files": files})
        elif content_type.startswith("text/") or content_type in {"application/xml", "application/graphql", "application/msgpack", "application/octet-stream"}:
            request_options["content"] = body if isinstance(body, (bytes, bytearray)) else str(body)
        else:
            request_options["json"] = body
    try:
        response = httpx.request(method, url, **request_options)
    finally:
        for file_handle in request_options.get("files", {}).values():
            file_handle.close()
    try:
        elapsed = round(response.elapsed.total_seconds() * 1000)
    except (AttributeError, RuntimeError):
        # 手工构造的响应可能没有 HTTP 传输耗时。
        elapsed = round((time.perf_counter() - started) * 1000)
    bearer_token = ""
    successful_login = capture_bearer_token and 200 <= response.status_code < 300
    if successful_login:
        scheme, _, credentials = response.headers.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer":
            bearer_token = credentials.strip()
    try:
        raw_payload = response.json()
    except ValueError:
        payload = response.text[:20000]
    else:
        if successful_login:
            if bearer_token_path:
                value = json_path(raw_payload, bearer_token_path)
                bearer_token = value.strip() if isinstance(value, str) else ""
            else:
                bearer_token = _find_bearer_token(raw_payload) or bearer_token
        payload = redact(raw_payload)
    headers = dict(response.headers)
    if capture_bearer_token:
        headers = redact(headers)
    return HttpResult(response.status_code, elapsed, headers, payload, bearer_token)
