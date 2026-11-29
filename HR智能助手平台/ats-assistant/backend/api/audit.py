"""F4 操作日志查询：GET /api/audit（登录即可读）"""
from __future__ import annotations

from flask import jsonify, request

from . import bp
from .deps import get_conn
from .. import audit


@bp.get("/api/audit")
def api_list_audit():
    """最近操作日志（新→旧），默认 100 条，?limit= 可调"""
    try:
        limit = max(1, min(int(request.args.get("limit", 100)), 500))
    except (TypeError, ValueError):
        limit = 100
    records = audit.list_audit(get_conn(), limit=limit)
    return jsonify({"ok": True, "total": len(records), "records": records})
