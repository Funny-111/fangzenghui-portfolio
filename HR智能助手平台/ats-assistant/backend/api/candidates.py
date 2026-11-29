"""候选人导入 / 列表 / 删除（F4：导入/删除/清空落 audit_log）"""
from __future__ import annotations

from flask import jsonify, request
from sqlalchemy import select

from . import bp
from .deps import get_conn, parse_name, split_resumes
from .. import audit, db, models
from ..auth import require_hr
from ..orm import Candidate


@bp.get("/api/candidates")
def api_list_candidates():
    """候选人列表（默认不含简历全文；include_resume=1 显式带上）

    分页：page（从 1 起）、page_size（0=不限制，前端全量加载用）；
    响应带 total/page/page_size 供分页消费方使用。
    """
    include_result = request.args.get("include_result") == "1"
    include_resume = request.args.get("include_resume") == "1"
    try:
        page = max(1, int(request.args.get("page", 1)))
    except (TypeError, ValueError):
        page = 1
    try:
        page_size = max(0, int(request.args.get("page_size", 0)))
    except (TypeError, ValueError):
        page_size = 0
    conn = get_conn()
    cands = models.list_candidates(conn, with_resume=include_resume)
    total = len(cands)
    if page_size:
        start = (page - 1) * page_size
        cands = cands[start:start + page_size]
    results = {r["candidate_id"]: r for r in models.list_results(conn)} if include_result else {}
    for c in cands:
        c["result"] = results.get(c["id"]) if include_result else None
    return jsonify({
        "candidates": cands,
        "total": total,
        "page": page,
        "page_size": page_size,
    })


@bp.get("/api/candidates/<int:candidate_id>")
def api_get_candidate(candidate_id: int):
    """单个候选人详情（含简历全文）——列表默认不带简历，详情/看简历走这里"""
    cand = models.get_candidate(get_conn(), candidate_id)
    if not cand:
        return jsonify({"error": "候选人不存在"}), 404
    return jsonify({"ok": True, "candidate": cand})


@bp.post("/api/candidates")
@require_hr
def api_add_candidate():
    data = request.get_json(silent=True) or {}
    resume = (data.get("resume_text") or "").strip()
    conn = get_conn()
    if not resume:
        audit.log_action(conn, "import_candidate", "candidate", "",
                         {}, ok=False, reason="简历内容为空")
        return jsonify({"error": "简历内容为空"}), 400
    name = (data.get("name") or "").strip() or parse_name(resume)
    h = db.make_resume_hash(name, resume)
    dup = conn.execute(
        select(Candidate.id).where(Candidate.resume_hash == h)
    ).first()
    if dup:
        audit.log_action(conn, "import_candidate", "candidate", dup[0],
                         {"name": name, "duplicated": True}, ok=True,
                         reason="内容指纹重复，跳过")
        return jsonify({"ok": True, "id": dup[0], "duplicated": True})
    cid = models.insert_candidate(conn, name, resume)
    audit_id = audit.log_action(conn, "import_candidate", "candidate", cid,
                                {"name": name}, ok=True)
    return jsonify({"ok": True, "id": cid, "name": name, "audit_id": audit_id})


@bp.post("/api/candidates/batch")
@require_hr
def api_add_candidates_batch():
    data = request.get_json(silent=True) or {}
    raw_resumes = data.get("resumes")
    text = data.get("text") or ""
    if isinstance(raw_resumes, list) and raw_resumes:
        resumes = [str(r).strip() for r in raw_resumes if str(r).strip()]
    else:
        resumes = split_resumes(text)
    conn = get_conn()
    if not resumes:
        audit.log_action(conn, "import_candidates_batch", "candidate", "",
                         {}, ok=False, reason="未识别到有效简历")
        return jsonify({"error": "未识别到有效简历"}), 400

    # 去重：用内容指纹（resume_hash）判断，避免全文本比较
    seen_hashes = models.existing_hashes(conn)
    imported, skipped_dup = 0, 0
    for r in resumes:
        name = parse_name(r)
        h = db.make_resume_hash(name, r)
        if h in seen_hashes:
            skipped_dup += 1
            continue
        try:
            models.insert_candidate(conn, name, r)
            seen_hashes.add(h)
            imported += 1
        except Exception:  # UNIQUE 冲突兜底（极端并发场景）
            skipped_dup += 1
    audit_id = audit.log_action(
        conn, "import_candidates_batch", "candidate", "",
        {"imported": imported, "skipped_dup": skipped_dup,
         "submitted": len(resumes)}, ok=True,
    )
    return jsonify({"ok": True, "imported": imported,
                    "skipped_dup": skipped_dup, "audit_id": audit_id})


@bp.delete("/api/candidates/<int:candidate_id>")
@require_hr
def api_delete_candidate(candidate_id: int):
    conn = get_conn()
    cand = models.get_candidate(conn, candidate_id)
    ok = models.delete_candidate(conn, candidate_id)
    audit_id = audit.log_action(
        conn, "delete_candidate", "candidate", candidate_id,
        {"name": cand["name"] if cand else ""}, ok=ok,
        reason="" if ok else "候选人不存在",
    )
    return jsonify({"ok": ok, "audit_id": audit_id})


@bp.delete("/api/candidates")
@require_hr
def api_clear_all_candidates():
    """清空所有候选人及分析结果，保留岗位配置"""
    conn = get_conn()
    n = models.clear_all_candidates(conn)
    audit_id = audit.log_action(conn, "clear_candidates", "candidate", "",
                                {"deleted": n}, ok=True)
    return jsonify({"ok": True, "deleted": n, "audit_id": audit_id})
