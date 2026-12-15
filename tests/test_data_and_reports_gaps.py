import json
import re
import threading
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from testpilot.engines import browser_checks
from testpilot.engines.browser_checks import (accessibility_check, artifact_type, atomic_image,
                                              browser_targets, wcag_check, write_baseline)
from testpilot.engines.data_templates import (bind_request_data, list_data_templates,
                                              prepare_data_rows, save_data_templates)
from testpilot.engines.ui_recorded_data import (MAX_INPUT_LENGTH, generate_input_scenarios,
                                                generate_input_variants)
from testpilot.reports.browser_evidence import (accessibility_findings, baseline_file,
                                                decide_visual, evidence_rows, review_id,
                                                triage_accessibility)
from testpilot.reports.difference import build_combined_difference, generate_difference_report


@pytest.fixture
def http_server():
    state = {"status": 200, "headers": {}, "calls": []}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _respond(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            status = state["status"](state["calls"]) if callable(state["status"]) else state["status"]
            payload = {"method": self.command, "path": self.path,
                       "content_type": self.headers.get("Content-Type", ""),
                       "authorization": self.headers.get("Authorization", ""),
                       "body": raw.decode("utf-8", "replace")}
            body = state.get("body")
            data = body if body is not None else json.dumps(payload).encode("utf-8")
            if isinstance(data, str):
                data = data.encode("utf-8")
            state["calls"].append({"method": self.command, "path": self.path})
            self.send_response(status)
            for key, value in state["headers"].items():
                self.send_header(key, value)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            self.close_connection = True

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _respond

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield state, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


class _MemoryDB:
    def __init__(self, root):
        self.path = Path(root) / "memory.db"
        self.settings = {}
        self.audit_log = []
        self.runs = []
        self.runs_by_id = {}

    def get_setting(self, key, default=""):
        return self.settings.get(key, default)

    def set_setting(self, key, value):
        self.settings[key] = value

    def list_endpoints(self, project_id):
        return []

    def list_runs(self, project_id):
        return list(self.runs)

    def list_scenario_cases(self, project_id):
        return []

    def get_project_run(self, project_id, run_id):
        return self.runs_by_id.get(run_id)

    def audit(self, project_id, action, detail):
        self.audit_log.append((project_id, action, detail))


class _MemoryWorkspace:
    def __init__(self, db, results=None, jobs=None):
        self.db = db
        self.lock = threading.Lock()
        self._results = results or {}
        self.jobs = jobs or {}
        self._artifacts = {}

    def run_results(self, run_id):
        return self._results.get(run_id, [])

    def task_artifact(self, project_id, run_id, name):
        return self._artifacts.get((project_id, run_id, name))


# ---------- data_templates ----------

TEMPLATE = {"name": "基础数据", "rows": [{"data_id": "d1", "nickname": "小明"}], "lookups": []}


def test_data_templates_roundtrip(tmp_path):
    db = _MemoryDB(tmp_path)
    save_data_templates(db, 7, [TEMPLATE])
    assert list_data_templates(db, 7) == [TEMPLATE]
    save_data_templates(db, 7, [])
    assert list_data_templates(db, 7) == []


@pytest.mark.parametrize("templates,message", [
    (None, "JSON 数组"),
    (["x"], "JSON 对象"),
    ([{"rows": [{"data_id": "d1"}]}], "唯一名称"),
    ([{"name": 5, "rows": [{"data_id": "d1"}]}], "唯一名称"),
    ([{"name": "A", "rows": [{"data_id": "d1"}]}, {"name": "A", "rows": [{"data_id": "d1"}]}], "唯一名称"),
    ([{"name": "A", "rows": [{"data_id": ""}]}], "data_id"),
    ([{"name": "A", "rows": [{"data_id": "d1", "token": "x"}]}], "不能保存凭据"),
    ([{"name": "A", "rows": [{"data_id": "d1"}], "lookups": "x"}], "lookups 必须是数组"),
    ([{"name": "A", "rows": [{"data_id": "d1"}], "lookups": [{"path": 1}]}], "path"),
    ([{"name": "A", "rows": [{"data_id": "d1"}], "lookups": [{"path": "http://x"}]}], "以 / 开头"),
    ([{"name": "A", "rows": [{"data_id": "d1"}], "lookups": [{"path": "/a", "method": "POST"}]}], "GET 或 HEAD"),
    ([{"name": "A", "rows": [{"data_id": "d1"}], "lookups": [{"path": "/a", "query": []}]}], "query 必须是 JSON 对象"),
    ([{"name": "A", "rows": [{"data_id": "d1"}], "lookups": [{"path": "/a", "extract": [{"path": "$.x"}]}]}], "提取或断言规则格式有误"),
    ([{"name": "A", "rows": [{"data_id": "d1"}], "lookups": [{"path": "/a", "assertions": [{"expected": 200}]}]}], "提取或断言规则格式有误"),
])
def test_save_data_templates_rejects_invalid(tmp_path, templates, message):
    with pytest.raises(ValueError, match=message):
        save_data_templates(_MemoryDB(tmp_path), 7, templates)


def test_prepare_rows_missing_template(tmp_path):
    with pytest.raises(ValueError, match="数据模板不存在"):
        prepare_data_rows(_MemoryDB(tmp_path), 7, "测试环境", "没有",
                          runtime={"base_url": "http://x", "headers": {}, "variables": {}})


def test_prepare_rows_resolves_without_lookups(tmp_path):
    db = _MemoryDB(tmp_path)
    save_data_templates(db, 7, [{"name": "T", "rows": [{"data_id": "${user}", "nick": "a"}], "lookups": []}])
    rows = prepare_data_rows(db, 7, "测试环境", "T",
                             runtime={"base_url": "http://x", "headers": {}, "variables": {"user": "alice"}})
    assert rows == [{"data_id": "alice", "nick": "a"}]
    save_data_templates(db, 7, [{"name": "U", "rows": [{"data_id": "${UUID}"}], "lookups": []}])
    rows = prepare_data_rows(db, 7, "测试环境", "U",
                             runtime={"base_url": "http://x", "headers": {}, "variables": {}})
    assert re.fullmatch(r"[0-9a-f-]{36}", rows[0]["data_id"])


def test_prepare_rows_rejects_unresolved_secret(tmp_path):
    db = _MemoryDB(tmp_path)
    save_data_templates(db, 7, [{"name": "T", "rows": [{"data_id": "${password}"}], "lookups": []}])
    with pytest.raises(ValueError, match="未准备"):
        prepare_data_rows(db, 7, "测试环境", "T",
                          runtime={"base_url": "http://x", "headers": {}, "variables": {"password": "p"}})


def test_prepare_rows_lookup_requires_authorization(tmp_path):
    db = _MemoryDB(tmp_path)
    save_data_templates(db, 7, [{"name": "T", "rows": [{"data_id": "d1"}],
                                 "lookups": [{"path": "/api", "extract": []}]}])
    runtime = {"base_url": "http://127.0.0.1:1", "headers": {}, "variables": {}}
    with pytest.raises(ValueError, match="授权测试环境"):
        prepare_data_rows(db, 7, "测试环境", "T", runtime=runtime)
    with pytest.raises(ValueError, match="授权测试环境"):
        prepare_data_rows(db, 7, "测试环境", "T", runtime=runtime, authorized=False)


def test_prepare_rows_lookup_authorized_flow(tmp_path, http_server):
    state, base = http_server
    db = _MemoryDB(tmp_path)
    save_data_templates(db, 7, [{"name": "T", "rows": [{"data_id": "${name}"}], "lookups": [
        {"path": "/api/data", "query": {"q": "1"}, "extract": [{"variable": "name", "path": "data.name"}],
         "assertions": [{"type": "status_code", "expected": 200}]}]}])
    state["body"] = json.dumps({"data": {"name": "alpha"}}).encode()
    db.set_setting("environment_authorized:7:测试环境", "1")
    rows = prepare_data_rows(db, 7, "测试环境", "T", runtime={"base_url": base, "headers": {}, "variables": {}})
    assert rows == [{"data_id": "alpha"}]
    assert state["calls"][-1]["path"] == "/api/data?q=1"


def test_prepare_rows_lookup_failures(tmp_path, http_server):
    state, base = http_server
    db = _MemoryDB(tmp_path)
    runtime = {"base_url": base, "headers": {}, "variables": {}}
    save_data_templates(db, 7, [{"name": "T", "rows": [{"data_id": "d1"}], "lookups": [
        {"path": "/api", "extract": [{"variable": "name", "path": "data.name"}],
         "assertions": [{"type": "status_code", "expected": 201}]}]}])
    with pytest.raises(ValueError, match="未满足数据条件"):
        prepare_data_rows(db, 7, "测试环境", "T", runtime=runtime, authorized=True)
    save_data_templates(db, 7, [{"name": "E", "rows": [{"data_id": "d1"}], "lookups": [
        {"path": "/api", "extract": [{"variable": "ghost", "path": "ghost"}]}]}])
    with pytest.raises(ValueError, match="缺少可用于数据模板的字段"):
        prepare_data_rows(db, 7, "测试环境", "E", runtime=runtime, authorized=True)
    save_data_templates(db, 7, [{"name": "V", "rows": [{"data_id": "d1"}], "lookups": [{"path": "/api/${missing}"}]}])
    with pytest.raises(ValueError, match="未准备的变量"):
        prepare_data_rows(db, 7, "测试环境", "V", runtime=runtime, authorized=True)
    save_data_templates(db, 7, [{"name": "C", "rows": [{"data_id": "d1"}], "lookups": [{"path": "/api"}]}])
    with pytest.raises(ValueError, match="连接失败"):
        prepare_data_rows(db, 7, "测试环境", "C",
                          runtime={"base_url": "http://127.0.0.1:9", "headers": {}, "variables": {}}, authorized=True)


def test_bind_request_data():
    request = {"path": "/users/${id}", "query": {"q": "${q}", "data_id": "${data_id}"},
               "body": {"name": "${name}"}, "path_parameters": {"pid": "${id}"}}
    result = bind_request_data(request, {"id": 3, "q": "v1"})
    assert result["path"] == "/users/3"
    assert result["query"] == {"q": "v1", "data_id": "${data_id}"}
    assert result["body"] == {"name": "${name}"}
    assert result["path_parameters"] == {"pid": 3}


# ---------- browser_checks ----------

def test_browser_targets_default_and_valid():
    assert browser_targets(None) == [{"browser": "chromium", "width": 1280, "height": 720}]
    value = [{"browser": "firefox", "width": 375, "height": 812}, {"browser": "webkit", "width": 2560, "height": 1800}]
    assert browser_targets(value) == value


@pytest.mark.parametrize("value", [
    "chromium", [], [{"browser": "ie", "width": 100, "height": 100}],
    [{"browser": "chromium", "width": 100, "height": 720}],
    [{"browser": "chromium", "width": 1280, "height": 1801}],
    [{"browser": "chromium", "width": "1280", "height": 720}],
    [{"browser": "chromium", "width": 1280, "height": 720}] * 2,
    [{"browser": "chromium", "width": 1280, "height": 720}] * 13,
])
def test_browser_targets_invalid(value):
    with pytest.raises(ValueError):
        browser_targets(value)


@pytest.mark.parametrize("name,expected", [
    ("case-1-target-1-trace.zip", "application/zip"),
    ("trace.zip", "application/zip"),
    ("target-2-completed.png", "image/png"),
    ("target-1-failure.png", "image/png"),
    ("target-1-failure.webm", "video/webm"),
    ("visual-3-diff.png", "image/png"),
    ("target-1-visual-1-baseline.png", "image/png"),
    ("case-12-target-240-visual-10-current.png", "image/png"),
    ("shot.png", None),
    ("case-0-target-1-trace.zip", None),
    ("target-241-completed.png", None),
    ("visual-0-diff.png", None),
])
def test_artifact_type(name, expected):
    assert artifact_type(name) == expected


def test_atomic_image_writes_content(tmp_path):
    target = tmp_path / "a" / "b" / "shot.png"
    atomic_image(target, b"png-data")
    assert target.read_bytes() == b"png-data"


def test_write_baseline_history(tmp_path):
    target = tmp_path / "visuals" / "key1.png"
    write_baseline(target, b"one")
    assert target.read_bytes() == b"one"
    write_baseline(target, b"one")
    assert not (target.parent / "history" / "key1").exists()
    write_baseline(target, b"two")
    archived = list((target.parent / "history" / "key1").glob("*.png"))
    assert len(archived) == 1
    assert archived[0].name == sha256(b"one").hexdigest() + ".png"
    assert archived[0].read_bytes() == b"one" and target.read_bytes() == b"two"


class _EvalPage:
    def __init__(self, issues):
        self.issues = issues

    def evaluate(self, script):
        return self.issues


def test_accessibility_check_threshold_and_truncation():
    issue = {"rule": "image-alt", "element": "img", "locator": "img"}
    assert accessibility_check(_EvalPage([issue]), 1)["status"] == "passed"
    assert accessibility_check(_EvalPage([issue]), 0)["status"] == "failed"
    many = [{"rule": "r", "element": "div", "locator": "div"} for _ in range(200)]
    result = accessibility_check(_EvalPage(many), 100)
    assert result["status"] == "failed" and result["issues_truncated"] is True


_AXE_ENGINE_PRESENT = ((Path(browser_checks.__file__).resolve().parent.parent / "resources" / "axe.min.js").is_file()
                       or (Path(browser_checks.__file__).resolve().parents[3] / "client" / "node_modules"
                           / "axe-core" / "axe.min.js").is_file())


class _AxePage:
    def __init__(self, total, manual=0):
        self._total = total
        self._manual = manual
        self.url = "http://127.0.0.1:8000/app/dashboard/"

    def evaluate(self, script, *args):
        if isinstance(script, str) and script.lstrip().startswith("async"):
            issues = [{"rule": "color-contrast", "element": "[]", "locator": "[]", "impact": "serious",
                       "help": "对比度", "manual": False}] * 2
            return {"issues": issues, "total": self._total, "manual": self._manual, "checked": 3}
        return None


def test_wcag_check():
    if not _AXE_ENGINE_PRESENT:
        assert wcag_check(_AxePage(0), 0, "wcag21aa") == {"status": "error", "message": "缺少 axe-core 扫描引擎。"}
        return
    assert wcag_check(_AxePage(1), 2, "wcag21aa")["status"] == "passed"
    result = wcag_check(_AxePage(3), 2, "wcag21aa")
    assert result["status"] == "failed"
    assert result["page_path"] == "/app/dashboard/"
    assert result["axe_profile"] == "wcag21aa"
    assert result["issue_count"] == 3 and result["issues_truncated"] is True


# ---------- ui_recorded_data ----------

def test_generate_input_variants():
    variants = generate_input_variants({"count": 3, "fields": [
        {"value": "user", "input_type": "text"}, {"value": "7", "input_type": "number"},
        {"value": "a@b.com", "input_type": "email"}, {"value": "2024-01-01", "input_type": "date"}]})
    assert [len(column) for column in variants] == [2, 2, 2, 2]
    assert variants[0] == ["user-02", "user-03"]
    assert variants[1] == ["8", "9"]
    assert variants[2] == ["a+qa1@b.com", "a+qa2@b.com"]
    assert variants[3] == ["2024-01-02", "2024-01-03"]


@pytest.mark.parametrize("payload", [
    {"count": 1, "fields": [{"value": "a"}]},
    {"count": 21, "fields": [{"value": "a"}]},
    {"count": "3", "fields": [{"value": "a"}]},
    {"count": 3, "fields": []},
    {"count": 3, "fields": ["a"]},
    {"count": 3, "fields": [{"value": ""}]},
    {"count": 3, "fields": [{"value": "${x}"}]},
    {"count": 3, "fields": [{"value": "x" * (MAX_INPUT_LENGTH - 7)}]},
    {"count": 3, "fields": [{"value": "p", "input_type": "password"}]},
])
def test_generate_input_variants_invalid(payload):
    with pytest.raises(ValueError):
        generate_input_variants(payload)


VALID_INPUT = {"count": 3, "fields": [{"value": "user", "input_type": "text", "step": 1},
                                      {"value": "7", "input_type": "number", "step": 2}]}


@pytest.mark.parametrize("payload", [
    {**VALID_INPUT, "scenarios": []},
    {**VALID_INPUT, "scenarios": ["weird"]},
    {**VALID_INPUT, "scenarios": ["normal", "normal"]},
    {**VALID_INPUT, "scenarios": ["normal", "invalid", "boundary", "duplicate"]},
    {"count": 3, "fields": [{"value": "a", "step": 0}], "scenarios": ["normal"]},
    {"count": 3, "fields": [{"value": "a", "step": 51}], "scenarios": ["normal"]},
    {"count": 3, "fields": [{"value": "abc", "input_type": "number", "step": 1}], "scenarios": ["normal"]},
    {"count": 3, "fields": [{"value": "2024/01/01", "input_type": "date", "step": 1}], "scenarios": ["normal"]},
])
def test_generate_input_scenarios_invalid(payload):
    with pytest.raises(ValueError):
        generate_input_scenarios(payload)


def test_generate_input_scenarios_modes():
    result = generate_input_scenarios({"count": 5, "fields": [
        {"value": "name", "input_type": "text", "step": 1},
        {"value": "5", "input_type": "number", "step": 2}],
        "scenarios": ["normal", "invalid", "boundary", "duplicate"]})
    assert result["labels"] == ["正常 · 样例同格式", "异常 · 第 1 步留空", "边界 · 第 1 步输入 1 字符", "重复 · 重放第 1 行"]
    assert result["variants"][0] == ["name-02", "", "n", "name"]
    assert result["variants"][1] == ["6", "5", "5", "5"]


def test_generate_input_scenarios_boundaries():
    number = generate_input_scenarios({"count": 3, "fields": [{"value": "5", "input_type": "number", "step": 1}],
                                       "scenarios": ["boundary", "normal"]})
    assert number["labels"] == ["正常 · 样例同格式", "边界 · 第 1 步输入零"]
    assert number["variants"][0] == ["6", "0"]
    date = generate_input_scenarios({"count": 3, "fields": [{"value": "2024-02-29", "input_type": "date", "step": 1}],
                                     "scenarios": ["boundary", "normal"]})
    assert date["labels"][1] == "边界 · 第 1 步输入月末前一天"
    assert date["variants"][0] == ["2024-03-01", "2024-02-28"]


def test_generate_input_scenarios_boundary_special_fields():
    email = generate_input_scenarios({"count": 3, "fields": [{"value": "a@b.com", "input_type": "email", "step": 1}],
                                      "scenarios": ["boundary", "normal"]})
    assert email["variants"][0] == ["a+qa1@b.com", "x" * 64 + "@b.com"]
    assert email["labels"][1] == "边界 · 第 1 步输入 64 字符邮箱本地部分"
    url = generate_input_scenarios({"count": 3, "fields": [{"value": "https://a.test/x", "input_type": "url", "step": 1}],
                                    "scenarios": ["boundary", "normal"]})
    assert url["variants"][0] == ["https://a.test/x-02", "https://a.test/"]
    assert url["labels"][1] == "边界 · 第 1 步输入短网址"


def test_generate_input_scenarios_boundary_text_lengths():
    short = generate_input_scenarios({"count": 3, "fields": [{"value": "ab", "input_type": "text", "step": 1}],
                                      "scenarios": ["boundary", "normal"]})
    assert short["variants"][0] == ["ab-02", "a"]
    assert short["labels"][1] == "边界 · 第 1 步输入 1 字符"
    long = generate_input_scenarios({"count": 3, "fields": [{"value": "a", "input_type": "text", "step": 1}],
                                     "scenarios": ["boundary", "normal"]})
    assert long["variants"][0] == ["a-02", "a" * 255]
    assert long["labels"][1] == "边界 · 第 1 步输入 255 字符"


# ---------- reports/difference ----------

class _Endpoint:
    def __init__(self, method, path):
        self.method = method
        self.path = path


class _Document:
    def __init__(self, endpoints):
        self.endpoints = endpoints


def test_build_combined_difference_passed():
    report = build_combined_difference(_Document([_Endpoint("GET", "/api/a"), _Endpoint("POST", "/api/b")]),
                                       {"evidence": [{"file": "a.py"}, {"file": "b.py"}]},
                                       {"review_status": "confirmed", "flow_model": {"nodes": []}})
    assert report["status"] == "passed"
    assert report["endpoints"] == ["GET /api/a", "POST /api/b"]
    assert report["evidence_count"] == 2 and report["hidden_node_count"] == 0
    assert report["workflow_review_status"] == "confirmed"
    assert report["issues"] == []


def test_build_combined_difference_issues():
    report = build_combined_difference(_Document([_Endpoint("GET", "/a")]), {"evidence": [1]},
                                       {"review_status": "draft", "flow_model": {"nodes": [
                                           {"visibility": "hidden", "name": "内部态"}]}})
    kinds = {issue["kind"] for issue in report["issues"]}
    assert kinds == {"hidden_state_unobserved", "workflow_not_confirmed"}
    assert {issue["severity"] for issue in report["issues"]} == {"warning", "error"}
    assert report["status"] == "failed"
    assert report["issues"][0]["nodes"] == ["内部态"]


def test_build_combined_difference_partial_and_missing():
    partial = build_combined_difference(_Document([_Endpoint("GET", "/a")]), {"evidence": []},
                                        {"review_status": "confirmed", "flow_model": {"nodes": []}})
    assert partial["status"] == "partial"
    assert [issue["kind"] for issue in partial["issues"]] == ["source_evidence_missing"]
    missing = build_combined_difference(_Document([]), {"evidence": [1]}, {"review_status": "confirmed"})
    assert missing["status"] == "failed"
    assert missing["issues"][0]["kind"] == "endpoint_missing"


def test_generate_difference_report_writes_files(tmp_path):
    difference = {"status": "failed", "issues": [
        {"severity": "error", "kind": "workflow_not_confirmed", "message": "<script>alert(1)</script>"}]}
    html_path, json_path = generate_difference_report(tmp_path, "项目 <A> & Co", difference)
    assert html_path.suffix == ".html" and json_path.suffix == ".json"
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["project"] == "项目 <A> & Co" and payload["status"] == "failed"
    html = html_path.read_text(encoding="utf-8")
    assert "&lt;script&gt;" in html and "<script>" not in html
    assert "项目 &lt;A&gt; &amp; Co" in html


# ---------- reports/browser_evidence ----------

TARGET = {"browser": "chromium", "width": 1280, "height": 720}


def test_baseline_file_paths(tmp_path):
    db = _MemoryDB(tmp_path)
    file = baseline_file(db, 7, 12, TARGET, "checkout")
    assert file == db.path.parent / "visual-baselines" / "7" / "12" / "chromium" / "1280x720" / "checkout.png"


@pytest.mark.parametrize("case_id,key", [("x", "ok"), (0, "ok"), (1, "bad key"), (1, "../etc"), (1, "UPPER")])
def test_baseline_file_invalid(tmp_path, case_id, key):
    with pytest.raises(ValueError):
        baseline_file(_MemoryDB(tmp_path), 7, case_id, TARGET, key)


def test_review_id():
    assert review_id(5, 2, 3) == "5:2:3"


def test_evidence_rows_empty(tmp_path):
    workspace = _MemoryWorkspace(_MemoryDB(tmp_path))
    assert evidence_rows(workspace, 7) == {"visual": [], "accessibility": [], "findings": []}


def test_evidence_rows_shapes(tmp_path):
    db = _MemoryDB(tmp_path)
    db.runs = [{"id": 3, "status": "passed", "environment": "测试环境"}]
    workspace = _MemoryWorkspace(db, {3: [{
        "name": "登录流程", "browser_target": TARGET,
        "steps": [
            {"name": "视觉对比", "status": "failed", "visual_key": "home", "actual": 0.12,
             "visual_images": ["target-1-visual-1-current.png", "target-1-visual-1-diff.png"]},
            {"name": "无障碍", "status": "passed", "issues": [{"rule": "image-alt", "element": "img", "locator": "img"}],
             "issue_count": 1, "manual_count": 0, "axe_profile": "wcag21aa", "page_path": "/"},
        ]}]})
    rows = evidence_rows(workspace, 7)
    assert len(rows["visual"]) == 1
    visual = rows["visual"][0]
    assert visual["id"] == "3:0:0" and visual["key"] == "home" and visual["ratio"] == 0.12
    assert visual["decision"] == "" and visual["case"] == "登录流程"
    assert len(rows["accessibility"]) == 1
    assert rows["accessibility"][0]["count"] == 1 and rows["accessibility"][0]["profile"] == "wcag21aa"
    assert len(rows["findings"]) == 1
    finding = rows["findings"][0]
    assert re.fullmatch(r"[a-f0-9]{64}", finding["id"])
    assert finding["state"] == "open" and finding["run_id"] == 3


def test_accessibility_findings_dedup_and_verified(tmp_path):
    db = _MemoryDB(tmp_path)
    base = {"case_id": 2, "step_index": 0, "environment": "测试环境", "target": TARGET,
            "profile": "wcag21aa", "path": "/", "case": "用例A", "truncated": False}
    issue = {"rule": "image-alt", "locator": "img", "manual": False}
    scans = [{**base, "run_id": 2, "issues": []},
             {**base, "run_id": 1, "issues": [issue, issue]}]
    workspace = _MemoryWorkspace(db)
    findings = accessibility_findings(workspace, 7, scans)
    assert len(findings) == 1
    assert findings[0]["state"] == "open"
    identifier = findings[0]["id"]
    db.set_setting(f"a11y:7:{identifier}", json.dumps({"state": "ready", "run_id": 1, "owner": "QA"}))
    findings = accessibility_findings(workspace, 7, scans)
    assert findings[0]["state"] == "verified" and findings[0]["verified_run"] == 2
    assert findings[0]["owner"] == "QA"


def test_triage_accessibility(tmp_path):
    db = _MemoryDB(tmp_path)
    db.runs = [{"id": 3, "status": "passed", "environment": "测试环境"}]
    workspace = _MemoryWorkspace(db, {3: [{"name": "用例", "steps": [
        {"name": "s", "status": "passed", "issue_count": 1,
         "issues": [{"rule": "r", "element": "div", "locator": "div"}]}]}]})
    finding = evidence_rows(workspace, 7)["findings"][0]
    assert triage_accessibility(workspace, 7, {"id": finding["id"], "state": "fixing", "owner": "QA"}) == {"saved": True}
    saved = json.loads(db.get_setting(f"a11y:7:{finding['id']}"))
    assert saved["state"] == "fixing" and saved["owner"] == "QA"
    with pytest.raises(ValueError):
        triage_accessibility(workspace, 7, {"id": finding["id"], "state": "lost", "owner": "QA"})
    with pytest.raises(LookupError):
        triage_accessibility(workspace, 7, {"id": "0" * 64, "state": "open", "owner": ""})


def _visual_workspace(tmp_path):
    db = _MemoryDB(tmp_path)
    db.runs_by_id = {1: {"id": 1, "status": "passed"}}
    baseline = baseline_file(db, 7, 9, TARGET, "home")
    atomic_image(baseline, b"old-baseline")
    candidate = tmp_path / "candidate.png"
    atomic_image(candidate, b"new-content")
    workspace = _MemoryWorkspace(db, {1: [{"name": "视觉", "scenario_id": 9, "browser_target": TARGET,
                                           "steps": [{"name": "对比", "status": "failed", "visual_key": "home",
                                                      "baseline_digest": sha256(b"old-baseline").hexdigest(),
                                                      "visual_images": ["target-1-visual-1-current.png"]}]}]})
    workspace._artifacts[(7, 1, "target-1-visual-1-current.png")] = candidate
    return db, workspace, baseline, candidate


def test_decide_visual_approved(tmp_path):
    db, workspace, baseline, candidate = _visual_workspace(tmp_path)
    assert decide_visual(workspace, 7, "1:0:0", "approved") == {"decision": "approved"}
    assert baseline.read_bytes() == b"new-content"
    assert db.get_setting("visual-review:7:1:0:0") == "approved"
    assert db.audit_log[-1][1] == "visual_review"


def test_decide_visual_rejected(tmp_path):
    db, workspace, baseline, candidate = _visual_workspace(tmp_path)
    assert decide_visual(workspace, 7, "1:0:0", "rejected") == {"decision": "rejected"}
    assert baseline.read_bytes() == b"old-baseline"
    assert db.get_setting("visual-review:7:1:0:0") == "rejected"


@pytest.mark.parametrize("identifier,decision", [
    ("x", "approved"), ("1:0:0", "ok"), ("1:a:0", "approved"), ("-1:0:0", "approved")])
def test_decide_visual_invalid_identifier(tmp_path, identifier, decision):
    db, workspace, *_ = _visual_workspace(tmp_path)
    with pytest.raises(ValueError):
        decide_visual(workspace, 7, identifier, decision)


def test_decide_visual_guard_failures(tmp_path):
    db, workspace, baseline, candidate = _visual_workspace(tmp_path)
    with pytest.raises(LookupError):
        decide_visual(workspace, 7, "99:0:0", "approved")
    workspace.jobs = {"x": object()}
    with pytest.raises(ValueError):
        decide_visual(workspace, 7, "1:0:0", "approved")
    workspace.jobs = {}
    db.set_setting("visual-review:7:1:0:0", "approved")
    with pytest.raises(ValueError):
        decide_visual(workspace, 7, "1:0:0", "rejected")
    db.set_setting("visual-review:7:1:0:0", "")
    atomic_image(baseline, b"changed-baseline")
    with pytest.raises(ValueError):
        decide_visual(workspace, 7, "1:0:0", "approved")
