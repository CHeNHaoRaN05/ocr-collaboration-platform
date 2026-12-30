"""系统管理员维护角色和绑定，所有登录用户可查询自己的操作权限。"""
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from ...core.database import get_session
from ...core.principal import Principal, current_user, require_admin
from . import service
from .schemas import Assignment, MemberPage, MemberView, Permissions, RoleInput, RoleList, RoleView

router = APIRouter(prefix="/rbac")
DB = Annotated[Session, Depends(get_session)]
Admin = Annotated[Principal, Depends(require_admin)]


@router.get("/me", response_model=Permissions)
def my_permissions(response: Response, session: DB, user: Principal = Depends(current_user)):
    response.headers["Cache-Control"] = "no-store"
    return {"permissions": service.permissions(session, user)}


@router.get("/roles", response_model=RoleList)
def list_roles(session: DB, admin: Admin):
    return service.list_roles(session)


@router.post("/roles", status_code=201, response_model=RoleView)
def create_role(body: RoleInput, session: DB, admin: Admin):
    return service.save_role(session, admin.user_id, body)


@router.put("/roles/{role_id}", response_model=RoleView)
def update_role(role_id: str, body: RoleInput, session: DB, admin: Admin):
    return service.save_role(session, admin.user_id, body, role_id)


@router.delete("/roles/{role_id}", response_model=dict[str, bool])
def delete_role(role_id: str, session: DB, admin: Admin):
    service.delete_role(session, admin.user_id, role_id)
    return {"ok": True}


@router.get("/users", response_model=MemberPage)
def list_users(session: DB, admin: Admin, keyword: str = Query("", max_length=190),
               page: int = Query(1, ge=1, le=1_000_000), page_size: int = Query(20, ge=1, le=100)):
    return service.list_users(session, keyword, page, page_size)


@router.put("/users/{user_id}/roles", response_model=MemberView)
def assign_roles(user_id: str, body: Assignment, session: DB, admin: Admin):
    return service.assign_roles(session, admin.user_id, user_id, body.role_ids)
