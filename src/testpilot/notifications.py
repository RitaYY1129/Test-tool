from __future__ import annotations

import json
import smtplib
from email.message import EmailMessage
from typing import Any
from urllib.parse import urlsplit

from testpilot.common.security import SecretStore


def project_channel(db, project_id: int, payload: dict | None = None) -> dict:
    key = f"project_notification:{project_id}"
    if payload is None:
        return {"configured": bool(db.get_setting(key))}
    if payload.get("action") == "clear":
        db.set_setting(key, "")
        return {"configured": False}
    url = payload.get("url")
    if not isinstance(url, str) or len(url) > 1800:
        raise ValueError("请输入有效的 HTTPS Webhook 地址。")
    parsed = urlsplit(url.strip())
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        raise ValueError("请输入有效的 HTTPS Webhook 地址。")
    vault = SecretStore(db.path.parent / "config" / "master.key")
    db.set_setting(key, vault.encrypt_dict({"url": url.strip()}))
    return {"configured": True}


def notify_project(db, project_id: int, project: str, summary: dict) -> None:
    if not (summary.get("failed") or summary.get("error") or summary.get("gate") == "blocked"):
        return
    encrypted = db.get_setting(f"project_notification:{project_id}")
    if not encrypted:
        return
    try:
        vault = SecretStore(db.path.parent / "config" / "master.key")
        config = vault.decrypt_dict(encrypted)
        notify({"kind": "webhook", **config}, project, summary)
    except Exception:
        db.audit(project_id, "project_notification_failed", {"message": "通知发送失败，请检查预设渠道。"})
    else:
        db.audit(project_id, "project_notification_sent")


def notify(notification: dict[str, Any], project: str, summary: dict, report_path: str = "") -> None:
    """Deliver a failure notification through a webhook or SMTP.

    Webhooks are compatible with DingTalk and WeCom robot webhooks.  Notification
    failures are deliberately raised to the caller so a scheduler log is useful.
    """
    if not notification or not (summary.get("failed") or summary.get("error") or summary.get("gate") == "blocked"):
        return
    text = (f"TestPilot AI 执行失败\n项目：{project}\n通过率：{summary.get('pass_rate', 0)}%\n"
            f"失败：{summary.get('failed', 0)}，错误：{summary.get('error', 0)}")
    if summary.get("gate") == "blocked":
        text += "\n质量门禁：拦截"
    if report_path:
        text += f"\n报告：{report_path}"
    kind = notification.get("kind", "webhook")
    if kind == "webhook":
        import httpx
        response = httpx.post(str(notification["url"]), json={"msgtype": "text", "text": {"content": text}}, timeout=15)
        response.raise_for_status()
        return
    if kind == "email":
        message = EmailMessage()
        message["Subject"] = f"[TestPilot AI] {project} 测试失败"
        message["From"] = notification["from"]
        message["To"] = notification["to"]
        message.set_content(text)
        with smtplib.SMTP(str(notification["host"]), int(notification.get("port", 587)), timeout=15) as smtp:
            if notification.get("starttls", True):
                smtp.starttls()
            if notification.get("username"):
                smtp.login(str(notification["username"]), str(notification.get("password", "")))
            smtp.send_message(message)
        return
    raise ValueError(f"不支持的通知类型：{kind}")
