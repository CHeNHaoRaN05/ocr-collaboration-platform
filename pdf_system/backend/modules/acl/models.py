from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, String, UniqueConstraint, or_, select
from sqlalchemy.orm import Mapped, mapped_column

from ...models.base import Base, now, uid


class FileGrant(Base):
    """邮箱只用于查找账号。授权始终绑定稳定的用户 ID。"""

    __tablename__ = "file_grants"
    __table_args__ = (UniqueConstraint("file_id", "user_id", name="uq_file_grant_recipient"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    file_id: Mapped[str] = mapped_column(String(32), ForeignKey("files.id", ondelete="CASCADE"))
    user_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    permissions: Mapped[list[str]] = mapped_column(JSON)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


def active_grant_filters(user_id: str):
    """即使还留有旧授权行，团队成员关系失效后也不能再用它访问。"""
    from ..teams.models import TeamFile, TeamMember

    team_file = select(TeamFile.team_id).where(TeamFile.file_id == FileGrant.file_id)
    membership = (team_file.join(TeamMember, TeamMember.team_id == TeamFile.team_id)
                  .where(TeamMember.user_id == user_id))
    return (
        FileGrant.user_id == user_id,
        or_(FileGrant.expires_at.is_(None), FileGrant.expires_at > now()),
        or_(~team_file.exists(), membership.exists()),
    )
