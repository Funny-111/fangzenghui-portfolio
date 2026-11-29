"""F4 关键业务操作日志（audit_log）

记录：谁、什么时候、对哪个业务对象、做了什么、操作前后/结果、成功还是失败。
写入失败不阻断业务操作（日志尽力而为，异常直接吞掉）。
"""
from __future__ import annotations

from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import db
from .orm import AuditLog


def current_actor() -> tuple[str, str]:
    """当前操作者 (username, role)；非请求上下文/未登录 → ('system', '')"""
    try:
        from flask import has_request_context, session

        if has_request_context():
            user = session.get("user")
            if isinstance(user, dict) and user.get("username"):
                return str(user["username"]), str(user.get("role") or "")
    except Exception:  # noqa: BLE001  # 日志不因会话异常影响业务
        pass
    return "system", ""


def log_action(
    session: Session,
    action: str,
    object_type: str = "",
    object_id: Any = "",
    detail: Optional[dict] = None,
    ok: bool = True,
    reason: str = "",
) -> Optional[int]:
    """写一条操作日志，返回 audit id；失败返回 None（不阻断业务）"""
    try:
        username, role = current_actor()
        obj = AuditLog(
            created_at=db.now_str(),
            username=username,
            role=role,
            action=action,
            object_type=object_type,
            object_id=str(object_id) if object_id is not None else "",
            detail_json=db.dumps(detail or {}),
            ok=1 if ok else 0,
            reason=str(reason or ""),
        )
        session.add(obj)
        session.commit()
        return obj.id
    except Exception:  # noqa: BLE001
        # Session 语句失败后处于"待回滚"状态，先 rollback 才能继续复用
        try:
            session.rollback()
        except Exception:  # noqa: BLE001
            pass
        return None


def list_audit(session: Session, limit: int = 100) -> list[dict]:
    """最近的操作日志（新→旧）"""
    objs = session.execute(
        select(AuditLog).order_by(AuditLog.id.desc()).limit(int(limit))
    ).scalars().all()
    out = []
    for obj in objs:
        rec = {c.name: getattr(obj, c.name) for c in AuditLog.__table__.columns}
        rec["detail"] = db.loads(rec.pop("detail_json"), {})
        rec["ok"] = bool(rec.get("ok"))
        out.append(rec)
    return out
