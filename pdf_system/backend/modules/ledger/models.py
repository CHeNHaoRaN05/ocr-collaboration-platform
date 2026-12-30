"""新增独立表，保留原始流水及历次告警。"""
from datetime import datetime

from sqlalchemy import DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from ...models.base import Base, now, uid


class LedgerScan(Base):
    """单行锁使不同进程发起的扫描和处置串行，避免重叠扫描覆写结果。"""
    __tablename__ = "ledger_scans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    last_scan_at: Mapped[datetime | None] = mapped_column(DateTime)


class LedgerAlert(Base):
    __tablename__ = "ledger_alerts"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    # 相同证据只产生一次告警。异常消失后释放键，复发时保留两次处置记录。
    active_key: Mapped[str | None] = mapped_column(String(64), unique=True)
    user_id: Mapped[str] = mapped_column(String(32), index=True)
    month: Mapped[str] = mapped_column(String(7))
    ref_id: Mapped[str | None] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(24))
    message: Mapped[str] = mapped_column(String(500))
    can_compensate: Mapped[bool]
    status: Mapped[str] = mapped_column(String(16), default="open", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    handled_by: Mapped[str | None] = mapped_column(String(32))
    handled_at: Mapped[datetime | None] = mapped_column(DateTime)
    note: Mapped[str | None] = mapped_column(String(300))
