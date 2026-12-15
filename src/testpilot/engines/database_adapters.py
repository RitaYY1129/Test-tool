from __future__ import annotations

import importlib
import re
import sqlite3
from abc import ABC, abstractmethod
from contextlib import closing
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from testpilot.engines.workflow_runner import WorkflowError, SqliteTestDatabase

# 混编/流程用例可选择的数据库后端。SQLite 使用本地文件；PostgreSQL/MySQL 使用连接参数。
SUPPORTED_BACKENDS = ("sqlite", "postgresql", "mysql")
_CONNECTION_KEYS = {"host", "port", "user", "password", "database", "dbname", "dsn"}

# 只读断言只允许单条查询：拒绝多语句、注释和写操作（含 PostgreSQL 的可写 CTE）。
_SQL_WRITE = re.compile(
    r"\b(insert|update|delete|drop|alter|create|truncate|replace|grant|revoke|attach|detach|"
    r"vacuum|copy|call|execute|merge|upsert|into|set|lock|rename)\b", re.I)


def assert_single_read(statement: str) -> str:
    """校验 SQL 断言是单条只读查询，返回去掉尾部分号后的语句。

    仅允许 SELECT/WITH；分号、注释与写操作关键字一律拒绝，避免
    多语句注入或 `WITH d AS (DELETE ... RETURNING *) SELECT ...` 绕过只读限制。
    """
    if not isinstance(statement, str):
        raise WorkflowError("SQL 查询必须是文本。")
    text = statement.strip().rstrip(";").strip()
    if not text:
        raise WorkflowError("SQL 查询不能为空。")
    if ";" in text or "--" in text or "/*" in text or "*/" in text:
        raise WorkflowError("SQL 断言只允许单条只读查询，不能包含分号或注释。")
    head = text.lstrip().split(maxsplit=1)[0].upper()
    if head not in {"SELECT", "WITH"}:
        raise WorkflowError("SQL 断言仅支持 SELECT 或 WITH 查询。")
    if _SQL_WRITE.search(text):
        raise WorkflowError("SQL 断言只允许只读查询，不能包含写操作关键字。")
    return text


def _redact_dsn(dsn: str) -> str:
    """去掉 DSN 中的口令与查询串，仅保留可用于界面展示的信息。"""
    try:
        parts = urlsplit(dsn)
    except ValueError:
        return "***"
    if not parts.password and not parts.query and not parts.fragment:
        return dsn
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    netloc = host + (f":{parts.port}" if parts.port else "")
    if parts.username:
        netloc = f"{parts.username}:***@{netloc}" if parts.password else f"{parts.username}@{netloc}"
    return urlunsplit((parts.scheme, netloc, parts.path, "", ""))


def validate_connection(payload: dict, *, db_file: Path | None = None) -> tuple[str, str, dict, dict]:
    """校验数据库连接登记信息，返回 (backend, target_path, config, secrets)。

    * sqlite：payload.path 指向独立的测试库文件，禁止登记系统主库。
    * postgresql/mysql：支持 dsn 或 host/port/user/password/database 形式；
      敏感字段（password/dsn 中的口令）单独拆出加密保存。
    """
    from testpilot.common.security import split_sensitive

    backend = str(payload.get("backend") or "sqlite").strip().lower()
    if backend not in SUPPORTED_BACKENDS:
        raise WorkflowError(f"不支持的数据库类型：{backend}")

    if backend == "sqlite":
        raw_path = str(payload.get("path") or "").strip()
        if not raw_path:
            raise WorkflowError("请选择 SQLite 测试库文件。")
        path = Path(raw_path).expanduser().resolve()
        if (db_file is not None and path == db_file.resolve()) or not path.is_file():
            raise WorkflowError("请选择独立的 SQLite 测试数据库文件。")
        try:
            with closing(SqliteTestDatabase(str(path)).connect()) as connection:
                connection.execute("PRAGMA schema_version").fetchone()
        except (OSError, sqlite3.Error):
            raise WorkflowError("文件不是可读的 SQLite 数据库。") from None
        return backend, str(path), {}, {}

    config = {key: value for key, value in payload.items() if key in _CONNECTION_KEYS and value not in (None, "")}
    if "port" in config:
        try:
            port = int(config["port"])
        except (TypeError, ValueError):
            raise WorkflowError("端口必须是整数。") from None
        if not 1 <= port <= 65535:
            raise WorkflowError("端口须在 1–65535 之间。")
        config["port"] = port
    if not config.get("dsn") and not all(key in config for key in ("host", "user", "database")):
        raise WorkflowError("请填写 DSN，或完整的 host/user/database 连接信息。")
    public, secrets = split_sensitive(config)
    # split_sensitive 按字段名判断，dsn 不含 password/secret 字样，会被当成公开信息。
    # 完整 DSN 常带有口令，必须单独加密保存；对外只留去掉口令后的展示串，
    # 避免密码明文写入 target_path / config_json 并经 list_db_connections 回显。
    if "dsn" in public:
        full_dsn = str(public.pop("dsn"))
        secrets["dsn"] = full_dsn
        public["dsn"] = _redact_dsn(full_dsn)
    # 先用完整参数做一次真实连通性测试，失败则不保存。
    adapter = create_database_adapter(backend, "", True, {**public, **secrets})
    try:
        adapter.query("SELECT 1")
    except Exception as exc:
        raise WorkflowError(f"数据库连接失败（{type(exc).__name__}），请检查地址、端口、账号与驱动。") from None
    return backend, public.get("dsn", ""), public, secrets


_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class DatabaseAdapter(ABC):
    backend = "unknown"

    @abstractmethod
    def query(self, statement: str, params: list[Any] | tuple[Any, ...] | None = None) -> list[dict]: ...

    @abstractmethod
    def snapshot(self, observations: list[dict], variables: dict | None = None) -> dict: ...

    @abstractmethod
    def insert_fixture(self, fixture: dict) -> dict: ...

    @abstractmethod
    def delete_rows(self, action: dict, variables: dict) -> dict: ...


class DbApiAdapter(DatabaseAdapter):
    """Small DB-API adapter for PostgreSQL/MySQL without bundling drivers."""

    def __init__(self, backend: str, config: dict, read_only: bool = True):
        self.backend = backend.lower()
        self.config = dict(config)
        self.read_only = read_only
        self._driver = self._load_driver()

    def _load_driver(self):
        names = {"postgresql": ("psycopg", "psycopg2"), "postgres": ("psycopg", "psycopg2"),
                 "mysql": ("pymysql", "mysql.connector")}.get(self.backend, ())
        for name in names:
            try:
                return importlib.import_module(name)
            except ImportError:
                continue
        raise WorkflowError(f"{self.backend} 适配器需要安装 DB-API 驱动（可选依赖 data）：{', '.join(names)}")

    def _connect(self):
        if "dsn" in self.config:
            return self._driver.connect(self.config["dsn"])
        kwargs = {key: value for key, value in self.config.items() if key in {"host", "port", "user", "password", "database", "dbname"}}
        if self.backend == "mysql" and "dbname" in kwargs:
            kwargs["database"] = kwargs.pop("dbname")
        return self._driver.connect(**kwargs)

    def _validate_read(self, statement: str) -> str:
        if not statement.lstrip().lower().startswith(("select", "with", "show", "pragma")):
            raise WorkflowError("数据库观测只允许 SELECT/WITH/SHOW/PRAGMA")
        # 观测/快照允许 SHOW、PRAGMA 等扩展语法，但同样禁止多语句、注释与写操作。
        text = statement.strip().rstrip(";").strip()
        if not text or ";" in text or "--" in text or "/*" in text or "*/" in text:
            raise WorkflowError("数据库观测只允许单条只读查询，不能包含分号或注释。")
        if _SQL_WRITE.search(text):
            raise WorkflowError("数据库观测只允许只读查询，不能包含写操作关键字。")
        return text

    def query(self, statement: str, params=None) -> list[dict]:
        self._validate_read(statement)
        connection = self._connect()
        try:
            cursor = connection.cursor()
            cursor.execute(statement, params or [])
            names = [item[0] for item in cursor.description or []]
            return [dict(zip(names, row)) for row in cursor.fetchall()]
        finally:
            connection.close()

    def snapshot(self, observations: list[dict], variables: dict | None = None) -> dict:
        from testpilot.engines.variables import resolve
        return {str(item.get("name") or f"observation_{index + 1}"): self.query(str(resolve(item.get("query", ""), variables or {})), resolve(item.get("params") or [], variables or {})) for index, item in enumerate(observations)}

    def insert_fixture(self, fixture: dict) -> dict:
        if self.read_only:
            raise WorkflowError("当前数据库连接是只读的，不能准备夹具")
        table = str(fixture.get("table", "")); rows = fixture.get("rows") or []
        _safe_identifier(table)
        if not rows or not all(isinstance(row, dict) for row in rows):
            raise WorkflowError("夹具必须包含非空 rows 对象数组")
        columns = list(rows[0]); [ _safe_identifier(column) for column in columns ]
        marks = ",".join("%s" for _ in columns)
        sql = f"INSERT INTO {table} ({','.join(columns)}) VALUES ({marks})"
        connection = self._connect(); ids = []
        try:
            cursor = connection.cursor()
            for row in rows:
                cursor.execute(sql, [row[column] for column in columns]); ids.append(getattr(cursor, "lastrowid", None))
            connection.commit()
            return {"table": table, "inserted": len(rows), "ids": ids}
        finally:
            connection.close()

    def delete_rows(self, action: dict, variables: dict) -> dict:
        if self.read_only:
            raise WorkflowError("当前数据库连接是只读的，不能执行补偿删除")
        from testpilot.engines.variables import resolve
        table = str(action.get("table", "")); where = resolve(action.get("where") or {}, variables)
        _safe_identifier(table)
        if not where or not all(_IDENTIFIER.fullmatch(str(key)) for key in where):
            raise WorkflowError("补偿删除必须提供安全的 where 字段")
        clauses = " AND ".join(f"{key}=%s" for key in where)
        connection = self._connect()
        try:
            cursor = connection.cursor(); cursor.execute(f"DELETE FROM {table} WHERE {clauses}", list(where.values())); connection.commit()
            return {"table": table, "deleted": cursor.rowcount, "where": where}
        finally:
            connection.close()


def create_database_adapter(backend: str, target_path: str, read_only: bool = True, config: dict | None = None) -> DatabaseAdapter:
    backend = backend.lower()
    if backend == "sqlite":
        return SqliteTestDatabase(target_path, read_only)
    return DbApiAdapter(backend, {**(config or {}), "dsn": target_path} if target_path and not config else (config or {}), read_only)


def _safe_identifier(value: str) -> None:
    if not _IDENTIFIER.fullmatch(value):
        raise WorkflowError(f"不安全的数据库标识符：{value}")
