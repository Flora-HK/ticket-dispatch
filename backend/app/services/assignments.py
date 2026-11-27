"""旧 Service 导入路径的短期兼容层；实现位于 app.application。"""

from app.application.dispatch import (
    accept_assignment,
    close_ticket,
    complete_assignment,
    dispatch_ticket,
    read_active_assignment,
    read_assignment_page,
    read_dispatch_candidates,
    reject_assignment,
    reopen_ticket,
)

__all__ = [
    "read_dispatch_candidates",
    "read_assignment_page",
    "read_active_assignment",
    "dispatch_ticket",
    "accept_assignment",
    "complete_assignment",
    "reject_assignment",
    "close_ticket",
    "reopen_ticket",
]
