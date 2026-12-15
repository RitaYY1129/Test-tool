import json
import os
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

import pytest

from testpilot.engines import k6_runner
from testpilot.engines.http_engine import execute_request
from testpilot.engines.k6_runner import run_k6, validate_k6
from testpilot.engines.recording import Recorder
from testpilot.engines.reliability import (fault_configuration, intercept_fault,
                                           probe_configuration, run_probes)
from testpilot.engines.runtime_trace import TraceCollector, TraceEvent, read_otlp_spans

ROOT = Path(__file__).resolve().parents[1]


class _Task:
    def remaining(self):
        return 30.0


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
                       "x_custom": self.headers.get("X-Custom", ""),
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


# ---------- runtime_trace ----------

def test_trace_event_defaults_and_to_dict():
    event = TraceEvent("ui.step", "点击登录")
    assert event.status == "observed" and event.source == "workflow_runner"
    assert datetime.fromisoformat(event.timestamp)
    assert event.data == {}
    assert event.to_dict() == {"kind": "ui.step", "name": "点击登录", "status": "observed",
                               "timestamp": event.timestamp, "source": "workflow_runner", "data": {}}


def test_trace_collector_record_and_spans():
    collector = TraceCollector()
    collector.record("page.load", "打开首页")
    collector.start_span("登录")
    collector.finish_span("登录", status="passed", duration_ms=12)
    payload = collector.to_dict()
    assert payload["external_capture"] is False
    assert len(payload["trace_id"]) == 32
    kinds = [item["kind"] for item in payload["events"]]
    assert kinds == ["page.load", "span.start", "span.finish"]
    assert payload["events"][-1]["status"] == "passed"


def test_trace_collector_http_headers_injection():
    collector = TraceCollector("abc123")
    assert collector.http_headers({"X-Key": "1"}, "数据请求") == {"X-Key": "1"}
    collector = TraceCollector("abc123", capture_external=True)
    headers = collector.http_headers({"traceparent": "00-old", "tracestate": "s=1", "X-Key": "1"}, "数据请求")
    assert headers == {"X-Key": "1", "traceparent": headers["traceparent"]}
    prefix, trace_id, span_id, flags = headers["traceparent"].split("-")
    assert prefix == "00" and trace_id == "abc123" and len(span_id) == 16 and flags == "01"


def _otlp_span(trace="a" * 32, span="b" * 16, parent=None, name="GET /health", status=None,
               started=1730000000000000000, ended=1730000000500000000):
    item = {"traceId": trace, "spanId": span, "name": name,
            "startTimeUnixNano": str(started), "endTimeUnixNano": str(ended)}
    if parent:
        item["parentSpanId"] = parent
    if status is not None:
        item["status"] = {"code": status}
    return item


def _otlp_payload(spans, service="多 空格"):
    return {"resourceSpans": [{"resource": {"attributes": [
        {"key": "service.name", "value": {"stringValue": service}}]},
        "scopeSpans": [{"spans": spans}]}]}


def test_read_otlp_spans_valid():
    spans = read_otlp_spans(_otlp_payload([_otlp_span(parent="c" * 16, status=1)]))
    assert len(spans) == 1
    trace_id, event = spans[0]
    assert trace_id == "a" * 32
    assert event.kind == "otlp.span" and event.name == "GET /health"
    assert event.status == "passed" and event.source == "多 空格"
    assert event.data == {"span_id": "b" * 16, "parent_span_id": "c" * 16, "duration_ms": 500.0}
    assert event.timestamp == datetime.fromtimestamp(1730000000, timezone.utc).isoformat()
    assert read_otlp_spans({"resourceSpans": []}) == []


def test_read_otlp_spans_status_and_fallback():
    spans = read_otlp_spans(_otlp_payload([_otlp_span(status=2, name="  POST  /login  "),
                                           _otlp_span(span="d" * 16, name=None)]))
    assert spans[0][1].status == "error" and spans[0][1].name == "POST /login"
    assert spans[1][1].name == "未命名 Span" and spans[1][1].source == "多 空格"


@pytest.mark.parametrize("payload,message", [
    ({"resourceSpans": "bad"}, "Trace resourceSpans 格式无效。"),
    ([], "Trace resourceSpans 格式无效。"),
    (_otlp_payload([_otlp_span(span="z" * 16)]), "Trace 或 Span ID 格式无效。"),
    (_otlp_payload([_otlp_span(trace="0" * 32)]), "Trace 或 Span ID 格式无效。"),
    (_otlp_payload([_otlp_span(started="abc")]), "Trace Span 时间格式无效。"),
    (_otlp_payload([_otlp_span(started="0")]), "Trace Span 时间格式无效。"),
    (_otlp_payload([_otlp_span(ended=1730000000000000000, started=1730000000500000000)]),
     "Trace Span 结束时间早于开始时间。"),
    (_otlp_payload([_otlp_span(span=f"{n:016x}", trace=f"{n:032x}") for n in range(1, 102)]),
     "每批最多接收 100 个 Trace Span。"),
])
def test_read_otlp_spans_rejects_invalid(payload, message):
    with pytest.raises(ValueError, match=message):
        read_otlp_spans(payload)


# ---------- recording ----------

class _BlockingLauncher:
    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()

    def __call__(self):
        return self

    def __enter__(self):
        self.entered.set()
        self.release.wait(10)
        return None

    def __exit__(self, *exc):
        return False


@pytest.fixture
def launch_block(monkeypatch):
    sync_api = pytest.importorskip("playwright.sync_api")
    blocker = _BlockingLauncher()
    monkeypatch.setattr(sync_api, "sync_playwright", blocker)
    yield blocker
    blocker.release.set()


class _Frame:
    def __init__(self, url, parent=False):
        self.url = url
        self.parent_frame = True if parent else None


def _source(url, parent=False):
    return {"frame": _Frame(url, parent)}


def _make_recorder(blocker, url="http://127.0.0.1:8000/login", validator=None, retain=False):
    recorder = Recorder(7, url, "/login", validator or (lambda locator: locator), retain_inputs=retain)
    recorder.thread.start()
    assert blocker.entered.wait(5)
    return recorder


def test_recorder_snapshot_lifecycle(launch_block):
    recorder = _make_recorder(launch_block)
    assert recorder.snapshot() == {"state": "starting",
                                   "steps": [{"kind": "ui", "name": "打开起始页面", "action": "goto", "path": "/login"}]}
    recorder.stop()
    assert recorder.snapshot()["state"] == "finished"
    recorder.stop()
    assert recorder.snapshot()["state"] == "finished"


def test_recorder_error_state(launch_block):
    recorder = _make_recorder(launch_block)
    launch_block.release.set()
    deadline = monotonic() + 5
    while recorder.snapshot()["state"] != "error" and monotonic() < deadline:
        time.sleep(0.02)
    assert recorder.snapshot()["state"] == "error"


def test_recorder_init_script(launch_block):
    plain = _make_recorder(launch_block)
    assert "const retainInputs = false;" in plain.init_script
    retained = _make_recorder(launch_block, retain=True)
    assert "const retainInputs = true;" in retained.init_script


def test_recorder_get_origin():
    assert Recorder._get_origin("http://a.example.com/x") == ("http", "a.example.com", 80)
    assert Recorder._get_origin("https://a.example.com") == ("https", "a.example.com", 443)
    assert Recorder._get_origin("http://127.0.0.1:8080/x") == ("http", "127.0.0.1", 8080)


def test_capture_ignores_invalid_sources(launch_block):
    recorder = _make_recorder(launch_block)
    recorder._capture(_source("http://127.0.0.1:8000/iframe", parent=True), "click", {"by": "css", "value": "#a"})
    recorder._capture(_source("http://other.example.com/"), "click", {"by": "css", "value": "#b"})
    recorder._capture(_source("http://127.0.0.1:8000/login"), "hover", {"by": "css", "value": "#c"})
    assert len(recorder.snapshot()["steps"]) == 1


def test_capture_skips_invalid_locator(launch_block):
    def validator(locator):
        if locator.get("value") == "#bad":
            raise ValueError("无效定位")
        return locator

    recorder = _make_recorder(launch_block, validator=validator)
    recorder._capture(_source("http://127.0.0.1:8000/login"), "click", {"by": "css", "value": "#bad"})
    recorder._capture(_source("http://127.0.0.1:8000/login"), "click", {"by": "css", "value": "#ok"})
    steps = recorder.snapshot()["steps"]
    assert [step["action"] for step in steps] == ["goto", "click"]
    assert steps[1]["locator"] == {"by": "css", "value": "#ok"}


def test_capture_fill_value_rules(launch_block):
    recorder = _make_recorder(launch_block)
    source = _source("http://127.0.0.1:8000/login")
    recorder._capture(source, "fill", {"by": "css", "value": "#a"}, "plain-text", "")
    recorder._capture(source, "fill", {"by": "css", "value": "#b"}, "${TEST_USERNAME}", "")
    recorder._capture(source, "fill", {"by": "css", "value": "#c"}, "${TEST_PASSWORD}", "password")
    recorder._capture(source, "fill", {"by": "css", "value": "#d"}, "x" * 3000, "text")
    values = {step["locator"]["value"]: step.get("value")
              for step in recorder.snapshot()["steps"] if "value" in step}
    assert values == {"#a": "", "#b": "${TEST_USERNAME}", "#c": "${TEST_PASSWORD}", "#d": ""}


def test_capture_fill_retain_inputs(launch_block):
    recorder = _make_recorder(launch_block, retain=True)
    source = _source("http://127.0.0.1:8000/login")
    recorder._capture(source, "fill", {"by": "css", "value": "#user"}, "alice", "text")
    recorder._capture(source, "fill", {"by": "css", "value": "#pass"}, "secret", "password")
    recorder._capture(source, "fill", {"by": "css", "value": "#n"}, "12", "number")
    values = {step["locator"]["value"]: step.get("value")
              for step in recorder.snapshot()["steps"] if "value" in step}
    assert values == {"#user": "alice", "#pass": "", "#n": "12"}
    number_step = [step for step in recorder.snapshot()["steps"] if step.get("locator", {}).get("value") == "#n"][0]
    assert number_step["input_type"] == "number"


def test_capture_dedupes_consecutive_fill(launch_block):
    recorder = _make_recorder(launch_block, retain=True)
    source = _source("http://127.0.0.1:8000/login")
    locator = {"by": "css", "value": "#q"}
    recorder._capture(source, "fill", locator, "a", "text")
    recorder._capture(source, "fill", locator, "ab", "text")
    recorder._capture(source, "click", {"by": "css", "value": "#go"})
    recorder._capture(source, "fill", locator, "abc", "text")
    steps = recorder.snapshot()["steps"]
    assert [step["action"] for step in steps] == ["goto", "fill", "click", "fill"]
    assert steps[1]["value"] == "ab" and steps[3]["value"] == "abc"


def test_capture_step_cap(launch_block):
    recorder = _make_recorder(launch_block)
    source = _source("http://127.0.0.1:8000/login")
    for index in range(60):
        recorder._capture(source, "click", {"by": "css", "value": f"#n{index}"})
    assert len(recorder.snapshot()["steps"]) == 50


def test_capture_reload_and_stop(launch_block):
    recorder = _make_recorder(launch_block)
    source = _source("http://127.0.0.1:8000/login")
    recorder._capture(source, "reload", None)
    assert recorder.snapshot()["steps"][-1] == {"kind": "ui", "name": "刷新页面", "action": "reload"}
    recorder.stop()
    before = recorder.snapshot()["steps"]
    recorder._capture(source, "click", {"by": "css", "value": "#z"})
    assert recorder.snapshot()["steps"] == before


# ---------- http_engine ----------

def test_execute_request_rejects_bad_base_url():
    with pytest.raises(ValueError, match="http:// 或 https://"):
        execute_request("GET", "ftp://example.com", "/a")


def test_execute_request_join_and_params(http_server):
    state, base = http_server
    result = execute_request("GET", base + "/", "echo", params={"a": 1, "b": "x y"})
    assert result.status_code == 200 and result.elapsed_ms >= 0
    assert result.body["path"] == "/echo?a=1&b=x+y"


def test_execute_request_json_post_and_headers(http_server):
    state, base = http_server
    result = execute_request("POST", base, "/submit", headers={"X-Custom": "1"}, body={"k": "v"})
    assert result.body["method"] == "POST"
    assert result.body["content_type"] == "application/json"
    assert '"k":"v"' in result.body["body"]
    assert result.body["x_custom"] == "1"


def test_execute_request_form_and_text(http_server):
    state, base = http_server
    form = execute_request("POST", base, "/form", body={"a": "1"},
                           content_type="application/x-www-form-urlencoded")
    assert form.body["body"] == "a=1"
    text = execute_request("POST", base, "/text", body="你好", content_type="text/plain")
    assert text.body["body"] == "你好"


def test_execute_request_multipart_upload(http_server, tmp_path):
    state, base = http_server
    upload = tmp_path / "upload.txt"
    upload.write_text("文件内容", encoding="utf-8")
    result = execute_request("POST", base, "/files", body={"title": "报告", "file": {"file": str(upload)}},
                             content_type="multipart/form-data")
    assert result.status_code == 200
    assert "upload.txt" in result.body["body"] and "文件内容" in result.body["body"]


def test_execute_request_keeps_redirects_off(http_server):
    state, base = http_server
    state["status"] = 302
    state["headers"] = {"Location": "/elsewhere"}
    state["body"] = b"moved"
    result = execute_request("GET", base, "/start")
    assert result.status_code == 302 and result.body == "moved"
    assert state["calls"][-1]["path"] == "/start"


def test_execute_request_captures_bearer_header(http_server):
    state, base = http_server
    state["headers"] = {"Authorization": "Bearer tok-abc"}
    result = execute_request("GET", base, "/me", capture_bearer_token=True)
    assert result.bearer_token == "tok-abc"
    assert result.headers["authorization"] == "***"


def test_execute_request_captures_bearer_from_body(http_server):
    state, base = http_server
    state["body"] = json.dumps({"access_token": "tok-1"}).encode()
    result = execute_request("GET", base, "/login", capture_bearer_token=True)
    assert result.bearer_token == "tok-1"
    assert result.body["access_token"] == "***"


def test_execute_request_captures_bearer_from_path(http_server):
    state, base = http_server
    state["body"] = json.dumps({"data": {"token": "tok-2"}}).encode()
    result = execute_request("GET", base, "/login", capture_bearer_token=True, bearer_token_path="data.token")
    assert result.bearer_token == "tok-2"


def test_execute_request_no_token_on_failure(http_server):
    state, base = http_server
    state["status"] = 401
    state["body"] = json.dumps({"token": "tok"}).encode()
    result = execute_request("GET", base, "/login", capture_bearer_token=True)
    assert result.bearer_token == ""


def test_execute_request_redacts_secrets(http_server):
    state, base = http_server
    state["body"] = json.dumps({"password": "p", "ok": 1, "list": [{"secret": "s"}]}).encode()
    result = execute_request("GET", base, "/x")
    assert result.body["password"] == "***"
    assert result.body["ok"] == 1
    assert result.body["list"] == [{"secret": "***"}]


# ---------- reliability ----------

def test_fault_configuration_valid_and_invalid():
    assert fault_configuration({"path": "/api/health?x=1", "effect": "offline", "seconds": 30}) == {
        "path": "/api/health?x=1", "effect": "offline", "seconds": 30}
    for payload in ({}, {"path": "", "effect": "unavailable", "seconds": 5},
                    {"path": 5, "effect": "unavailable", "seconds": 5},
                    {"path": "x" * 501, "effect": "unavailable", "seconds": 5},
                    {"path": "/a#f", "effect": "unavailable", "seconds": 5},
                    {"path": "/a", "effect": "slow", "seconds": 5},
                    {"path": "/a", "effect": "unavailable", "seconds": 0},
                    {"path": "/a", "effect": "unavailable", "seconds": 121},
                    {"path": "/a", "effect": "unavailable", "seconds": "5"}):
        with pytest.raises(ValueError):
            fault_configuration(payload)


def test_probe_configuration_valid_and_invalid():
    assert probe_configuration({"path": "/health", "mode": "stability", "samples": 3, "interval": 2}) == (
        "/health", "stability", 3, 2)
    for payload in ({"path": "/h", "mode": "stable", "samples": 2, "interval": 1},
                    {"path": "/h", "mode": "stability", "samples": 1, "interval": 1},
                    {"path": "/h", "mode": "stability", "samples": 2501, "interval": 1},
                    {"path": "/h", "mode": "stability", "samples": 2, "interval": 0},
                    {"path": "/h", "mode": "stability", "samples": 2, "interval": 3601},
                    {"path": "/h", "mode": "stability", "samples": 2500, "interval": 3600},
                    {"path": "/h#frag", "mode": "stability", "samples": 2, "interval": 1}):
        with pytest.raises(ValueError):
            probe_configuration(payload)


ORIGIN = urlsplit("http://127.0.0.1:8000")


def _route(url, method="GET", navigation=False):
    class _Request:
        def is_navigation_request(self):
            return navigation

    class _Route:
        def __init__(self):
            self.request = _Request()
            self.request.url = url
            self.request.method = method
            self.calls = []

        def abort(self, error_code=None):
            self.calls.append(("abort", error_code))

        def fulfill(self, **kwargs):
            self.calls.append(("fulfill", kwargs))

        def continue_(self):
            self.calls.append(("continue",))

    return _Route()


def test_intercept_fault_unavailable_and_offline():
    fault = {"path": "/api/health", "effect": "unavailable", "seconds": 60, "hits": 0}
    route = _route("http://127.0.0.1:8000/api/health")
    intercept_fault(route, ORIGIN, fault, threading.Event())
    assert route.calls[0][0] == "fulfill" and route.calls[0][1]["status"] == 503
    assert fault["hits"] == 1 and fault["until"] > monotonic()
    offline = {"path": "/api/health", "effect": "offline", "seconds": 60, "hits": 0}
    route = _route("http://127.0.0.1:8000/api/health")
    intercept_fault(route, ORIGIN, offline, threading.Event())
    assert route.calls[0] == ("abort", "internetdisconnected")


def test_intercept_fault_expired_and_mismatch():
    fault = {"path": "/api/health", "effect": "unavailable", "seconds": 60, "hits": 0, "until": monotonic() - 1}
    route = _route("http://127.0.0.1:8000/api/health")
    intercept_fault(route, ORIGIN, fault, threading.Event())
    assert route.calls == [("continue",)]
    fresh = {"path": "/api/health", "effect": "unavailable", "seconds": 60, "hits": 0}
    other = _route("http://127.0.0.1:8000/api/other")
    intercept_fault(other, ORIGIN, fresh, threading.Event())
    posted = _route("http://127.0.0.1:8000/api/health", method="POST")
    intercept_fault(posted, ORIGIN, fresh, threading.Event())
    assert other.calls == [("continue",)] and posted.calls == [("continue",)]


def test_intercept_fault_task_set_and_cross_origin():
    fault = {"path": "/api/health", "effect": "unavailable", "seconds": 60, "hits": 0}
    task = threading.Event()
    task.set()
    route = _route("http://127.0.0.1:8000/api/health")
    intercept_fault(route, ORIGIN, fault, task)
    assert route.calls == [("continue",)]
    route = _route("http://evil.example.com/login", navigation=True)
    intercept_fault(route, ORIGIN, fault, threading.Event())
    assert route.calls == [("abort", None)]


def test_run_probes_stability(http_server):
    state, base = http_server
    collected = []
    results, summary = run_probes(base, ("/health", "stability", 2, 1), _Task(), collected.append)
    assert summary == {"total": 2, "passed": 1, "failed": 0, "pass_rate": 100,
                       "reliability_mode": "stability", "unhealthy_samples": 0, "recovery_ms": None}
    assert all(item["status"] == "passed" and item["status_code"] == 200 for item in results)
    assert len(collected) == 2


def test_run_probes_recovery(http_server):
    state, base = http_server
    state["status"] = lambda calls: 503 if len(calls) < 1 else 200
    results, summary = run_probes(base, ("/health", "recovery", 3, 1), _Task(), lambda r: None)
    assert [item["status"] for item in results] == ["failed", "passed"]
    assert summary["passed"] == 1 and summary["unhealthy_samples"] == 1
    assert summary["recovery_ms"] is not None and summary["recovery_ms"] >= 0


def test_run_probes_unstable_fails(http_server):
    state, base = http_server
    state["status"] = 503
    results, summary = run_probes(base, ("/health", "stability", 2, 1), _Task(), lambda r: None)
    assert summary["passed"] == 0 and summary["pass_rate"] == 0 and summary["unhealthy_samples"] == 2


# ---------- k6_runner ----------

VALID_K6 = {"vus": 1, "duration": 1, "p99_ms": 1000, "error_percent": 10, "mode": "constant"}


def test_validate_k6_accepts_valid():
    validate_k6(VALID_K6)
    validate_k6({**VALID_K6, "vus": 2, "duration": 2, "mode": "stepped"})


@pytest.mark.parametrize("options", [
    None, [],
    {"vus": 6, "duration": 1, "p99_ms": 1, "error_percent": 0},
    {"vus": 1, "duration": 121, "p99_ms": 1, "error_percent": 0},
    {"vus": 1, "duration": 1, "p99_ms": 30001, "error_percent": 0},
    {"vus": 1, "duration": 1, "p99_ms": 1, "error_percent": 101},
    {**VALID_K6, "mode": "spike"},
    {"vus": 1, "duration": 1, "p99_ms": 1, "error_percent": 0, "mode": "stepped"},
    {"vus": 5, "duration": 25, "p99_ms": 1, "error_percent": 0, "mode": "stepped"},
])
def test_validate_k6_rejects_invalid(options):
    with pytest.raises(ValueError):
        validate_k6(options)


def test_run_k6_rejects_remote_and_post(http_server):
    state, base = http_server
    step = {"k6": VALID_K6, "request": {"method": "GET", "path": "/probe"}, "max_p95_ms": 5000}
    result = run_k6(step, "http://example.com", _Task())
    assert result["status"] == "error" and "127.0.0.1" in result["message"]
    result = run_k6({**step, "request": {"method": "POST", "path": "/probe"}}, base, _Task())
    assert result["status"] == "error" and "GET 或 HEAD" in result["message"]


def test_run_k6_missing_executable(monkeypatch, http_server):
    state, base = http_server
    monkeypatch.setattr(k6_runner, "which", lambda name: None)
    monkeypatch.setattr(k6_runner.os, "name", "posix")
    step = {"k6": VALID_K6, "request": {"method": "GET", "path": "/probe"}, "max_p95_ms": 5000}
    result = run_k6(step, base, _Task())
    assert result["status"] == "error" and "k6" in result["message"]


def _k6_executable():
    from shutil import which
    executable = which("k6")
    if executable is None and os.name == "nt":
        portable = ROOT / ".local-tools" / "k6" / "k6.exe"
        if portable.is_file():
            executable = str(portable)
    return executable


@pytest.mark.skipif(_k6_executable() is None, reason="当前执行节点未安装 k6")
def test_run_k6_real_execution(http_server):
    state, base = http_server
    step = {"k6": {"vus": 1, "duration": 1, "p99_ms": 30000, "error_percent": 100, "mode": "constant"},
            "request": {"method": "GET", "path": "/probe"}, "max_p95_ms": 30000}
    result = run_k6(step, base, _Task())
    assert result["status"] == "passed" and result["engine"] == "k6"
    assert result["observations"] and all(item["status"] == "passed" for item in result["observations"])
    assert result["performance"]["requests_per_second"] >= 0
    assert result["performance"]["p50_ms"] >= 0 and result["p95_ms"] >= 0
