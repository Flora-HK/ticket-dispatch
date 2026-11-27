from sqlmodel import Session, create_engine, select

from app.application.identity import create_user, ensure_user_role
from app.core.config import settings
from app.models.identity import User
from app.schemas.identity import UserCreate

database_timeout_options = " ".join(
    (
        f"-c statement_timeout={settings.DB_STATEMENT_TIMEOUT_MS}",
        f"-c lock_timeout={settings.DB_LOCK_TIMEOUT_MS}",
        "-c idle_in_transaction_session_timeout="
        f"{settings.DB_IDLE_TRANSACTION_TIMEOUT_MS}",
    )
)
engine = create_engine(
    str(settings.DATABASE_URL),
    pool_pre_ping=True,
    connect_args={"options": database_timeout_options},
)


# make sure all SQLModel models are imported (app.models) before initializing DB
# otherwise, SQLModel might fail to initialize relationships properly
# for more details: https://github.com/fastapi/full-stack-fastapi-template/issues/28


def init_db(session: Session) -> None:
    # Tables should be created with Alembic migrations
    # But if you don't want to use migrations, create
    # the tables un-commenting the next lines
    # from sqlmodel import SQLModel

    # This works because the models are already imported and registered from app.models
    # SQLModel.metadata.create_all(engine)

    user = session.exec(
        select(User).where(User.email == settings.FIRST_SUPERUSER)
    ).first()
    if not user:
        user_in = UserCreate(
            email=settings.FIRST_SUPERUSER,
            password=settings.FIRST_SUPERUSER_PASSWORD,
            is_superuser=True,
        )
        user = create_user(session=session, user_create=user_in)
    # The first administrator is identified by an ADMIN role binding, not only by
    # the legacy is_superuser flag. This call is idempotent (unique constraint).
    ensure_user_role(session=session, user_id=user.id, role_code="ADMIN")
