import uuid

from sqlmodel import Session, col, select

from app.models.teams import Team, TeamMembership


def get_team_by_name(*, session: Session, name: str) -> Team | None:
    """按名称读取 Team，供幂等种子和后续管理用例复用。"""

    statement = (
        select(Team)
        .where(Team.name == name)
        .order_by(col(Team.is_active).desc(), col(Team.created_at).desc())
    )
    return session.exec(statement).first()


def create_team(*, session: Session, name: str) -> Team:
    db_team = Team(name=name)
    session.add(db_team)
    session.commit()
    session.refresh(db_team)
    return db_team


def create_team_membership(
    *, session: Session, team_id: uuid.UUID, user_id: uuid.UUID
) -> TeamMembership:
    db_membership = TeamMembership(team_id=team_id, user_id=user_id)
    session.add(db_membership)
    session.commit()
    session.refresh(db_membership)
    return db_membership
