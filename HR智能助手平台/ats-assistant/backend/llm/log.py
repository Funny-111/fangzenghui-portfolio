"""llm_call_log 独立日志表：每次 LLM 调用一行（12 字段全必选，Stage 1 定稿）

设计要点：
- 调用方负责把每次 attempt 单独写一行（重试一次 = 一行，retry_count 递增）
- failure_reason ∈ {timeout, auth_error, invalid_json, refusal, other}
- trace_id 串联一次任务链（jd_parse → resume_screening）的全部调用
- candidate_id / job_id 允许为空：jd_parse 尚未入库时两者皆无，筛选用 job_id
"""
from __future__ import annotations

import json
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import db
from ..orm import LlmCallLog

FAILURE_REASONS = ("timeout", "auth_error", "invalid_json", "refusal", "other")

# 日志 input_summary 截断长度
INPUT_SUMMARY_LIMIT = 1500


def log_attempt(
    session: Session,
    llm,
    attempt: dict,
    *,
    step: str,
    input_summary: str,
    retry_count: int,
    trace_id: str,
    candidate_id: Optional[int],
    job_id: Optional[int],
    kind: str = "chat",
) -> None:
    """把一次 attempt 写成 llm_call_log 一行（编排层与 JD 拆解共用）

    kind ∈ {chat, embed}：不传默认 'chat'，旧调用点行为完全不变
    """
    status = "success" if attempt["ok"] else "failure"
    log_call(
        session,
        step=step,
        kind=kind,
        model=getattr(llm, "model", "") or "",
        input_summary=input_summary[:INPUT_SUMMARY_LIMIT],
        output_raw=attempt.get("output_raw", ""),
        duration_ms=attempt.get("duration_ms", 0),
        status=status,
        failure_reason=attempt.get("failure_reason", ""),
        retry_count=retry_count,
        candidate_id=candidate_id,
        job_id=job_id,
        token_usage=attempt.get("usage") or "",
        trace_id=trace_id,
    )


def log_call(
    session: Session,
    *,
    step: str,
    model: str,
    input_summary: str,
    output_raw: str,
    duration_ms: int,
    status: str,
    failure_reason: str = "",
    retry_count: int = 1,
    candidate_id: Optional[int] = None,
    job_id: Optional[int] = None,
    token_usage: Any = "",
    trace_id: str,
    kind: str = "chat",
) -> int:
    """写一行调用日志，返回日志 id。status ∈ {success, failure}；kind ∈ {chat, embed}"""
    if status == "success":
        failure_reason = ""
    elif failure_reason not in FAILURE_REASONS:
        failure_reason = "other"
    if not isinstance(token_usage, str):
        token_usage = json.dumps(token_usage, ensure_ascii=False) if token_usage else ""
    obj = LlmCallLog(
        called_at=db.now_str(),
        step=step,
        kind=kind,
        model=model,
        input_summary=input_summary,
        output_raw=output_raw,
        duration_ms=int(duration_ms or 0),
        status=status,
        failure_reason=failure_reason,
        retry_count=int(retry_count or 1),
        candidate_id=candidate_id,
        job_id=job_id,
        token_usage=token_usage,
        trace_id=trace_id,
    )
    session.add(obj)
    session.commit()
    return obj.id


def trace_exists(session: Session, trace_id: str) -> bool:
    """该 trace 是否有任何调用记录（闸门审计查询的入口）"""
    if not trace_id:
        return False
    row = session.execute(
        select(LlmCallLog.id).where(LlmCallLog.trace_id == trace_id).limit(1)
    ).first()
    return row is not None
