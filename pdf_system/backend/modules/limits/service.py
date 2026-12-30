"""Host middleware, queue admission and live limit statistics."""
from collections import Counter
from contextlib import asynccontextmanager

from fastapi import HTTPException, Request
from sqlalchemy import select, update
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse

from ...core.principal import bearer, resolve_principal
from ...models.base import now
from ..teams.models import Team, TeamFile, TeamMember
from .counter import RequestCounter, Unavailable
from .models import LimitPolicy


def lock_policy(session):
    if session.get_bind().dialect.name == "sqlite":
        session.execute(update(LimitPolicy).where(LimitPolicy.id == 1).values(id=1))
    return session.scalars(select(LimitPolicy).where(LimitPolicy.id == 1)
                           .with_for_update().execution_options(populate_existing=True)).one()


def before_enqueue(session, user, file, page_numbers):
    """Inside the file CAS transaction, before either quota reservation."""
    from ocr_service.db import Job
    cap = lock_policy(session).policy["queue_capacity"]
    # MySQL REPEATABLE READ: the earlier file lookup may have established an
    # old snapshot. A locking read sees the preceding enqueue's committed job.
    ids = select(Job.id).where(Job.status.in_(("queued", "retry_wait", "running")))
    if len(session.scalars(ids.limit(cap).with_for_update()).all()) >= cap:
        raise HTTPException(429, "OCR 队列已满，请稍后再试", headers={"Retry-After": "5"})


def _check(request, credentials, management):
    try:
        actor = resolve_principal(request, credentials)
    except HTTPException:
        actor = None  # Missing, invalid and revoked tokens share the peer's budget.
    if management and actor and actor.is_admin:
        return None  # Administrators can recover from a low limit or a Redis outage.
    with request.app.state.sessions() as session:
        policy = session.get(LimitPolicy, 1).policy
        if actor:
            budgets = {f"user:{actor.user_id}": policy[f"{actor.role}_rpm"]}
            memberships = select(TeamMember.team_id).where(TeamMember.user_id == actor.user_id)
            for team_id in session.scalars(memberships):
                override = policy["teams"].get(team_id)
                budgets[f"team:{team_id}"] = override["rpm"] if override else policy["team_rpm"]
        else:
            peer = request.client.host if request.client else "unknown"
            budgets = {f"ip:{peer}": policy["anonymous_rpm"]}
    return request.app.state.limit_counter.consume(budgets)


class RateMiddleware:
    """Pure ASGI to avoid buffering streamed files or reading request bodies."""
    def __init__(self, app, prefix):
        self.app = app
        self.prefix = prefix.rstrip("/") + "/"

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] != "http" or scope["method"] == "OPTIONS" or not path.startswith(self.prefix):
            return await self.app(scope, receive, send)
        request = Request(scope)
        try:
            result = await run_in_threadpool(
                _check, request, await bearer(request), path.rstrip("/") == self.prefix + "limits")
        except Unavailable:
            response = JSONResponse({"detail": "共享限流服务暂不可用"}, status_code=503,
                                    headers={"Retry-After": "5"})
            return await response(scope, receive, send)
        if result is None:
            return await self.app(scope, receive, send)
        remaining, seconds = result
        if remaining < 0:
            response = JSONResponse({"detail": "本分钟请求次数已达上限，请稍后再试"}, status_code=429,
                                    headers={"Retry-After": str(seconds), "X-RateLimit-Remaining": "0"})
            return await response(scope, receive, send)

        async def with_budget(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-RateLimit-Remaining"] = str(remaining)
            await send(message)

        await self.app(scope, receive, with_budget)


def install(app, settings):
    counter = RequestCounter(settings.redis_url.strip())
    app.state.limit_counter = counter
    app.add_middleware(RateMiddleware, prefix=settings.api_prefix)
    previous = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        try:
            async with previous(application) as state:
                yield state
        finally:
            counter.close()

    app.router.lifespan_context = lifespan


def overview(session, state):
    teams = session.execute(select(Team.id, Team.name).order_by(Team.name, Team.id)).all()
    policy = session.get(LimitPolicy, 1).policy
    # Deleted teams have no effective override and should not block the next PUT.
    team_ids = {row.id for row in teams}
    overrides = {k: v for k, v in policy["teams"].items() if k in team_ids}
    counts, by_team = Counter(), Counter()
    if state.ocr_mounted:
        from ocr_service.db import Job
        stamp = now()
        query = (select(Job.status, Job.lease_until, TeamFile.team_id)
                 .outerjoin(TeamFile, TeamFile.file_id == Job.file_id)
                 .where(Job.status.in_(("queued", "retry_wait", "running"))))
        for status, lease, team_id in session.execute(query):
            if status == "running":
                if not lease or lease <= stamp:
                    status = "expired"
                elif team_id:
                    by_team[team_id] += 1
            counts[status] += 1
    counter = state.limit_counter
    try:
        stats = counter.snapshot(team_ids)
        backend = counter.backend
    except Unavailable:
        backend, stats = "unavailable", Counter()
    return dict(policy={**policy, "teams": overrides}, backend=backend,
                requests=stats["requests"], rejected=stats["rejected"],
                queued=counts["queued"], retry_wait=counts["retry_wait"],
                running=counts["running"], expired=counts["expired"],
                teams=[dict(id=t.id, name=t.name, running=by_team[t.id],
                            requests=stats[f"team:{t.id}"]) for t in teams])
