"""按预留月份重算个人账。任务结束标记、校正标记均不改变占用。"""
from collections import Counter, defaultdict
from datetime import timedelta
from hashlib import sha256
import json

from sqlalchemy import DateTime, column, inspect, select, table

from ...models import now
from .models import LedgerAlert

# 不依赖 OCR Python 包，也不向宿主的 Base.metadata 注册外部表。
JOBS = table("ocr_jobs", column("id"), column("owner_id"), column("status"),
             column("finished_at", DateTime))
TERMINAL = {"succeeded", "partial_success", "failed", "cancelled"}
RESERVED = {"reserve", "settle_reserve", "release"}
KINDS = RESERVED | {"settle_used", "job_close"}


def has_jobs(session):
    return inspect(session.connection()).has_table("ocr_jobs")


def jobs_for(session, refs, *, available=None):
    if not refs or not (has_jobs(session) if available is None else available):
        return {}
    refs = list(refs)
    tasks = {}
    for start in range(0, len(refs), 500):
        stmt = select(JOBS).where(JOBS.c.id.in_(refs[start:start + 500]))
        tasks.update((r.id, r) for r in session.execute(stmt))
    return tasks


def _digest(*values):
    return sha256(json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _reservation_issue(rows, task, available, legacy, stamp):
    amounts = Counter()
    for r in rows:
        amounts[r.reason] += r.pages
        if (r.reason not in KINDS or (r.reason == "job_close" and r.pages < 0)
                or (r.reason in {"reserve", "settle_used"} and r.pages <= 0)
                or (r.reason in {"settle_reserve", "release"} and r.pages >= 0)):
            return "存在未知流水类型或错误的页数方向，请核查原始记录"
    net = sum(amounts[k] for k in RESERVED)
    if amounts["settle_reserve"] + amounts["settle_used"] != 0:
        return "预留转出与已用转入页数不一致"
    if "job_close" in amounts and amounts["job_close"] != amounts["settle_used"]:
        return "任务结束标记与已用页数不一致"
    # 旧版入队未写 ref_id，结算仍带任务 ID，不逐条猜测其配对关系。
    if "reserve" not in amounts and legacy:
        return None
    if net < 0:
        return f"结算和退还超过任务预留 {-net} 页"
    if net > 0 and "job_close" in amounts:
        return f"任务已关账，仍预留 {net} 页"
    if not net:
        return None
    if available and task is None:
        return f"找不到对应任务，仍预留 {net} 页"
    if task is not None:
        if task.owner_id != rows[0].user_id:
            return f"任务与预留账户不匹配，涉及 {net} 页"
        if task.status in TERMINAL:
            # 留出两轮常规终态补结时间，不与 worker 抢结算。
            if not task.finished_at or stamp - task.finished_at >= timedelta(minutes=2):
                return f"任务已结束但未关账，仍预留 {net} 页"
            return None
    if stamp - min(r.created_at for r in rows) >= timedelta(days=1):
        return f"预留已超过 24 小时，仍有 {net} 页待核查"
    return None


def analyze(user_id, month, account, rows, tasks, available):
    """返回候选告警和由原始流水算出的目标值。对账和人工校正复用同一口径。"""
    alerts = []
    stamp = now()
    groups = defaultdict(list)
    reserved = used = 0

    def report(kind, message, evidence, ref=None, safe=False):
        key = _digest(user_id, month, kind, ref, message, safe, evidence)
        alerts.append(LedgerAlert(active_key=key, user_id=user_id, month=month, ref_id=ref,
                                  kind=kind, message=message, can_compensate=safe))

    for r in rows:
        if r.reason == "compensate" and r.pages == 0:
            continue
        if r.reason in RESERVED:
            reserved += r.pages
        elif r.reason == "settle_used":
            used += r.pages
        groups[r.ref_id].append(r)

    legacy = groups.pop(None, [])
    # 只有完整闭合且有来源的账可直接回填。缺少流水不等于零用量。
    complete = bool(groups) and not legacy
    legacy_net = sum(r.pages for r in legacy if r.reason in RESERVED)
    for ref, events in groups.items():
        counts = Counter(r.reason for r in events)
        duplicates = sorted(k for k, n in counts.items() if n > 1)
        ids = sorted(r.id for r in events)
        if duplicates:
            report("duplicate", "同一任务存在重复流水（" + "、".join(duplicates) + "）", ids, ref)
        issue = _reservation_issue(events, tasks.get(ref), available, bool(legacy), stamp)
        if issue:
            report("reservation", issue, ids, ref)
        if "reserve" not in counts:
            legacy_net += sum(r.pages for r in events if r.reason in RESERVED)
        if "reserve" not in counts or "job_close" not in counts:
            complete = False

    if legacy and legacy_net:
        report("reservation", f"未关联任务的预留净额为 {legacy_net} 页，请核查历史记录",
               sorted(r.id for r in legacy))

    actual = (account.pages_reserved, account.pages_used) if account else (0, 0)
    target = (reserved, used)
    if actual != target:
        safe = (account is not None and complete and not alerts and reserved == 0
                and 0 <= used <= 2**31 - 1)
        detail = f"账户预留 {actual[0]} 页、已用 {actual[1]} 页，流水预留 {reserved} 页、已用 {used} 页"
        evidence = sorted((r.id, r.ref_id, r.reason, r.pages) for r in rows)
        report("balance", detail, evidence, safe=safe)
    return alerts, target
