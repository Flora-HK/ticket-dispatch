import uuid
from datetime import datetime
from typing import Self

from pydantic import EmailStr, SecretStr, model_validator
from sqlmodel import Field, SQLModel

from app.models.common import RoleCode
from app.schemas.common import StrictRequestModel


class UserBase(SQLModel):
    email: EmailStr = Field(unique=True, index=True, max_length=255)
    is_active: bool = True
    is_superuser: bool = False
    full_name: str | None = Field(default=None, max_length=255)


class UserCreate(UserBase):
    password: str = Field(min_length=8, max_length=128)


class UserRegister(SQLModel):
    email: EmailStr = Field(max_length=255)
    password: str = Field(min_length=8, max_length=128)
    full_name: str | None = Field(default=None, max_length=255)


class UserUpdate(SQLModel):
    email: EmailStr | None = Field(default=None, max_length=255)
    is_active: bool | None = None
    is_superuser: bool | None = None
    full_name: str | None = Field(default=None, max_length=255)
    password: str | None = Field(default=None, min_length=8, max_length=128)


class UserUpdateMe(SQLModel):
    full_name: str | None = Field(default=None, max_length=255)
    email: EmailStr | None = Field(default=None, max_length=255)


class UserSelfUpdateRequest(StrictRequestModel):
    email: EmailStr | None = Field(default=None, max_length=255)
    full_name: str | None = Field(default=None, max_length=255)
    expected_user_version: int = Field(ge=1)

    @model_validator(mode="after")
    def require_profile_change(self) -> Self:
        if self.email is None and self.full_name is None:
            raise ValueError("at least one profile field is required")
        return self


class UserAdminUpdateRequest(StrictRequestModel):
    email: EmailStr | None = Field(default=None, max_length=255)
    full_name: str | None = Field(default=None, max_length=255)
    is_active: bool | None = None
    password: SecretStr | None = None
    expected_user_version: int = Field(ge=1)

    @model_validator(mode="after")
    def require_admin_change(self) -> Self:
        if all(
            value is None
            for value in (
                self.email,
                self.full_name,
                self.is_active,
                self.password,
            )
        ):
            raise ValueError("at least one user field is required")
        return self


class RoleSetReplaceRequest(StrictRequestModel):
    roles: list[RoleCode] = Field(min_length=1)
    expected_user_version: int = Field(ge=1)


class UserCreateRequest(StrictRequestModel):
    email: EmailStr = Field(max_length=255)
    password: SecretStr = Field(min_length=8, max_length=128)
    full_name: str | None = Field(default=None, max_length=255)
    roles: list[RoleCode] = Field(min_length=1)


class UserSummary(SQLModel):
    id: uuid.UUID
    email: EmailStr
    full_name: str | None = None
    is_active: bool


class UserPublic(UserSummary):
    """用户公开信息，角色在每次请求时从数据库加载。"""

    roles: list[RoleCode]
    version: int
    created_at: datetime | None = None


class UserPage(SQLModel):
    items: list[UserPublic]
    next_cursor: str | None = None


class UsersPublic(SQLModel):
    data: list[UserPublic]
    count: int
