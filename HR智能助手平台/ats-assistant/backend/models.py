"""数据存取 DAO：job / candidate / result 三张表

本模块所有函数的第一个参数都接收 session（SQLAlchemy Session，由
deps.get_conn() 提供请求级会话；后台线程则用 SessionLocal() 自管）。
函数签名与返回数据结构保持与 sqlite3 时代完全一致，调用方零改动：
写操作内部 commit（Session.commit 等价旧 conn.commit）；读出来的是
ORM 对象 → 立即转成等价 dict 返回（Session 关闭后 dict 仍可用）。
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import db
from .orm import Candidate, CsMessage, Job, LlmCallLog, Result


def _to_dict(model_cls, obj) -> dict:
    """ORM 对象 → {列名: 值} dict（列集合与旧 SELECT * 完全一致）"""
    return {c.name: getattr(obj, c.name) for c in model_cls.__table__.columns}


# ==================== job ====================
def get_job(session: Session) -> Optional[dict]:
    """读取岗位配置（单岗位，取最新一条；无则 None）"""
    obj = session.execute(
        select(Job).order_by(Job.id.desc()).limit(1)
    ).scalar_one_or_none()
    if obj is None:
        return None
    job = _to_dict(Job, obj)
    job["skills"] = db.loads(job.pop("skills_json"), [])
    return job


def save_job(session: Session, job: dict) -> dict:
    """覆盖式保存岗位配置：写入新一条（读取时按 id 倒序取最新）。

    status 默认「已确认」——手敲保存与拆解确认（parse-confirm）都是人工确认后入库。
    jd_raw / parse_json / trace_id 由 JD 拆解确认链路传入，手敲路径为空。
    """
    now = db.now_str()
    skills_json = db.dumps(job.get("skills") or [])
    try:
        conf_thr = float(job.get("conf_threshold") if job.get("conf_threshold") is not None else 0.6)
    except (TypeError, ValueError):
        conf_thr = 0.6
    conf_thr = max(0.0, min(1.0, conf_thr))
    obj = Job(
        name=job.get("name", ""),
        exp_years=int(job.get("exp_years") or 0),
        edu_requirement=job.get("edu_requirement", "不限"),
        threshold=int(job.get("threshold") or 70),
        skills_json=skills_json,
        constraints=job.get("constraints", ""),
        created_at=now,
        jd_raw=job.get("jd_raw", "") or "",
        parse_json=job.get("parse_json", "") or "",
        status=job.get("status", "已确认") or "已确认",
        trace_id=job.get("trace_id", "") or "",
        conf_threshold=conf_thr,
    )
    session.add(obj)
    session.commit()
    # expire_on_commit=False：commit 后对象属性仍可读，等价旧的"插入后回读"
    saved = _to_dict(Job, obj)
    saved["skills"] = job.get("skills") or []
    return saved


# ==================== candidate ====================
def insert_candidate(
    session: Session, name: str, resume_text: str
) -> int:
    """新增一位候选人，返回其 id。resume_hash 由内容自动生成，用于防重复导入；
    query_code 由系统自动生成（AI 客服进度查询凭证），导入后经候选人列表/详情可见。

    UNIQUE 冲突（同内容重复导入）→ rollback 后原样抛 IntegrityError，
    等价旧 sqlite3.IntegrityError 行为；rollback 让 Session 恢复可用，
    否则同请求后续操作会报 PendingRollbackError。
    """
    h = db.make_resume_hash(name, resume_text)
    obj = Candidate(name=name, resume_text=resume_text, resume_hash=h,
                    query_code=db.make_query_code(), created_at=db.now_str())
    session.add(obj)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise
    return obj.id


def existing_hashes(session: Session) -> set[str]:
    """返回库中所有已有的 resume_hash，用于批量导入前的去重检查"""
    rows = session.execute(select(Candidate.resume_hash)).all()
    return {r[0] for r in rows}


def list_candidates(
    session: Session, *, with_resume: bool = True
) -> list[dict]:
    """列出全部候选人。with_resume=False 时不带简历全文（列表接口默认用，减小载荷）"""
    stmt = select(Candidate.id, Candidate.name)
    if with_resume:
        stmt = stmt.add_columns(Candidate.resume_text)
    stmt = stmt.add_columns(Candidate.created_at, Candidate.query_code).order_by(Candidate.id)
    return [dict(r._mapping) for r in session.execute(stmt).all()]


def get_candidate(session: Session, candidate_id: int) -> Optional[dict]:
    """按 id 取候选人（含简历全文）"""
    obj = session.get(Candidate, candidate_id)
    return _to_dict(Candidate, obj) if obj else None


def get_candidate_by_query_code(session: Session, query_code: str) -> Optional[dict]:
    """按 AI 客服查询码取候选人（不含简历全文——客服链路用不到，也避免误用）"""
    obj = session.execute(
        select(Candidate).where(Candidate.query_code == (query_code or "").strip().upper())
    ).scalar_one_or_none()
    return _to_dict(Candidate, obj) if obj else None


def delete_candidate(session: Session, candidate_id: int) -> bool:
    """删除候选人（result 级联删除——DB 级 ON DELETE CASCADE；llm_call_log 手动清——该表 candidate_id 无外键）"""
    res = session.execute(delete(Candidate).where(Candidate.id == candidate_id))
    # LLM 调用日志含简历摘要/原始输出（个人信息），随人删除，不留孤儿
    session.execute(delete(LlmCallLog).where(LlmCallLog.candidate_id == candidate_id))
    session.commit()
    return res.rowcount > 0


def clear_all_candidates(session: Session) -> int:
    """清空所有候选人及其结果与调用日志，返回被删的候选人数（job 配置保留）"""
    res = session.execute(delete(Candidate))
    session.execute(delete(LlmCallLog))
    session.commit()
    return res.rowcount


# ==================== result ====================
def upsert_result(session: Session, result: dict) -> int:
    """写入/覆盖某候选人的筛选结果。result 需含 candidate_id。

    候选人与结果 1:1，重筛即覆盖。返回 result id。
    原实现用 SQLite 的 ON CONFLICT DO UPDATE；Session 版改为
    "先按 candidate_id 查、有则改属性无则新增"，语义完全一致且双方言通用。
    F3 新字段：queue（priority/batch）、need_human、verdicts+risks（存 verdicts_json 一列）。
    human_decision 随重筛清空——新一轮 AI 结果作废旧的人工判定，需重新确认。
    """
    now = db.now_str()
    verdicts_payload = db.dumps({
        "verdicts": result.get("verdicts") or [],
        "risks": result.get("risks") or [],
        "suggested_result": result.get("suggested_result") or "",
        "suggestion_reasons": result.get("suggestion_reasons") or [],
        "reason_detail": result.get("reason_detail") or "",
    })
    queue = result.get("queue") if result.get("queue") in ("priority", "batch") else "batch"
    degraded = 1 if result.get("degraded") else 0
    error_category = str(result.get("error_category") or "")
    job_id = result.get("job_id")
    job_id = int(job_id) if isinstance(job_id, int) or (
        isinstance(job_id, str) and job_id.isdigit()
    ) else None

    obj = session.execute(
        select(Result).where(Result.candidate_id == int(result["candidate_id"]))
    ).scalar_one_or_none()
    if obj is None:
        obj = Result(candidate_id=int(result["candidate_id"]))
        session.add(obj)
    obj.job_id = job_id
    obj.score = int(result.get("score") or 0)
    obj.confidence = result.get("confidence", "中")
    obj.conclusion = result.get("conclusion", "待复核")
    obj.skill_matches_json = db.dumps(result.get("skill_matches") or [])
    obj.reason = result.get("reason", "")
    obj.engine = result.get("engine", "rule")
    obj.exp_found = result.get("exp_found")
    obj.edu_found = result.get("edu_found")
    obj.human_decision = None
    obj.created_at = now
    obj.queue = queue
    obj.need_human = int(result.get("need_human") or 0)
    obj.verdicts_json = verdicts_payload
    obj.degraded = degraded
    obj.error_category = error_category
    obj.ai_adopted = None
    session.commit()
    return obj.id


def _hydrate_result(res: dict) -> dict:
    """result dict：展开 skill_matches_json 与 verdicts_json"""
    res["skill_matches"] = db.loads(res.pop("skill_matches_json"), [])
    payload = db.loads(res.pop("verdicts_json"), {"verdicts": [], "risks": []})
    if isinstance(payload, list):  # 兼容早期只存 verdicts 列表的行
        res["verdicts"] = payload
        res["risks"] = []
        res["suggested_result"] = ""
        res["suggestion_reasons"] = []
        res["reason_detail"] = ""
    else:
        res["verdicts"] = payload.get("verdicts") or []
        res["risks"] = payload.get("risks") or []
        res["suggested_result"] = payload.get("suggested_result") or ""
        res["reason_detail"] = payload.get("reason_detail") or ""
        reasons = payload.get("suggestion_reasons") or []
        # 旧数据自愈：曾因模型返回字符串被按字符拆分的依据列表，合并回整句
        if reasons and all(isinstance(x, str) and len(x) <= 1 for x in reasons):
            reasons = ["".join(reasons)]
        res["suggestion_reasons"] = reasons
    return res


def get_result_by_candidate(
    session: Session, candidate_id: int
) -> Optional[dict]:
    """按候选人 id 取结果"""
    obj = session.execute(
        select(Result).where(Result.candidate_id == candidate_id)
    ).scalar_one_or_none()
    return _hydrate_result(_to_dict(Result, obj)) if obj else None


def list_results(session: Session) -> list[dict]:
    """列出全部结果"""
    objs = session.execute(select(Result)).scalars().all()
    return [_hydrate_result(_to_dict(Result, o)) for o in objs]


def set_human_decision(
    session: Session, result_id: int, decision: str
) -> bool:
    """人工复核：写入 human_decision 并计算 ai_adopted（是否采纳 AI 建议）

    ai_adopted：1=人工终判与 AI 建议一致；0=不一致；NULL=该结果无 AI 建议（不适用）。
    """
    obj = session.get(Result, result_id)
    if obj is None:
        return False
    payload = db.loads(obj.verdicts_json, {})
    suggested = ""
    if isinstance(payload, dict):
        suggested = str(payload.get("suggested_result") or "")
    suggested_short = suggested.replace("建议", "")
    ai_adopted = None
    if suggested_short:
        ai_adopted = 1 if suggested_short == decision else 0
    obj.human_decision = decision
    obj.ai_adopted = ai_adopted
    session.commit()
    return True


# ==================== AI 客服会话记录 ====================
def log_cs_message(
    session: Session, *, session_key: str, role: str, content: str,
    intent: str = "", intent_source: str = "", refused: bool = False,
    trace_id: str = "",
) -> int:
    """AI 客服会话消息逐条落库（只追加不改）：user 问 / assistant 答各一行。

    intent / intent_source / refused 只在 assistant 行有意义，
    供答准率、转人工率（拒答率）等客服指标统计。
    """
    obj = CsMessage(
        created_at=db.now_str(),
        session_key=session_key or "",
        role=role,
        content=content,
        intent=intent,
        intent_source=intent_source,
        refused=1 if refused else 0,
        trace_id=trace_id,
    )
    session.add(obj)
    session.commit()
    return obj.id

