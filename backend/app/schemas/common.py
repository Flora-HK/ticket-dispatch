import uuid
from datetime import datetime
from typing import Any, ClassVar, Literal

from sqlmodel import SQLModel

from app.models.common import TicketStatus


class StrictRequestModel(SQLModel):
    """业务写请求不接受契约外字段，避免客户端误把服务端事实当作可写输入。"""

    model_config: ClassVar[Any] = {"extra": "forbid"}  # ClassVar 为类级配置


class StateSnapshot(SQLModel):
    status: TicketStatus
    version: int


class TicketStatePublic(SQLModel):
    id: uuid.UUID
    status: TicketStatus
    version: int
    updated_at: datetime


class FieldViolation(SQLModel):
    loc: list[str | int]
    message: str
    type: str


class ErrorDetails(SQLModel):
    """统一错误详情只暴露可行动字段，不放原始请求体或敏感文本。"""

    ticket_id: uuid.UUID | None = None
    assignment_id: uuid.UUID | None = None
    expected_ticket_version: int | None = None
    actual_ticket_version: int | None = None
    expected_assignment_version: int | None = None
    actual_assignment_version: int | None = None
    ticket_status: TicketStatus | None = None
    candidate_count: int | None = None
    assignment_changed: bool | None = None
    retryable: bool | None = None
    fields: list[FieldViolation] | None = None


class ErrorDetail(SQLModel):
    """统一错误中的稳定业务码、可展示消息和请求追踪 ID。"""

    code: str
    message: str
    request_id: uuid.UUID
    details: ErrorDetails | None = None


class ErrorResponse(SQLModel):
    error: ErrorDetail


class Message(SQLModel):
    message: str


class HealthResponse(SQLModel):
    status: Literal["ok"]
    service: str
