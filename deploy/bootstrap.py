"""Compose-only launcher. Sensitive values stay in named volumes, never in YAML."""

import json
import logging
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile
import time
from urllib.request import urlopen

RUN = Path("/run")
ROLES = {"admin": "演示管理员", "user": "演示用户", "viewer": "演示查看者"}


def write_once(path: Path, value: str) -> None:
    """Install a complete value without overwriting existing credentials."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as stream:
        temp = Path(stream.name)
        stream.write(value)
    try:
        # MySQL and Redis switch UIDs. Only consumers mount each individual volume.
        if os.name == "posix":
            temp.chmod(0o444)
        try:
            os.link(temp, path)
        except FileExistsError:
            if path.read_text() != value:
                raise ValueError(f"Inconsistent credential file: {path.name}") from None
    finally:
        temp.unlink(missing_ok=True)


def token(path: Path) -> str:
    if not path.exists():
        write_once(path, secrets.token_hex(32))
    value = path.read_text()
    if not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError(f"Invalid credential file: {path.name}")
    return value


def provision(base: Path) -> None:
    app = base / "app-keys"
    db = base / "db-keys"
    token(db / "root")
    token(app / "jwt")
    write_once(db / "password", token(app / "mysql"))
    write_once(base / "redis-keys/redis.conf", "requirepass " + token(app / "redis") + "\n")
    for role in ROLES:
        token(base / "accounts" / role)
    print("Demo keys and initial passwords provisioned.")


def credentials(base: Path):
    for role in ROLES:
        yield role, f"{role}@demo.example", (base / "accounts" / role).read_text()


def configure(base: Path) -> None:
    app = base / "app-keys"
    mysql = (app / "mysql").read_text()
    redis = (app / "redis").read_text()
    os.environ.update(
        PDF_DATABASE_URL=f"mysql+pymysql://pdf_app:{mysql}@mysql:3306/pdf_demo?charset=utf8mb4",
        PDF_REDIS_URL=f"redis://:{redis}@redis:6379/0",
        PDF_JWT_SECRET=(app / "jwt").read_text(),
    )
    from backend.core.config import get_settings, validate
    settings = get_settings()
    validate(settings)
    os.environ.update(settings.ocr_env())


def initialize() -> None:
    from redis import Redis
    from sqlalchemy import select
    from backend.core.config import get_settings
    from backend.core.database import build_engine, build_session_factory
    from backend.core.security import hash_password
    from backend.models import User
    from backend.scripts.init_db import main as init_db

    settings = get_settings()
    with Redis.from_url(settings.redis_url, socket_connect_timeout=5, socket_timeout=5) as client:
        if not client.ping():
            raise RuntimeError("Redis unavailable")
    if not (settings.ocr_package_dir / "ocr_service").is_dir():
        raise RuntimeError("Missing OCR module")
    init_db()
    engine = build_engine(settings)
    try:
        with build_session_factory(engine).begin() as session:
            for role, email, password in credentials(RUN):
                if session.scalar(select(User.id).where(User.email == email)) is None:
                    session.add(User(email=email, role=role, display_name=ROLES[role],
                                     password_hash=hash_password(password)))
    finally:
        engine.dispose()
    print("Demo accounts initialized. Existing accounts were left unchanged.")


def run_worker() -> None:
    from ocr_service.backend import PaddleBackend
    from ocr_service.config import Settings
    from ocr_service.db import database
    from ocr_service.worker import Worker

    ready = Path("/tmp/ocr-ready")
    ready.unlink(missing_ok=True)
    logging.basicConfig(level=logging.INFO)
    cfg = Settings()
    engine, sessions = database(cfg)
    try:
        backend = PaddleBackend(cfg)
        backend.warmup()
        worker = Worker(cfg, sessions, backend)
        print(f"OCR ready: {backend.device}", flush=True)
        ready.touch()
        while True:
            if not worker.run_once():
                time.sleep(2)
    finally:
        ready.unlink(missing_ok=True)
        engine.dispose()


def check_api() -> None:
    with urlopen("http://127.0.0.1:8000/health", timeout=3) as response:
        data = json.load(response)
    if data.get("status") != "ok" or data.get("ocr_mounted") is not True or data.get("database") != "mysql+pymysql":
        raise RuntimeError("API did not load the expected OCR/MySQL configuration")


def main(action: str) -> None:
    if action == "secrets":
        provision(RUN)
    elif action == "accounts":
        for role, email, password in credentials(RUN):
            print(role, email, password)
    elif action == "check-api":
        check_api()
    elif action == "smoke":
        from smoke import verify
        verify(credentials(RUN))
    elif action in {"api", "worker", "init"}:
        configure(RUN)
        if action == "init":
            initialize()
        elif action == "worker":
            run_worker()
        else:
            os.execl(sys.executable, sys.executable, "-m", "uvicorn", "backend.main:create_app",
                     "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log")
    else:
        raise SystemExit("Unknown deployment action")


if __name__ == "__main__":
    main(sys.argv[1])
