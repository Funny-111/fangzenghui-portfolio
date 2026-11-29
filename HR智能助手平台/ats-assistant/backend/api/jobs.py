"""岗位配置 CRUD + JD 拆解（闸门 1）"""
from __future__ import annotations

import json

from flask import jsonify, request

from . import bp
from .deps import get_conn
from .. import audit, models, routes, screening
from ..auth import require_hr


def _jd_to_form(parsed: dict) -> dict:
    """拆解输出 → page1 岗位表单预填结构（闸门 1 的预填数据）"""
    skills = []
    for group, stype in (("must_skills", "must"), ("bonus_skills", "bonus")):
        items = parsed.get(group)
        if not isinstance(items, list):
            continue
        for s in items:
            if isinstance(s, dict) and s.get("name"):
                skills.append({
                    "name": str(s.get("name")),
                    "type": stype,
                    "source": str(s.get("source") or ""),
                })
            elif isinstance(s, str) and s.strip():
                skills.append({"name": s.strip(), "type": stype, "source": ""})
    constraints = parsed.get("constraints")
    if isinstance(constraints, list):
        constraints = "\n".join(str(c) for c in constraints if str(c).strip())
    return {
        "name": str(parsed.get("job_name") or ""),
        "exp_years": int(parsed.get("exp_years") or 0),
        "edu_requirement": str(parsed.get("edu_requirement") or "不限"),
        "skills": skills,
        "constraints": str(constraints or ""),
        "unclear": [str(u) for u in (parsed.get("unclear") or [])],
        "confidence": str(parsed.get("confidence") or ""),
        "need_human": bool(parsed.get("need_human")),
    }


def _validate_job_payload(data: dict) -> str | None:
    """岗位载荷类型校验，返回错误信息（通过返回 None）——避免 int() 抛 ValueError 变 500"""
    if not (data.get("name") or "").strip():
        return "岗位名称不能为空"
    for key in ("exp_years", "threshold"):
        val = data.get(key)
        if val is None or val == "":
            continue
        if isinstance(val, bool) or not isinstance(val, (int, float, str)):
            return f"{key} 必须是数字"
        try:
            int(val)
        except (TypeError, ValueError):
            return f"{key} 必须是整数"
    ct = data.get("conf_threshold")
    if ct is not None and ct != "":
        if isinstance(ct, bool) or not isinstance(ct, (int, float, str)):
            return "conf_threshold 必须是数字"
        try:
            float(ct)
        except (TypeError, ValueError):
            return "conf_threshold 必须是数字"
    skills = data.get("skills")
    if skills is not None and not isinstance(skills, list):
        return "skills 必须是数组"
    if isinstance(skills, list):
        for s in skills:
            if not isinstance(s, dict) or not str(s.get("name", "")).strip():
                return "skills 每项必须是含 name 的对象"
    return None


@bp.get("/api/job")
def api_get_job():
    job = models.get_job(get_conn())
    return jsonify(job or {"error": "尚未配置"})


@bp.post("/api/job")
@require_hr
def api_save_job():
    data = request.get_json(silent=True) or {}
    conn = get_conn()
    err = _validate_job_payload(data)
    if err:
        audit.log_action(conn, "save_job", "job", "",
                         {}, ok=False, reason=err)
        return jsonify({"error": err}), 400
    job = models.save_job(conn, data)
    audit_id = audit.log_action(
        conn, "save_job", "job", job.get("id"),
        {"name": job.get("name"), "threshold": job.get("threshold"),
         "skills": len(job.get("skills") or [])}, ok=True,
    )
    return jsonify({"ok": True, "job": job, "audit_id": audit_id})


@bp.post("/api/jd/parse")
@require_hr
def api_jd_parse():
    """AI 拆解 JD → 返回预填表单结构（不落库，HR 确认后才经 parse-confirm 生效）"""
    data = request.get_json(silent=True) or {}
    jd_raw = (data.get("jd_raw") or "").strip()
    if not jd_raw:
        return jsonify({"error": "JD原文不能为空"}), 400
    # 经 routes 模块属性动态查找——tests patch backend.routes._llm_client 必须生效
    llm = routes._llm_client()
    if llm is None:
        return jsonify({
            "error": "未配置LLM，无法AI拆解，请手动填写岗位要求",
            "fallback": "manual",
        }), 400
    conn = get_conn()
    # 费用护栏：当日 token 预算耗尽则拒绝新 AI 调用
    from ..domain.budget import budget_exhausted
    if budget_exhausted(conn):
        return jsonify({
            "error": "当日 AI 调用预算已耗尽，请明日再试或调高 LLM_DAILY_TOKEN_BUDGET",
            "fallback": "manual",
        }), 429
    trace_id = screening.make_trace_id()
    parsed, fail_reason = screening.parse_jd(conn, llm, jd_raw, trace_id)
    if parsed is None:
        return jsonify({
            "error": f"拆解失败（{fail_reason}），请手动填写岗位要求",
            "fallback": "manual",
            "trace_id": trace_id,
        }), 502
    return jsonify({
        "ok": True,
        "prefill": _jd_to_form(parsed),
        "parse": parsed,
        "trace_id": trace_id,
    })


@bp.post("/api/jd/parse-confirm")
@require_hr
def api_jd_parse_confirm():
    """HR 核对/修改后的拆解结果确认入库（闸门 1 出口：确认即生效 status=已确认）"""
    data = request.get_json(silent=True) or {}
    conn = get_conn()
    err = _validate_job_payload(data)
    if err:
        audit.log_action(conn, "jd_confirm", "job", "",
                         {}, ok=False, reason=err)
        return jsonify({"error": err}), 400
    parse_obj = data.get("parse")
    parse_json = (
        json.dumps(parse_obj, ensure_ascii=False)
        if isinstance(parse_obj, dict)
        else str(data.get("parse_json") or "")
    )
    job = models.save_job(conn, {
        "name": data.get("name"),
        "exp_years": data.get("exp_years"),
        "edu_requirement": data.get("edu_requirement"),
        "threshold": data.get("threshold"),
        "skills": data.get("skills") or [],
        "constraints": data.get("constraints") or "",
        "jd_raw": data.get("jd_raw") or "",
        "parse_json": parse_json,
        "status": "已确认",
        "trace_id": data.get("trace_id") or "",
    })
    audit_id = audit.log_action(
        conn, "jd_confirm", "job", job.get("id"),
        {"name": job.get("name"), "trace_id": data.get("trace_id") or "",
         "skills": len(job.get("skills") or [])}, ok=True,
    )
    return jsonify({"ok": True, "job": job, "audit_id": audit_id})
