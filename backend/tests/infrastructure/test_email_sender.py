"""F4 SMTP 邮件适配器与 Mailpit 端到端验收。"""

import os

import httpx

from app.infrastructure.email.sender import (
    AssignmentEmailContent,
    SmtpAssignmentEmailSender,
)

MAILPIT_API = os.environ.get(
    "MAILPIT_URL",
    "http://127.0.0.1:8025",
).rstrip("/") + "/api/v1"


def test_f4_smtp_sender_delivers_escaped_assignment_email() -> None:
    httpx.delete(f"{MAILPIT_API}/messages").raise_for_status()
    sender = SmtpAssignmentEmailSender(
        smtp_host="127.0.0.1",
        smtp_port=int(os.environ.get("SMTP_PORT", "1025")),
        smtp_tls=False,
        smtp_ssl=False,
        smtp_user=None,
        smtp_password=None,
        from_email="tickets@example.com",
        from_name="Dispatch Desk",
    )
    sender.send_assignment_received(
        AssignmentEmailContent(
            recipient_email="handler@example.com",
            recipient_name="处理人",
            ticket_title="<紧急>共享目录",
            notification_message="工单“<紧急>共享目录”已派发给你。",
            ticket_url="http://frontend.localhost/tickets/ticket-123",
        )
    )

    messages = httpx.get(f"{MAILPIT_API}/messages").raise_for_status().json()[
        "messages"
    ]
    assert len(messages) == 1
    assert messages[0]["Subject"] == "你收到一个新工单：<紧急>共享目录"
    assert messages[0]["To"][0]["Address"] == "handler@example.com"

    detail = httpx.get(
        f"{MAILPIT_API}/message/{messages[0]['ID']}"
    ).raise_for_status().json()
    assert "工单“<紧急>共享目录”已派发给你。" in detail["Text"]
    assert "http://frontend.localhost/tickets/ticket-123" in detail["Text"]
    assert "&lt;紧急&gt;" in detail["HTML"]
    assert "http://frontend.localhost/tickets/ticket-123" in detail["HTML"]
    assert "<紧急>" not in detail["HTML"]
