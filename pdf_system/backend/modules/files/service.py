"""文件落盘、列表、标签与删除（负责人：乙）。

与丙的耦合点（契约 C2/C5）：
  · 上传成功后调用 ocr.bridge.ensure_ocr_file 写 ocr_files 镜像；
  · 软删除调用 ocr.lifecycle.cancel_tasks（保留数据，可还原）；
  · 彻底删除调用 ocr.lifecycle.purge_file（清理任务、页 PNG、全文索引）。
OCR 模块未挂载时这些调用自动降级为 no-op，乙的代码不依赖 Paddle 环境。
"""
from pathlib import Path
import errno
import unicodedata

from fastapi import UploadFile, HTTPException
from sqlalchemy import delete, select, update as sql_update

from ...core.audit import audit
from ...core.errors import bad_request, not_found
from ...core.media import MediaError, inspect_media, save_upload
from ...core.principal import Principal, authorize_file, require_action, visible_files
from ...models import File, Tag, User, now, uid
from ..quota.service import check_storage


def normalize_folder(value: str) -> str:
    parts = [part.strip() for part in value.replace("\\", "/").split("/") if part.strip()]
    if len(parts) > 5 or any(p in {".", ".."} for p in parts):
        raise bad_request("分类最多5级，且不能包含 . 或 ..")
    result = "/" + "/".join(parts)
    if len(result) > 255:
        raise bad_request("分类路径过长")
    return result


def normalize_tags(values: list[str]) -> list[str]:
    result = list(dict.fromkeys(v.strip() for v in values if v.strip()))
    if len(result) > 20 or any(len(v) > 64 for v in result):
        raise bad_request("最多20个标签，每个不超过64字符")
    return result


def safe_name(value: str) -> str:
    name = value.replace("\\", "/").split("/")[-1].strip()
    name = "".join(c for c in name if not unicodedata.category(c).startswith("C")).strip()
    if not name or name in {".", ".."}:
        raise bad_request("文件名不能为空")
    suffix = Path(name).suffix[:20]
    stem = (name[:-len(suffix)] if suffix else name).rstrip()
    if not stem:
        raise bad_request("文件名不能为空")
    return stem[:255-len(suffix)].rstrip() + suffix


def pdf_name(value: str) -> str:
    return safe_name(value if value.lower().endswith(".pdf") else value + ".pdf")


def lock_names(session, owner_id: str) -> None:
    # A real UPDATE acquires SQLite's writer lock and a MySQL user-row lock.
    # The lock is held by this transaction until commit/rollback, including other processes.
    session.execute(sql_update(User).where(User.id == owner_id).values(token_version=User.token_version),
                    execution_options={"synchronize_session": False})


def available_name(session, owner_id: str, value: str, exclude_id: str | None = None) -> str:
    name = safe_name(value)
    query = select(File.name).where(File.owner_id == owner_id, File.deleted_at.is_(None))
    if exclude_id:
        query = query.where(File.id != exclude_id)
    names = set(session.scalars(query))
    suffix = Path(name).suffix
    stem = name[:-len(suffix)] if suffix else name
    index = 1
    while name in names:
        tail = f"({index}){suffix}"
        name = stem[:255-len(tail)] + tail
        index += 1
    return name


def _tags_of(session, owner_id: str, names: list[str]) -> list[Tag]:
    result = []
    for raw in normalize_tags(names):
        name = raw.strip()
        if not name or len(name) > 64:
            continue
        tag = session.scalar(select(Tag).where(Tag.owner_id == owner_id, Tag.name == name))
        if tag is None:
            tag = Tag(owner_id=owner_id, name=name)
            session.add(tag)
            session.flush()
        result.append(tag)
    return result


def upload(session, settings, user: Principal, upload_file: UploadFile) -> File:
    require_action(session, user, "upload")
    safe_name(upload_file.filename or "document")
    ident = uid()
    key = f"uploads/{ident}.bin"
    try:
        size, digest = save_upload(storage=settings.storage_dir, key=key, stream=upload_file.file,
                                   max_upload_bytes=settings.max_upload_bytes)
        media_type, page_count = inspect_media(settings.storage_dir / key,
                                               max_pages=settings.max_pages, max_pixels=settings.max_pixels)
    except (MediaError, OSError) as exc:
        (settings.storage_dir / key).unlink(missing_ok=True)
        if isinstance(exc, OSError):
            if exc.errno == errno.ENOSPC:
                raise HTTPException(507, "存储空间不足") from exc
            raise
        raise bad_request(str(exc))
    try:
        lock_names(session, user.user_id)
        check_storage(session, user.user_id, settings, size)
        raw_name = available_name(session, user.user_id, upload_file.filename or "document")
    except Exception:
        (settings.storage_dir / key).unlink(missing_ok=True)
        raise
    record = File(id=ident, owner_id=user.user_id, name=raw_name, storage_key=key, media_type=media_type,
                  sha256=digest, size=size, page_count=page_count)
    try:
        session.add(record)
        session.flush()
        audit(session, user.user_id, "file_uploaded", ident, bytes=size, pages=page_count)
        _sync_ocr_file(session, record)
    except Exception:
        (settings.storage_dir / key).unlink(missing_ok=True)
        raise
    return record


def _sync_ocr_file(session, record: File) -> None:
    """写 OCR 适配层镜像（契约 C2）。OCR 未挂载时静默跳过。"""
    try:
        from ..ocr.bridge import ensure_ocr_file, is_ready
    except ImportError:
        return
    if not is_ready():
        return
    ensure_ocr_file(session, record)


def get(session, file_id: str, user: Principal) -> File:
    return authorize_file(session, file_id, user, "view")


def listing(session, user: Principal, *, folder: str | None, tag: str | None, q: str | None,
            limit: int, offset: int) -> list[File]:
    require_action(session, user, "view")
    statement = visible_files(select(File), user)
    if folder:
        statement = statement.where(File.folder == folder)
    if tag:
        statement = statement.where(File.tags.any(Tag.name == tag))
    if q:
        statement = statement.where(File.name.contains(q, autoescape=True))
    statement = statement.order_by(File.created_at.desc(), File.id).limit(limit).offset(offset)
    return list(session.scalars(statement).unique().all())


def update(session, file_id: str, user: Principal, *, name=None, folder=None, tags=None) -> File:
    record = authorize_file(session, file_id, user, "edit")
    if name is not None:
        lock_names(session, record.owner_id)
        record.name = available_name(session, record.owner_id, name, exclude_id=file_id)
    if folder is not None:
        record.folder = normalize_folder(folder)
    if tags is not None:
        record.tags = _tags_of(session, record.owner_id, tags)
    audit(session, user.user_id, "file_updated", file_id)
    _sync_ocr_file(session, record)
    return record


def _private_for_write(session, file_id: str, user: Principal) -> File:
    """仅所有者或管理员能操作回收站。先锁主文件，再操作关联 OCR 任务。"""
    conditions = [File.id == file_id]
    if not user.is_admin:
        conditions.append(File.owner_id == user.user_id)
    if session.get_bind().dialect.name == "sqlite":
        session.execute(sql_update(File).where(*conditions).values(id=File.id),
                        execution_options={"synchronize_session": False})
    record = session.scalar(select(File).where(*conditions).with_for_update()
                            .execution_options(populate_existing=True))
    if record is None:
        raise not_found()
    require_action(session, user, "view")
    require_action(session, user, "edit")
    return record


def soft_delete(session, file_id: str, user: Principal) -> File:
    """移入回收站：先取消未完成的 OCR 任务，数据与结果保留。"""
    record = _private_for_write(session, file_id, user)
    if record.deleted_at is not None:
        raise not_found()
    record.deleted_at = now()
    _cancel_ocr(session, file_id)
    audit(session, user.user_id, "file_trashed", file_id)
    return record


def restore(session, file_id: str, user: Principal) -> File:
    record = _private_for_write(session, file_id, user)
    if record.deleted_at is None:
        raise not_found()
    lock_names(session, record.owner_id)
    record.name = available_name(session, record.owner_id, record.name, exclude_id=file_id)
    record.deleted_at = None
    _sync_ocr_file(session, record)
    audit(session, user.user_id, "file_restored", file_id)
    return record


def purge(session, settings, file_id: str, user: Principal) -> None:
    """彻底删除：OCR 侧任务/页图/索引一并清理（契约 C5）。"""
    from ..acl.models import FileGrant
    from ..teams.models import TeamFile

    record = _private_for_write(session, file_id, user)
    _purge_ocr(session, settings, file_id)
    # SQLite 可能没有启用外键级联，关联行与原文件在同一个事务内清理。
    session.execute(delete(TeamFile).where(TeamFile.file_id == file_id))
    session.execute(delete(FileGrant).where(FileGrant.file_id == file_id))
    from ...core.media import safe_path
    from ...core.file_cleanup import after_commit_remove
    after_commit_remove(session, safe_path(settings.storage_dir, record.storage_key))
    session.delete(record)
    audit(session, user.user_id, "file_purged", file_id)


def _guard_offline_jobs(session, file_id: str) -> None:
    """Keep jobs and reservations recoverable if the host restarted without OCR."""
    from sqlalchemy import inspect, text
    if inspect(session.connection()).has_table("ocr_jobs"):
        job = session.scalar(text("SELECT id FROM ocr_jobs WHERE file_id = :fid LIMIT 1"), {"fid": file_id})
        if job:
            raise HTTPException(503, "该文件有关联识别任务，请恢复 OCR 服务后再删除。")


def _cancel_ocr(session, file_id: str) -> None:
    try:
        from ..ocr.bridge import is_ready
        from ..ocr.lifecycle import cancel_tasks
    except ImportError:
        return _guard_offline_jobs(session, file_id)
    if not is_ready():
        return _guard_offline_jobs(session, file_id)
    cancel_tasks(session, file_id)


def _purge_ocr(session, settings, file_id: str) -> None:
    try:
        from ..ocr.bridge import is_ready
        from ..ocr.lifecycle import purge_file
    except ImportError:
        return _guard_offline_jobs(session, file_id)
    if not is_ready():
        return _guard_offline_jobs(session, file_id)
    purge_file(session, settings, file_id)


def folders(session, user: Principal) -> list[str]:
    require_action(session, user, "view")
    statement = select(File.folder).where(File.deleted_at.is_(None))
    if not user.is_admin:
        statement = statement.where(File.owner_id == user.user_id)
    return sorted({row for row in session.scalars(statement.distinct()) if row})


def tags(session, user: Principal) -> list[str]:
    require_action(session, user, "view")
    statement = select(Tag.name).where(Tag.owner_id == user.user_id)
    return sorted(session.scalars(statement))


def page_sizes(session, settings, file_id: str, user: Principal) -> list[dict]:
    """阅读器契约 C4：返回每页点阵尺寸与内置旋转，供覆盖层换算。"""
    import pypdfium2 as pdfium
    record = authorize_file(session, file_id, user, "view")
    if record.media_type != "application/pdf":
        raise bad_request("仅 PDF 支持分页尺寸")
    from ...core.media import PDFIUM_LOCK
    with PDFIUM_LOCK, pdfium.PdfDocument(str(settings.storage_dir / record.storage_key)) as pdf:
        # pypdfium2 >= 4 起 PdfPage 只有 get_rotation()，没有 .rotation 属性
        return [{"page_no": i + 1, "width_pt": float(pdf[i].get_size()[0]), "height_pt": float(pdf[i].get_size()[1]),
                 "rotation": int(pdf[i].get_rotation())} for i in range(len(pdf))]
