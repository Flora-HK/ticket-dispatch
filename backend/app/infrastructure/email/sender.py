"""通过 SMTP 投递派发邮件。"""

import smtplib
from collections.abc import Mapping
from email.message import EmailMessage
from email.utils import formataddr
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.application.messaging.email import AssignmentEmailContent

TEMPLATE_DIR = Path(__file__).resolve().parents[2] / "email-templates"


class SmtpAssignmentEmailSender:
    """同步 SMTP 适配器；只在独立 Worker 中调用。"""

    def __init__(
        self,
        *,
        smtp_host: str,
        smtp_port: int,
        smtp_tls: bool,
        smtp_ssl: bool,
        smtp_user: str | None,
        smtp_password: str | None,
        from_email: str,
        from_name: str | None,
        timeout_seconds: float = 10.0,
    ) -> None:
        self.smtp_host = smtp_host
        self.smtp_port = smtp_port
        self.smtp_tls = smtp_tls
        self.smtp_ssl = smtp_ssl
        self.smtp_user = smtp_user
        self.smtp_password = smtp_password
        self.from_email = from_email
        self.from_name = from_name
        self.timeout_seconds = timeout_seconds
        self.html_env = Environment(
            loader=FileSystemLoader(TEMPLATE_DIR),
            autoescape=select_autoescape(("html", "xml")),
        )
        self.text_env = Environment(
            loader=FileSystemLoader(TEMPLATE_DIR),
            autoescape=False,
        )

    def _render_context(
        self,
        content: AssignmentEmailContent,
    ) -> dict[str, str]:
        return {
            "recipient_name": content.recipient_name or content.recipient_email,
            "ticket_title": content.ticket_title,
            "notification_message": content.notification_message,
            "ticket_url": content.ticket_url,
        }

    def send_assignment_received(self, content: AssignmentEmailContent) -> None:
        context = self._render_context(content)
        html = self.html_env.get_template("assignment_received.html").render(
            context
        )
        text = self.text_env.get_template("assignment_received.txt").render(
            context
        )
        message = EmailMessage()
        message["Subject"] = f"你收到一个新工单：{content.ticket_title}"
        message["From"] = formataddr((self.from_name or "", self.from_email))
        message["To"] = formataddr(
            (content.recipient_name or "", content.recipient_email)
        )
        message.set_content(text)
        message.add_alternative(html, subtype="html")

        smtp_class = smtplib.SMTP_SSL if self.smtp_ssl else smtplib.SMTP
        with smtp_class(
            self.smtp_host,
            self.smtp_port,
            local_hostname="localhost",
            timeout=self.timeout_seconds,
        ) as smtp:
            if self.smtp_tls and not self.smtp_ssl:
                smtp.starttls()
            if self.smtp_user:
                smtp.login(self.smtp_user, self.smtp_password or "")
            smtp.send_message(message)

    @classmethod
    def from_settings(
        cls,
        *,
        settings_values: Mapping[str, object],
    ) -> SmtpAssignmentEmailSender:
        smtp_host = settings_values.get("SMTP_HOST")
        from_email = settings_values.get("EMAILS_FROM_EMAIL")
        if not smtp_host or not from_email:
            raise ValueError("SMTP_HOST and EMAILS_FROM_EMAIL are required")
        return cls(
            smtp_host=str(smtp_host),
            smtp_port=int(str(settings_values.get("SMTP_PORT", 587))),
            smtp_tls=bool(settings_values.get("SMTP_TLS", True)),
            smtp_ssl=bool(settings_values.get("SMTP_SSL", False)),
            smtp_user=(
                str(settings_values["SMTP_USER"])
                if settings_values.get("SMTP_USER")
                else None
            ),
            smtp_password=(
                str(settings_values["SMTP_PASSWORD"])
                if settings_values.get("SMTP_PASSWORD")
                else None
            ),
            from_email=str(from_email),
            from_name=(
                str(settings_values["EMAILS_FROM_NAME"])
                if settings_values.get("EMAILS_FROM_NAME")
                else None
            ),
        )
