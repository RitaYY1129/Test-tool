"""只读查看本次测试涉及的平台数据，不输出凭据。"""

import json
import os
import sqlite3
from pathlib import Path


path = Path(os.environ["LOCALAPPDATA"]) / "TestPilotAI" / "testpilot.db"
with sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True) as db:
    db.row_factory = sqlite3.Row
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    result = {"database": str(path), "tables": sorted(name for name in tables if "runner" in name)}
    for name, columns in (
        ("projects", "id, name, mode"),
        ("environments", "project_id, name, base_url"),
        ("api_endpoints", "source_id, method, path"),
        ("test_cases", "project_id, name, review_status"),
    ):
        if name in tables:
            rows = db.execute(f"SELECT {columns} FROM {name}").fetchall()
            result[name] = {"count": len(rows), "sample": [dict(row) for row in rows[:10]]}
    for name in sorted(result["tables"]):
        rows = db.execute(f"SELECT * FROM {name} ORDER BY id DESC LIMIT 10").fetchall()
        allowed = {"id", "project_id", "name", "version", "enabled", "status", "run_key", "environment_id", "created_at", "finished_at"}
        result[name] = [{key: row[key] for key in row.keys() if key in allowed} for row in rows]
    result["read_only_endpoint_paths"] = [
        row[0] for row in db.execute(
            "SELECT path FROM api_endpoints WHERE method='GET' ORDER BY path LIMIT 50"
        )
    ]
print(json.dumps(result, ensure_ascii=False, indent=2))
