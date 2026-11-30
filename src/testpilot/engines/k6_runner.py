from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
from time import sleep
from urllib.parse import urljoin, urlsplit
import json
import os
import subprocess

from testpilot.engines.authentication import relative_path


def validate_k6(options):
    if not isinstance(options, dict):
        raise ValueError("k6 参数须为 JSON 对象。")
    for field, low, high in (("vus", 1, 5), ("duration", 1, 120), ("p99_ms", 1, 30000), ("error_percent", 0, 100)):
        value = options.get(field)
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"k6 参数 {field} 须为 {low}–{high} 的整数。")
    if options.get("mode", "constant") not in ("constant", "stepped"):
        raise ValueError("请选择有效的 k6 负载方式。")
    if options.get("mode") == "stepped" and (options["vus"] < 2 or options["vus"] * options["duration"] > 120):
        raise ValueError("阶梯模式需设定 2–5 个并发用户，各档采样时间合计不得超过 120 秒。")


def run_k6(step, base_url, task):
    options = step["k6"]
    validate_k6(options)
    request = step["request"]
    url = urljoin(base_url, relative_path(request["path"]))
    parsed = urlsplit(url)
    if (parsed.scheme not in ("http", "https") or parsed.hostname != "127.0.0.1" or parsed.username
            or parsed.password or parsed.fragment or request["method"] not in ("GET", "HEAD")):
        return {"status": "error", "message": "k6 仅执行本机 127.0.0.1 测试环境的 GET 或 HEAD 请求。"}
    executable = which("k6")
    if executable is None and os.name == "nt":
        portable = Path(__file__).resolve().parents[3] / ".local-tools" / "k6" / "k6.exe"
        if portable.is_file():
            executable = str(portable)
    if executable is None:
        return {"status": "error", "message": "当前执行节点未在 PATH 中找到 k6。"}
    duration = options["duration"]
    stepped = options.get("mode") == "stepped"
    levels = {f"level_{vus}": vus for vus in range(1, options["vus"] + 1)} if stepped else {"probe": options["vus"]}
    latency = [f"p(95)<={step['max_p95_ms']}", f"p(99)<={options['p99_ms']}"]
    failures = [f"rate<={options['error_percent'] / 100}"]
    thresholds = {"http_req_duration": latency, "http_req_failed": failures}
    scenarios = {}
    for index, (name, vus) in enumerate(levels.items()):
        scenarios[name] = {"executor": "constant-vus", "vus": vus, "duration": f"{duration}s",
                           "startTime": f"{index * (duration + 3)}s", "gracefulStop": "3s"}
        if stepped:
            thresholds[f"http_req_duration{{scenario:{name}}}"] = latency
            thresholds[f"http_req_failed{{scenario:{name}}}"] = failures
            thresholds[f"http_reqs{{scenario:{name}}}"] = ["count>0"]
    config = {"scenarios": scenarios, "thresholds": thresholds,
              "discardResponseBodies": True, "maxRedirects": 0, "summaryTrendStats": ["med", "p(95)", "p(99)"]}
    script = ("import http from 'k6/http';\nimport { sleep } from 'k6';\n"
              f"export const options = {json.dumps(config)};\n"
              "http.setResponseCallback(http.expectedStatuses({ min: 200, max: 299 }));\n"
              f"export default function () {{ http.request({json.dumps(request['method'])}, {json.dumps(url)}, "
              "null, {timeout: '2s'}); sleep(0.5); }\n"
              "export function handleSummary(data) { return { 'summary.json': JSON.stringify(data) }; }\n")
    with TemporaryDirectory(prefix="testpilot-k6-") as directory:
        root = Path(directory)
        (root / "scenario.js").write_text(script, encoding="utf-8")
        settings = {key: value for key, value in os.environ.items() if key.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP"}}
        with subprocess.Popen([executable, "run", "--quiet", "--no-usage-report", "--out", "json=samples.json", "scenario.js"],
                              cwd=root, env=settings, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
            try:
                while process.poll() is None:
                    sleep(min(.2, task.remaining()))
            finally:
                if process.poll() is None:
                    process.kill()
        samples = root / "samples.json"
        summary_file = root / "summary.json"
        if process.returncode not in (0, 99) or not samples.is_file() or not summary_file.is_file():
            return {"status": "error", "message": f"k6 执行失败，退出码 {process.returncode}。"}
        observations = []
        with samples.open(encoding="utf-8") as data:
            for line in data:
                record = json.loads(line)
                if record.get("type") != "Point" or record.get("metric") != "http_req_duration":
                    continue
                point = record["data"]
                code = int(point["tags"]["status"])
                observations.append({"kind": "api", "status_code": code, "elapsed_ms": point["value"],
                                     "status": "passed" if 200 <= code < 300 else "failed"})
        try:
            metrics = json.loads(summary_file.read_text(encoding="utf-8"))["metrics"]
            timing = metrics["http_req_duration"]["values"]
            rate = metrics["http_req_failed"]["values"]["rate"]
            requests_per_second = metrics["http_reqs"]["values"]["rate"]
            p50, p95, p99 = (timing[name] for name in ("med", "p(95)", "p(99)"))
            stages = []
            if stepped:
                for name, vus in levels.items():
                    trend = metrics[f"http_req_duration{{scenario:{name}}}"]["values"]
                    count = metrics[f"http_reqs{{scenario:{name}}}"]["values"]["count"]
                    errors = metrics[f"http_req_failed{{scenario:{name}}}"]["values"]["rate"] * 100
                    stages.append({"vus": vus, "duration": duration, "requests": count, "p95_ms": trend["p(95)"],
                                   "p99_ms": trend["p(99)"], "error_percent": errors})
        except (KeyError, ValueError, TypeError):
            return {"status": "error", "message": "k6 未生成可用的请求统计。"}
    if not observations:
        return {"status": "error", "message": "k6 未采集到请求样本。"}
    return {"status": "passed" if process.returncode == 0 else "failed", "engine": "k6",
            "p95_ms": p95, "max_p95_ms": step["max_p95_ms"],
            "observations": observations,
            "performance": {"p50_ms": p50, "p99_ms": p99, "max_p99_ms": options["p99_ms"],
                            "error_percent": rate * 100, "max_error_percent": options["error_percent"],
                            "requests_per_second": requests_per_second, **({"stages": stages} if stepped else {})}}
