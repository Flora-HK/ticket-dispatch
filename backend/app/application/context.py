import uuid
from dataclasses import dataclass

from app.models.identity import User


@dataclass(frozen=True, slots=True)
class ActorContext:
    """一次受信任调用的身份上下文；角色来源于数据库而非 JWT 快照。"""

    user: User
    roles: frozenset[str]
    request_id: str

    @property
    def user_id(self) -> uuid.UUID:
        return self.user.id

    def has_any_role(self, required_roles: tuple[str, ...]) -> bool:
        return bool(self.roles.intersection(required_roles))
