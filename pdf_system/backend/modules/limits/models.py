"""One durable policy row doubles as the admission/claim mutex."""
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import JSON, Integer, event
from sqlalchemy.orm import Mapped, mapped_column

from ...models.base import Base

Limit = Annotated[int, Field(ge=1, le=1_000_000, strict=True)]


class TeamLimits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rpm: Limit
    running: Limit


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    admin_rpm: Limit = 600
    user_rpm: Limit = 120
    viewer_rpm: Limit = 60
    anonymous_rpm: Limit = 120
    team_rpm: Limit = 600
    queue_capacity: Limit = 100
    user_running: Limit = 2
    team_running: Limit = 4
    teams: dict[Annotated[str, Field(min_length=1, max_length=32)], TeamLimits] = Field(default_factory=dict)


class LimitPolicy(Base):
    __tablename__ = "limit_policy"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    policy: Mapped[dict] = mapped_column(JSON)


@event.listens_for(LimitPolicy.__table__, "after_create")
def initialize_policy(table, connection, **kwargs):
    connection.execute(table.insert().values(id=1, policy=Policy().model_dump()))
