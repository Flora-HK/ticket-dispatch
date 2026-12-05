"""外部邮件投递适配器。"""

from app.infrastructure.email.sender import (
    AssignmentEmailContent,
    SmtpAssignmentEmailSender,
)

__all__ = ["AssignmentEmailContent", "SmtpAssignmentEmailSender"]
