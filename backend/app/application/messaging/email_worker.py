"""Outbox claim 到邮件发送的用例编排。"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlmodel import Session

from app.application.messaging.email import (
    AssignmentEmailContent,
    AssignmentEmailSender,
)
from app.application.messaging.outbox import (
    OutboxClaim,
    claim_outbox_events,
    mark_outbox_delivered,
    mark_outbox_failed,
)
from app.models.activity import Notification
from app.models.identity import User
from app.models.tickets import Ticket


class OutboxDeliveryError(Exception):
    """可由 Worker 转成受控错误码的数据或资格问题。"""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class OutboxBatchResult:
    claimed: int
    delivered: int
    retried: int
    dead_lettered: int
    claim_lost: int


def _payload_uuid(
    payload: dict[str, object],
    key: str,
) -> uuid.UUID:
    try:
        return uuid.UUID(str(payload[key]))
    except (KeyError, TypeError, ValueError) as exc:
        raise OutboxDeliveryError("INVALID_OUTBOX_PAYLOAD") from exc


def load_assignment_email_content(
    *,
    session_factory: Callable[[], Session],
    claim: OutboxClaim,
    frontend_host: str,
) -> AssignmentEmailContent:
    """读取发送所需最小事实，不复制工单正文或评论。"""

    if claim.event_type != "ASSIGNMENT_RECEIVED":
        raise OutboxDeliveryError("UNSUPPORTED_OUTBOX_EVENT")
    notification_id = _payload_uuid(claim.payload, "notification_id")
    recipient_id = _payload_uuid(claim.payload, "recipient_id")
    ticket_id = _payload_uuid(claim.payload, "ticket_id")

    with session_factory() as session:
        notification = session.get(Notification, notification_id)
        recipient = session.get(User, recipient_id)
        ticket = session.get(Ticket, ticket_id)
        if notification is None or recipient is None or ticket is None:
            raise OutboxDeliveryError("OUTBOX_RELATED_DATA_MISSING")
        if (
            notification.recipient_id != recipient.id
            or notification.ticket_id != ticket.id
            or notification.assignment_id != claim.aggregate_id
        ):
            raise OutboxDeliveryError("OUTBOX_RELATED_DATA_MISMATCH")
        if not recipient.is_active:
            raise OutboxDeliveryError("RECIPIENT_INACTIVE")
        message = notification.payload.get("message")
        if not isinstance(message, str) or not message.strip():
            raise OutboxDeliveryError("INVALID_NOTIFICATION_PAYLOAD")
        return AssignmentEmailContent(
            recipient_email=str(recipient.email),
            recipient_name=recipient.full_name,
            ticket_title=ticket.title,
            notification_message=message,
            ticket_url=f"{frontend_host.rstrip('/')}/tickets/{ticket.id}",
        )


def deliver_outbox_claim(
    *,
    claim: OutboxClaim,
    session_factory: Callable[[], Session],
    sender: AssignmentEmailSender,
    now: datetime,
    frontend_host: str,
    max_attempts: int,
    backoff_base_seconds: int,
    backoff_max_seconds: int,
) -> str:
    """执行一次领取；任何失败都落为可重试或死信结果。"""

    try:
        content = load_assignment_email_content(
            session_factory=session_factory,
            claim=claim,
            frontend_host=frontend_host,
        )
        sender.send_assignment_received(content)
    except OutboxDeliveryError as exc:
        error_code = exc.code
    except Exception:
        error_code = "EMAIL_DELIVERY_FAILED"
    else:
        delivered = mark_outbox_delivered(
            session_factory=session_factory,
            event_id=claim.id,
            claim_token=claim.claim_token,
            now=now,
        )
        return "DELIVERED" if delivered else "CLAIM_LOST"

    return mark_outbox_failed(
        session_factory=session_factory,
        event_id=claim.id,
        claim_token=claim.claim_token,
        error_code=error_code,
        now=now,
        max_attempts=max_attempts,
        backoff_base_seconds=backoff_base_seconds,
        backoff_max_seconds=backoff_max_seconds,
    )


def process_outbox_batch(
    *,
    session_factory: Callable[[], Session],
    sender: AssignmentEmailSender,
    worker_id: str,
    now: datetime,
    frontend_host: str,
    batch_size: int,
    lease_seconds: int,
    max_attempts: int,
    backoff_base_seconds: int,
    backoff_max_seconds: int,
) -> OutboxBatchResult:
    """领取并处理一批事件，返回可供 Worker 日志汇总的计数。"""

    claims = claim_outbox_events(
        session_factory=session_factory,
        worker_id=worker_id,
        now=now,
        lease_seconds=lease_seconds,
        batch_size=batch_size,
        max_attempts=max_attempts,
    )
    statuses = [
        deliver_outbox_claim(
            claim=claim,
            session_factory=session_factory,
            sender=sender,
            now=now,
            frontend_host=frontend_host,
            max_attempts=max_attempts,
            backoff_base_seconds=backoff_base_seconds,
            backoff_max_seconds=backoff_max_seconds,
        )
        for claim in claims
    ]
    return OutboxBatchResult(
        claimed=len(claims),
        delivered=statuses.count("DELIVERED"),
        retried=statuses.count("PENDING"),
        dead_lettered=statuses.count("DEAD_LETTER"),
        claim_lost=statuses.count("CLAIM_LOST"),
    )
