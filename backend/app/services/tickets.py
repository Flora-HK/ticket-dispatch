"""旧 Service 导入路径的短期兼容层；实现位于 app.application。"""

from app.application.tickets import (
    create_comment,
    create_ticket,
    read_comments,
    read_ticket_detail,
    read_ticket_page,
    update_ticket,
)

__all__ = [
    "create_ticket",
    "read_ticket_page",
    "read_ticket_detail",
    "update_ticket",
    "read_comments",
    "create_comment",
]
