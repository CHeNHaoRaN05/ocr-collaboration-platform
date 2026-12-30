"""自定义角色与用户绑定，保留 users.role 作为系统角色。"""
from sqlalchemy import JSON, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from ...models.base import Base, uid


class Role(Base):
    __tablename__ = "rbac_roles"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String(64))
    name_key: Mapped[str] = mapped_column(String(192), unique=True)
    description: Mapped[str] = mapped_column(String(255), default="")
    permissions: Mapped[list[str]] = mapped_column(JSON, default=list)


class UserRole(Base):
    __tablename__ = "rbac_user_roles"

    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True,
    )
    role_id: Mapped[str] = mapped_column(
        ForeignKey("rbac_roles.id", ondelete="RESTRICT"), primary_key=True, index=True,
    )
