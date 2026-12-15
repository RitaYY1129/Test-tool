from __future__ import annotations

import argparse
from base64 import b64decode
from binascii import Error as Base64Error
from dataclasses import asdict
from datetime import datetime, timezone
from contextlib import closing
from functools import partial
from hashlib import sha256
from hmac import compare_digest
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from itertools import islice, zip_longest
import json
import logging
import mimetypes
import os
from pathlib import Path
import re
import sqlite3
from shutil import copyfileobj
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from urllib.parse import unquote, urljoin, urlsplit
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

import httpx

from testpilot.app.bootstrap import default_data_dir
from testpilot.cases.generator import generate_cases
from testpilot.common.security import SecretStore, redact, split_sensitive
from testpilot.engines.assertions import evaluate
from testpilot.engines.authentication import AuthenticatedClient, load_environment, relative_path
from testpilot.engines.batch_runner import run_cases
from testpilot.engines.data_templates import (bind_request_data, delete_data_template, list_data_templates,
                                             prepare_data_rows, save_data_template, save_data_templates, template_summary)
from testpilot.engines.data_factory import generate_rows
from testpilot.engines.ego_replay import ego_executable, run_ego_scenario
from testpilot.engines.browser_checks import artifact_type, browser_targets
from testpilot.engines.database_adapters import SUPPORTED_BACKENDS, create_database_adapter, validate_connection
from testpilot.engines.workflow_runner import WorkflowError
from testpilot.engines.scenario import LOCATOR_ACTIONS, run_scenario, scenario_domain, validate_locator, validate_steps
from testpilot.engines.ui_case_assets import parse_codegen_steps
from testpilot.engines.ui_path import build_ui_path, environment_path
from testpilot.engines.ui_recorded_data import generate_input_scenarios, generate_input_variants
from testpilot.engines.recording import Recorder
from testpilot.engines.reconciliation import reconcile
from testpilot.engines.reliability import PROBE_MAX_SPAN, fault_configuration, probe_configuration, run_probes
from testpilot.engines.runtime_trace import read_otlp_spans
from testpilot.engines.task_control import TaskControl, TaskInterrupted
from testpilot.engines.variables import resolve
from testpilot.engines.workflow_runner import SqliteTestDatabase
from testpilot.parsers.completeness_checker import check_completeness
from testpilot.parsers.openapi_parser import OpenApiParser
from testpilot.notifications import notify_project, project_channel
from testpilot.reports.generator import generate_report
from testpilot.reports.coverage import analyze_coverage, project_cases, update_catalog
from testpilot.reports.browser_evidence import decide_visual, evidence_rows, list_baselines, triage_accessibility
from testpilot.reports import ci_feedback
from testpilot.reports import validation_tools
from testpilot.reports.quality_gate import evaluate_gate, junit_report, project_policy, save_policy
from testpilot.reports.trends import analyze_trends
from testpilot.storage.database import Database
from testpilot.storage.recovery import MAX_ARCHIVE, recover_backup, write_backup
from testpilot.storage.ui_automation import UIAutomationStore


_READ_METHODS = {"GET", "HEAD", "OPTIONS"}
_METHODS = _READ_METHODS | {"POST", "PUT", "PATCH", "DELETE"}
_PROJECT_ROUTE = re.compile(r"/api/projects/(\d+)(?:/(.*))?")
_SIZE_LIMIT = 10 * 1024 * 1024
_ATTACHMENT_LIMIT = 2 * 1024 * 1024
_ATTACHMENT_TYPES = {
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/gif": (b"GIF87a", b"GIF89a"),
    "image/webp": (b"RIFF",),
}
_ATTACHMENT_SUFFIX = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}
_ATTACHMENT_NAME = re.compile(r"[0-9a-f]{32}\.(?:png|jpg|gif|webp)")
_DOMAIN_DEFECT_KIND = {
    "api": "接口", "web": "UI", "performance": "性能", "accessibility": "无障碍", "compatibility": "兼容性",
    "visual": "视觉", "erp": "数据", "industrial": "工业", "mixed": "混编", "suite": "套件",
    "fault": "故障", "reliability": "可靠性",
}
_STEP_DEFECT_KIND = {"api": "接口", "ui": "UI", "sql": "数据", "simulation": "工业", "performance": "性能"}
_REPORT_TYPES = {
    "api": "接口测试报告", "web": "UI 自动化报告", "compatibility": "兼容性测试报告",
    "visual": "视觉回归报告", "accessibility": "无障碍测试报告", "erp": "数据对账报告",
    "industrial": "工业仿真报告", "performance": "性能测试报告", "mixed": "全链路混编报告",
    "suite": "测试套件报告", "fault": "故障注入报告", "reliability": "可靠性探测报告",
}


def _text(payload: dict, key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"请填写 {key}。")
    return value.strip()


def _object(value, label: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{label} 必须是 JSON 对象。")
    return value


def _environment_url(payload: dict, key: str = "base_url") -> str:
    value = payload.get(key, "")
    if not isinstance(value, str):
        raise ValueError("请输入有效的 HTTP 或 HTTPS 测试环境地址。")
    value = value.strip()
    if not value:
        return ""
    url = urlsplit(value)
    if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError("请输入有效的 HTTP 或 HTTPS 测试环境地址。")
    return value


def _case_address(payload: dict, key: str) -> str:
    """用例级地址覆盖：与运行环境地址使用同一套严格校验，留空表示沿用环境。"""
    value = payload.get(key, "")
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{key} 须为 http 或 https 地址。")
    value = value.strip()
    if not value:
        return ""
    if len(value) > 2000:
        raise ValueError(f"{key} 最多 2000 字。")
    try:
        port = urlsplit(value).port
    except ValueError:
        raise ValueError(f"{key} 的端口无效。") from None
    if port is not None and not 1 <= port <= 65535:
        raise ValueError(f"{key} 的端口无效。")
    return _environment_url({key: value}, key)


def _environment_addresses(payload: dict, previous: dict | None = None) -> tuple[str, str]:
    previous = previous or {}
    api_url = _environment_url(payload) if "base_url" in payload else previous.get("base_url", "")
    ui_url = _environment_url(payload, "ui_base_url") if "ui_base_url" in payload else previous.get("ui_base_url", "")
    if not (api_url or ui_url):
        raise ValueError("请至少配置 API 测试地址或 UI 客户端地址。")
    return api_url, ui_url


def _release_fields(payload: dict) -> dict:
    fields = {key: _text(payload, key) for key in ("version", "name", "owner")}
    if len(fields["version"]) > 100 or max(len(fields["name"]), len(fields["owner"])) > 120:
        raise ValueError("版本号最多 100 字，版本名称和负责人最多 120 字。")
    return fields


def _requirement_document(payload: dict) -> dict:
    name = Path(_text(payload, "name")).name
    content = _text(payload, "content")
    if len(content) > 2_800_000:
        raise ValueError("需求文档最多 2 MB。")
    try:
        data = b64decode(content, validate=True)
        if len(data) > 2 * 1024 * 1024:
            raise ValueError("需求文档最多 2 MB。")
        suffix = Path(name).suffix.lower()
        if suffix == ".docx":
            from docx import Document
            from docx.opc.exceptions import PackageNotFoundError
            from lxml.etree import XMLSyntaxError

            with ZipFile(BytesIO(data)) as archive:
                members = archive.infolist()
                if "word/document.xml" not in archive.namelist() or sum(item.file_size for item in members) > 16 * 1024 * 1024:
                    raise ValueError("Word 文档无效或解压后超过 16 MB。")
            try:
                document = Document(BytesIO(data))
            except (PackageNotFoundError, XMLSyntaxError) as exc:
                raise ValueError("无法读取 Word 文档。") from exc
            blocks = []
            for block in document.iter_inner_content():
                if hasattr(block, "text"):
                    blocks.append(block.text)
                else:
                    blocks.extend(" | ".join(cell.text for cell in row.cells) for row in block.rows)
            text = "\n".join(blocks)
        elif suffix in {".txt", ".md"}:
            text = data.decode("utf-8-sig")
        else:
            raise ValueError("请选择 DOCX、Markdown 或 UTF-8 文本文件。")
    except (Base64Error, BadZipFile, UnicodeError, KeyError, TypeError) as exc:
        raise ValueError("无法读取需求文档，请检查文件格式和编码。") from exc
    text = text.strip()
    if not text or len(text) > 30_000:
        raise ValueError("需求文档须包含正文，且提取后的正文不能超过 30,000 字。")
    return {"title": Path(name).stem[:200], "description": text, "source": name[:240]}


def _websocket_endpoint(row: dict) -> bool:
    """识别 OpenAPI 中通过 101 升级或标注为 WebSocket 的接口。"""
    try:
        definition = json.loads(row.get("definition_json") or "{}")
    except (ValueError, TypeError):
        definition = {}
    if any(str(code).startswith("101") for code in (definition.get("responses") or {})):
        return True
    text = " ".join(str(value or "") for value in (
        definition.get("summary"), row.get("summary"), row.get("path"))).lower()
    return "websocket" in text or text.endswith("/ws")


def _release_sort_key(release: str):
    """按自然序比较版本号，避免 V1.10 被排在 V1.9 之前。"""
    return [(0, int(part)) if part.isdigit() else (1, part.lower()) for part in re.split(r"(\d+)", release) if part]


def _ids(payload: dict) -> list[int]:
    values = payload.get("ids")
    if not isinstance(values, list) or not values or any(type(value) is not int or value < 1 for value in values):
        raise ValueError("请勾选需要操作的用例。")
    return list(dict.fromkeys(values))


class Workspace:
    def __init__(self, db: Database):
        self.db = db
        self.lock = Lock()
        self.jobs: dict[int, tuple[TaskControl, Thread]] = {}
        self._auth_clients: dict[tuple[int, str], AuthenticatedClient] = {}
        self.probe_jobs: set[int] = set()
        self.recorder: Recorder | None = None

    def project(self, project_id: int) -> dict:
        return next((p for p in self.db.list_projects() if p["id"] == project_id), None) or self._missing("项目")

    @staticmethod
    def _missing(label: str):
        raise LookupError(f"{label}不存在。")

    def authorized(self, project_id: int, name: str) -> bool:
        return self.db.get_setting(f"environment_authorized:{project_id}:{name}") == "1"

    def create_project(self, payload: dict) -> dict:
        name = _text(payload, "name")
        if len(name) > 120:
            raise ValueError("项目名称最多 120 字。")
        release = _release_fields(_object(payload["release"], "首个发布版本")) if "release" in payload else None
        if "environment" not in payload:
            return {"id": self.db.create_project(name, initial_release=release)}
        environment = _object(payload["environment"], "首个运行环境")
        api_url, ui_url = _environment_addresses(environment)
        return {"id": self.db.create_project(name, environment_name=_text(environment, "name"),
                                             base_url=api_url, ui_base_url=ui_url,
                                             authorized=environment.get("authorized") is True, initial_release=release)}

    def overview(self, project_id: int) -> dict:
        endpoints = [
            {**{k: row[k] for k in ("id", "method", "path", "summary", "module")},
             "websocket": _websocket_endpoint(row)}
            for row in self.db.list_endpoints(project_id)
        ]
        environments = [
            {"name": row["name"], "base_url": row["base_url"], "ui_base_url": row["ui_base_url"], "authorized": self.authorized(project_id, row["name"]),
             "test_username": str(json.loads(row["variables_json"] or "{}").get("TEST_USERNAME") or ""),
             "auth_login_path": str(json.loads(row["variables_json"] or "{}").get("AUTH_LOGIN_PATH") or ""),
             **self.environment_profile(row)}
            for row in self.db.list_environments(project_id)
        ]
        return {"endpoints": endpoints, "environments": environments,
                "templates": [item["name"] for item in list_data_templates(self.db, project_id)]}

    def save_environment(self, project_id: int, payload: dict, *, accounts_only: bool = False) -> dict:
        name = _text(payload, "name")
        with self.lock:
            previous = next((row for row in self.db.list_environments(project_id) if row["name"] == name), {})
            if payload.get("create") is True and previous:
                raise ValueError("当前项目已有同名环境。")
            if accounts_only:
                if not previous:
                    raise LookupError("运行环境不存在。")
                variables = _object(payload.get("variables"), "测试账号")
                if not variables or any(key not in {"TEST_USERNAME", "TEST_PASSWORD"} or not isinstance(value, str)
                                        for key, value in variables.items()):
                    raise ValueError("请填写有效的测试用户名或密码。")
                payload = {"base_url": previous["base_url"], "variables": variables, "authorized": self.authorized(project_id, name)}
            base_url, ui_url = (previous["base_url"], previous["ui_base_url"]) if accounts_only else _environment_addresses(payload, previous)
            headers = json.loads(previous.get("headers_json") or "{}")
            headers.update(_object(payload.get("headers", {}), "请求头"))
            variables = json.loads(previous.get("variables_json") or "{}")
            secret = previous.get("secrets_encrypted") or ""
            additions = _object(payload.get("variables", {}), "变量").copy()
            if "auth_login_path" in payload:
                login_path = payload["auth_login_path"]
                if not isinstance(login_path, str) or (login_path and not re.fullmatch(r"/(?!/)[A-Za-z0-9_./-]{1,255}", login_path)):
                    raise ValueError("登录路径须为相对于 API 地址的路径，例如 /auth/login。")
                additions["AUTH_LOGIN_PATH"] = login_path
            if "auth_token_path" in payload:
                token_path = _text(payload, "auth_token_path")
                if not token_path.startswith("$.") or len(token_path) > 255:
                    raise ValueError("Token JSON 路径须以 $. 开头，例如 $.data.token。")
                additions["AUTH_TOKEN_PATH"] = token_path
            if additions:
                variables.update(additions)
                variables, added = split_sensitive(variables)
                if added:
                    store = SecretStore(self.db.path.parent / "config" / "master.key")
                    secret = store.encrypt_dict({**store.decrypt_dict(secret), **added})
            authorized = payload.get("authorized") is True
            capabilities = json.loads(previous.get("capabilities_json") or "{}")
            profile = self.environment_profile(previous)
            for key in ("version", "owner", "purpose", "agent"):
                if key in payload:
                    value = payload[key]
                    if not isinstance(value, str) or len(value) > 100:
                        raise ValueError("环境版本、负责人、用途和执行节点须为不超过 100 字的文本。")
                    profile[key] = value.strip()
            self.db.save_environment(project_id, name, base_url, headers, variables, secret,
                                     capabilities=capabilities | {"profile": profile},
                                     authorized=None if accounts_only else authorized, ui_base_url=ui_url)
        self._auth_clients.pop((project_id, name), None)
        return {"name": name, "base_url": base_url, "ui_base_url": ui_url, "authorized": authorized, **profile}

    def delete_environment(self, project_id: int, payload: dict) -> dict:
        name = _text(payload, "name")
        if payload.get("confirmed") is not True:
            raise ValueError("请确认删除该运行环境。")
        with self.lock:
            rows = self.db.list_environments(project_id)
            if not any(row["name"] == name for row in rows):
                raise LookupError("运行环境不存在。")
            if len(rows) <= 1:
                raise ValueError("至少需要保留一个运行环境。")
            self.db.delete_environment(project_id, name)
            self.db.audit(project_id, "environment_deleted", {"name": name})
        return {"deleted": True, "name": name}

    def attachment_dir(self, project_id: int) -> Path:
        folder = self.db.path.parent / "attachments" / str(project_id)
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def save_attachment(self, project_id: int, payload: dict) -> dict:
        self.project(project_id)
        name = Path(_text(payload, "name")).name
        kind = _text(payload, "type")
        if kind not in _ATTACHMENT_TYPES:
            raise ValueError("缺陷附件仅支持 PNG、JPEG、GIF 或 WebP 图片。")
        content = _text(payload, "content")
        if len(content) > 2_900_000:
            raise ValueError("单张图片不能超过 2 MB。")
        try:
            data = b64decode(content, validate=True)
        except (Base64Error, ValueError):
            raise ValueError("图片内容不是有效的 Base64。") from None
        if not data or len(data) > _ATTACHMENT_LIMIT:
            raise ValueError("单张图片不能超过 2 MB。")
        if not any(data.startswith(signature) for signature in _ATTACHMENT_TYPES[kind]):
            raise ValueError("图片内容与声明的格式不一致。")
        if kind == "image/webp" and data[8:12] != b"WEBP":
            raise ValueError("图片内容与声明的格式不一致。")
        identifier = uuid4().hex + _ATTACHMENT_SUFFIX[kind]
        (self.attachment_dir(project_id) / identifier).write_bytes(data)
        return {"id": identifier, "name": name[:120], "size": len(data), "type": kind}

    def _store_attachment(self, project_id: int, name: str, data: bytes, kind: str) -> dict:
        identifier = uuid4().hex + _ATTACHMENT_SUFFIX[kind]
        (self.attachment_dir(project_id) / identifier).write_bytes(data)
        return {"id": identifier, "name": Path(name).name[:120] or "执行截图", "size": len(data), "type": kind}

    def _run_screenshots(self, project_id: int, run_id: int, limit: int = 2) -> list[dict]:
        folder = self.db.path.parent / "reports" / "task-artifacts" / str(run_id)
        if not folder.is_dir():
            return []
        stored, seen = [], set()
        for file in sorted(folder.glob("*.png")):
            try:
                data = file.read_bytes()
            except OSError:
                continue
            if not data or len(data) > _ATTACHMENT_LIMIT or not data.startswith(_ATTACHMENT_TYPES["image/png"][0]):
                continue
            digest = sha256(data).hexdigest()
            if digest in seen:
                continue
            seen.add(digest)
            stored.append(self._store_attachment(project_id, file.name, data, "image/png"))
            if len(stored) >= limit:
                break
        return stored

    @staticmethod
    def _defect_kind(domain: str, result: dict) -> str:
        for step in result.get("steps") or []:
            if step.get("status") in {"failed", "error"}:
                return _STEP_DEFECT_KIND.get(str(step.get("kind")), _DOMAIN_DEFECT_KIND.get(domain, "功能"))
        return _DOMAIN_DEFECT_KIND.get(domain, "功能")

    @staticmethod
    def _defect_reason(result: dict) -> str:
        if result.get("error"):
            return str(result["error"])[:2000]
        for step in result.get("steps") or []:
            if step.get("status") not in {"failed", "error"}:
                continue
            if step.get("error"):
                return str(step["error"])[:2000]
            if step.get("expected") is not None or step.get("actual") is not None:
                expected = json.dumps(step.get("expected"), ensure_ascii=False)[:400]
                actual = json.dumps(step.get("actual"), ensure_ascii=False)[:400]
                return f"步骤「{step.get('name')}」期望 {expected}，实际 {actual}"[:2000]
            return f"步骤「{step.get('name')}」未通过。"[:2000]
        for check in result.get("assertions") or []:
            if not check.get("passed"):
                return f"断言 {check.get('type')} 期望 {check.get('expected')}，实际 {check.get('actual')}"[:2000]
        return "执行未通过，请查看执行报告中的步骤明细。"

    def file_run_defects(self, project: dict, run_id: int, results: list[dict], metadata: dict) -> int:
        """执行失败后按出错环节归类，自动录入缺陷管理并附上执行截图。"""
        project_id = project["id"]
        releases = self.db.list_coverage_releases(project_id)
        if not releases:
            return 0
        failures = [item for item in results if item.get("status") in {"failed", "error"}][:10]
        if not failures:
            return 0
        release = max(releases, key=_release_sort_key)
        domain = str(metadata.get("domain") or "api")
        known_cases = project_cases(self.db, project_id)
        with self.lock:
            catalog = self.db.get_coverage_catalog(project_id, release)
            rows = list(catalog.get("defects", []))
            existing = {row.get("id") for row in rows}
            pending = [(index, result) for index, result in enumerate(failures, 1)
                       if f"AUTO-{run_id}-{index}" not in existing]
            if not pending:
                return 0
            shots = self._run_screenshots(project_id, run_id, 2)
            for index, result in pending:
                kind = self._defect_kind(domain, result)
                name = str(result.get("name") or "未命名用例")[:160]
                reference = f"api:{result['case_id']}" if result.get("case_id") else ""
                rows.append({
                    "id": f"AUTO-{run_id}-{index}",
                    "title": f"[{kind}] {name} 执行失败"[:200],
                    "owner": "",
                    "kind": kind,
                    "cases": [reference] if reference in known_cases else [],
                    "description": self._defect_reason(result),
                    "source": f"自动录入：执行 #{run_id}"[:240],
                    "attachments": shots,
                })
            update_catalog(self.db, project_id, release, {"defects": rows})
            self.db.audit(project_id, "defects_auto_filed",
                          {"run_id": run_id, "release": release, "count": len(pending)})
        return len(pending)

    def attachment_file(self, project_id: int, identifier: str) -> Path:
        if not _ATTACHMENT_NAME.fullmatch(identifier):
            raise LookupError("附件不存在。")
        file = self.attachment_dir(project_id) / identifier
        if not file.is_file():
            raise LookupError("附件不存在。")
        return file

    def environment_variables(self, project_id: int, payload: dict) -> dict:
        name = _text(payload, "environment")
        with self.lock:
            row = next((item for item in self.db.list_environments(project_id) if item["name"] == name), None)
            if not row:
                return self._missing("运行环境")
            action = payload.get("action")
            public, inherited_secrets = split_sensitive(json.loads(row["variables_json"] or "{}"))
            secret = row["secrets_encrypted"] or ""
            store = SecretStore(self.db.path.parent / "config" / "master.key") if secret or action in {"save", "delete"} else None
            private = {**inherited_secrets, **(store.decrypt_dict(secret) if secret else {})}
            if action == "delete":
                key = _text(payload, "key")
                if key in {"TEST_USERNAME", "TEST_PASSWORD"}:
                    raise ValueError("请在账号池中维护测试账号。")
                if key not in public and key not in private:
                    raise ValueError("环境变量不存在，可能已被删除。")
                public.pop(key, None)
                private.pop(key, None)
                self.db.save_environment(project_id, name, row["base_url"], json.loads(row["headers_json"] or "{}"),
                                         public, store.encrypt_dict(private) if private else "")
                self.db.audit(project_id, "environment_variable_deleted", {"environment": name, "key": key})
            elif action == "save":
                key = _text(payload, "key")
                value = payload.get("value")
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", key) or not isinstance(value, str) or len(value) > 4096:
                    raise ValueError("变量名须由字母、数字或下划线组成，变量值最多 4096 字。")
                if key in {"TEST_USERNAME", "TEST_PASSWORD"}:
                    raise ValueError("请在账号池中维护测试账号。")
                if key in private or payload.get("secret") is True or split_sensitive({key: value})[1]:
                    private[key] = value
                    public.pop(key, None)
                else:
                    public[key] = value
                self.db.save_environment(project_id, name, row["base_url"], json.loads(row["headers_json"] or "{}"),
                                         public, store.encrypt_dict(private) if private else "")
            self._auth_clients.pop((project_id, name), None)
            return {"variables": [{"key": key, "secret": key in private, "value": None if key in private else redact(public[key])}
                                  for key in sorted(public.keys() | private.keys()) if key not in {"TEST_USERNAME", "TEST_PASSWORD"}]}

    @staticmethod
    def environment_profile(row: dict) -> dict:
        profile = json.loads(row.get("capabilities_json") or "{}").get("profile") or {}
        return {key: profile.get(key, "") for key in ("version", "owner", "purpose", "agent")}

    def runtime(self, project_id: int, payload: dict) -> tuple[str, dict, AuthenticatedClient]:
        name = _text(payload, "environment")
        with self.lock:
            if not self.authorized(project_id, name):
                raise ValueError("请先确认当前环境为授权测试环境。")
            runtime = load_environment(self.db, project_id, name, include_ui=True)
            key = (project_id, name)
            client = self._auth_clients.get(key)
            if client is None:
                client = AuthenticatedClient(runtime["base_url"], runtime["headers"], runtime["variables"],
                                             self.db.list_endpoints(project_id))
                self._auth_clients[key] = client
        return name, runtime, client

    def endpoint(self, project_id: int, endpoint_id: int) -> dict:
        return next((item for item in self.db.list_endpoints(project_id) if item["id"] == endpoint_id), None) or self._missing("接口")

    def request_fields(self, endpoint: dict, payload: dict) -> dict:
        defaults = generate_cases([endpoint], "正向")[0]["request"]
        custom = _object(payload.get("request", {}), "请求")
        for key in ("query", "headers", "path_parameters"):
            if key in custom:
                defaults[key] = _object(custom[key], key)
        if "body" in custom:
            defaults["body"] = custom["body"]
        if "content_type" in custom:
            defaults["content_type"] = _text(custom, "content_type")
        self.verify_request(defaults)
        return defaults

    @staticmethod
    def verify_request(request: dict):
        if request.get("method") not in _METHODS:
            raise ValueError("不支持该 HTTP 方法。")
        relative_path(_text(request, "path"))
        for key in ("headers", "query", "path_parameters"):
            values = _object(request.get(key, {}), key)
            if key == "path_parameters":
                for value in values.values():
                    if isinstance(value, (dict, list)) or any(c in str(value) for c in "/\\?#"):
                        raise ValueError("路径参数只能包含单个路径段。")
        body = request.get("body")
        if request.get("content_type") == "multipart/form-data" and isinstance(body, dict):
            if any(isinstance(value, dict) and value.get("file") for value in body.values()):
                raise ValueError("带本地文件的 multipart 请求请在原桌面版导入文件后执行。")

    def endpoint_action(self, project_id: int, endpoint: dict, action: str, payload: dict) -> dict:
        request = self.request_fields(endpoint, payload)
        if action == "prepare":
            name, runtime, _ = self.runtime(project_id, payload)
            rows = prepare_data_rows(self.db, project_id, name, _text(payload, "template"), runtime=runtime, authorized=True)
            return {"rows": rows}
        if action == "trials":
            if "data" in payload:
                request = bind_request_data(request, _object(payload["data"], "测试数据"))
            return {"cases": redact(generate_cases([endpoint], "正向、负向、边界", request_defaults=request))}
        if action == "send":
            _, runtime, client = self.runtime(project_id, payload)
            if not runtime["base_url"]:
                raise ValueError("请为当前环境配置 API 测试地址。")
            if request["method"] not in _READ_METHODS and payload.get("allow_write") is not True:
                raise ValueError("请确认当前请求可能修改测试数据。")
            path = request["path"]
            for key, value in request["path_parameters"].items():
                path = path.replace("{" + key + "}", str(value))
            if re.search(r"\{[^{}]+\}", path):
                raise ValueError("请填齐路径参数。")
            auth_mode = payload.get("auth_mode", "auto")
            if auth_mode not in ("auto", "manual"):
                raise ValueError("接口调试的鉴权模式无效。")
            headers = request["headers"]
            if auth_mode == "auto":
                baseline = generate_cases([endpoint], "正向")[0]["request"]["headers"]
                examples = {key.lower(): value for key, value in baseline.items()}
                auth_names = {"authorization", "cookie", "x-api-key", "api-key"}
                headers = {key: value for key, value in headers.items() if key.lower() not in auth_names or
                           (value and value not in ("***", "Bearer ***", examples.get(key.lower())))}
            explicit_auth = any(key.lower() in {"authorization", "cookie", "x-api-key", "api-key"} and value
                                for key, value in headers.items())
            response = client.request(request["method"], path, headers=headers, body=request["body"],
                                      params=request["query"], content_type=request["content_type"],
                                      authenticate=auth_mode == "auto" and not explicit_auth)
            assertions = [evaluate(rule, response.status_code, response.elapsed_ms, response.body)
                          for rule in self.assertions(payload.get("assertions", []))]
            return {"status_code": response.status_code, "elapsed_ms": response.elapsed_ms,
                    "headers": redact(response.headers), "body": redact(response.body), "assertions": redact(assertions)}
        if action == "save":
            definitions = payload.get("cases")
            if not isinstance(definitions, list) or not 1 <= len(definitions) <= 200:
                raise ValueError("请选择 1 至 200 条要保存的草稿。")
            clean = []
            for item in definitions:
                item = _object(item, "用例")
                definition_request = self.request_fields(endpoint, item)
                clean.append({
                    "name": _text(item, "name"), "endpoint_id": endpoint["id"], "module": endpoint["module"],
                    "priority": "P1", "request": definition_request, "review_status": "draft",
                    "risk": "low" if definition_request["method"] in _READ_METHODS else "high",
                    "source": "request_debug",
                    "assertions": self.assertions(item.get("assertions", [])),
                })
            saved = self.db.save_test_cases(project_id, clean, skip_existing=True)
            return {"saved": len(saved), "duplicates": len(clean) - len(saved), "ids": saved}
        return self._missing("操作")

    @staticmethod
    def assertions(value) -> list[dict]:
        if not isinstance(value, list) or len(value) > 30 or any(not isinstance(item, dict) for item in value):
            raise ValueError("断言必须是 JSON 数组，最多 30 条。")
        for rule in value:
            kind, expected = rule.get("type"), rule.get("expected")
            if kind == "status_code":
                allowed = expected if rule.get("operator") in {"in", "not_in"} else [expected]
                if not isinstance(allowed, list) or not allowed or any(type(code) is not int or not 100 <= code <= 599 for code in allowed):
                    raise ValueError("HTTP 状态断言必须使用 100 至 599 的有效状态码。")
            elif kind == "response_time":
                if type(expected) not in {int, float} or expected <= 0:
                    raise ValueError("响应耗时断言必须是正数。")
            elif kind == "json_path":
                _text(rule, "path")
            else:
                raise ValueError("不支持该断言类型。")
        return value

    def case_rows(self, project_id: int) -> list[dict]:
        rows = []
        for row in self.db.list_test_cases(project_id):
            definition = json.loads(row["definition_json"])
            request = definition.get("request") or {}
            rows.append({k: row[k] for k in ("id", "name", "priority", "review_status")} | {
                "method": request.get("method", ""), "path": request.get("path", ""),
                "risk": definition.get("risk", "low"), "module": definition.get("module", ""),
            })
        return rows

    def api_case_editor(self, project_id: int, case_id: int | None, payload: dict | None) -> dict:
        row = self.db.get_test_case(project_id, case_id) if case_id is not None else None
        if case_id is not None and row is None:
            return self._missing("用例")
        original = json.loads(row["definition_json"]) if row else {}
        if payload is None:
            return {"case": redact(original | {"name": row["name"], "priority": row["priority"]})}
        name = _text(payload, "name")
        priority = _text(payload, "priority")
        if len(name) > 120 or priority not in {"P0", "P1", "P2", "P3"}:
            raise ValueError("请填写 1–120 字的用例名称，并选择有效优先级。")
        request = _object(payload.get("request", redact(original.get("request"))), "请求")
        assertions = payload.get("assertions", redact(original.get("assertions", [])))
        for key, value in (("request", request), ("assertions", assertions)):
            prior = original.get(key)
            if prior is not None and redact(prior) != prior and value != redact(prior):
                raise ValueError("该字段含有已脱敏数据，请使用环境变量维护后再编辑。")
        if request == redact(original.get("request")):
            request = original["request"]
        else:
            self.verify_request(request)
            if row and row["endpoint_id"] and (request["method"], request["path"]) != (
                    original.get("request", {}).get("method"), original.get("request", {}).get("path")):
                raise ValueError("已关联接口的用例只能修改参数、请求体和断言。")
        if assertions == redact(original.get("assertions", [])):
            assertions = original.get("assertions", [])
        else:
            assertions = self.assertions(assertions)
        definition = {**original, "name": name, "priority": priority, "request": request, "assertions": assertions,
                      "review_status": "draft", "risk": "high" if request["method"] not in _READ_METHODS
                      or original.get("risk") == "high" else "low"}
        if row is None:
            case_id = self.db.save_test_cases(project_id, [definition])[0]
        else:
            self.db.update_test_case(case_id, definition)
        return {"id": case_id}

    def case_catalog(self, project_id: int) -> dict:
        items = [{"id": row["id"], "type": "api", "name": row["name"], "status": row["review_status"],
                  "detail": row["path"]} for row in self.case_rows(project_id)]
        for row in self.db.list_scenario_assets(project_id):
            steps = json.loads(row["steps_json"])
            items.append({"id": row["id"], "type": scenario_domain(steps), "name": row["name"],
                          "detail": f"{len(steps)} 步"})
        store = UIAutomationStore(self.db)
        legacy = store.load()
        linked = {item["id"] for item in legacy["projects"] if store.platform_project_id(item["id"]) == project_id}
        items.extend({"id": row["id"], "type": "legacy", "name": row.get("name") or row["id"],
                      "legacy_project": row["project"]} for row in legacy["cases"] if row.get("project") in linked)
        return {"cases": items}

    def release_catalog(self, project_id: int) -> dict:
        return {"releases": [{"version": version, "status": "draft", "name": version, "owner": "", "environment": ""}
                             | self.db.get_coverage_catalog(project_id, version).get("metadata", {})
                             for version in self.db.list_coverage_releases(project_id)]}

    def release_action(self, project_id: int, payload: dict | None) -> dict:
        if payload is None:
            return self.release_catalog(project_id)
        version = _text(payload, "version")
        if len(version) > 100:
            raise ValueError("版本号最多 100 字。")
        with self.lock:
            exists = version in self.db.list_coverage_releases(project_id)
            catalog = self.db.get_coverage_catalog(project_id, version)
            action = payload.get("action")
            if action in ("edit", "delete") and (not exists or catalog.get("metadata", {}).get("status", "draft") != "draft"):
                raise ValueError("仅可编辑或删除草稿版本。")
            if action == "delete":
                if payload.get("confirmed") is not True:
                    raise ValueError("请确认删除草稿版本。")
                if any(catalog.get(key) for key in ("requirements", "defects", "pages", "code")) or any(
                        json.loads(row.get("summary_json") or "{}").get("environment_version") == version
                        for row in self.db.list_runs(project_id)):
                    raise ValueError("该版本已有追溯或执行记录，不能删除。")
                self.db.delete_coverage_catalog(project_id, version)
                return self.release_catalog(project_id)
            if action in ("create", "edit"):
                if action == "create" and exists:
                    raise ValueError("当前项目已有该版本。")
                fields = _release_fields(payload)
                environment = _text(payload, "environment")
                if not any(row["name"] == environment for row in self.db.list_environments(project_id)):
                    raise ValueError("请选择当前项目的运行环境。")
                catalog["metadata"] = {**fields, "environment": environment, "status": "draft"}
            else:
                if not exists:
                    return self._missing("发布版本")
                metadata = catalog.setdefault("metadata", {"name": version})
                current = metadata.get("status", "draft")
                next_status = {"draft": "testing", "testing": "published", "published": "archived"}.get(current)
                if (payload.get("action") != "advance" or not next_status or payload.get("status") != current
                        or payload.get("confirmed") is not True):
                    raise ValueError("版本状态已变更，请刷新后重新确认。")
                if next_status == "published":
                    verification = analyze_coverage(self.db, project_id, version)
                    entries = verification["requirements"] + verification["defects"]
                    if not verification["requirements"] or any(not item["links"] or any(
                            (link["latest"] or {}).get("status") != "passed" for link in item["links"]) for item in entries):
                        raise ValueError("请先关联并验证本版本的需求及缺陷回归。")
                    run = next((row for row in self.db.list_runs(project_id) if
                                (summary := json.loads(row.get("summary_json") or "{}")).get("environment_version") == version
                                and not summary.get("baseline_capture")), None)
                    if not run or evaluate_gate(run, self.run_results(run["id"]), project_policy(self.db, project_id))["state"] != "passed":
                        raise ValueError("本版本最近一次执行尚未通过质量门禁。")
                    metadata["published_at"] = datetime.now(timezone.utc).isoformat()
                    metadata["run_id"] = run["id"]
                metadata["status"] = next_status
            self.db.save_coverage_catalog(project_id, version, catalog)
        return self.release_catalog(project_id)

    def selected_cases(self, project_id: int, payload: dict) -> list[dict]:
        ids = set(_ids(payload))
        rows = [case for case in self.db.list_test_cases(project_id) if case["id"] in ids]
        if len(rows) != len(ids):
            raise ValueError("选择的用例有变动，请刷新列表后重试。")
        return rows

    def begin_run(self, project: dict, payload: dict) -> dict:
        name, runtime, client = self.runtime(project["id"], payload)
        execute, total = self.prepare_api(project["id"], payload, runtime, client)
        return self.start_task(project, name, "接口回归测试", total, payload, execute)

    def prepare_api(self, project_id, payload, runtime, client):
        if not runtime["base_url"]:
            raise ValueError("请为当前环境配置 API 测试地址。")
        rows = self.selected_cases(project_id, payload)
        if any(case["review_status"] != "confirmed" for case in rows):
            raise ValueError("请先审核确认所选用例。")
        for row in rows:
            definition = json.loads(row["definition_json"])
            request = _object(definition.get("request"), "请求")
            self.verify_request(request)
            for data in definition.get("data_sets") or []:
                self.verify_request(resolve(request, _object(data, "数据行")))
            for cleanup in definition.get("cleanup") or []:
                self.verify_request(_object(cleanup, "清理步骤"))
            if (request["method"] not in _READ_METHODS or definition.get("cleanup")) and payload.get("allow_write") is not True:
                raise ValueError("请确认所选用例可能修改测试数据。")
        def execute(task, persist, _run_id):
            return run_cases(rows, runtime["base_url"], runtime["headers"], on_result=persist,
                             variables=client.prepare(timeout=min(30, task.remaining())), task=task)

        total = sum(max(1, len(json.loads(row["definition_json"]).get("data_sets") or [])) for row in rows)
        return execute, total

    def start_task(self, project, environment, label, total, payload, execute, *, kind="api", scenario_id=None,
                   domain="api", suite_id=None, report_kind=None):
        timeout = payload.get("timeout_seconds", 900)
        probe = kind == "reliability" and domain == "reliability"
        maximum = PROBE_MAX_SPAN + 60 if probe else 86400
        if type(timeout) is not int or not 1 <= timeout <= maximum:
            raise ValueError(f"任务超时须为 1–{maximum} 秒。")
        stored = next((row for row in self.db.list_environments(project["id"]) if row["name"] == environment), {})
        version = payload.get("environment_version", self.environment_profile(stored)["version"])
        if not isinstance(version, str) or len(version) > 100:
            raise ValueError("被测版本须为不超过 100 字的文本。")
        metadata = {"timeout_seconds": timeout, "environment_version": version.strip(), "task_kind": kind, "domain": domain}
        if payload.get("compatibility") is True and kind == "scenario" and domain == "web":
            metadata["compatibility"] = True
            report_kind = "compatibility"
        if report_kind:
            metadata["report_kind"] = report_kind
        if scenario_id is not None:
            metadata["scenario_id"] = scenario_id
        if suite_id is not None:
            metadata["suite_id"] = suite_id
        with self.lock:
            if (self.probe_jobs if probe else self.jobs.keys() - self.probe_jobs):
                raise ValueError("已有任务运行中，请等待任务结束。")
            run_id = self.db.create_run(project["id"], label=label, environment=environment,
                                        planned_total=total, metadata=metadata)
            task = TaskControl(timeout)
            thread = Thread(target=self.run, args=(run_id, project, environment, execute, task, metadata),
                            daemon=True)
            self.jobs[run_id] = task, thread
            if probe:
                self.probe_jobs.add(run_id)
            thread.start()
        return {"run_id": run_id}

    def begin_scenario(self, project: dict, payload: dict) -> dict:
        environment, runtime, client = self.runtime(project["id"], payload)
        execute, total, case, domain = self.prepare_scenario(project["id"], payload, runtime, client)
        # 只有视觉/无障碍专项检查才带 report_kind；其余交给 domain 归类，
        # 纯 UI 用例落 UI 自动化报告，只有多类型步骤（domain=mixed）才是全链路混编报告。
        return self.start_task(project, environment, case["name"], total, payload, execute,
                               kind="scenario", scenario_id=case["id"], domain=domain,
                               report_kind=case.get("report_kind"))

    def prepare_scenario(self, project_id, payload, runtime, client, artifact_group="", browser_fault=None):
        case_id = payload.get("scenario_id")
        if type(case_id) is not int or case_id < 1:
            raise ValueError("请选择混编用例。")
        case = self.db.get_scenario_case(project_id, case_id) or self._missing("混编用例")
        steps = self.resolve_web_elements(project_id, json.loads(case["steps_json"]))
        domain = scenario_domain(steps)
        # 用例级地址优先，未填写时沿用运行环境（向后兼容）。
        if case.get("api_base_url"):
            runtime = {**runtime, "base_url": case["api_base_url"]}
        if case.get("ui_base_url"):
            runtime = {**runtime, "ui_base_url": case["ui_base_url"]}
        for index, step in enumerate(steps, 1):
            if step["kind"] == "ui" and step.get("action") == "fill":
                value = str(step.get("value", ""))
                if any("${" + name + "}" in value and not runtime["variables"].get(name)
                       for name in ("TEST_USERNAME", "TEST_PASSWORD")):
                    raise ValueError(f"第 {index} 步引用了测试账号，请先在运行环境填写相应信息。")
        if any(step.get("kind") == "ui" for step in steps) and not runtime.get("ui_base_url"):
            raise ValueError("请为用例或当前环境配置 UI 客户端地址。")
        if any(step.get("kind") in {"api", "performance"} for step in steps) and not runtime.get("base_url"):
            raise ValueError("请为用例或当前环境配置 API 测试地址。")
        replay_mode = payload.get("replay_mode", "background")
        if replay_mode not in ("background", "visible", "ego"):
            raise ValueError("请选择可见窗口、后台运行或 ego lite 浏览器。")
        if replay_mode != "background" and (domain != "web" or artifact_group or browser_fault):
            raise ValueError("可见回放适用于单独运行的 UI 用例。")
        ego = None
        if replay_mode == "ego":
            if any(step.get("action") in {"visual", "accessibility"} for step in steps):
                raise ValueError("视觉回归和无障碍检查请选择 Playwright 回放。")
            if payload.get("record_failure_video") is True or payload.get("capture_baselines") is True:
                raise ValueError("失败录像和基线采集请选择 Playwright 回放。")
            ego = ego_executable()
            if ego is None:
                raise ValueError("未找到 ego-browser，请在本机安装 ego lite 并重开 TestPilot。")
        checks = {step.get("action") for step in steps} & {"visual", "accessibility"}
        if domain == "web" and len(checks) == 1:
            case = {**case, "report_kind": checks.pop()}
        if browser_fault is not None and scenario_domain(steps) != "web":
            raise ValueError("故障注入需要纯 UI 用例。")
        if validate_steps(steps, self.verify_request) and payload.get("allow_write") is not True:
            raise ValueError("请确认混编用例可能修改测试数据。")
        targets = browser_targets(payload.get("browser_targets"))
        matrix_ego = any(target["browser"] == "ego lite" for target in targets)
        if matrix_ego:
            if any(step.get("action") in {"visual", "accessibility"} for step in steps):
                raise ValueError("视觉回归和无障碍检查请选择 Playwright 回放。")
            if payload.get("capture_baselines") is True or payload.get("record_failure_video") is True:
                raise ValueError("ego lite 不支持视觉基线与失败录像。")
        if ego and any(target["browser"] != "chromium" for target in targets):
            raise ValueError("ego lite 回放使用 Chromium。")
        if not any(step["kind"] == "ui" for step in steps):
            if len(targets) > 1 and not artifact_group:
                raise ValueError("只有包含 UI 步骤的用例可选择多个浏览器组合。")
            targets = browser_targets(None)
        capture_baselines = payload.get("capture_baselines") is True
        database = None
        if any(step["kind"] == "sql" for step in steps):
            target = payload.get("database_id")
            connection = next((row for row in self.scenario_databases(project_id, sqlite_only=False)
                               if row["id"] == target), None)
            if type(target) is not int or not connection:
                raise ValueError("请选择当前项目已登记的测试库。")
            settings = json.loads(connection.get("config_json") or "{}")
            if connection.get("secrets_encrypted"):
                store = SecretStore(self.db.path.parent / "config" / "master.key")
                settings.update(store.decrypt_dict(connection["secrets_encrypted"]))
            database = create_database_adapter(connection.get("backend", "sqlite"), connection["target_path"],
                                               bool(connection["read_only"]), settings)

        data_count = 1 + max((len(step.get("data_variants") or []) for step in steps if step.get("action") == "fill"), default=0)
        if capture_baselines:
            data_count = 1  # 视觉基线使用样例行，每个浏览器组合只写入一次。
        combinations = [(row, target) for row in range(data_count) for target in targets]

        def execute(task, persist, run_id):
            results = []
            offset = 0
            directory = self.db.path.parent / "reports" / "task-artifacts" / str(run_id)
            for index, (row, target) in enumerate(combinations, 1):
                label = f"{target['browser']} {target['width']}×{target['height']}"
                name = case["name"] if len(targets) == 1 else f"{case['name']} · {label}"
                run_steps = steps
                if data_count > 1:
                    name += f" · 数据行 {row + 1}"
                    row_label = next((step["data_variant_labels"][row - 1] for step in steps
                                      if row and row <= len(step.get("data_variant_labels", []))), "")
                    if row_label:
                        name += f" · {row_label}"
                    if row:
                        run_steps = []
                        for step in steps:
                            variants = (step.get("data_variants") or []) if step.get("action") == "fill" else []
                            run_steps.append({**step, "value": variants[row - 1]} if row <= len(variants) else step)
                baselines = (self.db.path.parent / "visual-baselines" / str(project_id) / str(case_id)
                             / target["browser"] / f"{target['width']}x{target['height']}")
                progress_total = len(combinations) * len(steps)
                artifact_prefix = artifact_group + (f"target-{index}-" if len(combinations) > 1 else "")
                target_ego = target["browser"] == "ego lite"
                if ego or target_ego:
                    executable = ego or ego_executable()
                    if executable is None:
                        raise ValueError("未找到 ego-browser，请在本机安装 ego lite 并重开 TestPilot。")
                    result = run_ego_scenario(name, run_steps, runtime, task, directory, executable=executable, target=target,
                                              progress_offset=offset, progress_total=progress_total,
                                              artifact_prefix=artifact_prefix, keep_page=index == len(combinations))
                else:
                    result = run_scenario(
                        name, run_steps, runtime, client, database, self.verify_request, task, directory,
                        target=target, baselines=baselines, capture_baselines=capture_baselines,
                        progress_offset=offset, progress_total=progress_total, artifact_prefix=artifact_prefix,
                        record_failure_video=payload.get("record_failure_video") is True, browser_fault=browser_fault,
                        visible=replay_mode == "visible",
                        capture_report_image=domain == "web" and not artifact_group and not browser_fault and not case.get("report_kind"),
                    )
                result["scenario_id"] = case_id
                if data_count > 1:
                    result["data_row"] = row + 1
                    if row_label:
                        result["data_scenario"] = row_label
                offset += sum(step["status"] != "skipped" for step in result["steps"])
                persist(result)
                results.append(result)
            summary = {key: sum(result["status"] == key for result in results)
                       for key in ("passed", "failed", "error", "skipped")}
            summary.update(total=len(combinations), pass_rate=100 * summary["passed"] / len(combinations),
                           baseline_capture=capture_baselines)
            return results, summary

        return execute, len(combinations), case, domain

    def reliability_action(self, project, route, payload):
        project_id = project["id"]
        domain = "fault" if route == "fault-injection" else "reliability"
        if payload is None:
            runs = [self.public_run(row) for row in self.db.list_runs(project_id)
                    if json.loads(row["summary_json"] or "{}").get("domain") == domain]
            cases = self.domain_cases(project_id, "web", None, None)["cases"] if domain == "fault" else []
            return {"runs": runs[:50], "cases": cases}
        if payload.get("confirmed") is not True:
            raise ValueError("请确认在当前授权测试环境运行。")
        environment, runtime, client = self.runtime(project_id, payload)
        if domain == "fault":
            fault = fault_configuration(payload)
            execute, total, case, _ = self.prepare_scenario(project_id, payload, runtime, client, browser_fault=fault)
            return self.start_task(project, environment, "故障注入 · " + case["name"], total,
                                   {"timeout_seconds": 300}, execute, kind="reliability", domain=domain)
        if not runtime["base_url"]:
            raise ValueError("请为当前环境配置 API 测试地址。")
        config = probe_configuration(payload)
        _, mode, count, interval = config

        def execute(task, persist, _run_id):
            return run_probes(runtime["base_url"], config, task, persist)

        return self.start_task(project, environment, "健康探测 · " + ("恢复验证" if mode == "recovery" else "持续监测"),
                               count, {"timeout_seconds": (count - 1) * interval + 60}, execute,
                               kind="reliability", domain=domain)

    def suite_action(self, project_id, suite_id, payload):
        if payload is None:
            if suite_id is None:
                return {
                    "suites": [{"id": row["id"], "name": row["name"], **json.loads(row["selection_json"])}
                               for row in self.db.list_suites(project_id)],
                    "api_cases": [{"id": row["id"], "name": row["name"]} for row in self.db.list_test_cases(project_id)
                                  if row["review_status"] == "confirmed"],
                    "scenarios": self.db.list_scenario_cases(project_id),
                    "databases": [{"id": row["id"], "name": row["name"]} for row in self.scenario_databases(project_id)],
                }
            row = self.db.get_suite(project_id, suite_id) or self._missing("测试套件")
            return {"id": row["id"], "name": row["name"], **json.loads(row["selection_json"])}
        name = _text(payload, "name")
        if len(name) > 120:
            raise ValueError("套件名称最多 120 字。")
        api_ids = self.suite_ids(payload, "api_ids")
        scenarios = self.suite_ids(payload, "scenario_ids")
        if not api_ids and not scenarios:
            raise ValueError("请至少选择一条用例。")
        if api_ids and any(row["review_status"] != "confirmed" for row in self.selected_cases(project_id, {"ids": api_ids})):
            raise ValueError("套件接口用例须先确认。")
        if any(not self.db.get_scenario_case(project_id, item) for item in scenarios):
            raise ValueError("套件包含当前项目中不存在的用例。")
        return {"id": self.db.save_suite(project_id, name, {"api_ids": api_ids, "scenario_ids": scenarios}, suite_id)}

    @staticmethod
    def suite_ids(payload, key):
        values = payload.get(key, [])
        if not isinstance(values, list) or len(values) > 50 or any(type(value) is not int or value < 1 for value in values):
            raise ValueError("每种套件用例最多 50 条，且必须使用有效 ID。")
        return list(dict.fromkeys(values))

    def begin_suite(self, project, payload):
        project_id = project["id"]
        suite_id = payload.get("suite_id")
        if type(suite_id) is not int or suite_id < 1:
            raise ValueError("请选择测试套件。")
        suite = self.suite_action(project_id, suite_id, None)
        environment, runtime, client = self.runtime(project_id, payload)
        entries = []
        if suite["api_ids"]:
            operation, count = self.prepare_api(project_id, {**payload, "ids": suite["api_ids"]}, runtime, client)
            entries.append(("接口用例", operation, count))
        for index, case_id in enumerate(suite["scenario_ids"], 1):
            operation, count, case, _ = self.prepare_scenario(
                project_id, {**payload, "scenario_id": case_id, "capture_baselines": False}, runtime, client, f"case-{index}-")
            entries.append((case["name"], operation, count))
        total = sum(count for _, _, count in entries)

        def execute(task, persist, run_id):
            results = []
            for name, operation, count in entries:
                items = []

                def record(item):
                    persist(item)
                    items.append(item)

                try:
                    task.remaining()
                    operation(task, record, run_id)
                except (TaskInterrupted, ValueError, httpx.HTTPError) as error:
                    status = "skipped" if task.is_set() else "error"
                    for _ in range(count - len(items)):
                        record({"case_id": None, "name": name, "status": status,
                                "error": "任务已停止" if status == "skipped" else f"执行失败（{type(error).__name__}）"})
                results.extend(items)
            summary = {key: sum(item["status"] == key for item in results) for key in ("passed", "failed", "error", "skipped")}
            return results, {**summary, "total": total, "pass_rate": 100 * summary["passed"] / total}

        return self.start_task(project, environment, suite["name"], total, payload, execute,
                               kind="suite", domain="suite", suite_id=suite_id)

    def scenario_databases(self, project_id: int, *, sqlite_only: bool = True) -> list[dict]:
        rows = self.db.list_db_connections(project_id)
        if sqlite_only:
            return [row for row in rows if row.get("backend", "sqlite") == "sqlite"]
        return rows

    def scenario_action(self, project_id: int, case_id: int | None, payload: dict | None) -> dict:
        if payload is None:
            if case_id is None:
                return {"cases": self.db.list_scenario_cases(project_id),
                        "databases": [{key: row[key] for key in ("id", "name", "backend")}
                                      for row in self.scenario_databases(project_id, sqlite_only=False)]}
            case = self.db.get_scenario_case(project_id, case_id) or self._missing("混编用例")
            return {"id": case_id, "name": case["name"], "steps": json.loads(case["steps_json"]),
                    "api_base_url": case.get("api_base_url", ""), "ui_base_url": case.get("ui_base_url", "")}
        name = _text(payload, "name")
        if len(name) > 120:
            raise ValueError("混编用例名称须为 1–120 字。")
        steps = payload.get("steps")
        validate_steps(self.resolve_web_elements(project_id, steps), self.verify_request)
        api_url = _case_address(payload, "api_base_url")
        ui_url = _case_address(payload, "ui_base_url")
        return {"id": self.db.save_scenario_case(project_id, name, steps, case_id, api_url, ui_url)}

    def domain_cases(self, project_id: int, domain: str, case_id: int | None, payload: dict | None, delete=False) -> dict:
        case = None
        if case_id is not None:
            case = self.db.get_scenario_case(project_id, case_id)
            if not case or scenario_domain(json.loads(case["steps_json"])) != domain:
                return self._missing("用例")
        if payload is None and case is None:
            latest = {}
            for run in self.db.list_runs(project_id):
                summary = json.loads(run.get("summary_json") or "{}")
                key = summary.get("scenario_id")
                if key is not None:
                    latest.setdefault(key, {"id": run["id"], "status": self.task_state(self.public_run(run)),
                                            "environment": run["environment"], "started_at": run["started_at"],
                                            "passed": summary.get("passed"), "total": run["planned_total"]})
            return {
                "cases": [{"id": row["id"], "name": row["name"], "updated_at": row["updated_at"],
                           "step_count": len(steps), "latest": latest.get(row["id"])}
                          for row in self.db.list_scenario_assets(project_id)
                          if scenario_domain(steps := json.loads(row["steps_json"])) == domain],
                "databases": [{key: row[key] for key in ("id", "name")} for row in self.scenario_databases(project_id)],
            }
        if payload is not None:
            if delete:
                if payload.get("confirmed") is not True:
                    raise ValueError("请确认删除该用例。")
                self.db.delete_scenario_case(project_id, case_id)
                return {"deleted": True}
            steps = payload.get("steps")
            validate_steps(self.resolve_web_elements(project_id, steps), self.verify_request)
            if scenario_domain(steps) != domain:
                raise ValueError("步骤类型与所在模块不一致。")
        return self.scenario_action(project_id, case_id, payload)

    def resolve_web_elements(self, project_id, steps):
        if not isinstance(steps, list) or not any(isinstance(step, dict) and "element_id" in step for step in steps):
            return steps
        elements = {row["id"]: json.loads(row["locator_json"]) for row in self.db.list_web_elements(project_id)}
        resolved = []
        for step in steps:
            if isinstance(step, dict) and "element_id" in step:
                identifier = step["element_id"]
                action = step.get("action")
                if (type(identifier) is not int or identifier not in elements or step.get("kind") != "ui"
                        or not isinstance(action, str) or action not in LOCATOR_ACTIONS):
                    raise ValueError("步骤引用了当前项目中不存在或不适用的页面元素。")
                resolved.append({**step, "locator": elements[identifier]})
            else:
                resolved.append(step)
        return resolved

    def legacy_ui_cases(self, payload: dict | None) -> dict:
        workspace = UIAutomationStore(self.db).load()
        if payload is None:
            return {"projects": [{"id": p["id"], "name": p.get("name", p["id"])} for p in workspace["projects"]],
                    "cases": [{"id": case["id"], "project": case.get("project"), "name": case.get("name", case["id"])}
                              for case in workspace["cases"] if case.get("stepsJson")] }
        ui_project, case_id = _text(payload, "project"), _text(payload, "case_id")
        case = next((case for case in workspace["cases"] if case.get("project") == ui_project and case.get("id") == case_id), None)
        if not case:
            return self._missing("旧版用例")
        raw = case.get("stepsJson")
        operations = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(operations, list) or not operations or case.get("risk") == "mutation":
            raise ValueError("该旧用例需要数据准备或清理逻辑，请在新版按步骤重新配置。")
        steps = self.convert_ui_steps(operations, case.get("path") or "/")
        return {"name": str(case.get("name") or case_id)[:120], "steps": steps}

    def convert_ui_steps(self, operations, path):
        steps = [{"kind": "ui", "name": "打开起始页面", "action": "goto", "path": path}]
        for index, step in enumerate(operations, 1):
            if (not isinstance(step, dict) or step.get("phase", "main") != "main"
                    or any(key in step for key in ("env_key", "data_key"))):
                raise ValueError("该旧用例含动态数据或清理步骤，请在新版重新配置。")
            action = step.get("action")
            converted = {"kind": "ui", "name": str(step.get("name") or f"步骤 {index}"), "action": action}
            if action != "reload":
                converted["locator"] = {"by": step.get("by"), "value": step.get("role") if step.get("by") == "role" else step.get("value"),
                                        "name": step.get("name")}
            if "text" in step:
                converted["value"] = step["text"]
            steps.append(converted)
        validate_steps(steps, self.verify_request)
        return steps

    def run(self, run_id, project, environment, execute, task, metadata):
        summary = {}
        status = "failed"
        results = []
        try:
            def persist(result):
                self.db.save_result(run_id, result.get("case_id"), redact(result))

            results, summary = execute(task, persist, run_id)
            reason = task.seal()
            summary.update(metadata)
            if reason:
                summary.update(stopped=True, stop_reason=reason)
            report_type = _REPORT_TYPES.get(metadata.get("report_kind", metadata["domain"]), "接口测试报告")
            html, document = generate_report(self.db.path.parent / "reports", project["name"], results, summary,
                                             environment=environment, report_type=report_type)
            self.db.save_report(run_id, str(html), str(document), report_type=report_type, environment=environment)
            status = "failed" if reason else "completed"
        except TaskInterrupted:
            pass
        except (ValueError, httpx.HTTPError) as exc:
            summary.update(error=1, message=str(exc))
        except Exception:
            logging.exception("保存接口执行结果失败")
            summary.update(error=1, message="执行失败，请检查本机日志。")
        finally:
            reason = task.seal()
            if reason:
                summary.update(stopped=True, stop_reason=reason)
            try:
                self.db.finish_run(run_id, summary | metadata, status=status)
            finally:
                with self.lock:
                    self.jobs.pop(run_id, None)
                    self.probe_jobs.discard(run_id)
        try:
            self.file_run_defects(project, run_id, results, metadata)
        except Exception:
            logging.exception("自动录入缺陷失败")
        if metadata["domain"] not in {"fault", "reliability"}:
            notify_project(self.db, project["id"], project["name"], summary)

    def shutdown(self):
        if self.recorder:
            self.recorder.stop()
            self.recorder.thread.join(18)
        with self.lock:
            jobs = list(self.jobs.values())
            for task, _ in jobs:
                task.cancel()
        for _, thread in jobs:
            thread.join()

    def suite_schedule_action(self, project_id: int, payload: dict | None) -> dict:
        if payload is not None:
            action = payload.get("action")
            if action == "create":
                suite = payload.get("suite_id")
                environment = _text(payload, "environment")
                interval = payload.get("interval")
                if type(suite) is not int or not self.db.get_suite(project_id, suite):
                    raise ValueError("请选择当前项目的测试套件。")
                if type(interval) is not int or not 5 <= interval <= 10080:
                    raise ValueError("间隔须为 5 至 10080 分钟。")
                if not self.authorized(project_id, environment):
                    raise ValueError("请先确认测试环境授权。")
                self.db.add_suite_schedule(project_id, suite, environment, interval)
            elif action == "toggle" and type(payload.get("id")) is int and type(payload.get("enabled")) is bool:
                self.db.enable_suite_schedule(project_id, payload["id"], payload["enabled"])
            else:
                raise ValueError("定时任务操作无效。")
        rows = []
        for row in self.db.suite_schedules(project_id):
            summary = json.loads(row.pop("summary_json") or "{}")
            if row["last_status"] == "completed" and (summary.get("failed") or summary.get("error")):
                row["last_status"] = "failed"
            rows.append(row)
        return {"schedules": rows}

    def run_due_suite_schedule(self):
        with self.lock:
            if self.jobs.keys() - self.probe_jobs:
                return
        schedule = self.db.claim_due_suite_schedule()
        if not schedule:
            return
        try:
            project = self.project(schedule["project_id"])
            task = self.begin_suite(project, {"suite_id": schedule["suite_id"], "environment": schedule["environment"],
                                              "allow_write": False})
        except (LookupError, ValueError) as error:
            self.db.finish_suite_schedule(schedule["id"], None, str(error))
        else:
            self.db.finish_suite_schedule(schedule["id"], task["run_id"])

    def schedule_loop(self, stop: Event):
        while not stop.wait(10):
            try:
                self.run_due_suite_schedule()
            except Exception:
                logging.exception("定时套件执行失败")

    def additional_reports(self, project_id: int) -> list[dict]:
        reports = []
        for source, rows in (("workflow", self.db.list_workflow_reports(project_id)),
                             ("evidence", self.db.list_evidence_reports(project_id))):
            for row in rows:
                summary = json.loads(row["summary_json"] or "{}")
                reports.append({"id": row["id"], "source": source, "type": row["report_type"],
                                "title": row.get("workflow_name") or summary.get("title") or row["report_type"],
                                "environment": row["environment"], "status": row.get("status") or summary.get("status") or "",
                                "created_at": row.get("started_at") or row.get("created_at"),
                                "downloadable": bool(row.get("json_path"))})
        for row in self.db.list_runner_runs(project_id):
            if not row["result"]:
                continue
            manifest = row["manifest"]
            ui = (manifest.get("metadata") or {}).get("kind") == "ui"
            reports.append({"id": row["id"], "source": "runner", "type": "UI 自动化报告" if ui else "外部 Runner 报告",
                            "title": (manifest.get("metadata") or {}).get("task_name") or row["run_key"],
                            "environment": row.get("environment_name") or manifest.get("environment_id") or "",
                            "status": row["status"], "created_at": row.get("started_at") or row.get("finished_at"),
                            "downloadable": True})
        return reports

    def report(self, project_id: int, report_id: int, source="api") -> Path:
        listing = {"api": self.db.list_reports, "workflow": self.db.list_workflow_reports,
                   "evidence": self.db.list_evidence_reports}[source]
        row = next((item for item in listing(project_id) if item["id"] == report_id), None)
        if not row or not row["json_path"]:
            return self._missing("报告")
        file = Path(row["json_path"]).resolve()
        if not file.is_relative_to((self.db.path.parent / "reports").resolve()) or not file.is_file():
            return self._missing("报告文件")
        return file

    def task_artifact(self, project_id: int, run_id: int, name: str) -> Path:
        row = self.db.get_project_run(project_id, run_id)
        if not row or artifact_type(name) is None:
            return self._missing("任务产物")
        root = (self.db.path.parent / "reports" / "task-artifacts").resolve()
        directory = root / str(run_id)
        file = (directory / name).resolve()
        if not file.is_relative_to(directory) or not file.is_file():
            return self._missing("任务产物")
        return file

    def run_results(self, run_id: int) -> list[dict]:
        return [redact(json.loads(result["result_json"])) for result in self.db.get_run_results(run_id)]

    def task_junit(self, project_id: int, run_id: int) -> bytes:
        row = self.db.get_project_run(project_id, run_id) or self._missing("运行记录")
        if row["status"] == "running":
            raise ValueError("请等待任务结束后再导出 JUnit。")
        return junit_report(row, self.run_results(run_id))

    def workbench(self) -> dict:
        data = self.db.workbench()
        data["recent"] = [self.public_run(row) | {"project_id": row["project_id"], "project_name": row["project_name"]}
                          for row in data["recent"]]
        return data

    def search_project(self, project_id: int, query: str) -> dict:
        keyword = query.casefold()

        def matches(*values):
            return keyword in " ".join(str(value) for value in values).casefold()

        groups = [
            [{"kind": "requests", "id": row["id"], "title": row["path"], "detail": row["method"]}
             for row in self.db.list_endpoints(project_id) if matches(row["method"], row["path"], row["summary"])],
            [{"kind": "cases", "id": row["id"], "title": row["name"]}
             for row in self.db.list_test_cases(project_id) if matches(row["name"])],
            [{"kind": scenario_domain(json.loads(row["steps_json"])), "id": row["id"], "title": row["name"]}
             for row in self.db.list_scenario_assets(project_id) if matches(row["name"])],
        ]
        for kind in ("requirements", "defects"):
            entries = []
            for release in self.db.list_coverage_releases(project_id):
                entries.extend({"kind": kind, "id": row["id"], "title": row["title"], "detail": release}
                               for row in self.db.get_coverage_catalog(project_id, release).get(kind, [])
                               if matches(row["id"], row["title"], row.get("owner", "")))
                if len(entries) >= 8:
                    break
            groups.append(entries)
        return {"results": [item for group in groups for item in group[:8]]}

    def project_action(self, project_id: int, route: str, payload: dict | None) -> dict:
        project = self.project(project_id)
        if route == "web-recording":
            with self.lock:
                recording = self.recorder
                if payload and payload.get("action") == "start":
                    if recording and recording.thread.is_alive():
                        raise ValueError("已有浏览器录制正在运行。")
                    name = _text(payload, "environment")
                    environment = self.db.get_environment(project_id, name)
                    if not environment or not self.authorized(project_id, name):
                        raise ValueError("请先确认录制环境授权。")
                    ui_url = environment["ui_base_url"] or environment["base_url"]
                    if not ui_url:
                        raise ValueError("请为当前环境配置 UI 客户端地址。")
                    path = environment_path(_text(payload, "path"), ui_url)
                    recording = Recorder(project_id, urljoin(ui_url, path), path, validate_locator,
                                         retain_inputs=payload.get("retain_inputs") is True)
                    self.recorder = recording
                    recording.thread.start()
                if not recording or recording.project_id != project_id:
                    return {"state": "idle", "steps": []}
                if payload and payload.get("action") == "stop":
                    recording.stop()
                return recording.snapshot()
        if payload is None and not route:
            return self.overview(project_id)
        if route == "releases":
            return self.release_action(project_id, payload)
        if route in {"contract-check", "security-evidence", "public-api-token"}:
            with self.lock:
                if route == "contract-check":
                    return validation_tools.contract(self.db, project_id, payload)
                if route == "security-evidence":
                    return validation_tools.securities(self.db, project_id, payload)
                if payload is not None and payload.get("rotate") is True:
                    return validation_tools.rotate_token(self.db, project_id)
            raise ValueError("请选择要执行的操作。")
        if route in {"fault-injection", "reliability-runs"}:
            return self.reliability_action(project, route, payload)
        if route == "industrial-read" and payload is not None:
            from testpilot.engines.modbus_check import read_registers, register_request

            name = _text(payload, "environment")
            if payload.get("confirmed") is not True or not self.authorized(project_id, name):
                raise ValueError("请确认当前环境和端口为授权测试设备。")
            target = self.db.get_environment(project_id, name)
            hostname = urlsplit(target["base_url"]).hostname
            if not hostname:
                raise ValueError("环境地址没有有效主机。")
            config = register_request(payload)

            def execute(task, persist, _run_id):
                result = read_registers(hostname, config, task)
                persist(result)
                summary = {state: int(result["status"] == state) for state in ("passed", "failed", "error")}
                return [result], summary | {"total": 1, "pass_rate": summary["passed"] * 100}

            return self.start_task(project, name, "Modbus TCP 输入寄存器校验", 1, {"timeout_seconds": 20},
                                   execute, kind="reliability", domain="industrial")
        if match := re.fullmatch(r"performance-baseline/(\d+)", route):
            run = self.db.get_project_run(project_id, int(match[1])) or self._missing("性能执行记录")
            summary = json.loads(run["summary_json"])
            if summary.get("domain") != "performance" or not summary.get("scenario_id"):
                raise ValueError("基线必须关联单条性能用例的执行记录。")
            source = sha256(run["environment"].encode()).hexdigest()
            key = f"performance-baseline:{project_id}:{summary['scenario_id']}:{source}"
            if payload is not None:
                if run["status"] != "completed" or summary.get("stopped") or not summary.get("passed"):
                    raise ValueError("请选择通过的性能执行作为基线。")
                self.db.set_setting(key, str(run["id"]))
            return {"run_id": int(self.db.get_setting(key, "0")) or None}
        if route == "data-reconcile/gate":
            if payload is None:
                return {"evidence": self.db.reconciliation_gate(project_id)}
            if payload.get("clear") is True:
                self.db.set_setting(f"reconciliation_gate:{project_id}", "")
                return {"evidence": None}
            identifier = payload.get("run_id")
            if type(identifier) is not int or identifier < 1:
                raise ValueError("请选择当前项目的对账记录。")
            return {"evidence": self.db.reconciliation_gate(project_id, identifier)}
        if match := re.fullmatch(r"data-reconcile/(\d+)", route):
            if payload is None:
                return self.db.get_reconciliation(project_id, int(match[1])) or self._missing("对账记录")
        if route == "data-reconcile":
            databases = {row["id"]: row for row in self.scenario_databases(project_id) if row["read_only"]}
            if payload is None:
                return {"databases": [{"id": row["id"], "name": row["name"]} for row in databases.values()],
                        "history": self.db.list_reconciliations(project_id)}
            left, right = payload.get("left"), payload.get("right")
            if type(left) is not int or type(right) is not int or left not in databases or right not in databases:
                raise ValueError("请选择当前项目已登记的只读 SQLite 库。")
            result = reconcile(databases[left]["target_path"], databases[right]["target_path"], payload)
            label = payload.get("label", "")
            if not isinstance(label, str) or len(label) > 120:
                raise ValueError("对账任务名称最多 120 字。")
            label = label.strip() or f"{databases[left]['name']} ↔ {databases[right]['name']}"
            fields = ("left", "right", "left_query", "right_query", "keys", "amount_fields", "tolerance")
            key = sha256(json.dumps([payload.get(field) for field in fields], ensure_ascii=False).encode()).hexdigest()
            identifier = self.db.save_reconciliation(project_id, key, label, result)
            return self.db.get_reconciliation(project_id, identifier)
        if route == "suite-schedules":
            return self.suite_schedule_action(project_id, payload)
        if route == "runner-overview" and payload is None:
            return {"runners": [{key: row[key] for key in ("id", "name", "kind", "version", "enabled")}
                                for row in self.db.list_runners(project_id)],
                    "runs": [{key: row.get(key) for key in ("id", "run_key", "runner_name", "environment_name",
                                                           "status", "finished_at")}
                             for row in self.db.list_runner_runs(project_id)[:50]]}
        if route == "ci-feedback":
            if payload is not None and payload.get("rotate") is not True:
                raise ValueError("请确认生成新的 CI 令牌。")
            return ci_feedback.configure(self.db, project_id, rotate=payload is not None)
        if route == "notification-channel":
            return project_channel(self.db, project_id, payload)
        if route == "browser-evidence" and payload is None:
            return evidence_rows(self, project_id)
        if route == "accessibility-triage" and payload is not None:
            return triage_accessibility(self, project_id, payload)
        if route == "accessibility-cases" and payload is None:
            return {"cases": [{"id": row["id"], "name": row["name"]} for row in self.db.list_scenario_assets(project_id)
                              if (steps := json.loads(row["steps_json"])) and scenario_domain(steps) == "web"
                              and any(step.get("action") == "accessibility" for step in steps)]}
        if route == "visual-baselines" and payload is None:
            return {"baselines": list_baselines(self.db, project_id)}
        if route == "visual-review" and payload is not None:
            if payload.get("confirmed") is not True:
                raise ValueError("请确认视觉审核结论。")
            return decide_visual(self, project_id, payload.get("id"), payload.get("decision"))
        if route == "trends":
            days = (payload or {}).get("days", 14)
            if type(days) is not int or days not in {7, 14, 30}:
                raise ValueError("趋势范围须为 7、14 或 30 天。")
            return analyze_trends(self.db, project_id, days)
        if route == "compatibility":
            key = f"compatibility:{project_id}"
            if payload is not None:
                targets = browser_targets(payload.get("targets", []))
                self.db.set_setting(key, json.dumps(targets))
            return {"targets": browser_targets(json.loads(self.db.get_setting(key, "null")))}
        if route == "compatibility/run" and payload is not None:
            case_id = payload.get("scenario_id")
            case = self.db.get_scenario_case(project_id, case_id) if type(case_id) is int else None
            if not case or scenario_domain(json.loads(case["steps_json"])) != "web":
                raise ValueError("请选择当前项目的 UI 用例。")
            targets = self.project_action(project_id, "compatibility", None)["targets"]
            result = self.begin_scenario(project, {**payload, "browser_targets": targets, "compatibility": True})
            return {"task_id": result["run_id"]}
        if payload is not None and route == "search":
            query = _text(payload, "query")
            if len(query) > 120:
                raise ValueError("搜索词最多 120 字。")
            return self.search_project(project_id, query)
        if payload is None and route == "dashboard":
            recent = [self.public_run(row) for row in self.db.list_runs(project_id)[:8]]
            return {"recent": recent, "draft_cases": sum(row["review_status"] == "draft"
                    for row in self.db.list_test_cases(project_id))}
        if match := re.fullmatch(r"web-elements(?:/(\d+)(?:/(delete))?)?", route):
            identifier = int(match[1]) if match[1] else None
            if payload is None and identifier is None:
                return {"elements": [{"id": row["id"], "name": row["name"], "locator": json.loads(row["locator_json"])}
                                     for row in self.db.list_web_elements(project_id)]}
            if payload is not None:
                if match[2]:
                    if payload.get("confirmed") is not True:
                        raise ValueError("请确认删除页面元素。")
                    self.db.delete_web_element(project_id, identifier)
                    return {"deleted": True}
                name = _text(payload, "name")
                if len(name) > 120:
                    raise ValueError("元素名称最多 120 字。")
                return {"id": self.db.save_web_element(project_id, name, validate_locator(payload.get("locator")), identifier)}
        if payload is not None and (suite := re.fullmatch(r"suites/(\d+)/delete", route)):
            if payload.get("confirmed") is not True:
                raise ValueError("请确认删除套件。")
            self.db.delete_suite(project_id, int(suite[1]))
            return {"deleted": True}
        if match := re.fullmatch(r"suites(?:/(\d+))?", route):
            return self.suite_action(project_id, int(match[1]) if match[1] else None, payload)
        if route == "project-settings" and payload is not None:
            name = _text(payload, "name")
            if len(name) > 120:
                raise ValueError("项目名称最多 120 字。")
            with self.lock:
                environments = {row["name"]: row for row in self.db.list_environments(project_id)}
                environment = None
                if "environment" in payload:
                    fields = _object(payload["environment"], "运行环境")
                    env_name = _text(fields, "name")
                    if env_name not in environments:
                        raise LookupError("运行环境不存在。")
                    api_url, ui_url = _environment_addresses(fields, environments[env_name])
                    environment = {"name": env_name, "base_url": api_url, "ui_base_url": ui_url, "authorized": fields.get("authorized") is True}
                release = None
                if "release" in payload:
                    fields = _object(payload["release"], "发布版本")
                    metadata = _release_fields(fields)
                    version = metadata["version"]
                    baseline = _text(fields, "environment")
                    if baseline not in environments:
                        raise ValueError("请选择当前项目的基线环境。")
                    catalog = self.db.get_coverage_catalog(project_id, version)
                    exists = version in self.db.list_coverage_releases(project_id)
                    if exists != (fields.get("editing") is True) or catalog.get("metadata", {}).get("status", "draft") != "draft":
                        raise ValueError("仅可新建版本或编辑现有草稿。")
                    catalog["metadata"] = {**metadata, "environment": baseline, "status": "draft"}
                    release = (version, catalog)
                self.db.rename_project(project_id, name, environment=environment, release=release)
            return {"id": project_id, "name": name}
        if route == "delete" and payload is not None:
            with self.lock:
                if self.recorder is not None and self.recorder.project_id == project_id:
                    raise ValueError("请先结束当前项目的录制。")
                self.db.delete_project(project_id, expected_name=_text(payload, "name"))
            return {"deleted": True}
        if route == "web-cases/legacy":
            if payload is not None and payload.get("linked") is True and UIAutomationStore(self.db).platform_project_id(
                    _text(payload, "project")) != project_id:
                return self._missing("旧版用例")
            return self.legacy_ui_cases(payload)
        if route == "web-cases/from-path" and payload is not None:
            environment = self.db.get_environment(project_id, _text(payload, "environment"))
            ui_url = (environment["ui_base_url"] or environment["base_url"]) if environment else ""
            if not ui_url:
                raise ValueError("请先登记当前项目的 UI 客户端地址。")
            instructions = _text(payload, "instructions")
            if len(instructions) > 16_000:
                raise ValueError("操作路径最多 16,000 字。")
            steps = build_ui_path(_text(payload, "path"), instructions, ui_url)
            validate_steps(steps, self.verify_request)
            return {"steps": steps}
        if route == "web-cases/codegen" and payload is not None:
            try:
                parsed = parse_codegen_steps(_text(payload, "source"), environment_credentials=True)
            except SyntaxError as error:
                raise ValueError(f"录制文本第 {error.lineno or 1} 行不是有效的 Python 语法。") from None
            if not parsed["steps"]:
                raise ValueError("录制文本没有可导入的语义定位步骤。")
            return {"steps": self.convert_ui_steps(parsed["steps"], _text(payload, "path")),
                    "warnings": parsed["warnings"]}
        if route == "web-cases/data-variants" and payload is not None:
            if "scenarios" in payload:
                return generate_input_scenarios(payload)
            return {"variants": generate_input_variants(payload)}
        if route == "erp-cases/database" and payload is not None:
            name = _text(payload, "name")
            if len(name) > 120:
                raise ValueError("数据库名称最多 120 字。")
            if any(row["name"] == name for row in self.db.list_db_connections(project_id)):
                raise ValueError("项目已有同名数据库，请使用不同名称。")
            try:
                backend, target, config, secrets = validate_connection(payload, db_file=self.db.path)
            except WorkflowError as exc:
                raise ValueError(str(exc)) from None
            encrypted = ""
            if secrets:
                store = SecretStore(self.db.path.parent / "config" / "master.key")
                encrypted = store.encrypt_dict(secrets)
            return {"id": self.db.save_db_connection(project_id, name, target, read_only=True,
                                                     config=config, secrets_encrypted=encrypted, backend=backend)}
        if match := re.fullmatch(r"(web|erp|industrial|performance)-cases(?:/(\d+)(?:/(delete))?)?", route):
            if match[3] and payload is None:
                return self._missing("操作")
            return self.domain_cases(project_id, match[1], int(match[2]) if match[2] else None, payload, bool(match[3]))
        if route == "coverage/defects/backfill" and payload is not None:
            created = 0
            for row in self.db.list_runs(project_id):
                if row["status"] == "running":
                    continue
                summary = json.loads(row.get("summary_json") or "{}")
                created += self.file_run_defects(project, row["id"], self.run_results(row["id"]), summary)
            self.db.audit(project_id, "defects_backfilled", {"created": created})
            return {"created": created}
        if route == "coverage/requirements/document" and payload is not None:
            return _requirement_document(payload)
        if payload is not None and (match := re.fullmatch(r"coverage/(requirements|defects)/(entry|delete)", route)):
            release = _text(payload, "release")
            if len(release) > 100:
                raise ValueError("发版标识最多 100 字。")
            kind = match[1]
            deleting = match[2] == "delete"
            entry = payload if deleting else _object(payload.get("entry"), "追溯条目")
            identifier = _text(entry, "id")
            with self.lock:
                if release not in self.db.list_coverage_releases(project_id):
                    raise LookupError("发布版本不存在。")
                catalog = self.db.get_coverage_catalog(project_id, release)
                rows = catalog.get(kind, [])
                metadata = catalog.get("metadata", {})
                if kind == "requirements" and metadata.get("status") in {"published", "archived"}:
                    raise ValueError("发布后的版本已锁定需求关联。")
                exists = any(row["id"] == identifier for row in rows)
                if deleting:
                    if payload.get("confirmed") is not True or not exists:
                        raise ValueError("请确认删除当前版本中的条目。")
                    updated = [row for row in rows if row["id"] != identifier]
                elif exists != (payload.get("edit") is True):
                    raise ValueError("条目已变化，请刷新后重试。")
                else:
                    updated = [entry if row["id"] == identifier else row for row in rows] if exists else [*rows, entry]
                update_catalog(self.db, project_id, release, {kind: updated})
            return analyze_coverage(self.db, project_id, release)
        if route in {"coverage", "coverage/query"}:
            release = (payload or {}).get("release", "")
            if not isinstance(release, str) or len(release) > 100:
                raise ValueError("发版标识须为不超过 100 字的文本。")
            release = release.strip()
            if route == "coverage" and payload is not None:
                if not release:
                    raise ValueError("保存覆盖目录前请填写发版标识。")
                with self.lock:
                    if payload.get("create") is True and release in self.db.list_coverage_releases(project_id):
                        raise ValueError("当前项目已有该版本。")
                    if "requirements" in payload and self.db.get_coverage_catalog(project_id, release).get(
                            "metadata", {}).get("status") in {"published", "archived"}:
                        raise ValueError("发布后的版本已锁定需求关联。")
                    update_catalog(self.db, project_id, release, payload)
            return analyze_coverage(self.db, project_id, release)
        if route == "quality-gate":
            return {"policy": project_policy(self.db, project_id) if payload is None
                    else save_policy(self.db, project_id, payload)}
        if route == "scenarios":
            return self.scenario_action(project_id, None, payload)
        if match := re.fullmatch(r"scenarios/(\d+)(?:/(delete))?", route):
            case_id = int(match[1])
            if not match[2]:
                return self.scenario_action(project_id, case_id, payload)
            if payload is not None:
                if payload.get("confirmed") is not True:
                    raise ValueError("请确认删除混编用例。")
                self.db.delete_scenario_case(project_id, case_id)
                return {"deleted": True}
        if payload is not None and route == "cases/generate":
            profile = payload.get("profile", "functional")
            if profile not in ("positive", "functional"):
                raise ValueError("请选择有效的用例生成范围。")
            scenario_tags = {"positive": "正向", "negative": "负向", "boundary": "边界值"}
            scenarios = payload.get("scenarios", ["positive"] if profile == "positive" else list(scenario_tags))
            if not isinstance(scenarios, list) or not scenarios or any(
                not isinstance(item, str) or item not in scenario_tags for item in scenarios
            ):
                raise ValueError("请至少选择一种有效的生成场景。")
            limit = payload.get("limit")
            if limit is not None and (type(limit) is not int or limit < 1):
                raise ValueError("生成数量须为正整数。")
            module = payload.get("module", "")
            if not isinstance(module, str):
                raise ValueError("模块名称必须是文本。")
            endpoints = [item for item in self.db.list_endpoints(project_id) if not module or item["module"] == module]
            if not endpoints:
                raise ValueError("当前范围没有接口，请先导入 OpenAPI。")
            tags = {scenario_tags[item] for item in scenarios}
            cases = [case for case in generate_cases(endpoints, "、".join(sorted(tags))) if case["tags"][0] in tags]
            if limit is not None and limit < len(cases):
                groups: dict[tuple[int, str], list[dict]] = {}
                for case in cases:
                    groups.setdefault((case["endpoint_id"], case["tags"][0]), []).append(case)
                cases = list(islice((case for group in zip_longest(*groups.values()) for case in group if case is not None), limit))
            for case in cases:
                case["review_status"] = "draft"
            ids = self.db.save_test_cases(project_id, cases, skip_existing=True)
            return {"endpoints": len(endpoints), "saved": len(ids), "duplicates": len(cases) - len(ids)}
        if payload is None and route == "cases":
            return {"cases": self.case_rows(project_id)}
        if payload is None and route == "case-catalog":
            return self.case_catalog(project_id)
        if payload is not None and route == "cases/editor":
            return self.api_case_editor(project_id, None, payload)
        if match := re.fullmatch(r"cases/(\d+)/editor", route):
            return self.api_case_editor(project_id, int(match[1]), payload)
        if payload is None and (case := re.fullmatch(r"cases/(\d+)", route)):
            row = next((item for item in self.db.list_test_cases(project_id) if item["id"] == int(case[1])), None)
            return {"case": redact(json.loads(row["definition_json"]))} if row else self._missing("用例")
        if route == "test-modules" and payload is None:
            """测试数据模块取自接口目录与 UI 工作台的真实模块，不再由用户随意编造。"""
            api_modules = sorted({str(row["module"]).strip() for row in self.db.list_endpoints(project_id)
                                  if row.get("module") and str(row["module"]).strip()})
            ui_modules: list[str] = []
            with self.db.connect() as connection:
                keys = [row[0] for row in connection.execute(
                    "SELECT ui_key FROM ui_automation_projects WHERE project_id=?", (project_id,))]
            if keys:
                state = UIAutomationStore(self.db).load()
                ui_modules = sorted({str(item.get("name")).strip() for item in state.get("modules", [])
                                     if isinstance(item, dict) and item.get("project") in keys and str(item.get("name") or "").strip()})
            modules = [{"name": name, "source": "接口"} for name in api_modules]
            modules.extend({"name": name, "source": "UI"} for name in ui_modules if name not in api_modules)
            return {"api": api_modules, "ui": ui_modules, "modules": modules}
        if route == "data-templates":
            if payload is None:
                return {"templates": [template_summary(item) for item in list_data_templates(self.db, project_id)]}
            action = payload.get("action")
            if action == "open":
                name = _text(payload, "name")
                template = next((item for item in list_data_templates(self.db, project_id) if item["name"] == name), None)
                if template is None:
                    raise ValueError("数据集不存在，可能已被删除。")
                return {"template": redact(template)}
            if action == "delete":
                if payload.get("confirmed") is not True:
                    raise ValueError("请确认删除该数据集。")
                name = _text(payload, "name")
                with self.lock:
                    remaining = delete_data_template(self.db, project_id, name)
                    self.db.audit(project_id, "data_template_deleted", {"name": name})
                return {"templates": [template_summary(item) for item in remaining]}
            if action == "save":
                name = _text(payload, "name")
                if len(name) > 120:
                    raise ValueError("数据集名称最多 120 字。")
                module = payload.get("module", "")
                if not isinstance(module, str) or len(module.strip()) > 40:
                    raise ValueError("所属模块须为不超过 40 字的文本。")
                rows = payload.get("rows")
                if not isinstance(rows, list) or not rows:
                    raise ValueError("数据行须为非空数组。")
                if len(rows) > 500:
                    raise ValueError("单个数据集最多 500 行。")
                normalized = []
                for row in rows:
                    if not isinstance(row, dict):
                        raise ValueError("每一行数据都必须是 JSON 对象。")
                    identifier = row.get("data_id")
                    normalized.append({**row, "data_id": identifier.strip()
                                       if isinstance(identifier, str) and identifier.strip() else uuid4().hex})
                rows = normalized
                template = {"name": name, "module": module.strip(), "rows": rows,
                            "preset": str(payload.get("preset", ""))[:20], "seed": str(payload.get("seed", ""))[:80],
                            "lookups": payload.get("lookups") if isinstance(payload.get("lookups"), list) else []}
                with self.lock:
                    remaining = save_data_template(self.db, project_id, template, create=payload.get("create") is True)
                    self.db.audit(project_id, "data_template_saved", {"name": name, "rows": len(rows)})
                return {"templates": [template_summary(item) for item in remaining]}
            if action == "rename-module":
                source = payload.get("from", "")
                target = _text(payload, "to")
                if not isinstance(source, str):
                    raise ValueError("原模块名称无效。")
                if len(target) > 40:
                    raise ValueError("模块名称最多 40 字。")
                with self.lock:
                    templates = list_data_templates(self.db, project_id)
                    if not any((item.get("module") or "") == source for item in templates):
                        raise ValueError("该模块下没有数据集。")
                    if target != source and any((item.get("module") or "") == target for item in templates):
                        raise ValueError("已有同名模块，请换一个名称。")
                    updated = [{**item, "module": target} if (item.get("module") or "") == source else item
                               for item in templates]
                    save_data_templates(self.db, project_id, updated)
                    self.db.audit(project_id, "data_module_renamed", {"from": source, "to": target})
                return {"templates": [template_summary(item) for item in list_data_templates(self.db, project_id)]}
            if action == "delete-module":
                if payload.get("confirmed") is not True:
                    raise ValueError("请确认删除该模块。")
                source = payload.get("module", "")
                if not isinstance(source, str):
                    raise ValueError("模块名称无效。")
                with self.lock:
                    templates = list_data_templates(self.db, project_id)
                    remaining = [item for item in templates if (item.get("module") or "") != source]
                    if len(remaining) == len(templates):
                        raise ValueError("该模块下没有数据集。")
                    save_data_templates(self.db, project_id, remaining)
                    self.db.audit(project_id, "data_module_deleted",
                                  {"module": source, "removed": len(templates) - len(remaining)})
                return {"templates": [template_summary(item) for item in remaining]}
            raise ValueError("不支持的数据集操作。")
        if route == "templates":
            if payload is not None:
                save_data_templates(self.db, project_id, payload.get("templates"))
            return {"templates": redact(list_data_templates(self.db, project_id))}
        if route == "data-factory" and payload is not None:
            rows = generate_rows(project_id, payload)
            if "save_as" in payload:
                name = _text(payload, "save_as")
                if len(name) > 120:
                    raise ValueError("模板名称最多 120 字。")
                with self.lock:
                    templates = list_data_templates(self.db, project_id)
                    if any(item["name"] == name for item in templates):
                        raise ValueError("项目已有同名模板，请使用不同名称。")
                    save_data_templates(self.db, project_id, [*templates, {"name": name, "rows": rows}])
                    self.db.audit(project_id, "synthetic_data_saved", {"name": name, "rows": len(rows)})
            return {"rows": rows}
        if payload is None and route in {"runs", "tasks"}:
            reports = {row["run_id"]: row["id"] for row in self.db.list_reports(project_id)}
            names = self.db.list_run_case_names(project_id)
            counts = self.db.list_run_result_counts(project_id)
            kinds = self.db.legacy_browser_report_kinds(project_id)
            runs = [self.public_run(row, reports.get(row["id"]), kinds.get(row["id"])) |
                    {"case_names": names.get(row["id"], []), "result_counts": counts.get(row["id"], {})}
                    for row in self.db.list_runs(project_id)]
            return {"schema_version": 1, "runs": runs} if route == "tasks" else {"runs": runs}
        if payload is None and route == "report-catalog":
            return {"reports": self.additional_reports(project_id)}
        if payload is None and (trace := re.fullmatch(r"workflow-traces/([1-9]\d*)", route)):
            stored = self.db.get_workflow_trace(int(trace[1]), project_id=project_id) or self._missing("Trace")
            return redact({key: stored[key] for key in ("id", "run_id", "trace_id", "status", "events")})
        if match := re.fullmatch(r"(runs|tasks)/(\d+)(?:/(stop|cancel))?", route):
            versioned = match[1] == "tasks"
            run_id = int(match[2])
            row = self.db.get_project_run(project_id, run_id)
            if not row:
                return self._missing("运行记录")
            run = self.public_run(row)
            if payload is None and not match[3]:
                results = self.run_results(run_id)
                if run["summary"].get("domain") == "web" and not run["summary"].get("report_kind"):
                    legacy_kind = self.db.legacy_browser_report_kinds(project_id, run_id).get(run_id)
                    if legacy_kind:
                        run["summary"]["report_kind"] = legacy_kind
                detail = {"run": run, "results": results}
                if versioned:
                    detail.update(schema_version=1, task=self.task_snapshot(run, results),
                                  results=[self.task_result(result) for result in results],
                                  gate=evaluate_gate(row, results, project_policy(self.db, project_id)))
                return detail
            if payload is not None and match[3] == ("cancel" if versioned else "stop"):
                with self.lock:
                    job = self.jobs.get(run_id)
                    if row["status"] != "running" and versioned:
                        return {"schema_version": 1, "state": self.task_state(run)}
                    if job:
                        reason = job[0].cancel()
                    elif versioned and (latest := self.db.get_project_run(project_id, run_id)) and latest["status"] != "running":
                        return {"schema_version": 1, "state": self.task_state(self.public_run(latest))}
                    else:
                        raise ValueError("该任务已结束，或由其他客户端发起。")
                if versioned:
                    return {"schema_version": 1, "state": "stopping" if reason else "finalizing", "stop_reason": reason}
                return {"stopping": reason is not None}
        if match := re.fullmatch(r"endpoints/(\d+)(?:/(\w+))?", route):
            endpoint = self.endpoint(project_id, int(match[1]))
            if payload is None and not match[2]:
                baseline = generate_cases([endpoint], "正向")[0]
                return redact({"request": baseline["request"], "assertions": baseline["assertions"]})
            if payload is not None and match[2]:
                return self.endpoint_action(project_id, endpoint, match[2], payload)
        if payload is None:
            return self._missing("页面")
        if route == "import":
            name = Path(_text(payload, "name")).name
            document = OpenApiParser().parse_text(_text(payload, "content"), name)
            if not document.endpoints:
                raise ValueError("文档中没有可导入的接口。")
            self.db.save_document(project_id, name, document, check_completeness(document))
            return {"imported": len(document.endpoints)}
        if route == "attachments" and payload is not None:
            return self.save_attachment(project_id, payload)
        if route == "environment/accounts" and payload is not None:
            return self.save_environment(project_id, payload, accounts_only=True)
        if route == "environment/variables" and payload is not None:
            return self.environment_variables(project_id, payload)
        if route == "environment" and payload.get("action") == "delete":
            return self.delete_environment(project_id, payload)
        if route == "environment":
            return self.save_environment(project_id, payload)
        if route == "cases/confirm":
            ids = self.db.confirm_test_cases(project_id, _ids(payload), allow_write=payload.get("allow_write") is True,
                                             draft_only=payload.get("draft_only") is True)
            return {"confirmed": len(ids), "ids": ids}
        if route == "cases/delete":
            if payload.get("confirmed") is not True:
                raise ValueError("请确认删除选定范围的接口用例。")
            rows = self.selected_cases(project_id, payload)
            self.db.delete_test_cases(project_id, [row["id"] for row in rows])
            return {"deleted": len(rows)}
        if route in {"runs", "tasks"}:
            kind = payload.get("kind", "api") if route == "tasks" else "api"
            if kind == "api":
                started = self.begin_run(project, payload)
            elif kind == "scenario":
                started = self.begin_scenario(project, payload)
            elif kind == "suite":
                started = self.begin_suite(project, payload)
            else:
                raise ValueError("任务类型不受支持。")
            return {"schema_version": 1, "task_id": started["run_id"]} if route == "tasks" else started
        return self._missing("操作")

    @staticmethod
    def task_state(run: dict) -> str:
        reason = run["summary"].get("stop_reason")
        if reason or run["summary"].get("stopped"):
            return reason or "cancelled"
        return run["status"]

    @staticmethod
    def task_result(result: dict) -> dict:
        status = result["status"]
        request = result.get("request") or {}
        steps = result.get("steps")
        if steps is None:
            steps = [{
                "kind": "api", "status": status, "elapsed_ms": result.get("elapsed_ms", 0),
                "name": " ".join(filter(None, [request.get("method"), request.get("path")])) or result.get("name", ""),
            }]
        failure = {"failed": "assertion", "error": "engine"}.get(status)
        return result | {
            "steps": steps, "artifacts": result.get("artifacts", []),
            "tags": result.get("tags", {}), "failure_kind": result.get("failure_kind", failure),
        }

    def task_snapshot(self, run: dict, results: list[dict]) -> dict:
        state = self.task_state(run)
        with self.lock:
            job = self.jobs.get(run["id"]) if state == "running" else None
            active = job[0].snapshot() if job else None
        if active and not active["can_cancel"]:
            state = "stopping" if active["stop_reason"] else "finalizing"
        skipped = sum(result["status"] == "skipped" for result in results)
        steps = [step for result in results for step in result.get("steps", [])]
        step_progress = active["step_progress"] if active else None
        if not step_progress and steps:
            step_progress = {"finished": sum(step["status"] != "skipped" for step in steps), "total": len(steps)}
        return {
            "id": run["id"], "kind": run["summary"].get("task_kind", "api"), "state": state,
            "domain": run["summary"].get("domain", "api"), "scenario_id": run["summary"].get("scenario_id"),
            "suite_id": run["summary"].get("suite_id"),
            "timeout_seconds": run["summary"].get("timeout_seconds"),
            "environment_version": run["summary"].get("environment_version", ""),
            "progress": {"recorded": len(results), "skipped": skipped,
                         "total": run["planned_total"] or len(results)},
            "heartbeat_at": active["heartbeat_at"] if active else None,
            "can_cancel": active["can_cancel"] if active else False,
            "stop_reason": active["stop_reason"] if active else run["summary"].get("stop_reason"),
            "step_progress": None if run["summary"].get("task_kind") == "suite" else step_progress,
        }

    @staticmethod
    def public_run(row, report_id=None, report_kind=None):
        summary = json.loads(row.get("summary_json") or "{}")
        if report_kind:
            summary["report_kind"] = report_kind
        return {k: row[k] for k in ("id", "label", "status", "environment", "planned_total", "started_at", "finished_at")} | {
            "summary": summary, "report_id": report_id,
        }


class Handler(BaseHTTPRequestHandler):
    def __init__(self, *args, workspace: Workspace, assets: Path | None, **kwargs):
        self.workspace, self.assets = workspace, assets
        super().__init__(*args, **kwargs)

    def log_message(self, *_):
        pass

    def do_GET(self):
        self.handle_request()

    def do_POST(self):
        self.handle_request()

    def handle_request(self):
        host = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get("Host") != host:
            self.reply(HTTPStatus.FORBIDDEN, {"error": "仅接受本地 TestPilot 页面请求。"})
            return
        if self.headers.get("Origin", f"http://{host}") != f"http://{host}" or self.headers.get("Sec-Fetch-Site") == "cross-site":
            self.reply(HTTPStatus.FORBIDDEN, {"error": "不允许跨站请求。"})
            return
        path = urlsplit(self.path).path
        try:
            payload = None
            if self.command == "POST" and path == "/v1/traces":
                self.receive_traces()
                return
            if self.command == "GET" and (summary := re.fullmatch(r"/api/public/v1/projects/([1-9]\d*)/quality", path)):
                project_id = int(summary[1])
                if not validation_tools.public_authorized(self.workspace.db, project_id, self.headers.get("Authorization", "")):
                    self.reply(HTTPStatus.UNAUTHORIZED, {"error": "项目 API 令牌无效。"})
                    return
                self.workspace.project(project_id)
                self.reply(HTTPStatus.OK, validation_tools.public_summary(self.workspace.db, project_id))
                return
            if self.command == "POST" and (feedback := re.fullmatch(r"/api/ci/projects/([1-9]\d*)/feedback", path)):
                project_id = int(feedback[1])
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length) if 0 < length <= 8192 else b""
                if not ci_feedback.authorized(self.workspace.db, project_id, self.headers.get("Authorization", "")):
                    self.reply(HTTPStatus.UNAUTHORIZED, {"error": "CI 令牌无效。"})
                    return
                if not body or self.headers.get("Content-Type") != "application/json":
                    raise ValueError("CI 结果格式无效。")
                data = _object(json.loads(body), "CI 结果")
                project = self.workspace.project(project_id)
                feedback_state = ci_feedback.accept(self.workspace.db, project_id, data)
                if feedback_state["new"]:
                    summary = {key: data.get(key, 0) for key in ("failed", "error", "gate")}
                    Thread(target=notify_project, args=(self.workspace.db, project_id, project["name"], summary), daemon=True).start()
                self.reply(HTTPStatus.OK, feedback_state)
                return
            if path == "/api/system/restore" and self.command == "POST":
                action = self.headers.get("X-TestPilot-Backup-Action")
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length) if 0 < length <= MAX_ARCHIVE else b""
                if (self.headers.get("X-TestPilot-Request") != "1"
                        or self.headers.get("Content-Type") != "application/zip" or action not in ("preview", "restore")):
                    raise ValueError("备份恢复请求格式无效。")
                if not body:
                    raise ValueError("备份必须为不超过 64 MB 的 ZIP 文件。")
                self.reply(HTTPStatus.OK, recover_backup(self.workspace.db, body, action == "restore"))
                return
            if self.command == "POST":
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length) if 0 < length <= _SIZE_LIMIT else b""
                if (not path.startswith("/api/") or self.headers.get("Content-Type") != "application/json"
                        or self.headers.get("X-TestPilot-Request") != "1"):
                    self.reply(HTTPStatus.FORBIDDEN, {"error": "请求来源或格式无效。"})
                    return
                if not body:
                    raise ValueError("请求为空或超过 10 MB。")
                payload = _object(json.loads(body), "请求")
            if path == "/api/projects":
                if payload is not None:
                    result = self.workspace.create_project(payload)
                else:
                    result = {"projects": self.workspace.db.project_inventory()}
            elif path == "/api/workbench" and payload is None:
                result = self.workspace.workbench()
            elif path == "/api/system/status" and payload is None:
                result = {"engine_url": f"http://{host}", "storage": self.workspace.db.storage_status()}
            elif path == "/api/system/backup" and payload is None:
                self.download_backup()
                return
            elif match := _PROJECT_ROUTE.fullmatch(path):
                if payload is None and (report := re.fullmatch(r"reports/(?:(workflow|evidence|runner)/)?(\d+)", match[2] or "")):
                    project_id, report_id = int(match[1]), int(report[2])
                    source = report[1] or "api"
                    if source == "runner":
                        row = self.workspace.db.get_runner_run(report_id)
                        if not row or row["project_id"] != project_id or not row["result"]:
                            raise LookupError("报告不存在。")
                        data = json.dumps(redact(row["result"]), ensure_ascii=False).encode("utf-8")
                    else:
                        data = self.workspace.report(project_id, report_id, source).read_bytes()
                    filename = f"report-{report_id}.json" if source == "api" else f"report-{source}-{report_id}.json"
                    self.write(HTTPStatus.OK, "application/json", data, download=filename)
                    return
                if payload is None and (artifact := re.fullmatch(r"tasks/(\d+)/artifacts/([^/]+)", match[2] or "")):
                    file = self.workspace.task_artifact(int(match[1]), int(artifact[1]), artifact[2])
                    content_type = artifact_type(artifact[2])
                    inline = urlsplit(self.path).query == "preview=1" and content_type == "image/png"
                    with file.open("rb") as stream:
                        self.write_headers(HTTPStatus.OK, content_type, file.stat().st_size, None if inline else artifact[2])
                        copyfileobj(stream, self.wfile)
                    return
                if payload is None and (attachment := re.fullmatch(r"attachments/([0-9a-f]{32}\.(?:png|jpg|gif|webp))", match[2] or "")):
                    file = self.workspace.attachment_file(int(match[1]), attachment[1])
                    with file.open("rb") as stream:
                        self.write_headers(HTTPStatus.OK, mimetypes.guess_type(file.name)[0] or "application/octet-stream",
                                           file.stat().st_size, None)
                        copyfileobj(stream, self.wfile)
                    return
                if payload is None and (junit := re.fullmatch(r"tasks/(\d+)/junit", match[2] or "")):
                    data = self.workspace.task_junit(int(match[1]), int(junit[1]))
                    self.write(HTTPStatus.OK, "application/xml", data, download=f"testpilot-{junit[1]}.xml")
                    return
                result = self.workspace.project_action(int(match[1]), match[2] or "", payload)
            elif path.startswith("/api/"):
                raise LookupError("接口不存在。")
            else:
                self.static(path)
                return
            self.reply(HTTPStatus.OK, result)
        except LookupError:
            self.reply(HTTPStatus.NOT_FOUND, {"error": "项目、接口或记录不存在。"})
        except (ValueError, TypeError) as exc:
            self.reply(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except httpx.HTTPError as exc:
            self.reply(HTTPStatus.BAD_GATEWAY, {"error": f"测试请求失败（{type(exc).__name__}）。"})
        except ConnectionError:
            pass
        except Exception:
            logging.exception("TestPilot 本地请求失败")
            self.reply(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "本地服务发生错误，请查看运行日志。"})

    def static(self, path: str):
        if self.assets is None:
            self.reply(HTTPStatus.NOT_FOUND, {"error": "页面不存在。"})
            return
        file = (self.assets / unquote(path.lstrip("/"))).resolve() if path != "/" else self.assets / "index.html"
        if not file.is_relative_to(self.assets) or not file.is_file():
            self.reply(HTTPStatus.NOT_FOUND, {"error": "页面不存在。"})
            return
        content_type = mimetypes.guess_type(file)[0] or "application/octet-stream"
        self.write(HTTPStatus.OK, content_type, file.read_bytes())

    def download_backup(self):
        with TemporaryDirectory(prefix="testpilot-backup-") as scratch:
            archive = Path(scratch) / "testpilot-backup.zip"
            write_backup(self.workspace.db, archive)
            with archive.open("rb") as stream:
                self.write_headers(HTTPStatus.OK, "application/zip", archive.stat().st_size, archive.name)
                copyfileobj(stream, self.wfile)

    def receive_traces(self):
        token = os.environ.get("TESTPILOT_TRACE_TOKEN", "")
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if 0 < length <= 256 * 1024 else b""
        if len(token) < 32 or not compare_digest(self.headers.get("Authorization", "").encode(), f"Bearer {token}".encode()):
            self.reply(HTTPStatus.UNAUTHORIZED, {"code": 16, "message": "Trace 接收未启用或令牌无效。"})
            return
        try:
            if not body or self.headers.get_content_type() != "application/json":
                raise ValueError("Trace 接收仅支持不超过 256 KB 的 OTLP HTTP/JSON。")
            payload = _object(json.loads(body), "Trace 数据")
            spans = [(trace_id, event.to_dict()) for trace_id, event in read_otlp_spans(payload)]
        except (ValueError, RecursionError) as exc:
            self.reply(HTTPStatus.BAD_REQUEST, {"code": 3, "message": str(exc)})
            return
        rejected = self.workspace.db.accept_workflow_spans(spans)
        result = {"partialSuccess": {"rejectedSpans": str(rejected), "errorMessage": "Trace 未登记或已达到容量。"}} if rejected else {}
        self.reply(HTTPStatus.OK, result)

    def reply(self, status: int, result: dict):
        self.write(status, "application/json; charset=utf-8", json.dumps(result, ensure_ascii=False).encode("utf-8"))

    def write(self, status: int, content_type: str, data: bytes, *, download: str | None = None):
        self.write_headers(status, content_type, len(data), download)
        self.wfile.write(data)

    def write_headers(self, status: int, content_type: str, length: int, download: str | None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if download:
            self.send_header("Content-Disposition", f'attachment; filename="{download}"')
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()


def main() -> int:
    parser = argparse.ArgumentParser(description="启动 TestPilot 本地 Web 服务")
    parser.add_argument("--db", type=Path, default=default_data_dir() / "testpilot.db")
    parser.add_argument("--assets", type=Path, default=Path(__file__).resolve().parents[2] / "client" / "dist")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--desktop", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--api-only", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    assets = None if args.api_only else args.assets.resolve()
    if assets is not None and not (assets / "index.html").is_file():
        parser.error("未找到前端构建，请先在 client 运行 npm run build。")
    mimetypes.add_type("text/javascript", ".js")
    mimetypes.add_type("text/css", ".css")
    workspace = Workspace(Database(args.db))
    with ThreadingHTTPServer(("127.0.0.1", args.port), partial(Handler, workspace=workspace, assets=assets)) as server:
        if args.desktop:
            def wait_for_owner():
                sys.stdin.buffer.read()
                server.shutdown()

            Thread(target=wait_for_owner, daemon=True).start()
        print(json.dumps({"url": f"http://127.0.0.1:{server.server_port}"}), flush=True)
        stop_schedules = Event()
        scheduler = Thread(target=workspace.schedule_loop, args=(stop_schedules,), daemon=True)
        scheduler.start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop_schedules.set()
            scheduler.join()
            workspace.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
