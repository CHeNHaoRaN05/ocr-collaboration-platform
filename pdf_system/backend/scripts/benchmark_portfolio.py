"""Local HTTP concurrency checks on disposable SQLite. See docs/portfolio/benchmark.md."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from io import BytesIO
import json
import math
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, Thread
from time import perf_counter_ns, sleep

import httpx
from PIL import Image
import uvicorn


ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "_local" / "v3-bench"
JOBS = "/ocr/jobs"
QUOTA_ERROR = "E_QUOTA_EXCEEDED"


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def revision():
    def git(*args):
        result = subprocess.run(["git", "-C", str(ROOT), *args], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, encoding="utf-8", errors="replace")
        return result.stdout.strip() if result.returncode == 0 else None

    try:
        status = git("status", "--porcelain")
        return {"version": git("describe", "--tags", "--always"), "sha": git("rev-parse", "HEAD"),
                "dirty": None if status is None else bool(status)}
    except FileNotFoundError:
        return {"version": None, "sha": None, "dirty": None}


@contextmanager
def local_server(folder):
    # Isolate both settings loaders, including any implicit get_settings() calls.
    for key in list(os.environ):
        if key.upper().startswith(("PDF_", "OCR_")):
            del os.environ[key]
    storage = folder / "storage"
    url = "sqlite:///" + (folder / "run.sqlite3").as_posix()
    package = ROOT / "pdf_ocr_module"
    os.environ.update(PDF_DATABASE_URL=url, PDF_STORAGE_DIR=str(storage),
                      PDF_OCR_STORAGE=str(storage), PDF_OCR_ENABLED="true",
                      PDF_OCR_PACKAGE_DIR=str(package), PDF_REDIS_URL="",
                      PDF_JWT_SECRET=secrets.token_hex(32), OCR_DATABASE_URL=url,
                      OCR_STORAGE=str(storage), OCR_DEVICE="cpu", PDF_OCR_DEVICE="cpu")
    sys.path[:0] = [str(ROOT / "pdf_system"), str(package)]
    from backend.core.config import Settings
    from backend.main import create_app
    from backend.models import Base
    from ocr_service.db import Base as OcrBase

    cfg = Settings(_env_file=None)
    check(cfg.database_url == url and cfg.storage_dir == cfg.ocr_storage_dir == storage
          and not getattr(cfg, "redis_url", ""), "unsafe benchmark settings")
    os.environ.update(cfg.ocr_env())
    app = create_app(cfg)
    state = app.state
    check(state.ocr_mounted, "OCR unavailable")
    check(all(str(engine.url) == url for engine in (state.engine, state.ocr_engine)),
          "host and OCR databases must be isolated together")
    Base.metadata.create_all(state.engine)
    OcrBase.metadata.create_all(state.ocr_engine)
    # Keep the already bound socket until Uvicorn accepts it. Never probe a fixed port.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False,
                                               lifespan="on", log_config=None))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = perf_counter_ns() + 60_000_000_000
            while not server.started:
                check(thread.is_alive() and perf_counter_ns() < deadline, "HTTP startup failed")
                sleep(.02)
            with httpx.Client(base_url=f"http://127.0.0.1:{port}/api/v1/",
                              trust_env=False, timeout=60.0) as client:
                health = client.get(f"http://127.0.0.1:{port}/health").raise_for_status().json()
                check(health["ocr_mounted"] and health["database"] == "sqlite", "invalid health")
                yield client, state
        finally:
            server.should_exit = True
            thread.join(65)
            check(not thread.is_alive(), "HTTP shutdown timeout")


def burst(results, name, n, operation, expected, accepted, error_code=None):
    """One synchronized wave. Return responses in input order, even if finish order differs."""
    barrier = Barrier(n, timeout=60)

    def timed(i):
        barrier.wait()
        start = perf_counter_ns()
        try:
            response = operation(i)
        except Exception as exc:
            # Preserve all samples when a worker raises. Its class cannot match an accepted code.
            response = type(exc).__name__
        return start, perf_counter_ns(), response

    with ThreadPoolExecutor(max_workers=n) as pool:
        samples = list(pool.map(timed, range(n)))
    elapsed = (max(end for _, end, _ in samples) - min(start for start, _, _ in samples)) / 1e9
    responses = [r for _, _, r in samples]
    codes = [str(r.status_code) if isinstance(r, httpx.Response) else r for r in responses]
    counts = Counter(codes)
    errors = Counter(r.headers.get("X-Error-Code", "missing") for r in responses
                     if isinstance(r, httpx.Response) and r.status_code >= 400)
    durations = [(end - start) / 1e6 for start, end, _ in samples]
    results.append({"name": name, "requests": n, "counts": dict(counts), "errors": dict(errors),
                    "elapsed_ms": round(elapsed * 1000, 3), "ops_s": round(n / elapsed, 3),
                    "accepted_ops_s": round(counts[accepted] / elapsed, 3),
                    "p95_ms": round(sorted(durations)[math.ceil(.95 * n) - 1], 3),
                    "samples": [{"code": code, "ms": round(ms, 3),
                                 "retry_after": r.headers.get("Retry-After") if isinstance(r, httpx.Response) else None}
                                for code, ms, r in zip(codes, durations, responses)]})
    check(counts == Counter(expected), f"{name}: expected {expected}, got {dict(counts)}")
    if error_code:
        check(errors == {error_code: expected["429"]}, f"{name}: wrong rejection category {errors}")
    return responses


def account(client, state, label, pages=None, storage=None, admin=False):
    from backend.models import QuotaPolicy, User

    data = {"email": f"{label}@example.com", "password": "Aa1" + secrets.token_hex(12)}
    token = client.post("/auth/register", json=data).raise_for_status().json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    uid = client.get("/auth/me", headers=headers).raise_for_status().json()["id"]
    with state.sessions.begin() as session:
        if admin:
            session.get(User, uid).role = "admin"
        if pages is not None or storage is not None:
            session.add(QuotaPolicy(user_id=uid, monthly_pages=pages, storage_bytes=storage))
    if admin:
        token = client.post("/auth/login", json=data).raise_for_status().json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
    return uid, headers


def document(kind):
    buf = BytesIO()
    with Image.new("RGB", (160, 120), "white") as page:
        if kind == "png":
            page.save(buf, "PNG")
        else:
            page.save(buf, "PDF", save_all=True, append_images=[page])
    return buf.getvalue()


def upload(client, headers, i, content, kind="png", path="/files"):
    mime = "image/png" if kind == "png" else "application/pdf"
    return client.post(path, headers=headers, files={"file": (f"sample-{i}.{kind}", content, mime)})


def assert_user(state, uid, jobs, reserved, used, ledger, status):
    from backend.models import QuotaAccount, QuotaLedger, current_month
    from ocr_service.db import File, Job, Page
    from sqlalchemy import select

    month = current_month()
    with state.sessions() as session:
        accounts = session.scalars(select(QuotaAccount).where(QuotaAccount.user_id == uid)).all()
        check([(a.month, a.pages_reserved, a.pages_used) for a in accounts] == [(month, reserved, used)],
              "account mismatch or UTC month boundary")
        entries = session.scalars(select(QuotaLedger).where(QuotaLedger.user_id == uid)).all()
        actual = Counter((e.ref_id, e.reason, e.pages, e.month) for e in entries)
        expected = Counter((job, reason, pages, month) for job in jobs for reason, pages in ledger)
        check(actual == expected, "wrong reservation, settlement or duplicate close marker")
        rows = session.scalars(select(Job).where(Job.owner_id == uid)).all()
        check({j.id: j.file_id for j in rows} == jobs and all(j.status == status for j in rows),
              "unexpected OCR jobs")
        files = session.scalars(select(File).where(File.owner_id == uid)).all()
        active = {f.id: f.active_job_id for f in files if f.active_job_id is not None}
        check(active == ({file_id: job for job, file_id in jobs.items()} if reserved else {}),
              "missing or stale active job")
        pages = session.scalars(select(Page).where(Page.job_id.in_(list(jobs)))).all()
        page_count = dict(ledger)["reserve"]
        check(Counter(p.job_id for p in pages) == Counter({job: page_count for job in jobs}),
              "page count mismatch")
        check(sum(p.status == "succeeded" for p in pages) == used, "saved page count mismatch")


def individual(client, state, n, results, evidence):
    from ocr_service.queue import claim, save_page

    png = document("png")
    slots = n // 2
    size = slots * len(png)
    _, h = account(client, state, "storage", storage=size)
    rows = burst(results, "storage", n, lambda i: upload(client, h, i, png),
                 {"201": slots, "429": n - slots}, "201", QUOTA_ERROR)
    overview = client.get("/quota/overview", headers=h).raise_for_status().json()
    files = list((state.settings.storage_dir / "uploads").glob("*.bin"))
    check(overview["files"] == len(files) == slots and overview["storage_bytes"] == size
          and overview["storage_remaining"] == 0 and all(f.read_bytes() == png for f in files)
          and len({r.json()["id"] for r in rows if r.status_code == 201}) == slots,
          "storage total, bytes on disk or file count mismatch")
    evidence["storage"] = {"limit_bytes": size, "retained": slots, "file_bytes": len(png)}

    uid, h = account(client, state, "pages", pages=2)
    pdf = document("pdf")
    ids = [upload(client, h, i, pdf, "pdf").raise_for_status().json()["id"] for i in range(n)]
    check(len(set(ids)) == n, "input files must be distinct")
    rows = burst(results, "enqueue", n,
                 lambda i: client.post(JOBS, headers=h, json={"file_id": ids[i]}),
                 {"202": 1, "429": n - 1}, "202", QUOTA_ERROR)
    jobs = {r.json()["id"]: ids[i] for i, r in enumerate(rows) if r.status_code == 202}
    job = next(iter(jobs))
    assert_user(state, uid, jobs, 2, 0, [("reserve", 2)], "queued")

    leases = []

    def compete(_):
        lease = claim(state.ocr_sessions, state.ocr_settings)
        if lease:
            leases.append(lease)
            return "claimed"
        return "idle"

    burst(results, "claim", n, compete, {"claimed": 1, "idle": n - 1}, "claimed")
    check(leases[0][0] == job and save_page(state.ocr_sessions, *leases[0], 1, result={"text": "sample"}),
          "cannot save the first page with the winning lease")
    burst(results, "cancel", n, lambda _: client.post(f"{JOBS}/{job}/cancel", headers=h),
          {"200": 1, "409": n - 1}, "200")
    check(not save_page(state.ocr_sessions, *leases[0], 2, result={"text": "late"}),
          "cancelled lease wrote a late result")
    repeats = burst(results, "settle", n,
                    lambda _: client.post(f"/ocr-host/jobs/{job}/settle", headers=h),
                    {"200": n}, "200")
    for response in repeats:
        body = response.json()
        check(body["job_id"] == job and body["settled"] is False and
              (body["reserved_pages"], body["succeeded_pages"]) == (2, 1), "duplicate settlement")
    assert_user(state, uid, jobs, 0, 1, [("reserve", 2), ("settle_reserve", -1),
                ("settle_used", 1), ("release", -1), ("job_close", 1)], "cancelled")
    quota = client.get("/quota", headers=h).raise_for_status().json()
    check((quota["pages_used"], quota["pages_reserved"], quota["pages_remaining"]) == (1, 0, 1),
          "quota API disagrees with ledger")
    evidence["individual"] = {"pages_reserved_at_peak": 2, "pages_used": 1, "pages_released": 1,
                              "reserved_final": 0, "close_markers": 1, "late_write_rejected": True}


def teams(client, state, n, results, evidence, admin):
    from backend.models import current_month
    from backend.modules.pool.models import PoolReservation
    from sqlalchemy import select

    capacity = n // 4
    teams = []
    png = document("png")
    for index in range(2):
        uid, h = account(client, state, f"owner-{index}", pages=n)
        tid = client.post("/teams", headers=h, json={"name": f"Team {index}"}).raise_for_status().json()["id"]
        client.put(f"/team-quota/{tid}", headers=admin, json={
            "monthly_pages": capacity, "storage_bytes": 1024 ** 3,
            "reason": "Isolated concurrent benchmark",
        }).raise_for_status()
        files = [upload(client, h, i, png, path=f"/teams/{tid}/upload").raise_for_status().json()["id"]
                 for i in range(n // 2)]
        teams.append((uid, h, tid, files))

    def submit(i):
        _, headers, _, files = teams[i % 2]
        return client.post(JOBS, headers=headers, json={"file_id": files[i // 2]})

    rows = burst(results, "team_enqueue", n, submit,
                 {"202": 2 * capacity, "429": n - 2 * capacity}, "202", QUOTA_ERROR)
    winners = []
    for i, (uid, h, tid, files) in enumerate(teams):
        jobs = {r.json()["id"]: fid for r, fid in zip(rows[i::2], files) if r.status_code == 202}
        check(len(jobs) == capacity, "one team consumed the other's capacity")
        winners.append((uid, h, tid, jobs))
        assert_user(state, uid, jobs, capacity, 0, [("reserve", 1)], "queued")

    def check_pools(succeeded):
        with state.sessions() as session:
            entries = session.scalars(select(PoolReservation)).all()
            actual = {r.job_id: (r.team_id, r.user_id, r.month, r.pages, r.succeeded) for r in entries}
            expected = {job: (tid, uid, current_month(), 1, succeeded)
                        for uid, _, tid, jobs in winners for job in jobs}
            check(actual == expected, "team reservation ownership or settlement mismatch")

    check_pools(None)
    for uid, headers, _, jobs in winners:
        for job in jobs:
            client.post(f"{JOBS}/{job}/cancel", headers=headers).raise_for_status()
        assert_user(state, uid, jobs, 0, 0, [("reserve", 1), ("release", -1), ("job_close", 0)],
                    "cancelled")
    check_pools(0)
    evidence["teams"] = {"per_team_limit": capacity, "accepted": [len(row[3]) for row in winners],
                         "reserved_final": 0, "used_final": 0}


def queue_capacity(client, state, n, results, evidence, admin):
    cap = n // 2
    uid, h = account(client, state, "queue", pages=n)
    png = document("png")
    files = [upload(client, h, i, png).raise_for_status().json()["id"] for i in range(n)]
    settings = client.put("/limits", headers=admin, json={"queue_capacity": cap}).raise_for_status().json()
    check(settings["backend"] == "local" and settings["policy"]["queue_capacity"] == cap,
          "wrong request counter or queue limit")
    rows = burst(results, "queue_capacity", n,
                 lambda i: client.post(JOBS, headers=h, json={"file_id": files[i]}),
                 {"202": cap, "429": n - cap}, "202")
    for r in rows:
        if r.status_code == 429:
            check(r.headers.get("Retry-After") == "5" and int(r.headers["X-RateLimit-Remaining"]) > 0
                  and r.headers.get("X-Error-Code") != QUOTA_ERROR, "expected queue capacity rejection")
    jobs = {r.json()["id"]: fid for r, fid in zip(rows, files) if r.status_code == 202}
    check(len(jobs) == cap, "duplicate admitted jobs")
    assert_user(state, uid, jobs, cap, 0, [("reserve", 1)], "queued")
    monitor = client.get("/limits", headers=admin).raise_for_status().json()
    check(monitor["queued"] == cap, "queue occupancy mismatch")
    for job in jobs:
        client.post(f"{JOBS}/{job}/cancel", headers=h).raise_for_status()
    assert_user(state, uid, jobs, 0, 0, [("reserve", 1), ("release", -1), ("job_close", 0)],
                "cancelled")
    monitor = client.get("/limits", headers=admin).raise_for_status().json()
    check(all(monitor[k] == 0 for k in ("queued", "running", "expired", "retry_wait")),
          "queue did not drain")
    evidence["queue"] = {"capacity": cap, "rejected_full": n - cap, "pending_final": 0}


def final_audit(state):
    from backend.modules.ledger.service import reconcile
    from ocr_service.db import File, Job, Page
    from sqlalchemy import func, select

    with state.sessions() as session:
        check(not session.scalar(select(func.count()).select_from(File).where(File.active_job_id.is_not(None))),
              "stale job reference")
        check(not session.scalar(select(func.count()).select_from(Page).outerjoin(Job).where(Job.id.is_(None))),
              "orphan OCR page")
    result = reconcile(state.sessions)
    check(result["ocr_available"] and result["open"] == 0 and result["created"] == 0,
          "reconciliation unavailable or raised alerts")
    return result


def aggregate(rounds):
    """Pool observations, not percentiles or per-round throughput ratios."""
    summary = {}
    for name in (p["name"] for p in rounds[0]["phases"]):
        phases = [p for row in rounds for p in row["phases"] if p["name"] == name]
        elapsed = sum(p["elapsed_ms"] for p in phases) / 1000
        samples = [s for p in phases for s in p["samples"]]
        durations = sorted(s["ms"] for s in samples)
        codes = Counter(s["code"] for s in samples)
        accepted = sum(count for code, count in codes.items() if code.startswith("2") or code == "claimed")
        summary[name] = {"requests": len(samples), "counts": dict(codes),
                         "elapsed_ms": round(elapsed * 1000, 3),
                         "ops_s": round(len(samples) / elapsed, 3),
                         "accepted_ops_s": round(accepted / elapsed, 3),
                         "p95_ms": durations[math.ceil(.95 * len(samples)) - 1]}
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=8, choices=range(4, 17, 2))
    parser.add_argument("--rounds", type=int, default=1, choices=range(1, 11))
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    path = OUT / f"run-{now:%Y%m%dT%H%M%SZ}-{secrets.token_hex(4)}.json"
    report = {"source": revision(), "started_utc": now.isoformat(), "parameters": vars(args),
              "python": sys.version.split()[0], "sqlite": sqlite3.sqlite_version,
              "server": "uvicorn-loopback", "rounds": [], "passed": False}
    try:
        for i in range(args.rounds):
            result = {"round": i + 1, "phases": [], "checks": {}, "passed": False}
            report["rounds"].append(result)
            with TemporaryDirectory(prefix="bench-", dir=OUT) as folder:
                with local_server(Path(folder)) as (client, state):
                    phases, checks = result["phases"], result["checks"]
                    individual(client, state, args.workers, phases, checks)
                    _, admin = account(client, state, "admin", admin=True)
                    teams(client, state, args.workers, phases, checks, admin)
                    queue_capacity(client, state, args.workers, phases, checks, admin)
                    result["checks"]["reconcile"] = final_audit(state)
            result["passed"] = True
            for phase in result["phases"]:
                print(f"round={i+1} {phase['name']} {phase['counts']} "
                      f"{phase['ops_s']} ops/s p95={phase['p95_ms']} ms")
        report["summary"] = aggregate(report["rounds"])
        report["passed"] = True
    except Exception as exc:
        report["error"] = str(exc) if isinstance(exc, AssertionError) else type(exc).__name__
        raise
    finally:
        report["finished_utc"] = datetime.now(timezone.utc).isoformat()
        path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Report: {path}")


if __name__ == "__main__":
    main()
