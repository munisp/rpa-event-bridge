from __future__ import annotations

import asyncio
import json
import os
import smtplib
import ssl
from email.message import EmailMessage
from urllib.parse import urlparse

import httpx

from .config import NotificationConfig
from .control_models import LiveEvent, NotificationRule


class NotificationDispatcher:
    def __init__(self, config: NotificationConfig):
        self.config = config

    def _destination(self, rule: NotificationRule) -> str:
        if rule.secret_env:
            value = os.environ.get(rule.secret_env)
            if not value:
                raise RuntimeError(f"Notification secret {rule.secret_env} is unavailable")
            return value
        return rule.destination

    def _url(self, rule: NotificationRule) -> str:
        value = self._destination(rule)
        parsed = urlparse(value)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError("Notification webhooks require HTTPS")
        if parsed.username or parsed.password:
            raise ValueError("Use secret_env instead of credentials embedded in a webhook URL")
        if parsed.hostname not in self.config.allowed_webhook_hosts:
            raise ValueError(f"Webhook host {parsed.hostname} is not allowlisted")
        return value

    async def send(self, rule: NotificationRule, event: LiveEvent) -> None:
        if not self.config.enabled:
            raise RuntimeError("Notification dispatch is disabled")
        if rule.channel == "email":
            await asyncio.to_thread(self._email, rule, event)
            return
        payload = self._payload(rule, event)
        async with httpx.AsyncClient(timeout=self.config.timeout_seconds) as client:
            response = await client.post(self._url(rule), json=payload)
            response.raise_for_status()

    @staticmethod
    def _payload(rule: NotificationRule, event: LiveEvent) -> dict:
        text = f"[{rule.severity.upper()}] {event.event_type}: {event.detail or event.reference_id}"
        safe = {
            "event_type": event.event_type, "platform": event.platform,
            "route": event.route, "reference_id": event.reference_id,
            "occurred_at": event.occurred_at, "severity": rule.severity,
        }
        if rule.channel == "slack":
            return {"text": text}
        if rule.channel == "teams":
            return {"text": text}
        return {"text": text, "event": safe}

    def _email(self, rule: NotificationRule, event: LiveEvent) -> None:
        if not self.config.smtp_host:
            raise RuntimeError("SMTP is not configured")
        recipients = [item.strip() for item in rule.destination.split(",") if item.strip()]
        if not recipients or any("@" not in item for item in recipients):
            raise ValueError("Email notification requires valid recipients")
        message = EmailMessage()
        message["From"] = self.config.from_address
        message["To"] = ", ".join(recipients)
        message["Subject"] = f"Bridge {rule.severity}: {event.event_type}"
        message.set_content(json.dumps(self._payload(rule, event)["event"], indent=2))
        username = os.environ.get(self.config.smtp_username_env, "")
        password = os.environ.get(self.config.smtp_password_env, "")
        with smtplib.SMTP(self.config.smtp_host, self.config.smtp_port, timeout=self.config.timeout_seconds) as server:
            server.starttls(context=ssl.create_default_context())
            if username:
                server.login(username, password)
            server.send_message(message)
