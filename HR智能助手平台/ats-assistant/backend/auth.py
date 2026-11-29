"""F4 最小权限：登录会话 + hr/viewer 两角色守卫

规则（最小权限组，见 README F4 章节）：
- 任何 API/页面先登录（未登录 401，前端跳 /login）
- viewer（guest）只读：所有写操作与 AI 分析接口需 hr（403 FORBIDDEN）
- 账号密码来自环境变量（.env），不入库、不进版本库
"""
from __future__ import annotations

import hmac
from functools import wraps
from typing import Optional

from flask import jsonify, request, session

from .config import get_config

ROLE_HR = "hr"
ROLE_VIEWER = "viewer"

# 公开接口：登录本身与健康检查不校验会话；AI 客服面向求职者（无账号体系，
# 进度查询凭查询码确认身份，见 cs_graph.progress_query 的口径红线）
PUBLIC_API = ("/api/login", "/api/health", "/api/cs/chat")


def _accounts() -> dict[str, tuple[str, str]]:
    """账号 → (密码, 角色)。默认值仅供本地演示，生产从 .env 覆盖"""
    return {
        get_config("HR_USER", "admin"): (
            get_config("HR_PASSWORD", "admin123"), ROLE_HR,
        ),
        get_config("VIEWER_USER", "guest"): (
            get_config("VIEWER_PASSWORD", "guest123"), ROLE_VIEWER,
        ),
    }


def verify_login(username: str, password: str) -> Optional[str]:
    """校验成功返回角色，失败返回 None（不区分账号不存在/密码错误）"""
    entry = _accounts().get((username or "").strip())
    if not entry:
        return None
    pwd, role = entry
    # 比较前编码为 bytes：hmac.compare_digest 对含中文的 str 会抛 TypeError
    if hmac.compare_digest((password or "").encode("utf-8"), pwd.encode("utf-8")):
        return role
    return None


def current_user() -> Optional[dict]:
    """当前会话用户 {username, role}；未登录 None"""
    user = session.get("user")
    if isinstance(user, dict) and user.get("username") and user.get("role"):
        return user
    return None


def login_user(username: str, role: str) -> None:
    session.clear()
    session["user"] = {"username": username.strip(), "role": role}


def logout_user() -> None:
    session.clear()


def unauthorized():
    """401 统一错误格式"""
    return jsonify({
        "ok": False, "code": "UNAUTHORIZED",
        "message": "未登录或会话已过期，请重新登录",
    }), 401


def forbidden():
    """403 统一错误格式"""
    return jsonify({
        "ok": False, "code": "FORBIDDEN",
        "message": "当前角色无权执行此操作（只读账号 guest 仅可查看）",
    }), 403


def require_login(view):
    """接口守卫：未登录 401"""

    @wraps(view)
    def wrapper(*args, **kwargs):
        if current_user() is None:
            return unauthorized()
        return view(*args, **kwargs)

    return wrapper


def require_hr(view):
    """接口守卫：未登录 401；非 hr 角色 403（viewer 只读）"""

    @wraps(view)
    def wrapper(*args, **kwargs):
        user = current_user()
        if user is None:
            return unauthorized()
        if user.get("role") != ROLE_HR:
            _log_denied("permission_denied",
                        reason=f"角色 {user.get('role')} 无权访问")
            return forbidden()
        return view(*args, **kwargs)

    return wrapper


def _log_denied(action: str, reason: str) -> None:
    """越权尝试落 audit_log（尽力而为，失败不影响响应）"""
    try:
        from . import audit
        from .api.deps import get_conn  # 惰性导入避免包初始化环

        audit.log_action(get_conn(), action, "api", request.path,
                         {"method": request.method}, ok=False, reason=reason)
    except Exception:  # noqa: BLE001
        pass


def guard_public_api():
    """全局 API 守卫（before_request）：白名单外的 /api/* 必须登录"""
    if request.path.startswith("/api/") and request.path not in PUBLIC_API:
        if current_user() is None:
            _log_denied("api_access_denied", reason="未登录")
            return unauthorized()
    return None
