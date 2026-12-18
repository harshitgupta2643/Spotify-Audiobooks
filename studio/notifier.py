"""Optional weekly review digest notifications (Webhook, Telegram, SMTP email)."""

from __future__ import annotations

import json
import os
import smtplib
import urllib.request
from email.message import EmailMessage
from typing import Any

from studio.config import StudioConfig


def send_weekly_notifications(cfg: StudioConfig, subject: str, summary_text: str) -> dict[str, Any]:
    results: dict[str, str] = {}

    if cfg.weekly_review.get("send_webhook"):
        url = os.environ.get("WEEKLY_WEBHOOK_URL", "").strip()
        if url:
            try:
                payload = {"text": f"**{subject}**\n\n{summary_text}", "content": f"**{subject}**\n\n{summary_text}"}
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=20):
                    pass
                results["webhook"] = "sent"
            except Exception as exc:
                results["webhook"] = f"error: {exc}"
        else:
            results["webhook"] = "skipped (WEEKLY_WEBHOOK_URL not set)"

    if cfg.weekly_review.get("send_telegram"):
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        if token and chat_id:
            try:
                url = f"https://api.telegram.org/bot{token}/sendMessage"
                payload = {"chat_id": chat_id, "text": f"{subject}\n\n{summary_text}"[:4000]}
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=20):
                    pass
                results["telegram"] = "sent"
            except Exception as exc:
                results["telegram"] = f"error: {exc}"
        else:
            results["telegram"] = "skipped (TELEGRAM_BOT_TOKEN/CHAT_ID not set)"

    if cfg.weekly_review.get("send_email"):
        host = os.environ.get("SMTP_HOST", "").strip()
        port = int(os.environ.get("SMTP_PORT", "587"))
        user = os.environ.get("SMTP_USERNAME", "").strip()
        password = os.environ.get("SMTP_PASSWORD", "").strip()
        sender = os.environ.get("SMTP_FROM", "").strip() or user
        recipient = os.environ.get("SMTP_TO", "").strip()
        if host and sender and recipient:
            try:
                msg = EmailMessage()
                msg["Subject"] = subject
                msg["From"] = sender
                msg["To"] = recipient
                msg.set_content(summary_text)
                with smtplib.SMTP(host, port, timeout=30) as smtp:
                    smtp.starttls()
                    if user and password:
                        smtp.login(user, password)
                    smtp.send_message(msg)
                results["email"] = "sent"
            except Exception as exc:
                results["email"] = f"error: {exc}"
        else:
            results["email"] = "skipped (SMTP_* settings incomplete)"

    return results
