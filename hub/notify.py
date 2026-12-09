"""Daily digest mail."""

from __future__ import annotations

import smtplib
from email.message import EmailMessage

from .config import Notify


def format_digest(results: list[dict]) -> str:
    lines = []
    for result in results:
        line = f"{result['name']}: {result['status']}"
        if result.get("duration_s") is not None:
            line += f" ({result['duration_s']}s)"
        if result.get("error"):
            line += f"\n  error: {result['error'].splitlines()[0]}"
        lines.append(line)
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

    with smtplib.SMTP(notify.host, notify.port, timeout=30) as smtp:
        smtp.send_message(message)
    return True
