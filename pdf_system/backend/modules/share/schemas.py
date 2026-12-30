"""分享链接视图模型（负责人：甲）。"""
from datetime import datetime

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator, field_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ShareCreate(StrictModel):
    file_id: str
    # expires_at 是带时区的绝对时刻；expires_in_days 是相对天数。两项都省略时由服务采用 7 天。
    expires_at: datetime | None = None
    expires_in_days: Literal[1, 7, 30] | None = None
    access_code: str | None = Field(default=None, max_length=32)
    # 此开关决定访客入口返回原件还是元数据；关闭下载时 PDF 仍然可以通过分页接口查看。
    allow_download: bool = True

    @field_validator("expires_at")
    @classmethod
    def timezone_required(cls, value):
        # 绝对时间必须能确定 UTC 偏移，才能与服务端的创建时刻比较。
        if value is not None and value.utcoffset() is None:
            raise ValueError("绝对有效期必须包含时区Z或偏移，建议传expires_in_days")
        return value

    @field_validator("access_code")
    @classmethod
    def visible_code(cls, value):
        # 空串和未填写统一为 None。其余输入必须同时满足 ASCII、字母数字和字段长度限制。
        if value is None or value == "":
            return None
        if not value.isascii() or not value.isalnum():
            raise ValueError("提取码只允许1至32位字母和数字")
        return value

    @model_validator(mode="after")
    def expiry_input(self):
        # 用模型级校验同时读取两个字段，防止客户端为同一分享给出两种到期规则。
        if self.expires_at is not None and self.expires_in_days is not None:
            raise ValueError("有效期不能同时使用绝对时间和相对天数")
        return self



class ShareOut(BaseModel):
    # 管理响应包含分享主键与访客 token；撤销使用主键，访客打开链接使用 token。
    id: str
    file_id: str
    token: str
    share_url: str
    expired: bool = False
    expires_at: datetime | None
    access_code: str | None
    allow_download: bool
    visit_count: int
    created_at: datetime


class ShareStats(BaseModel):
    # 统计响应挑选次数、策略和时间字段，不向调用端重复返回访客凭证。
    id: str
    file_id: str
    visit_count: int
    allow_download: bool
    expires_at: datetime | None
    created_at: datetime
