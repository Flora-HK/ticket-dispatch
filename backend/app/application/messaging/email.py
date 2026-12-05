"""邮件 Outbox 的应用层消息契约。"""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class AssignmentEmailContent:
    recipient_email: str
    recipient_name: str | None
    ticket_title: str
    notification_message: str
    ticket_url: str


class AssignmentEmailSender(Protocol):
    def send_assignment_received(
        self,
        content: AssignmentEmailContent,
    ) -> None: ...
