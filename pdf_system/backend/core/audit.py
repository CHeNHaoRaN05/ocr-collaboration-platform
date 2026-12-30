"""操作日志（负责人：甲；各线调用）。"""
from ..models import AuditLog, now


def audit(session, actor_id: str, action: str, resource_id: str, **detail) -> None:
    # actor_id 标识操作者，resource_id 标识该动作涉及的对象；具体对象类型由 action 决定。
    # 例如改角色时前者是管理员、后者是目标用户，role 作为额外字段存进 detail。
    # 这里只把事件加入调用方的数据库会话，由外层和对应的业务写入一起提交。
    session.add(AuditLog(actor_id=actor_id, action=action, resource_id=resource_id, detail=detail))
