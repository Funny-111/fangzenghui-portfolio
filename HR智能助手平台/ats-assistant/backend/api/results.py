"""人工复核判定 + 统计（F4：判定/撤销落 audit_log）"""
from __future__ import annotations

from flask import jsonify, request
from sqlalchemy import func, select, update

from . import bp
from .deps import get_conn
from .. import audit, models
from ..auth import require_hr
from ..orm import Candidate, Job, Result


@bp.post("/api/results/<int:result_id>/decision")
@require_hr
def api_set_decision(result_id: int):
    data = request.get_json(silent=True) or {}
    decision = (data.get("decision") or "").strip()
    conn = get_conn()
    VALID = ("通过", "淘汰", "待复核")
    if decision not in VALID:
        audit.log_action(conn, "decision", "result", result_id,
                         {"decision": decision}, ok=False,
                         reason="decision 取值非法")
        return jsonify({"error": "decision 必须是 通过/淘汰/待复核"}), 400
    row = conn.execute(
        select(Result.human_decision).where(Result.id == result_id)
    ).first()
    if not row:
        audit.log_action(conn, "decision", "result", result_id,
                         {"decision": decision}, ok=False, reason="结果不存在")
        return jsonify({"error": "结果不存在"}), 404
    models.set_human_decision(conn, result_id, decision)
    audit_id = audit.log_action(
        conn, "decision", "result", result_id,
        {"before": row[0], "after": decision},
        ok=True,
    )
    return jsonify({"ok": True, "audit_id": audit_id})


@bp.post("/api/results/<int:result_id>/clear")
@require_hr
def api_clear_decision(result_id: int):
    """撤销人工判定：把 human_decision 写回 NULL"""
    conn = get_conn()
    row = conn.execute(
        select(Result.human_decision).where(Result.id == result_id)
    ).first()
    if not row:
        audit.log_action(conn, "clear_decision", "result", result_id,
                         {}, ok=False, reason="结果不存在")
        return jsonify({"error": "结果不存在"}), 404
    conn.execute(
        update(Result)
        .where(Result.id == result_id)
        .values(human_decision=None, ai_adopted=None)
    )
    conn.commit()
    audit_id = audit.log_action(
        conn, "clear_decision", "result", result_id,
        {"before": row[0], "after": None}, ok=True,
    )
    return jsonify({"ok": True, "audit_id": audit_id})


@bp.get("/api/stats")
def api_stats():
    conn = get_conn()
    n_jobs = conn.execute(select(func.count()).select_from(Job)).scalar()
    n_cands = conn.execute(select(func.count()).select_from(Candidate)).scalar()
    n_results = conn.execute(select(func.count()).select_from(Result)).scalar()
    return jsonify({
        "jobs": n_jobs, "candidates": n_cands, "results": n_results,
    })
