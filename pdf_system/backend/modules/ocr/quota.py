"""C3: reserve in enqueue transaction, settle on the server at terminal state."""
from sqlalchemy import select
from ...models import QuotaLedger
from ..pool.service import reserve_for_file
from ..quota.service import limits, reserve

CLOSE_REASON = "job_close"


def make_before_enqueue(settings):
    def before_enqueue(session, user, file, page_numbers):
        from ..limits.service import before_enqueue as check_queue
        check_queue(session, user, file, page_numbers)
        policy = limits(session, file.owner_id, settings, lock=True)
        reserve(session, file.owner_id, len(page_numbers), ref_id=file.active_job_id,
                limit=policy["monthly_pages"])
        month = session.scalar(select(QuotaLedger.month).where(
            QuotaLedger.ref_id == file.active_job_id, QuotaLedger.reason == "reserve"))
        reservation = {"month": month, "pages": len(page_numbers)}
        team_id = reserve_for_file(session, file, month, len(page_numbers))
        if team_id is not None:
            reservation["team_id"] = team_id
        session.info["ocr_reservation"] = reservation
    return before_enqueue


def settle_job(session, job_id, owner_id, *, reserved_pages, succeeded_pages):
    from ocr_service.accounting import settle_terminal
    from ocr_service.db import Job
    from ocr_service.locking import locked_row
    job = locked_row(session, Job, Job.id == job_id, Job.owner_id == owner_id)
    if job is None:
        return False
    return settle_terminal(session, job)


def release_job(session, job_id, owner_id, *, pages):
    return settle_job(session, job_id, owner_id, reserved_pages=pages, succeeded_pages=0)
