from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from queue import Empty, Queue
from shutil import which
from subprocess import PIPE, STDOUT, Popen, TimeoutExpired
from threading import Thread
from time import monotonic
from uuid import uuid4

from testpilot.engines.browser_checks import artifact_type
from testpilot.engines.scenario import private_ui_input, ui_step_target
from testpilot.engines.task_control import TaskInterrupted
from testpilot.engines.variables import VARIABLE


def ego_executable() -> str | None:
    executable = which("ego-browser.exe" if sys.platform == "win32" else "ego-browser")
    if not executable and sys.platform == "win32":
        installed = Path.home() / ".local/share/ego/active_version_dir/ego-browser.exe"
        if installed.is_file():
            executable = str(installed)
    return executable


def run_ego_scenario(name, steps, runtime, task, artifact_dir, *, executable, target, progress_offset,
                     progress_total, artifact_prefix, keep_page):
    started = monotonic()
    results = [{"name": step["name"], "kind": "ui", "action": step["action"], "status": "skipped", **ui_step_target(step)} for step in steps]
    artifacts = []
    task.step_progress(progress_offset, progress_total)
    filename = artifact_prefix + "failure.png"
    image = artifact_dir / filename
    completed = artifact_dir / (artifact_prefix + "completed.png")
    if not task.is_set():
        artifact_dir.mkdir(parents=True, exist_ok=True)
        referenced = {key for step in steps for key in VARIABLE.findall(str(step.get("value", "")))}
        variables = {key: value for key, value in runtime["variables"].items() if key in referenced}
        try:
            payload = {"space": f"TestPilot · {name[:60]} · {uuid4().hex[:8]}",
                       "steps": [{**step, "privateInput": private_ui_input(step)} for step in steps],
                       "baseUrl": runtime.get("ui_base_url", runtime["base_url"]), "variables": variables, "keep": keep_page,
                       "timeout": int(task.remaining() * 1000), "failureImage": str(image.resolve()),
                       "completedImage": str(completed.resolve()),
                       "viewport": {key: target[key] for key in ("width", "height")}}
            script = "const replay = " + json.dumps(payload, ensure_ascii=True) + ";\n"
            script += Path(__file__).with_suffix(".mjs").read_text(encoding="utf-8")
            _execute(executable, script, task, results, progress_offset, progress_total)
        except TaskInterrupted:
            pass
        except (OSError, RuntimeError, TimeoutExpired):
            pending = next((result for result in results if result["status"] == "skipped"), None)
            if pending is not None:
                pending.update(status="error", failure_kind="environment",
                               message="无法启动 ego lite 回放，请确认本机浏览器已打开且允许任务访问。")
        for path in (image, completed):
            if path.is_file():
                artifacts.append({"name": path.name, "content_type": artifact_type(path.name)})
    for step, result in zip(steps, results):
        if step["action"] in {"fill", "select"} and result["status"] == "passed" and not result.get("input_hidden"):
            result["input_value"] = str(step["value"])
    failed = next((result for result in results if result["status"] in {"failed", "error"}), None)
    status = failed["status"] if failed else "passed" if all(result["status"] == "passed" for result in results) else "skipped"
    return {"case_id": None, "name": name, "status": status, "steps": results, "artifacts": artifacts,
            "error": failed.get("message", "") if failed else "", "failure_kind": failed.get("failure_kind") if failed else None,
            "elapsed_ms": round((monotonic() - started) * 1000), "browser_target": {**target, "browser": "ego lite"}}


def _execute(executable, script, task, results, offset, total):
    events = Queue()
    with Popen([executable, "nodejs"], stdin=PIPE, stdout=PIPE, stderr=STDOUT,
               encoding="utf-8", errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
        def read_output():
            try:
                for line in process.stdout:
                    if message := line.partition("TESTPILOT:")[2]:
                        try:
                            events.put(json.loads(message))
                        except ValueError:
                            continue
            finally:
                events.put(None)

        Thread(target=read_output, daemon=True).start()
        try:
            process.stdin.write(script)
            process.stdin.close()
            while True:
                task.remaining()
                try:
                    event = events.get(timeout=0.15)
                except Empty:
                    continue
                if event is None:
                    break
                if event.get("type") == "error":
                    raise RuntimeError("ego lite startup failed")
                index = event.get("index")
                if event.get("type") == "step" and type(index) is int and 0 <= index < len(results):
                    results[index].update(event["result"])
                    task.step_progress(offset + index + 1, total)
            if process.wait(timeout=2) or all(result["status"] == "skipped" for result in results):
                raise RuntimeError("ego lite did not return a result")
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(2)
                except TimeoutExpired:
                    process.kill()
