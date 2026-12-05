from typing import Literal

from pydantic import field_validator
from sqlmodel import Field, SQLModel


class UpdatePassword(SQLModel):
    current_password: str = Field(min_length=8, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class TokenResponse(SQLModel):
    # OAuth2 登录响应；token_type 固定为 bearer。
    access_token: str
    token_type: Literal["bearer"] = "bearer"


class TokenPayload(SQLModel):
    """JWT 只信任用户身份和认证版本；权限继续从数据库实时加载。"""

    sub: str | None = None
    ver: int | None = None

    @field_validator("ver", mode="before")
    @classmethod
    def validate_auth_version(cls, value: object) -> object:
        """严格禁用字符串、浮点和布尔值等宽松版本声明。"""

        if type(value) is not int or value < 1:
            raise ValueError("invalid authentication version")
        return value
