import uuid
from datetime import datetime

from pydantic import EmailStr
from sqlalchemy import CheckConstraint, Index, UniqueConstraint, text
from sqlmodel import Field, SQLModel

from app.models.common import get_datetime_utc


class User(SQLModel, table=True):
    __table_args__ = (
        CheckConstraint(
            "auth_version >= 1",
            name="ck_user_auth_version_positive",
        ),
    )

    email: EmailStr = Field(unique=True, index=True, max_length=255)
    is_active: bool = True
    is_superuser: bool = False
    full_name: str | None = Field(default=None, max_length=255)
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    hashed_password: str
    # 与治理乐观锁 version 分离：它只表示认证事实是否仍被当前 JWT 信任。
    auth_version: int = Field(
        default=1,
        ge=1,
        nullable=False,
        sa_column_kwargs={"server_default": text("1")},
    )
    version: int = Field(
        default=1,
        nullable=False,
        sa_column_kwargs={"server_default": text("1")},
    )
    created_at: datetime | None = Field(default_factory=get_datetime_utc)


class UserRole(SQLModel, table=True):
    """固定角色绑定；数据库约束保证同一用户与角色只出现一次。"""

    __tablename__ = "user_role"  # pyright: ignore[reportAssignmentType]

    __table_args__ = (
        UniqueConstraint("user_id", "role_code", name="uq_user_role_user_id_role_code"),
        CheckConstraint(
            "role_code IN ('SUBMITTER', 'DISPATCHER', 'HANDLER', 'ADMIN')",
            name="ck_user_role_role_code",
        ),
        Index("ix_user_role_role_code_user_id", "role_code", "user_id"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    user_id: uuid.UUID = Field(
        foreign_key="user.id", nullable=False, ondelete="CASCADE"
    )
    role_code: str = Field(max_length=20, nullable=False)
    granted_at: datetime = Field(default_factory=get_datetime_utc, nullable=False)
