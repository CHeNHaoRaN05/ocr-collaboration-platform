"""Persistent allocations and immutable job attribution, independent of OCR job retention."""
from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from ...models.base import Base


class PoolPolicy(Base):
    __tablename__ = "pool_policies"
    __table_args__ = (
        CheckConstraint("monthly_pages >= 0"),
        CheckConstraint("storage_bytes >= 0"),
        CheckConstraint("user_id <> '' OR (monthly_pages IS NOT NULL AND storage_bytes IS NOT NULL)"),
    )

    team_id: Mapped[str] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"), primary_key=True)
    # Empty user_id is the team's own limit. A missing member policy shares both resources.
    user_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    monthly_pages: Mapped[int | None] = mapped_column(Integer)
    storage_bytes: Mapped[int | None] = mapped_column(BigInteger)


class PoolReservation(Base):
    __tablename__ = "pool_reservations"
    __table_args__ = (
        Index("ix_pool_team_month_owner", "team_id", "month", "user_id"),
        CheckConstraint("pages > 0"),
        CheckConstraint("succeeded >= 0 AND succeeded <= pages"),
    )

    # Retain charges when jobs/files are purged or a member leaves.
    job_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    team_id: Mapped[str] = mapped_column(String(32))
    user_id: Mapped[str] = mapped_column(String(32))
    month: Mapped[str] = mapped_column(String(7))
    pages: Mapped[int] = mapped_column(Integer)
    succeeded: Mapped[int | None] = mapped_column(Integer)
