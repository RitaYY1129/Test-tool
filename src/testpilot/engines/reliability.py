from datetime import datetime, timezone
from time import monotonic, sleep
from urllib.parse import urljoin, urlsplit

import httpx

from testpilot.engines.authentication import relative_path

PROBE_MAX_SPAN = 7 * 24 * 3600


def fault_configuration(payload):
    path = payload.get("path")
    effect = payload.get("effect")
    seconds = payload.get("seconds")
    if not isinstance(path, str) or not path or len(path) > 500 or urlsplit(path).fragment:
        raise ValueError("请输入要注入的相对请求路径，可包含查询参数。")
    if effect not in ("unavailable", "offline") or type(seconds) is not int or not 1 <= seconds <= 120:
        raise ValueError("故障类型无效，自动恢复时间须为 1–120 秒。")
    return {"path": relative_path(path), "effect": effect, "seconds": seconds}


def intercept_fault(route, origin, fault, task):
    url = urlsplit(route.request.url)
    same_origin = (url.scheme, url.netloc) == (origin.scheme, origin.netloc)
    if route.request.is_navigation_request() and not same_origin:
        route.abort()
        return
    path = url.path + ("?" + url.query if url.query else "")
    if (same_origin and route.request.method == "GET" and path == fault["path"]
            and not task.is_set()):
        now = monotonic()
        if now < fault.setdefault("until", now + fault["seconds"]):
            fault["hits"] += 1
            if fault["effect"] == "unavailable":
                route.fulfill(status=503, content_type="application/json", body='{"message":"测试模拟：服务暂不可用"}')
            else:
                route.abort(error_code="internetdisconnected")
            return
    route.continue_()


def probe_configuration(payload):
    path = payload.get("path")
    if not isinstance(path, str) or not path or len(path) > 500 or urlsplit(path).fragment:
        raise ValueError("请输入健康检查相对路径，可包含查询参数。")
    mode = payload.get("mode")
    samples, interval = payload.get("samples"), payload.get("interval")
    if (mode not in ("stability", "recovery") or type(samples) is not int or not 2 <= samples <= 2500
            or type(interval) is not int or not 1 <= interval <= 3600 or (samples - 1) * interval > PROBE_MAX_SPAN):
        raise ValueError("请设置 2–2500 次采样，间隔 1–3600 秒，采样总跨度最多 7 天。")
    return relative_path(path), mode, samples, interval


def run_probes(base_url, configuration, task, persist):
    path, mode, samples, interval = configuration
    results = []
    recovery_ms = None
    outage = None
    last = None
    url = urljoin(base_url, path)
    with httpx.Client(follow_redirects=False, trust_env=False) as client:
        for index in range(samples):
            task.remaining()
            now = monotonic()
            status_code = None
            try:
                with client.stream("GET", url, timeout=min(5, task.remaining())) as response:
                    status_code = response.status_code
            except httpx.RequestError:
                pass
            healthy = status_code is not None and 200 <= status_code < 300
            if not healthy and outage is None:
                outage = now
            if healthy and last is False:
                recovery_ms = round((now - outage) * 1000)
                outage = None
            last = healthy
            result = {"name": f"健康检查 #{index + 1}", "status": "passed" if healthy else "failed",
                      "status_code": status_code, "request": {"method": "GET", "path": path},
                      "elapsed_ms": round((monotonic() - now) * 1000),
                      "sampled_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            persist(result)
            results.append(result)
            if mode == "recovery" and recovery_ms is not None:
                break
            if index + 1 < samples:
                while (remaining := now + interval - monotonic()) > 0:
                    sleep(min(remaining, task.remaining(), .2))
    unhealthy = sum(result["status"] == "failed" for result in results)
    passed = recovery_ms is not None if mode == "recovery" else unhealthy == 0
    return results, {"total": len(results), "passed": int(passed), "failed": int(not passed),
                     "pass_rate": 100 if passed else 0, "reliability_mode": mode, "unhealthy_samples": unhealthy,
                     "recovery_ms": recovery_ms}
