"""F3 智能筛选编排层（对外 facade）

任务链本体已迁移至 graphs/screen_graph.py（LangGraph StateGraph）：
重试预算回环、evidence 证据强化回环、越权黑名单、置信度分流均为图的
节点与条件边；本模块保留：
- screen_candidate：图执行入口（routes._analyze_candidate 调用点）
- parse_jd：JD 拆解（带重试预算 + 审计日志；闸门确认在 HTTP 层）
- make_trace_id：trace_id 生成
"""
from __future__ import annotations

import uuid
from typing import Optional

from .domain.budget import run_with_budget
from .graphs.screen_graph import run_screen
from .llm.log import log_attempt
from .llm.prompts import JD_PARSE_SYSTEM


def make_trace_id() -> str:
    return uuid.uuid4().hex[:16]


def screen_candidate(conn, job: dict, candidate: dict, llm) -> dict:
    """执行一位候选人的智能筛选（LangGraph 任务链），返回可落库的 result dict"""
    return run_screen(conn, job, candidate, llm)


# ==================== 步骤 jd_parse ====================

def parse_jd(conn, llm, jd_raw: str, trace_id: str) -> tuple[Optional[dict], str]:
    """JD 拆解（带重试预算 + 日志）。返回 (拆解结构 | None, 失败原因)。
    拆解结果不落库——由 /api/jd/parse-confirm 经 HR 确认后才入库生效。"""
    input_summary = (
        f"[system]\n{JD_PARSE_SYSTEM[:1000]}\n[user]\n{jd_raw[:500]}"
    )

    def make_attempt(opts):
        return llm.attempt_parse_jd(jd_raw, strict=bool(opts.get("strict_json")))

    def on_attempt(attempt, no):
        log_attempt(
            conn, llm, attempt,
            step="jd_parse", input_summary=input_summary, retry_count=no,
            trace_id=trace_id, candidate_id=None, job_id=None,
        )
        # 轻量合同校验：缺关键字段视为格式不合格
        if attempt["ok"] and not (
            isinstance(attempt["data"], dict)
            and "job_name" in attempt["data"]
            and "must_skills" in attempt["data"]
        ):
            attempt["ok"] = False
            attempt["failure_reason"] = "invalid_json"

    data, reason, _ = run_with_budget(
        make_attempt, on_attempt, strict_on_second_json_retry=True
    )
    return data, reason
