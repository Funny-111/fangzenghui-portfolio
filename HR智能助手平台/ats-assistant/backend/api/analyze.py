"""单人 / 批量智能筛选入口"""
from __future__ import annotations

from flask import jsonify, request

from . import bp
from .deps import get_conn
from .. import audit, models
from ..auth import require_hr
from ..routes import _analyze_candidate  # 函数体的 _llm_client 查找在 routes 命名空间，patch 生效


@bp.post("/api/candidates/<int:candidate_id>/analyze")
@require_hr
def api_analyze_candidate(candidate_id: int):
    conn = get_conn()
    cand = models.get_candidate(conn, candidate_id)
    if not cand:
        audit.log_action(conn, "analyze", "candidate", candidate_id,
                         {}, ok=False, reason="候选人不存在")
        return jsonify({"error": "候选人不存在"}), 404
    try:
        result = _analyze_candidate(conn, cand)
    except RuntimeError as e:
        audit.log_action(conn, "analyze", "candidate", candidate_id,
                         {"name": cand["name"]}, ok=False, reason=str(e))
        return jsonify({"error": str(e)}), 400
    except Exception as e:  # noqa: BLE001
        audit.log_action(conn, "analyze", "candidate", candidate_id,
                         {"name": cand["name"]}, ok=False, reason=f"分析失败：{e}")
        return jsonify({"error": f"分析失败：{e}"}), 500
    audit_id = audit.log_action(
        conn, "analyze", "candidate", candidate_id,
        {"name": cand["name"], "result_id": result.get("id"),
         "score": result.get("score"), "conclusion": result.get("conclusion"),
         "engine": result.get("engine")}, ok=True,
    )
    return jsonify({"ok": True, "result": result, "audit_id": audit_id})


@bp.post("/api/analyze-all")
@require_hr
def api_analyze_all():
    data = request.get_json(silent=True) or {}
    force = bool(data.get("force"))
    conn = get_conn()
    job = models.get_job(conn)
    if not job:
        audit.log_action(conn, "analyze_all", "job", "",
                         {"force": force}, ok=False,
                         reason="尚未保存岗位要求")
        return jsonify({"error": "尚未保存岗位要求，请先到页面1 配置并保存"}), 400
    cands = models.list_candidates(conn, with_resume=False)
    existing = {r["candidate_id"]: r for r in models.list_results(conn)}
    job_id = job.get("id")
    # 过期判定：无结果，或结果算自别的岗位（换岗位后必须重筛，不能跳过）
    targets = [
        c for c in cands
        if force
        or c["id"] not in existing
        or existing[c["id"]].get("job_id") != job_id
    ]
    analyzed, failed = [], []
    fail_detail = []  # 失败原因（审计与响应用，原样只记 id 无法排障）
    for c in targets:
        cand = models.get_candidate(conn, c["id"])
        try:
            result = _analyze_candidate(conn, cand)
            analyzed.append(result)
        except Exception as e:  # noqa: BLE001 — 单人失败不中断整批
            failed.append(c["id"])
            fail_detail.append({"id": c["id"], "reason": str(e)})
    audit_id = audit.log_action(
        conn, "analyze_all", "job", job.get("id"),
        {"total": len(cands), "analyzed": len(analyzed),
         "failed": fail_detail, "skipped": len(cands) - len(targets),
         "force": force}, ok=not failed,
        reason=f"{len(failed)} 人分析失败：{fail_detail[0]['reason']}" if failed else "",
    )
    return jsonify({
        "ok": True,
        "total": len(cands),
        "analyzed": len(analyzed),
        "failed": failed,
        "failed_detail": fail_detail,
        "skipped": len(cands) - len(targets),
        "audit_id": audit_id,
    })


# ==================== 异步批量 + SSE（P4） ====================

@bp.get("/api/analyze-all/stream")
@require_hr
def api_analyze_all_stream():
    """SSE 流式批量分析：progress / result / error 三类消息 + finished 终帧

    与 POST /api/analyze-all 同语义（force 参数相同），前端切到本端点拿进度。
    """
    import json
    import queue as queue_mod
    import time

    from flask import Response, current_app

    from ..services import batch_runner

    force = request.args.get("force") == "1"
    conn = get_conn()
    if not models.get_job(conn):
        audit.log_action(conn, "analyze_all_stream", "job", "",
                         {"force": force}, ok=False,
                         reason="尚未保存岗位要求")
        return jsonify({"error": "尚未保存岗位要求，请先到页面1 配置并保存"}), 400
    # 记录发起动作（后台线程无会话上下文，逐人结果见 llm_call_log 与分析结果表）
    audit.log_action(conn, "analyze_all_stream", "job",
                     models.get_job(conn).get("id"),
                     {"force": force, "mode": "sse"}, ok=True,
                     reason="发起批量分析")

    app = current_app._get_current_object()
    db_path = current_app.config["DB_PATH"]
    run_id = batch_runner.start_run(app, db_path, force)

    def gen():
        state = batch_runner.get_run(run_id)
        q = state["queue"]
        deadline = time.monotonic() + batch_runner.RUN_TIMEOUT_SECONDS
        try:
            while True:
                try:
                    item = q.get(timeout=1.0)
                except queue_mod.Empty:
                    # 线程已收尾但终帧未到（崩溃兜底）或墙钟超时
                    if state.get("status") == "done":
                        break
                    if time.monotonic() > deadline:
                        payload = {"type": "error", "code": "TIMEOUT",
                                   "message": "批量分析超时，请稍后重试"}
                        yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                        break
                    continue
                yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
                if item.get("finished"):
                    break
        finally:
            batch_runner.discard(run_id)

    return Response(
        gen(),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
