"""Change digest mail."""

from __future__ import annotations

import os
import smtplib
from email.message import EmailMessage
from pathlib import Path

from .config import Notify


def _error_summary(error: str) -> str:
    lines = [line.strip() for line in error.splitlines() if line.strip()]
    if not lines:
        return ""
    if len(lines) == 1 or lines[0] == lines[-1]:
        summary = lines[0]
    else:
        summary = f"{lines[0]} {lines[-1]}"
    return summary if len(summary) <= 300 else summary[:297] + "..."


def format_digest(results: list[dict]) -> str:
    lines = []
    for result in results:
        line = f"{result['name']}: {result['status']}"
        if result.get("duration_s") is not None:
            line += f" ({result['duration_s']}s)"
        if result.get("error"):
            line += f"\n  error: {_error_summary(result['error'])}"
        lines.append(line)
        new_documents = result.get("new_documents")
        if new_documents:
            lines.append(f"  new document versions: {', '.join(new_documents)}")
        divergence = result.get("divergence")
        if divergence and divergence.get("differ"):
            lines.append(
                "  divergence: canonical "
                f"{divergence['canonical']} vs viewer {divergence['viewer']}"
            )
    return "\n".join(lines) if lines else "No scheduled jobs ran."


def send_digest(notify: Notify, body: str, subject: str = "daily update") -> bool:
    if not notify.enabled or not notify.recipients:
        return False

    message = EmailMessage()
    message["Subject"] = f"{notify.subject_prefix} {subject}"
    message["From"] = notify.sender
    message["To"] = ", ".join(notify.recipients)
    message.set_content(body)

    username = notify.username or os.environ.get("HUB_SMTP_USERNAME", "")
    password = os.environ.get("HUB_SMTP_PASSWORD", "")
    if not password and notify.password_file:
        password = Path(notify.password_file).read_text().strip()

    smtp_class = smtplib.SMTP_SSL if notify.ssl else smtplib.SMTP
    with smtp_class(notify.host, notify.port, timeout=30) as smtp:
        if notify.starttls:
            smtp.starttls()
        if username:
            smtp.login(username, password)
        smtp.send_message(message)
    return True
