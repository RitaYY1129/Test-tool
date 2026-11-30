from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QRunnable, QThreadPool, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineWidgets import QWebEngineView

from testpilot.common.security import SecretStore
from testpilot.contracts.runner import RunManifest
from testpilot.engines.external_runner import (
    complete_external_run, queue_external_run,
    validate_local_runner_artifacts, write_runner_error_evidence,
)
from testpilot.engines.ui_case_assets import generate_ai_case_drafts, parse_case_data, parse_codegen_steps, preview_case_assets, publish_case_assets
from testpilot.engines.data_templates import list_data_templates, prepare_data_rows
from testpilot.engines.ui_runner import _test_paths
from testpilot.storage.ui_automation import UIAutomationStore


VIEWS = ("projects", "modules", "cases", "studio", "execution", "reports")


class _GenerationSignals(QObject):
    finished = Signal(str)


class _WorkspaceWorker(QRunnable):
    def __init__(self, operation, request):
        super().__init__()
        self.operation, self.request = operation, request
        self.signals = _GenerationSignals()

    def run(self):
        try:
            response = self.operation(self.request)
        except Exception as exc:
            response = {"error": str(exc)}
        response["request_id"] = self.request["request_id"]
        self.signals.finished.emit(json.dumps(response, ensure_ascii=False))


class UIAutomationBridge(QObject):
    generation_finished = Signal(str)
    publication_finished = Signal(str)
    run_updated = Signal(str)
    schedule_started = Signal(str)
    recording_updated = Signal(str)

    def __init__(self, database, parent=None):
        super().__init__(parent)
        self.database = database
        self.store = UIAutomationStore(database)
        self._processes: dict[str, QProcess] = {}
        self._recording_process: QProcess | None = None
        self._generation_worker = None
        self._publication_worker = None
        self._schedule_timer = QTimer(self)
        self._schedule_timer.timeout.connect(self._run_due_plans)
        self._schedule_timer.start(1_000)

    def _generation_provider(self):
        from testpilot.model_providers.codex_cli import CodexCliProvider
        from testpilot.model_providers.ollama import OllamaProvider
        from testpilot.model_providers.openai_compatible import OpenAICompatibleProvider

        get = self.database.get_setting
        options = {"timeout": int(get("ai_request_timeout", "45") or 45),
                   "retries": int(get("ai_request_retries", "1") or 1)}
        mode = get("ai_provider", "codex")
        if mode == "api":
            encrypted = get("ai_token_encrypted")
            secrets = SecretStore(self.database.path.parent / "config" / "master.key")
            key = secrets.decrypt_dict(encrypted).get("api_key") if encrypted else ""
            if not get("ai_base_url") or not get("ai_model") or not key:
                raise ValueError("请先在系统配置中保存 AI API 地址、模型和 Token")
            return OpenAICompatibleProvider(get("ai_base_url"), key, get("ai_model"), **options)
        if mode == "ollama":
            if not get("ollama_model"):
                raise ValueError("请先在系统配置中保存 Ollama 模型")
            return OllamaProvider(get("ollama_url", "http://localhost:11434"), get("ollama_model"), **options)
        if mode != "codex":
            raise ValueError("AI Provider 配置无效")
        return CodexCliProvider(get("codex_project_path") or str(Path.cwd()), get("codex_model"), **options)

    @Slot(str, result=str)
    def generate_cases(self, payload):
        try:
            if self._generation_worker is not None:
                raise ValueError("AI 正在生成，请等待当前请求完成")
            request = json.loads(payload)
            if not isinstance(request.get("request_id"), str) or not request["request_id"]:
                raise ValueError("生成请求缺少标识")
            provider = self._generation_provider()
            worker = _WorkspaceWorker(lambda req: {"cases": generate_ai_case_drafts(provider, req)}, request)
            worker.signals.finished.connect(self._finish_generation)
            self._generation_worker = worker
            QThreadPool.globalInstance().start(worker)
            return ""
        except (OSError, ValueError, KeyError) as exc:
            return str(exc)

    @Slot(str)
    def _finish_generation(self, payload):
        self._generation_worker = None
        self.generation_finished.emit(payload)

    def _run_due_plans(self) -> None:
        self._schedule_timer.setInterval(60_000)
        state = self.store.load()
        now = datetime.now()
        today = now.date().isoformat()
        for plan in state["plans"]:
            if not plan.get("enabled") or plan.get("lastRunDate") == today:
                continue
            time_value = str(plan.get("config", {}).get("time") or "")
            try:
                hour, minute = (int(part) for part in time_value.split(":"))
            except (TypeError, ValueError):
                continue
            if not 0 <= hour <= 23 or not 0 <= minute <= 59 or (now.hour, now.minute) < (hour, minute):
                continue
            selected = [case for case in state["cases"] if case.get("project") == plan.get("project")
                        and case.get("id") in plan.get("caseIds", [])]
            task = {"id": "scheduled_" + uuid4().hex[:12], "project": plan["project"],
                    "name": plan.get("name") or "UI 定时回归", "config": plan["config"],
                    "snapshots": selected, "status": "queued", "progress": 0,
                    "created": now.isoformat(timespec="seconds")}
            plan["lastRunDate"] = today
            state["tasks"].insert(0, task)
            self.store.save(state)
            response = json.loads(self.start_run(json.dumps(task, ensure_ascii=False)))
            if "error" in response:
                task.update(status="error", message=response["error"], progress=100)
            else:
                task.update(status="running", run_id=response["run_id"],
                            platform_id=response["platform_id"])
            state = self.store.load()
            stored = next(item for item in state["tasks"] if item["id"] == task["id"])
            stored.update(task)
            self.store.save(state)
            self.schedule_started.emit(json.dumps(task, ensure_ascii=False))

    @Slot(result=str)
    def load_state(self) -> str:
        state = self.store.load()
        changed = False
        for task in state["tasks"]:
            if task.get("status") not in {"queued", "running"} or task.get("run_id") in self._processes:
                continue
            platform_id = task.get("platform_id")
            record = self.database.get_runner_run(platform_id) if platform_id else None
            result = (record or {}).get("result") or {}
            if result.get("status") in {"passed", "failed", "error", "blocked", "cancelled"}:
                task["status"] = result["status"]
                task["message"] = result.get("error") or ""
            else:
                task["status"] = "error"
                task["message"] = "应用上次退出时任务中断，请核对 Runner 产物"
            task["progress"] = 100
            changed = True
        if changed:
            self.store.save(state)
        return json.dumps(state, ensure_ascii=False)

    @Slot(result=str)
    def choose_data_template(self) -> str:
        from PySide6.QtWidgets import QInputDialog

        options = {}
        try:
            for project in self.database.list_projects():
                if project["mode"] == "ui_automation":
                    continue
                project_id = project["id"]
                templates = list_data_templates(self.database, project_id)
                if not templates:
                    continue
                for environment in self.database.list_environments(project_id):
                    for template in templates:
                        name = template["name"]
                        label = f"{project['name']}（{project_id}） / {environment['name']} / {name}"
                        options[label] = project_id, environment["name"], name
            if not options:
                raise ValueError("请先在接口测试的环境与鉴权页面保存项目数据模板。")
            label, accepted = QInputDialog.getItem(
                self.parent(), "使用项目数据模板", "项目 / 取数环境 / 模板",
                list(options), 0, False,
            )
            if not accepted:
                return "{}"
            rows = prepare_data_rows(self.database, *options[label])
            if len(rows) > 1:
                all_rows = "导入全部数据"
                choices = [all_rows, *[f"{index + 1}. {row['data_id']}" for index, row in enumerate(rows)]]
                choice, accepted = QInputDialog.getItem(
                    self.parent(), "选择数据行", "导入全部或只导入一行", choices, 0, False,
                )
                if not accepted:
                    return "{}"
                if choice != all_rows:
                    rows = [rows[choices.index(choice) - 1]]
            return json.dumps({"rows": rows}, ensure_ascii=False)
        except (ValueError, TypeError) as exc:
            return json.dumps({"error": str(exc)}, ensure_ascii=False)

    @Slot(str, result=str)
    def list_report_history(self, ui_key: str) -> str:
        state = self.store.load()
        project = next((item for item in state["projects"] if item["id"] == ui_key), None)
        if project is None:
            return json.dumps({"error": "UI 项目不存在"}, ensure_ascii=False)
        adapter = (self.database.get_project_adapter_by_key(ui_key)
                   or self.database.get_project_adapter_by_key("ui_" + ui_key))
        if adapter is None:
            return json.dumps({"runs": []}, ensure_ascii=False)
        runs = []
        for row in self.database.list_runner_runs(int(adapter["project_id"])):
            manifest = row["manifest"]
            metadata = manifest.get("metadata") or {}
            if metadata.get("kind") != "ui" or row["status"] in {"queued", "running"}:
                continue
            result = row["result"]
            paths = manifest.get("selection", {}).get("paths") or []
            browsers = metadata.get("browsers") or ["chromium"]
            runs.append({
                "id": "archive_" + str(row["id"]), "project": ui_key,
                "name": project["name"] + " · UI Runner 报告",
                "created": row.get("started_at") or row.get("created_at") or "",
                "status": row["status"], "progress": 100,
                "run_id": row["run_key"], "platform_id": row["id"],
                "message": result.get("error") or "",
                "asset": project.get("repo") or "",
                "config": {
                    "testType": metadata.get("test_type") or "smoke",
                    "baseUrl": metadata.get("base_url") or "",
                    "entryPath": metadata.get("entry_path") or "/",
                    "env": row.get("environment_name") or manifest.get("environment_id") or "",
                    "browsers": browsers, "workers": metadata.get("workers") or 1,
                    "retry": metadata.get("retry") or 0,
                    "timeout": manifest.get("policy", {}).get("timeout_seconds") or 120,
                    "viewport": metadata.get("viewport") or "—",
                    "evidence": metadata.get("evidence") or "failure",
                },
                "snapshots": [{
                    "id": item.get("case_id") or item.get("name") or "unknown",
                    "name": item.get("name") or item.get("case_id") or "未命名用例",
                    "result": item.get("status") or "error",
                    "message": item.get("error") or "",
                    "steps": [], "assetPath": paths[0] if paths else "",
                    "attempts": (result.get("metadata") or {}).get("attempts") or 1,
                } for item in result.get("cases") or []],
            })
        return json.dumps({"runs": runs}, ensure_ascii=False)

    def _report_root(self, run_id: str) -> Path | None:
        if not run_id or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for c in run_id):
            return None
        with self.database.connect() as connection:
            row = connection.execute(
                """SELECT rr.artifacts_dir FROM runner_runs rr
                   JOIN projects p ON p.id=rr.project_id
                   WHERE rr.run_key=? AND p.mode='ui_automation'
                   ORDER BY rr.id DESC LIMIT 1""", (run_id,),
            ).fetchone()
        if row is None:
            return None
        root = Path(row["artifacts_dir"] or "").resolve()
        return root if root.is_dir() else None

    @Slot(str, result=str)
    def save_state(self, payload: str) -> str:
        try:
            self.store.save(json.loads(payload))
            return ""
        except (TypeError, ValueError) as exc:
            return str(exc)

    @Slot(str, result=str)
    def delete_projects(self, payload: str) -> str:
        try:
            ids = json.loads(payload)
            if not isinstance(ids, list) or any(not isinstance(item, str) for item in ids):
                raise ValueError("请选择有效的 UI 项目")
            state = self.store.delete_projects(ids)
            return json.dumps({"state": state}, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            return json.dumps({"error": str(exc)}, ensure_ascii=False)

    @Slot(str, result=str)
    def delete_runs(self, payload: str) -> str:
        try:
            request = json.loads(payload)
            ui_key = request["project"]
            task_ids = request["task_ids"]
            platform_ids = request["platform_ids"]
            if (not isinstance(ui_key, str) or not isinstance(task_ids, list)
                    or any(not isinstance(item, str) for item in task_ids)
                    or not isinstance(platform_ids, list)
                    or any(not isinstance(item, int) or isinstance(item, bool) for item in platform_ids)):
                raise ValueError("请选择有效的 UI 任务或报告")
            state = self.store.delete_runs(ui_key, task_ids, platform_ids)
            return json.dumps({"state": state}, ensure_ascii=False)
        except (KeyError, TypeError, ValueError) as exc:
            return json.dumps({"error": str(exc)}, ensure_ascii=False)

    def _platform_project(self, project: dict, environment: str, base_url: str, assets: Path,
                          allow_mutation: bool) -> str:
        ui_key = str(project["id"])
        adapter_key = ui_key if ui_key == "steelmill_ui" and self.database.get_project_adapter_by_key(ui_key) else "ui_" + ui_key
        existing = self.database.get_project_adapter_by_key(adapter_key)
        if existing:
            project_id = int(existing["project_id"])
        else:
            project_id = self.store.platform_project_id(ui_key)
            if project_id is None:
                project_id = self.database.create_project(str(project["name"]), "ui_automation")
                self.store.bind_project(ui_key, project_id)
            self.database.save_project_adapter(project_id, adapter_key, {"assets_root": str(assets)})
        existing_env = self.database.get_environment(project_id, environment)
        self.database.save_environment(
            project_id, environment, base_url, existing_env["headers"] if existing_env else {},
            variables=existing_env["variables"] if existing_env else {},
            secrets_encrypted=existing_env["secrets_encrypted"] if existing_env else "",
            capabilities={"allow_mutation": allow_mutation},
            secret_refs=existing_env["secret_refs"] if existing_env else [],
        )
        self.database.save_runner(project_id, "testpilot-ui-runner", kind="ui",
                                  working_directory=str(assets), version="0.1.0")
        return adapter_key

    @Slot(str, result=str)
    def start_run(self, payload: str) -> str:
        try:
            task = json.loads(payload)
            state = self.store.load()
            project = next(p for p in state["projects"] if p["id"] == task["project"])
            config = task["config"]
            assets = Path(str(project["repo"])).expanduser().resolve(strict=True)
            if not assets.is_dir():
                raise ValueError("测试资产目录不存在")
            if getattr(sys, "frozen", False) and not project.get("runnerPython"):
                raise ValueError("安装版请在项目设置中配置独立 Runner Python 路径")
            runner_python = Path(project.get("runnerPython") or sys.executable).expanduser()
            if not runner_python.is_file():
                raise ValueError("Runner Python 路径不存在")
            base_url = str(config["baseUrl"]).strip()
            parsed = urlparse(base_url)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError("目标网址必须是不含凭据的 http/https 地址")
            entry_path = str(config.get("entryPath") or "/")
            if not entry_path.startswith("/") or entry_path.startswith("//") or "\\" in entry_path or ".." in entry_path.split("/"):
                raise ValueError("任务入口路径无效")
            target_url = base_url if parsed.fragment else base_url.rstrip("/") + entry_path
            environment = str(config["env"]).strip()
            if not environment:
                raise ValueError("请选择运行环境")
            snapshots = task["snapshots"]
            if not snapshots:
                raise ValueError("请选择至少一条用例")
            mutation_cases = [case for case in snapshots if case.get("risk") == "mutation"]
            allow_mutation = bool(mutation_cases)
            if allow_mutation and (not project.get("allowMutation") or not config.get("allowMutation")):
                raise ValueError("写入用例需要项目和本次任务明确允许")
            if allow_mutation and parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
                raise ValueError("写入用例只允许指向本机隔离测试环境")
            if allow_mutation and int(config.get("workers") or 1) != 1:
                raise ValueError("写入用例须使用单 Worker，确保逐行资源清理台账完整")
            if any(not str(case.get("cleanupPlan") or "").strip() for case in mutation_cases):
                raise ValueError("写入用例必须登记清理方案")
            if any(case.get("cleanupMode") == "deferred" for case in mutation_cases) and config.get("testType") != "crud":
                raise ValueError("延后清理仅允许完整 CRUD 任务")
            if config.get("testType") == "crud":
                operations = [case.get("operation") for case in snapshots]
                if operations != ["create", "read", "update", "delete"]:
                    raise ValueError("CRUD 任务必须按新增、查询、修改、删除选择四条用例")
                if len(config.get("browsers") or ["Chromium"]) != 1:
                    raise ValueError("CRUD 任务每次只能选择一种浏览器")
                if not str(config.get("flowData") or "").strip():
                    raise ValueError("CRUD 任务必须填写共享的流程数据标识")
            paths = list(dict.fromkeys(str(case.get("assetPath") or "") for case in snapshots))
            if config.get("testType") == "crud" and len(paths) != len(snapshots):
                raise ValueError("CRUD 四步必须各自关联独立的测试文件")
            if any(not item for item in paths):
                raise ValueError("请为每条用例填写已登记测试文件的相对路径")
            adapter_key = self._platform_project(project, environment, base_url, assets,
                                                 allow_mutation)
            run_id = "ui_" + datetime.now(UTC).strftime("%Y%m%d_%H%M%S_") + uuid4().hex[:8]
            artifacts = (self.database.path.parent / "ui-runs" / run_id).resolve()
            data_ids = {case["id"]: [row["data_id"] for row in parse_case_data(
                case["dataText"], case.get("dataFormat") or "JSON")]
                for case in snapshots if case.get("dataText")}
            manifest = {
                "schema_version": "1.0", "run_id": run_id, "project_id": adapter_key,
                "runner": {"name": "testpilot-ui-runner", "version": "0.1.0"},
                "environment_id": environment, "selection": {"paths": paths},
                "policy": {"allow_mutation": allow_mutation, "timeout_seconds": int(config.get("timeout") or 120)},
                "artifacts_dir": str(artifacts),
                "metadata": {"kind": "ui", "task_name": task.get("name") or run_id,
                             "base_url": target_url, "entry_path": entry_path,
                             "headed": not bool(config.get("headless", True)),
                             "case_ids": [case["id"] for case in snapshots],
                             "case_data_counts": {case["id"]: len(data_ids.get(case["id"], [None])) for case in snapshots},
                             "case_data_ids": data_ids,
                             "cleanup_plan": [{"case_id": case["id"], "plan": case["cleanupPlan"]}
                                              for case in mutation_cases],
                             "cancel_file": str(artifacts / "cancel.request"),
                             "browsers": [str(item).lower() for item in config.get("browsers", ["Chromium"])],
                             "viewport": config.get("viewport") or "1440 × 900",
                             "evidence": config.get("evidence") or "failure",
                             "retry": int(config.get("retry") or 0),
                             "workers": int(config.get("workers") or 1),
                             "test_type": config.get("testType") or "smoke",
                             "flow_data": config.get("flowData") or ""},
            }
            _test_paths(assets, RunManifest.from_dict(manifest))
            platform_id = queue_external_run(self.database, manifest)
            artifacts.mkdir(parents=True, exist_ok=False)
            manifest_path = artifacts / "platform-manifest.json"
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            process = QProcess(self)
            process.setProgram(str(runner_python))
            process.setWorkingDirectory(str(assets))
            process.setArguments(["-m", "testpilot.engines.ui_runner", "--manifest", str(manifest_path),
                                  "--assets-root", str(assets)])
            process_environment = QProcessEnvironment.systemEnvironment()
            adapter = self.database.get_project_adapter_by_key(adapter_key)
            saved_environment = self.database.get_environment(int(adapter["project_id"]), environment)
            runtime_values = dict(saved_environment.get("variables") or {})
            encrypted = saved_environment.get("secrets_encrypted") or ""
            if encrypted:
                runtime_values.update(SecretStore(self.database.path.parent / "config" / "master.key").decrypt_dict(encrypted))
            if project["id"] == "steelmill_ui":
                username = runtime_values.get("STEELMILL_UI_USERNAME") or runtime_values.get("TEST_USERNAME") or runtime_values.get("USERNAME")
                password = runtime_values.get("STEELMILL_UI_PASSWORD") or runtime_values.get("TEST_PASSWORD") or runtime_values.get("PASSWORD")
                if not username or not password:
                    steelmill = self.database.get_project_adapter_by_key("steelmill")
                    source = self.database.get_environment(int(steelmill["project_id"]), "测试环境") if steelmill else None
                    if source:
                        fallback = dict(source.get("variables") or {})
                        if source.get("secrets_encrypted"):
                            fallback.update(SecretStore(self.database.path.parent / "config" / "master.key").decrypt_dict(source["secrets_encrypted"]))
                        username = username or fallback.get("TEST_USERNAME") or fallback.get("USERNAME")
                        password = password or fallback.get("TEST_PASSWORD") or fallback.get("PASSWORD")
                if username:
                    runtime_values["STEELMILL_UI_USERNAME"] = username
                if password:
                    runtime_values["STEELMILL_UI_PASSWORD"] = password
            for key, value in runtime_values.items():
                if isinstance(key, str) and key.isidentifier() and key.isupper() and isinstance(value, (str, int, float)):
                    process_environment.insert(key, str(value))
            process.setProcessEnvironment(process_environment)
            process.finished.connect(lambda code, status, key=run_id:
                                     self._run_finished(key, code, status, task, platform_id, artifacts))
            process.errorOccurred.connect(lambda error, key=run_id:
                                          self._run_error(key, error, task, platform_id, artifacts))
            self._processes[run_id] = process
            self.database.start_runner_run(platform_id)
            process.start()
            return json.dumps({"run_id": run_id, "platform_id": platform_id}, ensure_ascii=False)
        except (OSError, ValueError, KeyError, StopIteration) as exc:
            return json.dumps({"error": str(exc)}, ensure_ascii=False)

    def _run_finished(self, run_id, exit_code, _exit_status, task, platform_id, artifacts):
        process = self._processes.pop(run_id, None)
        if process is None:
            return
        try:
            result = json.loads((artifacts / "result.json").read_text(encoding="utf-8"))
            validate_local_runner_artifacts(artifacts, result)
            complete_external_run(self.database, platform_id, result)
            results = {}
            for item in result["cases"]:
                prior = results.get(item["case_id"])
                if prior is None or (prior["status"] == "passed" and item["status"] != "passed"):
                    results[item["case_id"]] = item
            snapshots = []
            for case in task["snapshots"]:
                item = results.get(case["id"])
                data_results = [entry for entry in result["cases"] if entry["case_id"] == case["id"]]
                rows = parse_case_data(case["dataText"], case.get("dataFormat") or "JSON") if case.get("dataText") else []
                for entry in data_results:
                    row_index = entry.get("data_row", 0) - 1
                    if 0 <= row_index < len(rows):
                        entry["data_id"] = rows[row_index]["data_id"]
                snapshots.append({**case, "result": item["status"] if item else ("cancelled" if result["status"] == "cancelled" else "error"),
                                  "dataResults": data_results,
                                  "message": (item or {}).get("error") or result.get("error") or ("" if item else "运行结果中缺少该用例"),
                                  "attempts": result.get("metadata", {}).get("attempts", 1),
                                   "cleanup": ("已生成资源清理台账" if case.get("risk") == "mutation" and result["status"] == "passed"
                                               else result.get("error") or "请检查资源清理台账" if case.get("risk") == "mutation"
                                               else "只读场景，无需清理")})
            update = {"id": task["id"], "run_id": run_id, "platform_id": platform_id,
                      "status": result["status"], "progress": 100, "snapshots": snapshots,
                      "report_path": str(artifacts / "report.html"), "exit_code": exit_code,
                       "message": result.get("error") or ""}
        except (OSError, ValueError, KeyError) as exc:
            message = str(exc)
            if not (artifacts / "result.json").is_file():
                result = write_runner_error_evidence(artifacts, run_id, message)
                complete_external_run(self.database, platform_id, result)
            update = {"id": task["id"], "run_id": run_id, "platform_id": platform_id,
                      "status": "error", "progress": 100, "message": message,
                      "report_path": str(artifacts / "report.html")}
        state = self.store.load()
        for stored in state["tasks"]:
            if stored.get("id") == task["id"]:
                stored.update(update)
                self.store.save(state)
                break
        self.run_updated.emit(json.dumps(update, ensure_ascii=False))
        process.deleteLater()

    def _run_error(self, run_id, error, task, platform_id, artifacts):
        process = self._processes.get(run_id)
        if error == QProcess.FailedToStart and process is not None:
            self._run_finished(run_id, -1, None, task, platform_id, artifacts)

    @Slot(str, result=str)
    def parse_recording(self, source: str) -> str:
        try:
            return json.dumps(parse_codegen_steps(source), ensure_ascii=False)
        except (SyntaxError, ValueError) as exc:
            return json.dumps({"error": str(exc)}, ensure_ascii=False)

    @Slot(str, result=str)
    def start_recording(self, payload: str) -> str:
        try:
            if self._recording_process is not None:
                raise ValueError("已有录制窗口正在运行")
            _, project, case, assets = self._asset_request(payload)
            request = json.loads(payload)
            base_url = str(request.get("baseUrl") or project.get("baseUrl") or "").strip()
            parsed = urlparse(base_url)
            case_path = str(case.get("path") or "/")
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or not case_path.startswith("/") or case_path.startswith("//") or ".." in case_path.split("/"):
                raise ValueError("项目环境或用例路径无效")
            runner_python = Path(project.get("runnerPython") or sys.executable).expanduser()
            if getattr(sys, "frozen", False) and not project.get("runnerPython"):
                raise ValueError("安装版请配置独立 Runner Python 路径")
            if not runner_python.is_file():
                raise ValueError("Runner Python 路径不存在")
            output_dir = self.database.path.parent / "ui-recordings"
            output_dir.mkdir(parents=True, exist_ok=True)
            output = output_dir / (uuid4().hex + ".py")
            process = QProcess(self)
            process.setProgram(str(runner_python))
            process.setWorkingDirectory(str(assets))
            process_environment = QProcessEnvironment.systemEnvironment()
            local_browsers = Path(__file__).resolve().parents[3] / ".playwright-browsers"
            if local_browsers.is_dir():
                process_environment.insert("PLAYWRIGHT_BROWSERS_PATH", str(local_browsers))
            process.setProcessEnvironment(process_environment)
            process.setArguments(["-m", "playwright", "codegen", "--target", "python-pytest",
                                  "-o", str(output), base_url.rstrip("/") + case_path])
            process.finished.connect(lambda code, status: self._recording_finished(process, output, case["id"], code))
            process.errorOccurred.connect(lambda error: self._recording_error(process, case["id"], error))
            self._recording_process = process
            process.start()
            return json.dumps({"status": "recording", "case_id": case["id"]}, ensure_ascii=False)
        except (OSError, ValueError, KeyError, StopIteration) as exc:
            return json.dumps({"error": str(exc)}, ensure_ascii=False)

    def _recording_finished(self, process: QProcess, output: Path, case_id: str, exit_code: int) -> None:
        if self._recording_process is not process:
            return
        self._recording_process = None
        try:
            source = output.read_text(encoding="utf-8")
            result = parse_codegen_steps(source)
            result.update(case_id=case_id, exit_code=exit_code)
        except (OSError, SyntaxError, ValueError) as exc:
            result = {"case_id": case_id, "error": str(exc), "exit_code": exit_code}
        finally:
            output.unlink(missing_ok=True)
        self.recording_updated.emit(json.dumps(result, ensure_ascii=False))
        process.deleteLater()

    def _recording_error(self, process: QProcess, case_id: str, error) -> None:
        if error == QProcess.FailedToStart and self._recording_process is process:
            self._recording_process = None
            self.recording_updated.emit(json.dumps({"case_id": case_id, "error": process.errorString()}, ensure_ascii=False))
            process.deleteLater()

    def _asset_request(self, payload: str):
        request = json.loads(payload)
        state = self.store.load()
        ui_key = request["project"]
        case_id = request["case"]
        project = next(item for item in state["projects"] if item["id"] == ui_key)
        case = next(item for item in state["cases"] if item["id"] == case_id and item["project"] == ui_key)
        assets = Path(str(project["repo"])).expanduser().resolve(strict=True)
        if not assets.is_dir():
            raise ValueError("测试资产目录不存在")
        return state, project, case, assets

    @Slot(str, result=str)
    def read_case_script(self, payload: str) -> str:
        try:
            _, _, case, assets = self._asset_request(payload)
            relative = Path(str(case.get("assetPath") or ""))
            target = (assets / relative).resolve()
            if relative.is_absolute() or not target.is_relative_to((assets / "tests").resolve()) or target.suffix != ".py" or not target.is_file():
                raise ValueError("用例尚未关联有效的测试脚本")
            return json.dumps({"path": relative.as_posix(), "script": target.read_text(encoding="utf-8")}, ensure_ascii=False)
        except (OSError, ValueError, KeyError, StopIteration) as exc:
            return json.dumps({"error": str(exc)}, ensure_ascii=False)

    @Slot(str, result=str)
    def preview_case(self, payload: str) -> str:
        try:
            _, _, case, assets = self._asset_request(payload)
            return json.dumps(preview_case_assets(assets, case), ensure_ascii=False)
        except (OSError, ValueError, KeyError, StopIteration) as exc:
            return json.dumps({"error": str(exc)}, ensure_ascii=False)

    @Slot(str, result=str)
    def publish_case(self, payload: str) -> str:
        try:
            state, project, case, assets = self._asset_request(payload)
            runner_python = Path(project.get("runnerPython") or sys.executable).expanduser()
            if getattr(sys, "frozen", False) and not project.get("runnerPython"):
                raise ValueError("安装版请配置独立 Runner Python 路径")
            generated = preview_case_assets(assets, case)
            if generated["test_path_exists"] or generated["data_path_exists"]:
                raise FileExistsError("目标文件已存在，请先评审差异并手工合并")
            with tempfile.TemporaryDirectory(prefix="testpilot-ui-collect-") as staging:
                staged_root = Path(staging)
                for key, content_key in (("test_path", "script"), ("data_path", "data")):
                    target = staged_root / generated[key]
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(generated[content_key], encoding="utf-8")
                collected = subprocess.run(
                    [str(runner_python), "-m", "pytest", generated["test_path"], "--collect-only", "-q"],
                    cwd=staged_root, capture_output=True, text=True, encoding="utf-8", errors="replace",
                    timeout=30, check=False,
                )
                if collected.returncode or case["id"] not in collected.stdout:
                    raise ValueError("生成脚本未通过 pytest 收集：" + (collected.stderr or collected.stdout)[-500:])
            asset_path = publish_case_assets(assets, case)
            case["assetPath"] = asset_path
            case["status"] = "ready"
            self.store.save(state)
            return json.dumps({"assetPath": asset_path}, ensure_ascii=False)
        except (OSError, ValueError, KeyError, StopIteration, subprocess.TimeoutExpired) as exc:
            return json.dumps({"error": str(exc)}, ensure_ascii=False)

    @Slot(str, result=str)
    def publish_cases(self, payload: str) -> str:
        try:
            if self._publication_worker is not None:
                raise ValueError("正在校验并发布，请等待完成")
            request = json.loads(payload)
            if not isinstance(request.get("request_id"), str) or not request["request_id"]:
                raise ValueError("发布请求缺少标识")
            worker = _WorkspaceWorker(lambda req: json.loads(self._publish_cases(json.dumps(req))), request)
            worker.signals.finished.connect(self._finish_publication)
            self._publication_worker = worker
            QThreadPool.globalInstance().start(worker)
            return ""
        except (ValueError, KeyError) as exc:
            return str(exc)

    @Slot(str)
    def _finish_publication(self, payload):
        self._publication_worker = None
        self.publication_finished.emit(payload)

    def _publish_cases(self, payload: str) -> str:
        published, errors = [], []
        try:
            request = json.loads(payload)
            ids = request["cases"]
            if not isinstance(ids, list) or not 1 <= len(ids) <= 500 or any(not isinstance(key, str) for key in ids) or len(set(ids)) != len(ids):
                raise ValueError("请选择 1–500 条不同的用例")
            state = self.store.load()
            project = next(p for p in state["projects"] if p["id"] == request["project"])
            assets = Path(project["repo"]).expanduser().resolve(strict=True)
            runner = project.get("runnerPython") or sys.executable
            if getattr(sys, "frozen", False) and not project.get("runnerPython"):
                raise ValueError("安装版请配置独立 Runner Python 路径")
            selected = []
            with tempfile.TemporaryDirectory(prefix="testpilot-ui-batch-") as staging:
                staged = Path(staging)
                for key in ids:
                    try:
                        case = next(c for c in state["cases"] if c["id"] == key and c["project"] == request["project"])
                        generated = preview_case_assets(assets, case)
                        if generated["test_path_exists"] or generated["data_path_exists"]:
                            raise ValueError("目标文件已存在，不能覆盖；已发布用例无需重复发布")
                        for path_key, content in (("test_path", "script"), ("data_path", "data")):
                            target = staged / generated[path_key]
                            target.parent.mkdir(parents=True, exist_ok=True)
                            target.write_text(generated[content], encoding="utf-8")
                        selected.append((case, generated))
                    except (OSError, ValueError, StopIteration) as exc:
                        errors.append({"id": key, "error": str(exc)})
                if selected:
                    collected = subprocess.run(
                        [str(runner), "-m", "pytest", "tests", "--collect-only", "-q"],
                        cwd=staged, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                    )
                    if collected.returncode or any(case["id"] not in collected.stdout for case, _ in selected):
                        raise ValueError("批量脚本未通过 pytest 收集：" + (collected.stderr or collected.stdout)[-800:])
            # 收集校验在后台完成；只合并仍未被编辑的用例，保留期间新增的任务和其他修改。
            with self.database.connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute("SELECT state_json FROM ui_automation_workspace WHERE id=1").fetchone()
                latest = json.loads(row["state_json"]) if row else state
                for case, _ in selected:
                    current = next((c for c in latest["cases"] if c["id"] == case["id"] and c["project"] == request["project"]), None)
                    if current != case:
                        errors.append({"id": case["id"], "error": "校验期间用例已被修改或删除，请重新发布"})
                        continue
                    try:
                        current.update(assetPath=publish_case_assets(assets, case), status="ready")
                        published.append({"id": case["id"], "assetPath": current["assetPath"]})
                    except (OSError, ValueError) as exc:
                        errors.append({"id": case["id"], "error": str(exc)})
                if published:
                    connection.execute("""INSERT INTO ui_automation_workspace(id,state_json) VALUES(1,?)
                                          ON CONFLICT(id) DO UPDATE SET state_json=excluded.state_json,
                                          updated_at=CURRENT_TIMESTAMP""", (json.dumps(latest, ensure_ascii=False),))
            return json.dumps({"published": published, "errors": errors}, ensure_ascii=False)
        except (OSError, ValueError, KeyError, StopIteration, subprocess.TimeoutExpired) as exc:
            return json.dumps({"error": str(exc), "published": published, "errors": errors}, ensure_ascii=False)

    @Slot(int, result=str)
    def compare_run(self, platform_id: int) -> str:
        current = self.database.get_runner_run(platform_id)
        if current is None or not current.get("result", {}).get("cases"):
            return json.dumps({"error": "没有可对比的运行结果"}, ensure_ascii=False)
        previous = next((item for item in self.database.list_runner_runs(current["project_id"])
                         if item["id"] < platform_id and item["environment_id"] == current["environment_id"]
                         and item.get("result", {}).get("cases")), None)
        if previous is None:
            return json.dumps({"baseline": None}, ensure_ascii=False)
        def statuses(run):
            result = {}
            for case in run["result"]["cases"]:
                key = str(case["case_id"])
                status = str(case["status"])
                if key not in result or status != "passed":
                    result[key] = status
            return result
        current_cases, earlier = statuses(current), statuses(previous)
        comparison = {"baseline": previous["run_key"], "current": current["run_key"],
                      "new_failures": [], "persistent_failures": [], "fixed": [],
                      "new_cases": [], "removed_cases": []}
        for key, status in current_cases.items():
            old = earlier.get(key)
            if old is None:
                comparison["new_cases"].append(key)
            if status != "passed":
                comparison["new_failures" if old in {None, "passed"} else "persistent_failures"].append(key)
            elif old is not None and old != "passed":
                comparison["fixed"].append(key)
        comparison["removed_cases"] = sorted(earlier.keys() - current_cases.keys())
        return json.dumps(comparison, ensure_ascii=False)

    @Slot(str, result=str)
    def list_artifacts(self, run_id: str) -> str:
        if not run_id or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for c in run_id):
            return json.dumps({"error": "无效的 run_id"}, ensure_ascii=False)
        root = self._report_root(run_id)
        if root is None:
            return json.dumps({"error": "未找到运行产物"}, ensure_ascii=False)
        allowed = {".html", ".xml", ".log", ".json", ".png", ".jpg", ".jpeg", ".webm", ".zip"}
        files = [item.relative_to(root).as_posix() for item in root.rglob("*")
                 if item.is_file() and item.suffix.lower() in allowed]
        return json.dumps({"files": sorted(files)[:200]}, ensure_ascii=False)

    @Slot(str, str, result=str)
    def open_artifact(self, run_id: str, relative_path: str) -> str:
        if not run_id or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for c in run_id):
            return "无效的 run_id"
        root = self._report_root(run_id)
        if root is None:
            return "未找到运行产物"
        target = (root / relative_path).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            return "产物路径无效或文件不存在"
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
        return ""

    @Slot(str, result=str)
    def cancel_run(self, run_id: str) -> str:
        if run_id not in self._processes:
            return "任务未在当前工作台运行"
        path = self.database.path.parent / "ui-runs" / run_id / "cancel.request"
        try:
            path.write_text("cancelled by user\n", encoding="utf-8")
            return ""
        except OSError as exc:
            return str(exc)

    @Slot(str, result=str)
    def read_result(self, run_id: str) -> str:
        if not run_id or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for c in run_id):
            return json.dumps({"error": "无效的 run_id"}, ensure_ascii=False)
        root = self._report_root(run_id)
        path = root / "result.json" if root else None
        try:
            return path.read_text(encoding="utf-8") if path else json.dumps({"error": "未找到运行产物"}, ensure_ascii=False)
        except OSError as exc:
            return json.dumps({"error": str(exc)}, ensure_ascii=False)

    @Slot(str, result=str)
    def read_log(self, run_id: str) -> str:
        if not run_id or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for c in run_id):
            return json.dumps({"error": "无效的 run_id"}, ensure_ascii=False)
        root = self._report_root(run_id)
        path = root / "runner.log" if root else None
        try:
            return json.dumps({"log": path.read_text(encoding="utf-8")[-200000:]}, ensure_ascii=False) if path else json.dumps({"error": "未找到运行产物"}, ensure_ascii=False)
        except OSError as exc:
            return json.dumps({"error": str(exc)}, ensure_ascii=False)

    @Slot(str, result=str)
    def open_report(self, run_id: str) -> str:
        if not run_id or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for c in run_id):
            return "无效的 run_id"
        root = self._report_root(run_id)
        path = root / "report.html" if root else None
        if path is None or not path.is_file():
            return "未找到 HTML 报告"
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        return ""


class UIAutomationWorkspace(QWebEngineView):
    view_changed = Signal(str)

    def __init__(self, database, parent=None):
        super().__init__(parent)
        self.setObjectName("UIAutomationWorkspace")
        self.bridge = UIAutomationBridge(database, self)
        self.channel = QWebChannel(self.page())
        self.channel.registerObject("testpilot", self.bridge)
        self.page().setWebChannel(self.channel)
        self._pending_view = "projects"
        self._loaded = False
        self.loadFinished.connect(self._on_loaded)
        self.urlChanged.connect(self._on_url_changed)
        root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[3]))
        prototype = root / "docs" / "UI自动化工作台原型.html"
        if not prototype.is_file():
            self.setHtml("<p>未找到 UI 自动化工作台原型文件。</p>")
            return
        url = QUrl.fromLocalFile(str(prototype))
        url.setQuery("embedded=1")
        self.load(url)

    def show_view(self, view: str) -> None:
        if view not in VIEWS:
            raise ValueError(f"Unknown UI automation view: {view}")
        self._pending_view = view
        if self._loaded:
            self.page().runJavaScript(f"requestWorkspaceView({view!r})")

    def _on_loaded(self, ok: bool) -> None:
        self._loaded = ok
        if ok:
            self.show_view(self._pending_view)

    def _on_url_changed(self, url: QUrl) -> None:
        view = url.fragment()
        if view in VIEWS:
            self.view_changed.emit(view)
