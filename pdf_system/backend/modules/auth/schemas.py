"""注册登录与用户视图（负责人：甲）。"""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    # 账号写入请求只接收模型列出的字段；多传字段会在进入接口函数之前得到 422。
    model_config = ConfigDict(extra="forbid")


class RegisterIn(StrictModel):
    # 注册时检查邮箱形状、密码长度和显示名长度。邮箱去空白、转小写和重复检查在 service.register 中完成。
    email: str = Field(min_length=3, max_length=190, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=8, max_length=128)
    display_name: str = Field(default="", max_length=64)


class LoginIn(StrictModel):
    # 登录接受已有账号的凭据；模型只做长度检查，实际账号状态及密码由 service.login 核对。
    email: str = Field(min_length=3, max_length=190)
    password: str = Field(min_length=1, max_length=128)


class TokenOut(BaseModel):
    # 客户端将 access_token 放进 Authorization 请求头；expires_in 表示本次签发的有效秒数。
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    role: Literal["user", "viewer", "admin"]


class UserOut(BaseModel):
    # 这是可返回给本人或管理员的资料集合，ORM 用户对象中的密码散列和令牌版本不进入响应。
    id: str
    email: str
    display_name: str
    role: str
    disabled: bool
    created_at: datetime


class RoleUpdate(StrictModel):
    # 目标 ID 由路径提供，这个请求体只接受三种角色。调用者是否为管理员由路由依赖另行检查。
    role: Literal["user", "viewer", "admin"]


class ChangePasswordIn(StrictModel):
    # 原密码用于验证当前操作者，新密码遵守与注册相同的长度范围。
    old_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class DisabledUpdate(StrictModel):
    # true 请求停用，false 请求启用；实际目标来自路径参数。
    disabled: bool
