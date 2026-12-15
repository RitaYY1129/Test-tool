from __future__ import annotations

from contextlib import ExitStack, closing
from math import ceil
from pathlib import Path
import logging
import re
from shutil import copyfile
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from time import sleep
from urllib.parse import urljoin, urlsplit

import httpx

from testpilot.common.security import redact
from testpilot.engines.assertions import evaluate
from testpilot.engines.authentication import auth_headers, relative_path
from testpilot.engines.browser_checks import VISUAL_KEY, WCAG_PROFILES, accessibility_check, artifact_type, visual_check, wcag_check
from testpilot.engines.database_adapters import assert_single_read
from testpilot.engines.domain_checks import reconcile_amount, simulate_interlock, validate_interlock
from testpilot.engines.http_engine import execute_request
from testpilot.engines.k6_runner import run_k6, validate_k6
from testpilot.engines.reliability import intercept_fault
from testpilot.engines.task_control import TaskControl, TaskInterrupted
from testpilot.engines.ui_recorded_data import MAX_DATA_ROWS, MAX_INPUT_LENGTH
from testpilot.engines.variables import VARIABLE, extract_values, resolve
from testpilot.engines.workflow_runner import SqliteTestDatabase, WorkflowError

LOCATOR_ACTIONS = {"click", "fill", "select", "press_enter", "expect_visible", "expect_hidden", "expect_text", "extract_text"}
_UI_ACTIONS = LOCATOR_ACTIONS | {"goto", "reload", "expect_title", "visual", "accessibility"}
UI_MUTATIONS = {"click", "fill", "select", "press_enter"}
_PRIVATE_INPUT = re.compile(r"password|passwd|secret|token|api.?key|one-time-code|密码|令牌|验证码", re.I)
_PRIVATE_INPUT_SELECTOR = "input[type=password], [data-testpilot-private]"


def ui_step_target(step: dict) -> dict:
    if step["action"] == "goto":
        return {"target_path": ui_report_path(step["path"])}
    return {"locator": step["locator"]} if "locator" in step else {}


def ui_report_path(url: str) -> str:
    parts = urlsplit(url)
    hash_route = "#" + parts.fragment.partition("?")[0] if parts.fragment.startswith("/") else ""
    return (parts.path or "/") + hash_route


def private_ui_input(step: dict) -> bool:
    locator = step.get("locator") or {}
    return bool(step.get("input_type") == "password" or "${" in str(step.get("value", ""))
                or _PRIVATE_INPUT.search(" ".join(str(item) for item in (step.get("name", ""), *locator.values()))))


def scenario_domain(steps: list[dict]) -> str:
    return {frozenset({"ui"}): "web", frozenset({"sql"}): "erp",
            frozenset({"simulation"}): "industrial", frozenset({"performance"}): "performance"}.get(
                frozenset(step["kind"] for step in steps), "mixed")


def step_failure_message(exc: BaseException, step: dict, timed_out: bool) -> str:
    """把底层异常转成用户可据此修正用例的中文提示，不暴露实现细节。"""
    if isinstance(exc, ValueError):
        message = str(exc).strip()
        return message[:500] if message else "步骤配置无效，请检查步骤参数。"
    detail = str(exc).lower()
    if any(token in detail for token in ("unknown engine", "while parsing selector", "not a valid selector", "unexpected token")):
        return "元素定位表达式无效，请检查定位方式与定位值。"
    if "strict mode violation" in detail:
        return "定位值匹配到多个页面元素，请改用更精确的定位方式或定位值。"
    if timed_out:
        if step.get("kind") == "ui" and step.get("locator"):
            return "等待页面元素或操作超时，请核对本步骤的元素定位和页面状态。"
        if step.get("kind") == "api":
            return "接口请求超时，请检查被测服务响应和超时设置。"
        return "操作超时，请检查服务响应和步骤配置。"
    if "net::err_" in detail or "navigation failed" in detail or "err_connection" in detail:
        return "页面打开失败，请检查页面路径、UI 客户端地址和被测服务状态。"
    return f"步骤执行失败（{type(exc).__name__}）。"


def _object(value, label: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{label}必须是对象。")
    return value


def _text(value, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"请填写{label}。")
    return value


def _assert_variable(value) -> None:
    if not isinstance(value, str) or not VARIABLE.fullmatch("${" + value + "}"):
        raise ValueError("变量名须以字母或下划线开头，且只包含字母、数字和下划线。")


def validate_locator(value) -> dict:
    locator = _object(value, "UI 定位")
    by = locator.get("by")
    if by not in ("role", "label", "testid", "css"):
        raise ValueError("UI 定位方式须为 role、label、testid 或 CSS。")
    text = _text(locator.get("value"), "定位值")
    if len(text) > 300:
        raise ValueError("定位值最多 300 字。")
    cleaned = {"by": by, "value": text}
    if by == "role":
        name = _text(locator.get("name"), "角色可访问名称")
        if len(name) > 300:
            raise ValueError("角色可访问名称最多 300 字。")
        cleaned["name"] = name
    return cleaned


def validate_steps(steps, verify_request) -> bool:
    """Validate before saving or executing, and report whether writes need confirmation."""
    if not isinstance(steps, list) or not 1 <= len(steps) <= 50:
        raise ValueError("混编用例须包含 1–50 个有序步骤。")
    writes = False
    visual_keys = set()
    for index, value in enumerate(steps, 1):
        step = _object(value, f"第 {index} 步")
        _text(step.get("name"), f"第 {index} 步名称")
        kind = step.get("kind")
        if kind == "ui":
            action = step.get("action")
            if not isinstance(action, str) or action not in _UI_ACTIONS:
                raise ValueError(f"第 {index} 步 UI 动作不受支持。")
            if action != "fill" and ("data_variants" in step or "data_variant_labels" in step):
                raise ValueError(f"第 {index} 步只有输入动作支持批量数据。")
            if action == "goto":
                relative_path(_text(step.get("path"), "页面路径"))
                continue
            if action == "reload":
                continue
            if action == "visual":
                key = step.get("key")
                ratio = step.get("max_changed_ratio", 0)
                if not isinstance(key, str) or not VISUAL_KEY.fullmatch(key) or key in visual_keys:
                    raise ValueError("视觉基线键须唯一，并由小写字母、数字或连字符组成。")
                if type(ratio) not in (int, float) or not 0 <= ratio <= 1:
                    raise ValueError("像素差异比例须在 0–1 之间。")
                selector, masks = step.get("selector", ""), step.get("mask", [])
                if not isinstance(selector, str) or len(selector) > 300:
                    raise ValueError("截图元素定位最多 300 字。")
                if not isinstance(masks, list) or len(masks) > 20 or any(
                    not isinstance(mask, str) or not mask.strip() or len(mask) > 300 for mask in masks
                ):
                    raise ValueError("最多可填写 20 条有效遮罩定位。")
                visual_keys.add(key)
                continue
            if action == "accessibility":
                limit = step.get("max_issues", 0)
                if type(limit) is not int or not 0 <= limit < 200:
                    raise ValueError("允许的无障碍问题数须为 0–199 的整数。")
                if step.get("axe_profile", "basic") not in ("basic", *WCAG_PROFILES):
                    raise ValueError("无障碍规则集不受支持。")
                continue
            if action == "expect_title":
                _text(step.get("value"), "页面标题")
                continue
            validate_locator(step.get("locator"))
            if action in {"fill", "select", "expect_text"} and "value" not in step:
                raise ValueError("输入或文本断言须填写 value。")
            if "data_variants" in step:
                variants = step["data_variants"]
                if (not isinstance(variants, list) or len(variants) >= MAX_DATA_ROWS
                        or not isinstance(step["value"], str) or "${" in step["value"]
                        or any(not isinstance(value, str) or len(value) > MAX_INPUT_LENGTH or "${" in value
                               for value in variants)):
                    raise ValueError(f"第 {index} 步的批量输入数据无效。")
            if "data_variant_labels" in step:
                labels = step["data_variant_labels"]
                if (not isinstance(labels, list) or len(labels) != len(step.get("data_variants", []))
                        or not labels or any(not isinstance(label, str) or not 1 <= len(label) <= 80 for label in labels)):
                    raise ValueError(f"第 {index} 步的批量场景标签无效。")
            if action == "extract_text":
                _assert_variable(step.get("variable"))
            writes |= action in UI_MUTATIONS
        elif kind == "api":
            request = _object(step.get("request"), "接口请求")
            verify_request(request)
            for key in ("assertions", "extract"):
                rules = step.get(key, [])
                if not isinstance(rules, list) or any(not isinstance(rule, dict) for rule in rules):
                    raise ValueError(f"{key} 须为对象数组。")
            for rule in step.get("extract", []):
                _assert_variable(rule.get("variable"))
            writes |= request["method"] not in {"GET", "HEAD", "OPTIONS"}
        elif kind == "sql":
            query = _text(step.get("query"), "SQL 查询")
            try:
                assert_single_read(query)
            except WorkflowError as exc:
                raise ValueError(str(exc)) from None
            if not isinstance(step.get("params", []), list):
                raise ValueError("SQL 参数须为数组。")
            if len({"equals", "row_count", "decimal"} & step.keys()) != 1:
                raise ValueError("每个 SQL 步骤须选择 equals、row_count 或 decimal 其中一种断言。")
            if "decimal" in step:
                rule = _object(step["decimal"], "金额断言")
                if "expected" not in rule:
                    raise ValueError("金额断言须设置 expected。")
        elif kind == "simulation":
            validate_interlock(step)
        elif kind == "performance":
            request = _object(step.get("request"), "性能请求")
            verify_request(request)
            if request["method"] not in {"GET", "HEAD"}:
                raise ValueError("性能基准仅支持 GET 或 HEAD 请求。")
            samples, limit = step.get("samples"), step.get("max_p95_ms")
            if "k6" in step:
                validate_k6(step["k6"])
            elif type(samples) is not int or not 2 <= samples <= 50:
                raise ValueError("每个性能步骤须配置 2–50 次采样。")
            if type(limit) not in (int, float) or not 0 < limit <= 30000:
                raise ValueError("P95 门槛须在 0–30000 毫秒之间。")
        else:
            raise ValueError(f"第 {index} 步类型须为 ui、api、sql、performance 或 simulation。")
    return writes


def _browser_step(step, page, base_url, variables, timeout, *, private_input=False):
    from playwright.sync_api import expect

    action = step["action"]
    if action in {"goto", "reload"}:
        if action == "goto":
            target = urljoin(base_url, relative_path(str(step["path"])))
            response = page.goto(target, wait_until="domcontentloaded", timeout=timeout)
        else:
            response = page.reload(wait_until="domcontentloaded", timeout=timeout)
        if response and response.status >= 400:
            return {"status": "failed", "status_code": response.status}
        return {"status": "passed", "page_path": ui_report_path(page.url)}
    if action == "accessibility":
        profile = step.get("axe_profile", "basic")
        if profile in WCAG_PROFILES:
            return wcag_check(page, step.get("max_issues", 0), profile)
        return accessibility_check(page, step.get("max_issues", 0))
    if action == "expect_title":
        expect(page).to_have_title(str(step["value"]), timeout=timeout)
        return {"status": "passed"}
    spec = step["locator"]
    if spec["by"] == "role":
        locator = page.get_by_role(spec["value"], name=spec["name"], exact=True)
    elif spec["by"] == "label":
        locator = page.get_by_label(spec["value"], exact=True)
    elif spec["by"] == "css":
        locator = page.locator("css=" + spec["value"])
    else:
        locator = page.get_by_test_id(spec["value"])
    if action in {"fill", "select"}:
        hidden = locator.evaluate("""(node, hidden) => {
            const metadata = ['type', 'name', 'id', 'autocomplete', 'aria-label'].map(name => node.getAttribute(name) || '').join(' ');
            const sensitive = hidden || /password|passwd|secret|token|api.?key|one-time-code|密码|令牌|验证码/i.test(metadata);
            if (sensitive) node.setAttribute('data-testpilot-private', '');
            return sensitive;
        }""", private_input, timeout=timeout)
        if action == "fill":
            locator.fill(str(step["value"]), timeout=timeout)
        else:
            locator.select_option(value=str(step["value"]), timeout=timeout)
        return {"status": "passed", **({"input_hidden": True} if hidden else {"input_value": str(step["value"])})}
    if action == "click":
        locator.click(timeout=timeout)
    elif action == "press_enter":
        locator.press("Enter", timeout=timeout)
    elif action == "expect_visible":
        expect(locator).to_be_visible(timeout=timeout)
    elif action == "expect_hidden":
        expect(locator).to_be_hidden(timeout=timeout)
    elif action == "expect_text":
        expect(locator).to_have_text(str(step["value"]), timeout=timeout)
    elif action == "extract_text":
        variables[step["variable"]] = locator.inner_text(timeout=timeout).strip()
    return {"status": "passed"}


def _api_step(step, runtime, variables, verify_request, timeout):
    request = step["request"]
    verify_request(request)
    path = request["path"]
    for name, value in request.get("path_parameters", {}).items():
        path = path.replace("{" + name + "}", str(value))
    relative_path(path)
    headers = auth_headers({**runtime["headers"], **request.get("headers", {})}, variables,
                           disabled=bool(request.get("disable_auth")))
    response = execute_request(request["method"], runtime["base_url"], path, headers, request.get("body"),
                               request.get("query"), request.get("content_type", "application/json"), timeout=timeout)
    checks = [evaluate(rule, response.status_code, response.elapsed_ms, response.body) for rule in step.get("assertions", [])]
    passed = all(item["passed"] for item in checks) if checks else 200 <= response.status_code < 400
    if passed:
        variables.update(extract_values(response.body, response.headers, step.get("extract", [])))
    return {
        "status": "passed" if passed else "failed", "status_code": response.status_code, "assertions": checks,
        "http_elapsed_ms": response.elapsed_ms,
        "request": redact(request | {"path": path}), "response_headers": redact(response.headers),
        "response_body": response.body,
    }


def _sql_step(step, params, expected, database, task):
    if task.is_set():
        raise TaskInterrupted()
    if "row_count" in step:
        rows = database.query(f"SELECT COUNT(*) FROM ({step['query'].strip().rstrip(';')})", params)
        actual = next(iter(rows[0].values())) if rows else None
    else:
        rows = database.query(step["query"], params)
        if not rows:
            return {"status": "failed", "expected": expected, "actual": None, "message": "查询未返回行。"}
        actual = next(iter(rows[0].values()))
        if isinstance(actual, bytes):
            actual = actual.hex()
        elif isinstance(actual, float) and str(actual) in {"inf", "-inf", "nan"}:
            actual = str(actual)
    return {"status": "passed" if type(actual) is type(expected) and actual == expected else "failed",
            "expected": expected, "actual": actual}


def _measure_performance(step, runtime, variables, verify_request, task):
    observations = []
    for index in range(step["samples"]):
        if index:
            sleep(min(0.2, task.remaining()))
        try:
            result = _api_step(step, runtime, variables, verify_request, min(30, task.remaining()))
        except httpx.HTTPError as exc:
            observations.append({"status": "error", "error": type(exc).__name__})
            continue
        observations.append({"status": result["status"], "status_code": result["status_code"],
                             "elapsed_ms": result["http_elapsed_ms"], "kind": "api"})
    observed = sorted(item["elapsed_ms"] for item in observations if "elapsed_ms" in item)
    p95 = observed[ceil(len(observed) * .95) - 1] if observed else None
    passed = p95 is not None and p95 <= step["max_p95_ms"] and all(item["status"] == "passed" for item in observations)
    return {"status": "passed" if passed else "failed", "p95_ms": p95, "max_p95_ms": step["max_p95_ms"],
            "observations": observations, "request": redact(step["request"])}


def _save_browser_evidence(context, page, directory: Path) -> list[dict]:
    artifacts = []
    for filename, capture in (
        ("failure.png", lambda path: page.screenshot(path=path, mask=[page.locator(_PRIVATE_INPUT_SELECTOR)], timeout=3000)),
        ("trace.zip", lambda path: context.tracing.stop(path=path)),
    ):
        try:
            directory.mkdir(parents=True, exist_ok=True)
            capture(directory / filename)
            artifacts.append({"name": filename, "content_type": artifact_type(filename)})
        except Exception:
            logging.exception("保存混编任务浏览器产物失败：%s", filename)
    return artifacts


def run_scenario(name: str, steps: list[dict], runtime: dict, client, database: SqliteTestDatabase | None,
                 verify_request, task: TaskControl, artifact_dir: Path, *, target: dict,
                 baselines: Path, capture_baselines: bool, progress_offset: int, progress_total: int,
                 artifact_prefix: str = "", record_failure_video: bool = False, browser_fault: dict | None = None,
                 visible: bool = False, capture_report_image: bool = False) -> dict:
    started = monotonic()
    results = []
    variables = dict(runtime["variables"])
    ui_base_url = runtime.get("ui_base_url", runtime["base_url"])
    page = None
    context = None
    artifacts = []
    authenticated = False
    status = "passed"
    fault = {**browser_fault, "hits": 0} if browser_fault else None
    task.step_progress(progress_offset, progress_total)
    with ExitStack() as stack:
        for index, step in enumerate(steps, 1):
            kind = step["kind"]
            result = {"name": step["name"], "kind": kind, "status": "skipped"}
            if kind == "ui":
                result["action"] = step["action"]
                result.update(ui_step_target(step))
            results.append(result)
            if status != "passed" or task.is_set():
                continue
            step_started = monotonic()
            try:
                timeout = min(30, task.remaining())
                if kind == "ui":
                    if page is None:
                        from playwright.sync_api import sync_playwright

                        playwright = stack.enter_context(sync_playwright())
                        options = {"headless": not visible, "timeout": max(1, timeout * 1000)}
                        if visible:
                            options["slow_mo"] = 220
                        engine = getattr(playwright, target["browser"])
                        if target["browser"] == "chromium" and sys.platform == "win32" and not Path(engine.executable_path).is_file():
                            options["channel"] = "msedge"
                        if "channel" not in options and not Path(engine.executable_path).is_file():
                            raise ModuleNotFoundError(f"缺少 {target['browser']} 浏览器。")
                        browser = engine.launch(**options)
                        stack.callback(browser.close)
                        recording = {"record_video_dir": stack.enter_context(TemporaryDirectory(prefix="testpilot-video-"))} if record_failure_video else {}
                        context = browser.new_context(service_workers="block", device_scale_factor=1, **recording,
                                                      viewport={key: target[key] for key in ("width", "height")})
                        stack.callback(context.close)
                        allowed = urlsplit(ui_base_url)
                        context.route("**/*", lambda route: route.abort() if route.request.is_navigation_request()
                                      and urlsplit(route.request.url).netloc != allowed.netloc else route.continue_())
                        if fault is not None:
                            context.route("**/*", lambda route: intercept_fault(route, allowed, fault, task))
                        page = context.new_page()
                        context.tracing.start(screenshots=True, snapshots=True)
                    step_timeout = max(1, min(30, task.remaining()) * 1000)
                    if step["action"] == "visual":
                        result.update(visual_check(page, step, index, artifact_dir, baselines, capture_baselines, step_timeout))
                    else:
                        result.update(_browser_step(resolve(step, variables), page, ui_base_url, variables, step_timeout,
                                                    private_input=private_ui_input(step)))
                elif kind == "performance" and "k6" in step:
                    result.update(run_k6(resolve(step, variables), runtime["base_url"], task))
                elif kind in {"api", "performance"}:
                    if not authenticated:
                        variables.update(client.prepare(timeout=timeout))
                        authenticated = True
                    resolved = resolve(step, variables)
                    if kind == "api":
                        result.update(_api_step(resolved, runtime, variables, verify_request, min(30, task.remaining())))
                    else:
                        if resolved["request"]["method"] not in {"GET", "HEAD"}:
                            raise ValueError("性能基准仅支持 GET 或 HEAD 请求。")
                        result.update(_measure_performance(resolved, runtime, variables, verify_request, task))
                elif kind == "sql":
                    expected = resolve(step.get("row_count", step.get("equals")), variables)
                    sql_result = _sql_step(step, resolve(step.get("params", []), variables), expected, database, task)
                    if "decimal" in step and "message" not in sql_result:
                        sql_result = reconcile_amount(sql_result["actual"], resolve(step["decimal"], variables))
                    result.update(sql_result)
                else:
                    result.update(simulate_interlock(step, task))
            except TaskInterrupted:
                pass
            except AssertionError:
                result.update(status="failed", failure_kind="assertion", message="界面断言未通过。")
            except ModuleNotFoundError:
                result.update(status="error", failure_kind="environment",
                              message=f"请安装 {target['browser']} 浏览器、Playwright 和视觉测试依赖。")
            except Exception as exc:
                timed_out = isinstance(exc, httpx.TimeoutException) or type(exc).__name__ == "TimeoutError"
                result.update(status="error", failure_kind="timeout" if timed_out else "engine",
                              message=step_failure_message(exc, step, timed_out))
            result["elapsed_ms"] = round((monotonic() - step_started) * 1000)
            status = result["status"]
            if status != "skipped":
                task.step_progress(progress_offset + index, progress_total)
        if page and context:
            if status in {"error", "failed"}:
                artifacts = _save_browser_evidence(context, page, artifact_dir)
            else:
                context.tracing.stop()
                if capture_report_image and status == "passed" and all(item["status"] == "passed" for item in results):
                    try:
                        artifact_dir.mkdir(parents=True, exist_ok=True)
                        page.screenshot(path=artifact_dir / "completed.png", mask=[page.locator(_PRIVATE_INPUT_SELECTOR)], timeout=3000)
                        artifacts.append({"name": "completed.png", "content_type": "image/png"})
                    except Exception:
                        logging.exception("保存 UI 执行完成截图失败")
            if record_failure_video:
                try:
                    video = page.video
                    context.close()
                    if video and status in {"error", "failed"}:
                        artifact_dir.mkdir(parents=True, exist_ok=True)
                        filename = "failure.webm"
                        copyfile(video.path(), artifact_dir / filename)
                        artifacts.append({"name": filename, "content_type": artifact_type(filename)})
                except Exception:
                    logging.exception("保存 Web UI 失败视频出错")
    for step_result in results:
        for filename in step_result.pop("artifacts", []):
            artifacts.append({"name": filename, "content_type": artifact_type(filename)})
            if step_result.get("visual_key"):
                step_result.setdefault("visual_images", []).append(artifact_prefix + filename)
    for artifact in artifacts:
        if artifact_prefix:
            source = artifact_dir / artifact["name"]
            artifact["name"] = artifact_prefix + source.name
            source.replace(artifact_dir / artifact["name"])
    if status == "passed" and any(item["status"] == "skipped" for item in results):
        status = "skipped"
    failed = next((item for item in results if item["status"] in {"failed", "error"}), None)
    if fault is not None and not fault["hits"] and status == "passed":
        status = "failed"
        failed = {"failure_kind": "simulation", "message": "运行时未命中故障请求，请检查路径和注入时段。"}
    if fault is not None:
        fault.pop("until", None)
    return redact({
        "case_id": None, "name": name, "status": status,
        "elapsed_ms": round((monotonic() - started) * 1000), "steps": results, "artifacts": artifacts,
        "failure_kind": failed.get("failure_kind", "assertion") if failed else None,
        "error": failed.get("message", "") if failed else "",
        "browser_target": target if any(step["kind"] == "ui" for step in steps) else None,
        **({"fault_injection": fault, "tags": {"execution_mode": "fault_injection"}} if fault is not None else {}),
    })
