"""旧 Service 导入路径的短期兼容层；实现位于 app.application。"""

from app.application.governance import (
    admin_update_user,
    create_managed_user,
    create_team_managed,
    list_team_members,
    list_users,
    read_user,
    remove_team_member,
    replace_user_roles,
    update_current_user,
    update_team_managed,
    upsert_team_member,
)

__all__ = [
    "list_users",
    "read_user",
    "create_managed_user",
    "admin_update_user",
    "update_current_user",
    "replace_user_roles",
    "create_team_managed",
    "update_team_managed",
    "list_team_members",
    "upsert_team_member",
    "remove_team_member",
]
