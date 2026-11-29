"""登录 / 登出 / 当前用户（F4 会话接口）"""
from __future__ import annotations

from flask import jsonify, request

from . import bp
from .deps import get_conn
from .. import audit, auth


@bp.post("/api/login")
def api_login():
    """登录：成功写会话返回 {username, role}；失败统一提示，不区分账号/密码"""
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip()
    role = auth.verify_login(username, data.get("password"))
    conn = get_conn()
    if not role:
        audit.log_action(conn, "login", "session", username,
                         {}, ok=False, reason="账号或密码错误")
        return jsonify({
            "ok": False, "code": "INVALID_CREDENTIALS",
            "message": "账号或密码错误",
        }), 401
    auth.login_user(username, role)
    audit.log_action(conn, "login", "session", username,
                     {"role": role}, ok=True)
    return jsonify({"ok": True, "username": username, "role": role})


@bp.post("/api/logout")
def api_logout():
    auth.logout_user()
    return jsonify({"ok": True})


@bp.get("/api/me")
def api_me():
    """当前登录用户；未登录由全局守卫返回 401"""
    user = auth.current_user()
    if user is None:  # 理论不可达（全局守卫已拦），兜底保持一致
        return auth.unauthorized()
    return jsonify({"ok": True, **user})
