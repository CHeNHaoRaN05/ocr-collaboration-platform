"""统一导出，避免各处重复 import，也便于 init_db 一次性建表。"""
from .audit import AuditLog
from .base import Base, now, uid
from .file import File, Tag, file_tags
from .quota import QuotaAccount, QuotaLedger, QuotaPolicy, current_month
from .reader import Annotation, Bookmark
from .revoked import RevokedToken
from .share import ShareLink
from .user import User

# Register collaboration tables for init_db as well as the API process.
from ..modules.acl import models as _acl
from ..modules.teams import models as _teams
from ..modules.pool import models as _pool
from ..modules.rbac import models as _rbac
from ..modules.ledger import models as _ledger
from ..modules.limits import models as _limits

__all__ = [
    "Annotation", "AuditLog", "Base", "Bookmark", "File", "QuotaAccount", "QuotaLedger", "QuotaPolicy",
    "RevokedToken", "ShareLink", "Tag", "User", "current_month", "file_tags", "now", "uid",
]
