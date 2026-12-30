from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class TeamInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CreateTeam(TeamInput):
    name: str = Field(min_length=1, max_length=80)


class ChangeRole(TeamInput):
    role: Literal["admin", "member", "guest"]


class Invite(TeamInput):
    email: str = Field(min_length=3, max_length=190, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    role: Literal["admin", "member", "guest"] = "member"


class Transfer(TeamInput):
    user_id: str = Field(min_length=1, max_length=32)


class AddFile(TeamInput):
    file_id: str = Field(min_length=1, max_length=32)
