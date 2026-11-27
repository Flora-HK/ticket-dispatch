import uuid
from typing import Any

from sqlmodel import Session, select

from app.core.security import get_password_hash, verify_password
from app.models.common import ROLE_CODES
from app.models.identity import User, UserRole
from app.schemas.identity import UserCreate, UserPublic, UserUpdate


def create_user(*, session: Session, user_create: UserCreate) -> User:
    """创建用户并提交事务；供初始化、种子和身份用例共同复用。"""

    db_obj = User.model_validate(
        user_create, update={"hashed_password": get_password_hash(user_create.password)}
    )
    session.add(db_obj)
    session.commit()
    session.refresh(db_obj)
    return db_obj


def update_user(*, session: Session, db_user: User, user_in: UserUpdate) -> Any:
    user_data = user_in.model_dump(exclude_unset=True)
    extra_data = {}
    if "password" in user_data:
        password = user_data["password"]
        hashed_password = get_password_hash(password)
        extra_data["hashed_password"] = hashed_password
    db_user.sqlmodel_update(user_data, update=extra_data)
    session.add(db_user)
    session.commit()
    session.refresh(db_user)
    return db_user


def get_user_by_email(*, session: Session, email: str) -> User | None:
    statement = select(User).where(User.email == email)
    session_user = session.exec(statement).first()
    return session_user


# 用户不存在时仍执行一次密码校验，避免通过响应耗时判断邮箱是否存在。
DUMMY_HASH = "$argon2id$v=19$m=65536,t=3,p=4$MjQyZWE1MzBjYjJlZTI0Yw$YTU4NGM5ZTZmYjE2NzZlZjY0ZWY3ZGRkY2U2OWFjNjk"


def authenticate_user(*, session: Session, email: str, password: str) -> User | None:
    db_user = get_user_by_email(session=session, email=email)
    if not db_user:
        verify_password(password, DUMMY_HASH)
        return None
    verified, updated_password_hash = verify_password(password, db_user.hashed_password)
    if not verified:
        return None
    if updated_password_hash:
        db_user.hashed_password = updated_password_hash
        session.add(db_user)
        session.commit()
        session.refresh(db_user)
    return db_user


def get_user_role(
    *, session: Session, user_id: uuid.UUID, role_code: str
) -> UserRole | None:
    statement = select(UserRole).where(
        UserRole.user_id == user_id, UserRole.role_code == role_code
    )
    return session.exec(statement).first()


def get_user_roles(*, session: Session, user_id: uuid.UUID) -> list[str]:
    """每次从数据库读取角色，确保角色变更对下一次请求立即生效。"""

    statement = select(UserRole.role_code).where(UserRole.user_id == user_id)
    stored_roles = set(session.exec(statement).all())
    return [role for role in ROLE_CODES if role in stored_roles]


def to_user_public(*, session: Session, user: User) -> UserPublic:
    """把数据库用户和实时角色组合成 API 公开模型。"""

    roles = get_user_roles(session=session, user_id=user.id)
    return UserPublic.model_validate(user, update={"roles": roles})


def ensure_user_role(
    *, session: Session, user_id: uuid.UUID, role_code: str
) -> UserRole:
    """仅在缺失时创建角色绑定，保证初始化和种子操作可重复执行。"""

    existing = get_user_role(session=session, user_id=user_id, role_code=role_code)
    if existing:
        return existing
    db_role = UserRole(user_id=user_id, role_code=role_code)
    session.add(db_role)
    session.commit()
    session.refresh(db_role)
    return db_role
