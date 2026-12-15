"""严格验收回归测试。

针对一次逐模块挑刺中确认的边界与安全缺口补齐自动化保护：
* 全路由冒烟与畸形 payload 模糊：任何输入都不得产生 HTTP 500（未捕获异常）。
* 混编用例级 URL 覆盖：必须与运行环境地址使用同一套严格校验。
* PostgreSQL/MySQL 登记：DSN 口令不得明文落库，驱动错误不得回显敏感信息。
* 只读 SQL 断言：拒绝多语句、注释、可写 CTE 与写操作关键字。
* 浏览器矩阵 / 路径穿越 / 跨项目隔离等边界。

这些用例刻意覆盖「新增功能」而非既有主流程，因为新增代码此前没有直接测试引用。
"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from testpilot.engines.browser_checks import BROWSERS, browser_targets
from testpilot.engines.database_adapters import (
    SUPPORTED_BACKENDS, _redact_dsn, assert_single_read, create_database_adapter, validate_connection,
)
from testpilot.engines.scenario import _sql_step
from testpilot.engines.workflow_runner import SqliteTestDatabase, WorkflowError
from testpilot.storage.database import Database
from testpilot.web import Handler, Workspace


@pytest.fixture
def workspace(tmp_path):
    db = Database(tmp_path / "strict.db")
    ws = Workspace(db)
    pid = ws.create_project({"name": "严格验收"})["id"]
    return db, ws, pid, tmp_path


def api_steps():
    return [{"kind": "api", "name": "健康检查", "request": {"method": "GET", "path": "/ping"},
             "assertions": []}]


def sql_steps(query="SELECT status FROM orders WHERE id = 1"):
    return [{"kind": "sql", "name": "落库核对", "query": query, "equals": "ok"}]


@contextmanager
def serving(ws, tmp_path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, workspace=ws, assets=tmp_path))
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        worker.join(5)


# HTTP 层只把 ValueError / TypeError / LookupError 映射为 4xx，其余一律 500。
BUSINESS_ERRORS = (ValueError, TypeError, LookupError)

READ_ROUTES = """web-recording releases contract-check security-evidence public-api-token
fault-injection reliability-runs industrial-read data-reconcile/gate data-reconcile
suite-schedules runner-overview ci-feedback notification-channel browser-evidence
accessibility-triage accessibility-cases visual-baselines visual-review trends
compatibility compatibility/run search dashboard project-settings delete
web-cases/legacy web-cases/from-path web-cases/codegen web-cases/data-variants
erp-cases/database coverage/defects/backfill coverage/requirements/document coverage
coverage/query quality-gate scenarios cases/generate cases case-catalog cases/editor
test-modules data-templates templates data-factory runs tasks report-catalog import
attachments environment/accounts environment/variables environment cases/confirm
cases/delete scenarios/1 scenarios/1/delete cases/1/editor""".split()

FUZZ_PAYLOADS = [
    {}, {"name": 123}, {"name": None}, {"name": [1, 2]}, {"name": "x" * 100000},
    {"name": "n", "steps": None}, {"name": "n", "steps": "abc"},
    {"name": "n", "steps": [None]}, {"name": "n", "steps": [{}]},
    {"name": "n", "steps": [{"kind": 123}]},
    {"targets": None}, {"targets": [None]}, {"targets": [{"browser": "chromium"}]},
    {"targets": [{"browser": "chromium", "width": -1, "height": "x"}]},
    {"name": "n", "steps": [], "api_base_url": {"a": 1}},
    {"name": "n", "steps": [], "api_base_url": "http://"},
    {"database_id": "1"}, {"limit": -1}, {"limit": True}, {"limit": 10 ** 30},
    {"confirmed": True}, {"action": 123}, {"environment": []},
    {"variables": [1, 2]}, {"accounts": "x"}, {"data": {"a": {"b": [None]}}},
    {"name": "n", "backend": "oracle", "dsn": "x"},
]

FUZZ_ROUTES = """scenarios erp-cases/database compatibility environment environment/accounts
environment/variables quality-gate coverage releases suite-schedules notification-channel
ci-feedback contract-check data-templates templates cases/generate cases/editor cases/confirm
cases/delete attachments import project-settings coverage/query data-reconcile/gate
web-cases/from-path web-cases/data-variants coverage/requirements/document""".split()


def test_all_read_routes_never_produce_unhandled_exceptions(workspace):
    _, ws, pid, _ = workspace
    for route in READ_ROUTES:
        try:
            ws.project_action(pid, route, None)
        except BUSINESS_ERRORS:
            pass
        except Exception as exc:
            pytest.fail(f"GET {route} 会变成 HTTP 500：{type(exc).__name__}: {exc}")


def test_malformed_payloads_never_produce_unhandled_exceptions(workspace):
    _, ws, pid, _ = workspace
    for route in FUZZ_ROUTES:
        for payload in FUZZ_PAYLOADS:
            try:
                ws.project_action(pid, route, payload)
            except BUSINESS_ERRORS:
                pass
            except Exception as exc:
                pytest.fail(f"POST {route} + {str(payload)[:60]} 会变成 HTTP 500：{type(exc).__name__}: {exc}")


# ---------------------------------------------------------------- 用例级 URL 覆盖

@pytest.mark.parametrize("address", [
    "http://",                              # 无主机
    "https://",
    "ftp://example.com",                    # 非 http/https
    "http://u:p@127.0.0.1",                 # 内嵌凭据 -> 会随请求跨域外带
    "http://example.com/?a=1#b",            # query / fragment
    "http://example.com:99999999",          # 非法端口
    "http://example.com/" + "a" * 3000,     # 超长
    "javascript:alert(1)",
])
def test_case_url_override_rejects_malformed_addresses(workspace, address):
    _, ws, pid, _ = workspace
    with pytest.raises(ValueError):
        ws.project_action(pid, "scenarios", {"name": "覆盖用例", "steps": api_steps(),
                                             "api_base_url": address})


@pytest.mark.parametrize("address", ["https://api.example.com", "http://10.0.0.5:8080/base"])
def test_case_url_override_accepts_valid_address_and_roundtrips(workspace, address):
    _, ws, pid, _ = workspace
    cid = ws.project_action(pid, "scenarios", {"name": "覆盖用例", "steps": api_steps(),
                                               "api_base_url": address})["id"]
    detail = ws.project_action(pid, f"scenarios/{cid}", None)
    assert detail["api_base_url"] == address
    assert detail["ui_base_url"] == ""


def test_case_url_override_is_optional_and_updatable(workspace):
    _, ws, pid, _ = workspace
    cid = ws.project_action(pid, "scenarios", {"name": "无覆盖", "steps": api_steps()})["id"]
    assert ws.project_action(pid, f"scenarios/{cid}", None)["api_base_url"] == ""
    ws.project_action(pid, f"scenarios/{cid}", {"name": "有覆盖", "steps": api_steps(),
                                                "ui_base_url": "https://ui.example.com"})
    detail = ws.project_action(pid, f"scenarios/{cid}", None)
    assert detail["api_base_url"] == "" and detail["ui_base_url"] == "https://ui.example.com"
    ws.project_action(pid, f"scenarios/{cid}", {"name": "清空覆盖", "steps": api_steps(),
                                                "ui_base_url": ""})
    assert ws.project_action(pid, f"scenarios/{cid}", None)["ui_base_url"] == ""


def test_case_url_override_wins_over_environment_at_runtime(workspace):
    import testpilot.web as web_module

    _, ws, pid, _ = workspace
    cid = ws.project_action(pid, "scenarios", {"name": "运行时覆盖", "steps": api_steps(),
                                               "api_base_url": "https://case.example.com"})["id"]
    captured = {}

    def fake_run(_name, _steps, runtime, *_args, **_kwargs):
        captured["base_url"] = runtime["base_url"]
        return {"status": "passed", "steps": []}

    original = web_module.run_scenario
    web_module.run_scenario = fake_run
    try:
        env = {"base_url": "https://env.example.com", "ui_base_url": "", "variables": {}}
        execute, _, _, _ = ws.prepare_scenario(pid, {"scenario_id": cid}, env, object())
        from testpilot.engines.task_control import TaskControl
        execute(TaskControl(60), lambda _result: None, 1)
    finally:
        web_module.run_scenario = original
    assert captured["base_url"] == "https://case.example.com"


def test_case_urls_are_scoped_to_own_project(workspace):
    _, ws, pid, _ = workspace
    other = ws.create_project({"name": "另一个项目"})["id"]
    cid = ws.project_action(pid, "scenarios", {"name": "A 项目用例", "steps": api_steps()})["id"]
    with pytest.raises(LookupError):
        ws.project_action(other, f"scenarios/{cid}", None)


# ---------------------------------------------------------------- 数据库连接登记

class _ConnectedAdapter:
    def query(self, *_args, **_kwargs):
        return [{"1": 1}]


def test_dsn_password_is_encrypted_and_never_written_in_clear(workspace):
    secret = "postgresql://admin:S3cret!@10.0.0.5:5432/prod"
    with patch("testpilot.engines.database_adapters.create_database_adapter", return_value=_ConnectedAdapter()):
        backend, target, public, secrets = validate_connection(
            {"name": "订单库", "backend": "postgresql", "dsn": secret})
    assert backend == "postgresql"
    assert "S3cret!" not in target
    assert "S3cret!" not in json.dumps(public, ensure_ascii=False)
    assert secrets["dsn"] == secret, "完整 DSN 必须进入加密 secrets，运行时才能连上"
    assert _redact_dsn(secret) == "postgresql://admin:***@10.0.0.5:5432/prod"


def test_dsn_is_always_encrypted_even_without_explicit_password(workspace):
    # DSN 的 query 参数里也可能藏口令，因此一律加密保存，只对外暴露脱敏串。
    dsn = "postgresql://10.0.0.5:5432/prod"
    with patch("testpilot.engines.database_adapters.create_database_adapter", return_value=_ConnectedAdapter()):
        _, target, public, secrets = validate_connection(
            {"name": "库", "backend": "postgresql", "dsn": dsn})
    assert target == dsn
    assert secrets["dsn"] == dsn
    assert public.get("dsn") == dsn


def test_connection_error_does_not_echo_driver_detail(workspace):
    class Leaky:
        def query(self, *_args, **_kwargs):
            raise RuntimeError("connection refused for admin:S3cret!@10.0.0.1:5432")

    with patch("testpilot.engines.database_adapters.create_database_adapter", return_value=Leaky()):
        with pytest.raises(WorkflowError) as exc:
            validate_connection({"name": "库", "backend": "postgresql",
                                 "dsn": "postgresql://admin:S3cret!@10.0.0.1/prod"})
    assert "S3cret!" not in str(exc.value)
    assert "10.0.0.1" not in str(exc.value)


def test_pg_credentials_survive_storage_roundtrip(workspace):
    """登记 -> 加密落库 -> 运行时解密，必须拿回完整 DSN，否则 pg/mysql 连接会失效。"""
    from testpilot.common.security import SecretStore

    db, ws, pid, _ = workspace
    secret = "postgresql://admin:S3cret!@10.0.0.5:5432/prod"
    with patch("testpilot.engines.database_adapters.create_database_adapter", return_value=_ConnectedAdapter()):
        ws.project_action(pid, "erp-cases/database",
                          {"name": "PG 库", "backend": "postgresql", "dsn": secret})
    row = next(item for item in db.list_db_connections(pid) if item["backend"] == "postgresql")
    assert "S3cret!" not in row["target_path"]
    assert "S3cret!" not in (row["config_json"] or "")
    settings = json.loads(row["config_json"] or "{}")
    store = SecretStore(db.path.parent / "config" / "master.key")
    settings.update(store.decrypt_dict(row["secrets_encrypted"]))
    assert settings["dsn"] == secret, "运行时必须还原完整 DSN 才能连上数据库"


def test_validate_connection_rejects_unknown_backend_and_bad_port(workspace):
    with pytest.raises(WorkflowError, match="不支持"):
        validate_connection({"name": "库", "backend": "oracle", "dsn": "x"})
    with pytest.raises(WorkflowError, match="端口"):
        validate_connection({"name": "库", "backend": "mysql", "host": "127.0.0.1",
                             "user": "u", "database": "d", "port": 70000})
    assert SUPPORTED_BACKENDS == ("sqlite", "postgresql", "mysql")


def test_saved_connection_exposes_no_plaintext_password_in_public_columns(workspace, tmp_path):
    db, ws, pid, _ = workspace
    db_file = tmp_path / "test.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE orders(id INTEGER, status TEXT)")
    conn.execute("INSERT INTO orders VALUES(1, 'ok')")
    conn.commit()
    conn.close()
    ws.project_action(pid, "erp-cases/database", {"name": "SQLite 库", "backend": "sqlite",
                                                  "path": str(db_file)})
    # 登记走 validate_connection，其内部使用的是 database_adapters 模块内的工厂引用。
    with patch("testpilot.engines.database_adapters.create_database_adapter", return_value=_ConnectedAdapter()):
        ws.project_action(pid, "erp-cases/database",
                          {"name": "PG 库", "backend": "postgresql",
                           "dsn": "postgresql://admin:S3cret!@10.0.0.5/prod"})
    rows = db.list_db_connections(pid)
    dumped = json.dumps(rows, ensure_ascii=False, default=str)
    assert "S3cret!" not in dumped, "list_db_connections 是 SELECT *，口令不能出现在任何公开列"
    pg = next(row for row in rows if row["name"] == "PG 库")
    assert pg["backend"] == "postgresql" and pg["secrets_encrypted"]


# ---------------------------------------------------------------- 只读 SQL 断言

@pytest.mark.parametrize("statement", [
    "SELECT 1; DROP TABLE orders",
    "SELECT 1) x; DROP TABLE orders; --",
    "WITH d AS (DELETE FROM orders RETURNING *) SELECT * FROM d",
    "WITH d AS (UPDATE orders SET status='x' RETURNING *) SELECT * FROM d",
    "SELECT 1 /* injected */",
    "SELECT 1 -- injected",
    "SELECT * FROM orders INTO OUTFILE '/tmp/x'",
    "UPDATE orders SET status='x'",
    "",
])
def test_readonly_sql_rejects_dangerous_statements(statement):
    with pytest.raises(WorkflowError):
        assert_single_read(statement)


@pytest.mark.parametrize("statement", [
    "SELECT status FROM orders WHERE id = ?",
    "SELECT COUNT(*) FROM (SELECT 1)",
    "WITH recent AS (SELECT * FROM orders) SELECT * FROM recent",
    "SELECT 1;",  # 尾部单分号是合法写法
])
def test_readonly_sql_accepts_plain_queries(statement):
    assert assert_single_read(statement).rstrip(";")


def test_scenario_save_rejects_dangerous_sql(workspace):
    _, ws, pid, _ = workspace
    for query in ("SELECT 1; DROP TABLE orders",
                  "WITH d AS (DELETE FROM orders RETURNING *) SELECT * FROM d"):
        with pytest.raises(ValueError):
            ws.project_action(pid, "scenarios", {"name": "危险 SQL", "steps": sql_steps(query)})
    cid = ws.project_action(pid, "scenarios", {"name": "正常 SQL", "steps": sql_steps()})["id"]
    assert ws.project_action(pid, f"scenarios/{cid}", None)["steps"][0]["query"].startswith("SELECT")


def test_sql_step_cannot_mutate_readonly_sqlite(workspace):
    db_file = workspace[3] / "orders.db"
    conn = sqlite3.connect(db_file)
    conn.executescript("CREATE TABLE orders(id INTEGER, status TEXT); INSERT INTO orders VALUES(1, 'ok');")
    conn.commit()
    conn.close()
    database = SqliteTestDatabase(str(db_file), read_only=True)

    class Task:
        def is_set(self):
            return False

    for query in ("SELECT 1; DROP TABLE orders",
                  "SELECT 1) x; DROP TABLE orders; --"):
        with pytest.raises(Exception):
            _sql_step({"kind": "sql", "query": query, "row_count": 1}, [], 1, database, Task())
    with sqlite3.connect(db_file) as check:
        assert check.execute("SELECT count(*) FROM orders").fetchone()[0] == 1


def test_pg_adapter_blocks_writes_before_connecting():
    """无需真实 pg 驱动：只读校验必须发生在建立连接之前。"""
    from testpilot.engines.database_adapters import DbApiAdapter

    with patch.object(DbApiAdapter, "_load_driver", return_value=object()):
        adapter = DbApiAdapter("postgresql", {"dsn": "postgresql://u:p@h/db"}, True)
        with pytest.raises(WorkflowError):
            adapter.query("WITH d AS (DELETE FROM orders RETURNING *) SELECT * FROM d")
        with pytest.raises(WorkflowError):
            adapter.query("SELECT 1; DROP TABLE orders")


def test_create_database_adapter_keeps_sqlite_readonly(workspace, tmp_path):
    db_file = tmp_path / "ro.db"
    sqlite3.connect(db_file).close()
    adapter = create_database_adapter("sqlite", str(db_file), True)
    assert isinstance(adapter, SqliteTestDatabase) and adapter.read_only is True


# ---------------------------------------------------------------- 浏览器矩阵 / 路径 / 语义

def test_browser_matrix_supports_ego_lite_and_enforces_viewport_bounds():
    assert "ego lite" in BROWSERS
    assert browser_targets([{"browser": "ego lite", "width": 800, "height": 600}])[0]["browser"] == "ego lite"
    for bad in ({"browser": "chromium", "width": 239, "height": 720},
                {"browser": "chromium", "width": 2561, "height": 720},
                {"browser": "chromium", "width": True, "height": 720},
                {"browser": "chromium", "width": 1280, "height": None},
                {"browser": "safari", "width": 1280, "height": 720}):
        with pytest.raises(ValueError):
            browser_targets([bad])
    with pytest.raises(ValueError, match="重复"):
        browser_targets([{"browser": "chromium", "width": 1280, "height": 720}] * 2)
    with pytest.raises(ValueError):
        browser_targets([{"browser": "chromium", "width": 1280, "height": 720}] * 17)


def test_task_artifact_rejects_path_traversal(workspace):
    _, ws, pid, _ = workspace
    for name in ("../../etc/passwd", "..%2f..%2fsecret", "failure.png/../x", "trace.zip;rm"):
        with pytest.raises(LookupError):
            ws.task_artifact(pid, 1, name)


def test_static_file_serving_blocks_path_traversal(workspace):
    _, ws, _, tmp_path = workspace
    (tmp_path / "index.html").write_text("ok", encoding="utf-8")
    outside = tmp_path.parent / "outside-secret.txt"
    outside.write_text("SECRET", encoding="utf-8")
    with serving(ws, tmp_path) as base:
        response = httpx.get(f"{base}/%2e%2e%2f{outside.name}")
        assert response.status_code == 404
        assert b"SECRET" not in response.content


def test_post_only_routes_are_not_silent_on_get(workspace):
    """GET 访问仅支持 POST 的路由必须给出明确的业务错误，且不得改动数据。"""
    _, ws, pid, _ = workspace
    cid = ws.project_action(pid, "scenarios", {"name": "保留用例", "steps": api_steps()})["id"]
    with pytest.raises(LookupError):
        ws.project_action(pid, f"scenarios/{cid}/delete", None)
    assert any(item["id"] == cid for item in ws.project_action(pid, "scenarios", None)["cases"])
    for route in ("project-settings", "delete"):
        with pytest.raises(LookupError):
            ws.project_action(pid, route, None)
    assert ws.project(pid), "GET 项目设置/删除不得误删项目"


def test_pytest_config_does_not_pin_shared_basetemp():
    """固定 --basetemp 会让并发 pytest 互相清空临时目录（实测 197 个 fixture ERROR）。"""
    content = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    assert "--basetemp=" not in content
