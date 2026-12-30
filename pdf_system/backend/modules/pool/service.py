"""A fixed allocation protects its unused portion. Other members share the balance.

The Team row serializes first-time allocation, file admission and OCR admission.
All writers use the caller's transaction and current reads on MySQL.
"""
from collections import defaultdict

from sqlalchemy import case, delete, func, select, update

from ...core.audit import audit
from ...core.errors import conflict, forbidden, not_found, quota_exceeded
from ...models import File, User, current_month
from ..quota.service import reset_date
from ..teams.models import Team, TeamFile, TeamMember
from .models import PoolPolicy, PoolReservation

DEFAULTS = {"monthly_pages": 500, "storage_bytes": 1024 ** 3}
SHARED = {"monthly_pages": None, "storage_bytes": None}


def _read(session, statement, lock):
    return session.execute(statement.with_for_update() if lock else statement)


def _lock_team(session, team_id):
    if session.get_bind().dialect.name == "sqlite":
        session.execute(update(Team).where(Team.id == team_id).values(name=Team.name))
    team = session.get(Team, team_id, with_for_update=True, populate_existing=True)
    if team is None:
        raise not_found()
    return team


def _empty():
    return dict(storage_used=0, pages_used=0, pages_reserved=0)


def _occupied(usage, key):
    if key == "storage_bytes":
        return usage["storage_used"]
    return usage["pages_reserved"] + usage["pages_used"]


class _Pool:
    def __init__(self, session, team_id, month, *, lock=False, resource=None):
        self.month = month
        self.roles = dict(_read(session, select(TeamMember.user_id, TeamMember.role)
                                .where(TeamMember.team_id == team_id), lock).all())
        self.policy = {"": DEFAULTS}
        for uid, pages, size in _read(session, select(
                PoolPolicy.user_id, PoolPolicy.monthly_pages, PoolPolicy.storage_bytes
        ).where(PoolPolicy.team_id == team_id), lock):
            if not uid or uid in self.roles:
                self.policy[uid] = dict(monthly_pages=pages, storage_bytes=size)
        self.usage = defaultdict(_empty)
        if resource != "monthly_pages":
            # Originals in trash remain billable until permanently removed/detached.
            files = select(File.owner_id, func.sum(File.size)).join(
                TeamFile, TeamFile.file_id == File.id
            ).where(TeamFile.team_id == team_id).group_by(File.owner_id)
            for uid, size in _read(session, files, lock):
                self.usage[uid]["storage_used"] = int(size)
        if resource != "storage_bytes":
            r = PoolReservation
            pending = case((r.succeeded.is_(None), r.pages), else_=0)
            jobs = select(r.user_id, func.sum(pending), func.sum(r.succeeded)).where(
                r.team_id == team_id, r.month == month
            ).group_by(r.user_id)
            for uid, reserved, used in _read(session, jobs, lock):
                self.usage[uid].update(pages_reserved=int(reserved), pages_used=int(used or 0))
        self.total = {k: sum(row[k] for row in self.usage.values()) for k in _empty()}

    def free(self, key):
        # Include former members' actual charges, but only current members' allocations.
        balance = self.policy[""][key] - _occupied(self.total, key)
        for uid, policy in self.policy.items():
            if uid and policy[key] is not None:
                balance -= max(0, policy[key] - _occupied(self.usage[uid], key))
        return balance

    def check(self, uid, key, amount):
        if uid not in self.roles:
            raise conflict("文件所有者不是当前团队成员，请先调整团队归属。")
        label, unit = ("存储", "字节") if key == "storage_bytes" else ("本月 OCR", "页")
        limit = self.policy.get(uid, SHARED)[key]
        team_left = self.policy[""][key] - _occupied(self.total, key)
        if amount > team_left:
            raise quota_exceeded(f"团队{label}配额不足，剩余 {max(team_left, 0)} {unit}。")
        left = self.free(key) if limit is None else limit - _occupied(self.usage[uid], key)
        if amount > left:
            scope = "团队共享" if limit is None else "成员"
            raise quota_exceeded(f"{scope}{label}配额不足，剩余 {max(left, 0)} {unit}。")

    def can_manage(self, user):
        return user.is_admin or (user.role != "viewer" and self.roles.get(user.user_id) in {"owner", "admin"})

    def view(self, session, team, user):
        manage = self.can_manage(user)
        if not manage and user.user_id not in self.roles:
            raise not_found()
        ids = self.roles.keys() if manage else [user.user_id]
        names = dict(session.execute(select(User.id, User.display_name).where(User.id.in_(ids))).all())
        free = {k: max(0, self.free(k)) for k in DEFAULTS}

        def usage(uid):
            policy = self.policy.get(uid, SHARED)
            row = self.usage[uid] if uid else self.total

            def remaining(key):
                return free[key] if policy[key] is None else max(0, policy[key] - _occupied(row, key))

            return dict(**policy, **row, pages_remaining=remaining("monthly_pages"),
                        storage_remaining=remaining("storage_bytes"))

        members = [dict(user_id=uid, role=self.roles[uid], display_name=names.get(uid) or uid,
                        **usage(uid)) for uid in sorted(ids, key=lambda u: (u != team.owner_id, names.get(u), u))]
        return dict(team_id=team.id, name=team.name, role=self.roles.get(user.user_id, "admin"),
                    can_manage=manage, can_set_team=user.is_admin, month=self.month,
                    reset_date=reset_date(self.month), team=usage(""), members=members, unallocated=free)


def overview(session, user):
    query = select(Team)
    if not user.is_admin:
        query = query.join(TeamMember).where(TeamMember.user_id == user.user_id)
    month = current_month()
    return {"items": [_Pool(session, team.id, month).view(session, team, user)
                      for team in session.scalars(query.order_by(Team.name, Team.id))]}


def change_limits(session, user, team_id, values, *, member_id=None, reason=""):
    team = _lock_team(session, team_id)
    pool = _Pool(session, team.id, current_month(), lock=True)
    if not user.is_admin and user.user_id not in pool.roles:
        raise not_found()
    if member_id is None:
        if not user.is_admin:
            raise forbidden("仅系统管理员可设置团队上限。")
    else:
        if not pool.can_manage(user):
            raise forbidden("仅团队管理者可分配成员额度。")
        if member_id not in pool.roles:
            raise not_found()
    uid = member_id or ""
    before = pool.policy.get(uid, SHARED)
    if before != values:
        pool.policy[uid] = values
        for key, label in [("monthly_pages", "本月 OCR"), ("storage_bytes", "存储")]:
            if uid and values[key] is not None and values[key] < _occupied(pool.usage[uid], key):
                raise conflict(f"成员{label}上限不能低于已占用量（含预留）。")
            if pool.free(key) < 0:
                raise conflict(f"团队{label}上限不足以覆盖已占用量和固定分配，请先回收额度。")
        if values == SHARED:
            forget_member(session, team.id, uid)
        else:
            session.merge(PoolPolicy(team_id=team.id, user_id=uid, **values))
        audit(session, user.user_id, "member_quota_changed" if uid else "team_quota_changed",
              team.id, member_id=member_id, before=before, after=values, reason=reason.strip())
        session.flush()
    return pool.view(session, team, user)


def forget_member(session, team_id, user_id):
    if user_id:
        session.execute(delete(PoolPolicy).where(PoolPolicy.team_id == team_id, PoolPolicy.user_id == user_id))


def attach(session, team_id, file):
    """Validate only. The teams service inserts the association under the same lock."""
    team = _lock_team(session, team_id)
    linked = session.scalar(select(TeamFile.team_id).where(TeamFile.file_id == file.id).with_for_update())
    if linked != team.id:
        pool = _Pool(session, team.id, current_month(), lock=True, resource="storage_bytes")
        pool.check(file.owner_id, "storage_bytes", file.size)


def reserve_for_file(session, file, month, pages):
    team_id = session.scalar(select(TeamFile.team_id).where(TeamFile.file_id == file.id).with_for_update())
    if team_id is None:
        return None
    _lock_team(session, team_id)
    pool = _Pool(session, team_id, month, lock=True, resource="monthly_pages")
    pool.check(file.owner_id, "monthly_pages", pages)
    session.add(PoolReservation(job_id=file.active_job_id, team_id=team_id, user_id=file.owner_id,
                                month=month, pages=pages))
    session.flush()
    return team_id
