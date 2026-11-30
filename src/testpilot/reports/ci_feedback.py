from hashlib import sha256
from hmac import compare_digest
from secrets import token_urlsafe
from urllib.parse import urlsplit
import os
import re

import httpx


def configure(db, project_id, rotate=False):
    setting = f"ci_token:{project_id}"
    if not rotate:
        return {"configured": bool(db.get_setting(setting, "")), "runs": db.list_ci_feedback(project_id)}
    token = token_urlsafe(32)
    db.set_setting(setting, sha256(token.encode()).hexdigest())
    return {"token": token}


def authorized(db, project_id, authorization):
    prefix = "Bearer "
    if not authorization.startswith(prefix) or len(authorization) > 120:
        return False
    expected = db.get_setting(f"ci_token:{project_id}", "")
    return bool(expected) and compare_digest(expected, sha256(authorization[len(prefix):].encode()).hexdigest())


def accept(db, project_id, payload):
    key = payload.get("key")
    if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9._:/-]{1,180}", key):
        raise ValueError("CI 执行标识无效。")
    clean = {}
    for field in ("environment", "version"):
        value = payload.get(field, "")
        if not isinstance(value, str) or len(value) > 120:
            raise ValueError("CI 环境或版本无效。")
        clean[field] = value.strip()
    for field in ("passed", "failed", "error", "skipped"):
        value = payload.get(field, 0)
        if type(value) is not int or not 0 <= value <= 1_000_000:
            raise ValueError("CI 结果计数无效。")
        clean[field] = value
    gate = payload.get("gate")
    if gate not in ("passed", "blocked", "pending"):
        raise ValueError("CI 门禁结论无效。")
    clean["gate"] = gate
    return {"received": True, "new": db.save_ci_feedback(project_id, key, clean)}


def send(project_id, environment, summary, gate):
    origin = os.environ.get("TESTPILOT_CI_ORIGIN", "").strip()
    if not origin:
        return
    token = os.environ.get("TESTPILOT_CI_TOKEN", "")
    key = os.environ.get("TESTPILOT_CI_RUN_KEY") or next((value for value in (
        os.environ.get("GITHUB_RUN_ID"), os.environ.get("CI_JOB_ID"), os.environ.get("BUILD_TAG"),
    ) if value), "")
    parsed = urlsplit(origin)
    local = parsed.scheme == "http" and parsed.hostname == "127.0.0.1" and parsed.port
    remote = parsed.scheme == "https" and bool(parsed.hostname)
    if (not (local or remote) or parsed.username
            or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/") or not token or not key):
        raise ValueError("CI 回流需要本机 HTTP 或受信任的 HTTPS 地址、令牌及流水线执行标识。")
    key = ":".join(filter(None, (key, os.environ.get("GITHUB_RUN_ATTEMPT"), os.environ.get("GITHUB_JOB"))))
    payload = {"key": key, "environment": environment, "version": summary.get("environment_version", ""),
               "gate": gate["state"], **{field: summary.get(field, 0) for field in ("passed", "failed", "error", "skipped")}}
    try:
        with httpx.Client(trust_env=False, timeout=10) as client:
            response = client.post(f"{parsed.scheme}://{parsed.netloc}/api/ci/projects/{project_id}/feedback",
                                   json=payload, headers={"Authorization": "Bearer " + token})
            response.raise_for_status()
    except httpx.HTTPError as error:
        raise ValueError("CI 回流失败，请检查引擎、项目和 CI 令牌。") from error
