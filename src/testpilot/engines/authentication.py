from __future__ import annotations

import base64
import json
import os
from threading import Lock
from urllib.parse import urlparse

import httpx

from testpilot.common.security import SecretStore
from testpilot.engines.http_engine import execute_request
from testpilot.engines.variables import resolve


def detect_login(endpoints: list[dict]) -> tuple[bool, dict | None]:
    login = None
    secured = False
    for endpoint in endpoints:
        if login is None and str(endpoint.get("method")).upper() == "POST":
            path = str(endpoint.get("path") or "").lower()
            if any(segment in {"login", "signin", "sign-in"} for segment in path.split("/")):
                login = endpoint
        try:
            definition = json.loads(endpoint.get("definition_json") or "{}")
            secured = secured or isinstance(definition, dict) and bool(definition.get("security"))
        except (ValueError, TypeError):
            continue
    return bool(login or secured), login


def relative_path(value: str) -> str:
    parsed = urlparse(value)
    if not value.startswith("/") or value.startswith("//") or "\\" in value or parsed.scheme or parsed.netloc:
        raise ValueError("请求路径必须相对于当前测试环境，并以 / 开头。")
    return value


def auth_headers(headers: dict, variables: dict, *, disabled: bool = False) -> dict:
    headers = resolve(headers, variables)
    names = {str(key).lower() for key in headers}
    if disabled:
        return {key: value for key, value in headers.items() if str(key).lower() not in {
            "authorization", "proxy-authorization", "x-api-key", "api-key", "apikey", "token", "cookie",
        }}
    mode = str(variables.get("AUTH_TYPE") or "").lower()
    token = variables.get("TOKEN") or variables.get("ACCESS_TOKEN")
    if mode in {"bearer", "jwt"} and token and "authorization" not in names:
        headers["Authorization"] = f"Bearer {token}"
    elif mode == "basic" and "authorization" not in names:
        raw = f"{variables.get('USERNAME', '')}:{variables.get('PASSWORD', '')}".encode()
        headers["Authorization"] = "Basic " + base64.b64encode(raw).decode()
    elif mode == "api_key" and variables.get("API_KEY"):
        name = str(variables.get("API_KEY_HEADER") or "X-API-Key")
        if name.lower() not in names:
            headers[name] = variables["API_KEY"]
    return headers


def load_environment(db, project_id: int, name: str, *, include_ui: bool = False) -> dict:
    row = next((item for item in db.list_environments(project_id) if item["name"] == name), None)
    if row is None:
        raise ValueError(f"未找到环境：{name}")
    variables = json.loads(row["variables_json"] or "{}")
    if row.get("secrets_encrypted"):
        store = SecretStore(db.path.parent / "config" / "master.key")
        variables.update(store.decrypt_dict(row["secrets_encrypted"]))
    for key in ("TEST_USERNAME", "TEST_PASSWORD", "ACCESS_TOKEN"):
        if value := os.environ.get(f"TESTPILOT_{key}"):
            variables[key] = value
    runtime = {"base_url": row["base_url"], "headers": json.loads(row["headers_json"] or "{}"), "variables": variables}
    if include_ui:
        runtime["ui_base_url"] = row["ui_base_url"] or row["base_url"]
    return runtime


class AuthenticatedClient:
    """一个实例复用一次登录，调用方按环境和身份创建实例。"""

    def __init__(self, base_url: str, headers: dict, variables: dict, endpoints: list[dict] = ()):
        self.base_url = base_url
        self.headers = dict(headers)
        self._variables = dict(variables)
        self._required, detected = detect_login(endpoints)
        self.login_path = str(self._variables.get("AUTH_LOGIN_PATH") or (detected or {}).get("path", ""))
        self._prepared = None
        self._lock = Lock()

    def prepare(self, *, timeout: float = 30) -> dict:
        with self._lock:
            if self._prepared is None:
                self._prepared = self._login(timeout)
            return dict(self._prepared)

    def _login(self, timeout: float) -> dict:
        values = dict(self._variables)
        mode = str(values.get("AUTH_TYPE") or "").lower()
        if values.get("TOKEN") or values.get("ACCESS_TOKEN"):
            values.setdefault("AUTH_TYPE", "bearer")
            return values
        if mode in {"none", "basic", "api_key"} or any(
            str(key).lower() in {"authorization", "cookie", "x-api-key", "api-key"}
            for key in self.headers
        ):
            return values
        if not (self._required or self.login_path or mode in {"bearer", "jwt"}):
            return values
        username = values.get("TEST_USERNAME") or values.get("USERNAME")
        password = values.get("TEST_PASSWORD") or values.get("PASSWORD")
        if not self.login_path or not username or not password:
            raise ValueError("请为该测试环境配置登录路径和测试账号，或填入已有鉴权信息。")
        body = values.get("AUTH_LOGIN_BODY", {"username": "${TEST_USERNAME}", "password": "${TEST_PASSWORD}"})
        if not isinstance(body, dict):
            raise ValueError("AUTH_LOGIN_BODY 必须是 JSON 对象。")
        body = resolve(body, {**values, "TEST_USERNAME": username, "TEST_PASSWORD": password})
        try:
            response = execute_request(
                "POST", self.base_url, relative_path(str(self.login_path)), auth_headers(self.headers, values, disabled=True), body,
                capture_bearer_token=True, bearer_token_path=str(values.get("AUTH_TOKEN_PATH") or ""), timeout=timeout,
            )
        except httpx.HTTPError as exc:
            raise ValueError(f"登录请求失败（{type(exc).__name__}）。") from exc
        if not 200 <= response.status_code < 300:
            raise ValueError(f"自动登录失败（HTTP {response.status_code}）。请检查测试账号和登录参数。")
        if isinstance(response.body, dict) and (response.body.get("isSuccess") is False or response.body.get("success") is False):
            raise ValueError("自动登录未通过业务校验。请检查测试账号、API 地址与登录参数。")
        if not response.bearer_token:
            raise ValueError("登录响应中找不到 Token，请检查 AUTH_TOKEN_PATH。")
        return {**values, "TOKEN": response.bearer_token, "AUTH_TYPE": "bearer"}

    def request(self, method: str, path: str, *, headers: dict | None = None, body=None,
                params: dict | None = None, content_type: str = "application/json", authenticate: bool = True):
        path = relative_path(path)
        variables = self.prepare() if authenticate and urlparse(path).path != urlparse(self.login_path).path else self._variables
        provided = headers or {}
        names = {str(key).lower() for key in provided}
        headers = auth_headers({key: value for key, value in self.headers.items() if str(key).lower() not in names} | provided, variables)
        return execute_request(method, self.base_url, path, headers, body, params, content_type)
