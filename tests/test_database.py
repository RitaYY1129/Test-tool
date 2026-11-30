from testpilot.storage.database import Database


def test_generated_case_deduplication_respects_project_and_request(tmp_path):
    db = Database(tmp_path / "generated.db")
    project = db.create_project("生成用例")
    other_project = db.create_project("另一项目")
    case = {"id": "TC-001", "name": "搜索", "review_status": "draft",
            "request": {"method": "GET", "path": "/search", "query": {"q": "A"}}}
    assert len(db.save_test_cases(project, [case, case], skip_existing=True)) == 1
    assert not db.save_test_cases(project, [{**case, "id": "TC-002"}], skip_existing=True)
    assert len(db.save_test_cases(other_project, [case], skip_existing=True)) == 1
    variant = {**case, "request": {**case["request"], "query": {"q": "B"}}}
    assert len(db.save_test_cases(project, [variant], skip_existing=True)) == 1
    assert len(db.save_test_cases(project, [case])) == 1


def test_project_lifecycle(tmp_path):
    db = Database(tmp_path / "test.db")
    project_id = db.create_project("示例项目")
    assert db.list_projects()[0]["name"] == "示例项目"
    assert db.list_environments(project_id)[0]["name"] == "测试环境"
    db.save_environment(project_id, "预发布", "https://staging.example.test", {"X-App": "test"})
    assert len(db.list_environments(project_id)) == 2
    db.delete_project(project_id)
    assert db.list_projects() == []


def test_delete_empty_sources(tmp_path):
    db = Database(tmp_path / "test.db")
    project_id = db.create_project("source cleanup")
    with db.connect() as connection:
        connection.execute(
            "INSERT INTO api_sources(project_id,name,kind) VALUES (?,?,?)",
            (project_id, "legacy empty import", "openapi"),
        )
    assert db.delete_empty_sources(project_id) == 1
    assert db.list_sources(project_id) == []


def test_data_flow_duplicate_nodes_are_deduplicated_and_source_can_be_deleted(tmp_path):
    db = Database(tmp_path / "test.db")
    project_id = db.create_project("flow")
    model_id = db.save_data_flow_model(project_id, "flow", {"nodes": [
        {"key": "db", "kind": "database", "name": "first"},
        {"key": "db", "kind": "database", "name": "last"},
    ], "edges": []})
    model = db.get_data_flow_model(model_id)
    assert len(model["nodes"]) == 1
    with db.connect() as connection:
        source_id = connection.execute("INSERT INTO api_sources(project_id,name,kind) VALUES (?,?,?)", (project_id, "spec", "openapi")).lastrowid
    db.delete_source(source_id, project_id)
    assert db.list_sources(project_id) == []


def test_route_a_schema_and_source_analysis_are_persisted(tmp_path):
    db = Database(tmp_path / "test.db")
    project_id = db.create_project("route-a")
    analysis = {
        "root_path": str(tmp_path / "service"),
        "name": "service",
        "framework": "aspnet",
        "revision": {"revision_key": "rev-1", "content_hash": "hash-1"},
        "files": [{"path": "UserController.cs", "language": "csharp", "size_bytes": 20, "content_hash": "f1"}],
        "symbols": [{"symbol_type": "class", "qualified_name": "UserController", "file_path": "UserController.cs", "line_start": 1}],
        "edges": [{"source_symbol": "UserController", "target_symbol": "UserService", "edge_type": "dependency_reference", "file_path": "UserController.cs", "line_start": 2}],
        "evidence": [{"evidence_type": "endpoint_route", "file_path": "UserController.cs", "line_start": 3, "details": {"method": "GET", "path": "/users"}}],
        "summary": {"file_count": 1, "symbol_count": 1},
    }
    run_id = db.save_source_analysis(project_id, analysis)
    assert db.list_source_projects(project_id)[0]["framework"] == "aspnet"
    assert db.list_analysis_runs(project_id)[0]["id"] == run_id
    assert db.list_analysis_symbols(run_id)[0]["qualified_name"] == "UserController"
    assert db.list_analysis_edges(run_id)[0]["target_symbol"] == "UserService"
    assert db.list_analysis_evidence(run_id)[0]["evidence_type"] == "endpoint_route"
    with db.connect() as connection:
            assert connection.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == 11
    # Re-opening the same legacy-compatible database must not duplicate the migration.
    Database(tmp_path / "test.db")
    with db.connect() as connection:
            assert connection.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == 11

def test_run_metadata_migrates_existing_database(tmp_path):
    import sqlite3

    path = tmp_path / "legacy-runs.db"
    with sqlite3.connect(path) as connection:
        connection.execute(
            """CREATE TABLE test_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id INTEGER NOT NULL,
                status TEXT NOT NULL,
                started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                finished_at TEXT,
                summary_json TEXT NOT NULL DEFAULT '{}'
            )"""
        )
    db = Database(path)
    project_id = db.create_project("旧库兼容")
    old_call_id = db.create_run(project_id)
    run_id = db.create_run(
        project_id, label="模型接口回归", environment="测试环境",
        workers=4, planned_total=96,
    )
    rows = {row["id"]: row for row in db.list_runs(project_id)}
    assert rows[old_call_id]["workers"] == 1
    assert rows[run_id]["label"] == "模型接口回归"
    assert rows[run_id]["environment"] == "测试环境"
    assert rows[run_id]["workers"] == 4
    assert rows[run_id]["planned_total"] == 96
    Database(path)
    assert db.list_runs(project_id)[0]["label"] == "模型接口回归"
