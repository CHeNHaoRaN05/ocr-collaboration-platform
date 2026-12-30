"""RBAC 写入白名单与管理页面响应。"""
from typing import Annotated, Literal, get_args
from unicodedata import normalize

from pydantic import BaseModel, ConfigDict, Field, field_validator

Action = Literal["view", "download", "edit", "ocr", "share", "upload", "team_create"]
ACTIONS = get_args(Action)
RoleId = Annotated[str, Field(min_length=1, max_length=32)]


class RoleInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=64)
    description: str = Field(default="", max_length=255)
    permissions: list[Action] = Field(max_length=len(ACTIONS))

    @field_validator("name")
    @classmethod
    def validate_name(cls, name: str) -> str:
        name = normalize("NFKC", name).strip()
        if not name or len(name) > 64 or not name.isprintable():
            raise ValueError("角色名称须为 1 至 64 个可见字符")
        if name.casefold() in {"admin", "viewer", "user", "系统管理员", "管理员"}:
            raise ValueError("不能使用系统保留角色名")
        return name

    @field_validator("permissions")
    @classmethod
    def order_permissions(cls, actions: list[Action]) -> list[Action]:
        return [action for action in ACTIONS if action in actions]


class Assignment(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    role_ids: list[RoleId] = Field(max_length=500)


class Permissions(BaseModel):
    permissions: list[Action]


class RoleView(Permissions):
    id: str
    name: str
    description: str
    user_count: int


class RoleList(BaseModel):
    items: list[RoleView]


class MemberView(Permissions):
    id: str
    email: str
    display_name: str
    role: str
    disabled: bool
    role_ids: list[str]


class MemberPage(BaseModel):
    items: list[MemberView]
    total: int
    page: int
    page_size: int
