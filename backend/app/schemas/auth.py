from typing import Literal

from sqlmodel import Field, SQLModel


class UpdatePassword(SQLModel):
    current_password: str = Field(min_length=8, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class TokenResponse(SQLModel):
    # OAuth2 登录响应；token_type 固定为 bearer。
    access_token: str
    token_type: Literal["bearer"] = "bearer"


class TokenPayload(SQLModel):
    """JWT 中只信任用户身份；权限继续从数据库实时加载。"""

    sub: str | None = None
