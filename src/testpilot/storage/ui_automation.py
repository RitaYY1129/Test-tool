"""Persist the UI automation workbench and its platform project mappings."""

from __future__ import annotations

import json

from testpilot.storage.database import Database


EMPTY_WORKSPACE = {
    "version": 6,
    "projects": [],
    "modules": [],
    "features": [],
    "points": [],
    "cases": [],
    "tasks": [],
    "plans": [],
    "configs": {},
}


class UIAutomationStore:
    def __init__(self, database: Database):
        self.database = database
        with database.connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS ui_automation_workspace (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    state_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS ui_automation_projects (
                    ui_key TEXT PRIMARY KEY,
                    project_id INTEGER NOT NULL UNIQUE REFERENCES projects(id) ON DELETE CASCADE
                );
                """
            )

    def load(self) -> dict:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT state_json FROM ui_automation_workspace WHERE id=1"
            ).fetchone()
        if row is None:
            return json.loads(json.dumps(EMPTY_WORKSPACE))
        state = json.loads(row["state_json"])
        old_urls = {"http://127.0.0.1:5110", "http://192.168.32.87:8848/#/login"}
        for project in state.get("projects", []):
            if project.get("id") == "steelmill_ui" and project.get("baseUrl") in old_urls:
                project["baseUrl"] = "http://192.168.32.87:8848"
        config = state.get("configs", {}).get("steelmill_ui")
        if config and config.get("baseUrl") in old_urls:
            config["baseUrl"] = "http://192.168.32.87:8848"
            config["entryPath"] = "/#/login"
        return state

    def save(self, state: dict) -> None:
        if state.get("version") != 6:
            raise ValueError("UI 工作台数据版本不匹配")
        for key in ("projects", "modules", "features", "points", "cases", "tasks", "plans"):
            if not isinstance(state.get(key), list):
                raise ValueError(f"UI 工作台 {key} 必须是数组")
        if not isinstance(state.get("configs"), dict):
            raise ValueError("UI 工作台 configs 必须是对象")
        payload = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
        with self.database.connect() as connection:
            connection.execute(
                """INSERT INTO ui_automation_workspace(id,state_json) VALUES (1,?)
                   ON CONFLICT(id) DO UPDATE SET state_json=excluded.state_json,
                   updated_at=CURRENT_TIMESTAMP""",
                (payload,),
            )

    def delete_projects(self, ui_keys: list[str]) -> dict:
        state = self.load()
        selected = set(ui_keys)
        existing = {str(project["id"]) for project in state["projects"]}
        if not selected or not selected <= existing:
            raise ValueError("所选 UI 项目不存在，请刷新列表后重试")
        if any(task.get("project") in selected and task.get("status") in {"queued", "running"}
               for task in state["tasks"]):
            raise ValueError("所选项目仍有运行中的任务，请先停止任务")
        for key in ("projects", "modules", "features", "points", "cases", "tasks", "plans"):
            state[key] = [item for item in state[key] if item.get("project", item.get("id") if key == "projects" else None) not in selected]
        for ui_key in selected:
            state["configs"].pop(ui_key, None)
        payload = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
        with self.database.connect() as connection:
            for ui_key in selected:
                row = connection.execute(
                    "SELECT project_id FROM ui_automation_projects WHERE ui_key=?", (ui_key,)
                ).fetchone()
                project_id = row["project_id"] if row else None
                if project_id is None:
                    adapter = (self.database.get_project_adapter_by_key(ui_key)
                               or self.database.get_project_adapter_by_key("ui_" + ui_key))
                    project_id = adapter["project_id"] if adapter else None
                if project_id is not None:
                    project = connection.execute("SELECT mode FROM projects WHERE id=?", (project_id,)).fetchone()
                    active_runs = connection.execute(
                        "SELECT manifest_json FROM runner_runs WHERE project_id=? AND status IN ('queued','running')",
                        (project_id,),
                    ).fetchall()
                    for run in active_runs:
                        if project and project["mode"] == "ui_automation":
                            raise ValueError("所选项目仍有运行中的任务，请先停止任务")
                        try:
                            kind = (json.loads(run["manifest_json"]).get("metadata") or {}).get("kind")
                        except (TypeError, ValueError):
                            kind = None
                        if kind == "ui":
                            raise ValueError("所选项目仍有运行中的任务，请先停止任务")
                    if project and project["mode"] == "ui_automation":
                        connection.execute("DELETE FROM projects WHERE id=?", (project_id,))
                    elif project:
                        # 旧版 UI 记录可能挂在接口项目下，只清理 UI 运行与报告。
                        runs = connection.execute(
                            "SELECT id,manifest_json FROM runner_runs WHERE project_id=?", (project_id,)
                        ).fetchall()
                        for run in runs:
                            try:
                                kind = (json.loads(run["manifest_json"]).get("metadata") or {}).get("kind")
                            except (TypeError, ValueError):
                                continue
                            if kind == "ui":
                                connection.execute("DELETE FROM runner_runs WHERE id=?", (run["id"],))
                        connection.execute(
                            "DELETE FROM evidence_reports WHERE project_id=? AND route='ui_automation'",
                            (project_id,),
                        )
                        connection.execute("DELETE FROM ui_automation_projects WHERE ui_key=?", (ui_key,))
            connection.execute(
                """INSERT INTO ui_automation_workspace(id,state_json) VALUES (1,?)
                   ON CONFLICT(id) DO UPDATE SET state_json=excluded.state_json,
                   updated_at=CURRENT_TIMESTAMP""",
                (payload,),
            )
        return state

    def delete_runs(self, ui_key: str, task_ids: list[str], platform_ids: list[int]) -> dict:
        state = self.load()
        if not any(project["id"] == ui_key for project in state["projects"]):
            raise ValueError("UI 项目不存在")
        selected_tasks = [task for task in state["tasks"] if task.get("project") == ui_key
                          and task.get("id") in task_ids]
        if len(selected_tasks) != len(set(task_ids)):
            raise ValueError("所选任务不存在，请刷新后重试")
        if any(task.get("status") in {"queued", "running"} for task in selected_tasks):
            raise ValueError("运行中的任务不能删除，请先停止任务")
        platform_project = self.platform_project_id(ui_key)
        if platform_project is None:
            adapter = (self.database.get_project_adapter_by_key(ui_key)
                       or self.database.get_project_adapter_by_key("ui_" + ui_key))
            platform_project = int(adapter["project_id"]) if adapter else None
        if platform_ids and platform_project is None:
            raise ValueError("所选报告不属于当前 UI 项目")
        state["tasks"] = [task for task in state["tasks"] if task not in selected_tasks]
        payload = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
        with self.database.connect() as connection:
            selected_platform_ids = set(platform_ids)
            if platform_project is not None:
                for task in selected_tasks:
                    if task.get("run_id"):
                        linked = connection.execute(
                            "SELECT id FROM runner_runs WHERE project_id=? AND run_key=?",
                            (platform_project, str(task["run_id"])),
                        ).fetchone()
                        if linked:
                            selected_platform_ids.add(int(linked["id"]))
            for run_id in selected_platform_ids:
                row = connection.execute(
                    "SELECT status,manifest_json FROM runner_runs WHERE id=? AND project_id=?",
                    (run_id, platform_project),
                ).fetchone()
                if row is None or (json.loads(row["manifest_json"]).get("metadata") or {}).get("kind") != "ui":
                    raise ValueError("所选报告不属于当前 UI 项目")
                if row["status"] in {"queued", "running"}:
                    raise ValueError("运行中的任务不能删除，请先停止任务")
                for report in connection.execute(
                    "SELECT id,summary_json FROM evidence_reports WHERE project_id=? AND route='ui_automation'",
                    (platform_project,),
                ):
                    try:
                        linked_id = json.loads(report["summary_json"]).get("platform_run_id")
                    except (TypeError, ValueError):
                        continue
                    if str(linked_id) == str(run_id):
                        connection.execute("DELETE FROM evidence_reports WHERE id=?", (report["id"],))
                connection.execute("DELETE FROM runner_runs WHERE id=?", (run_id,))
            connection.execute(
                """INSERT INTO ui_automation_workspace(id,state_json) VALUES (1,?)
                   ON CONFLICT(id) DO UPDATE SET state_json=excluded.state_json,
                   updated_at=CURRENT_TIMESTAMP""",
                (payload,),
            )
        return state

    def platform_project_id(self, ui_key: str) -> int | None:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT project_id FROM ui_automation_projects WHERE ui_key=?", (ui_key,)
            ).fetchone()
        return int(row["project_id"]) if row else None

    def bind_project(self, ui_key: str, project_id: int) -> None:
        with self.database.connect() as connection:
            connection.execute(
                "INSERT INTO ui_automation_projects(ui_key,project_id) VALUES (?,?)",
                (ui_key, project_id),
            )
