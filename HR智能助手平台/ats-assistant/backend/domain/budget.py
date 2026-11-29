"""LLM 调用预算：重试预算状态机 + 当日 token 总预算（防费用失控）

- 重试：failure_reason → 最大重试次数（PRD 异常表；auth/other 不重试）
- 日预算：LLM_DAILY_TOKEN_BUDGET（默认 500000，0=不限），超限后当天
  所有 AI 调用走降级规则路径（error_category=ai_budget_exhausted）
"""
from __future__ import annotations

import json
import os
from datetime import date
from typing import Callable, Optional

from sqlalchemy import select

from ..orm import LlmCallLog

# timeout/refusal 各 1 次；invalid_json 2 次（第 2 次加严格格式约束）
RETRY_BUDGET = {"timeout": 1, "refusal": 1, "invalid_json": 2}

_DEFAULT_DAILY_TOKEN_BUDGET = 500_000


def daily_budget() -> int:
    """当日 token 预算；LLM_DAILY_TOKEN_BUDGET=0 表示不限制"""
    raw = os.getenv("LLM_DAILY_TOKEN_BUDGET", "").strip()
    if raw == "":
        return _DEFAULT_DAILY_TOKEN_BUDGET
    try:
        return max(0, int(raw))
    except ValueError:
        return _DEFAULT_DAILY_TOKEN_BUDGET


def daily_token_usage(session) -> int:
    """当日（本地日期前缀）llm_call_log 的 total_tokens 求和

    只统计 kind='chat'：日预算约束的是对话调用费用，embedding 用量不占预算
    """
    prefix = date.today().isoformat()
    rows = session.execute(
        select(LlmCallLog.token_usage).where(
            LlmCallLog.called_at.like(prefix + "%"),
            LlmCallLog.kind == "chat",
        )
    ).all()
    total = 0
    for r in rows:
        try:
            usage = json.loads(r[0] or "{}")
            total += int(usage.get("total_tokens") or 0)
        except (ValueError, TypeError, AttributeError):
            continue  # 坏行不拖垮预算判断
    return total


def budget_exhausted(session) -> bool:
    """当日 token 消耗是否已达预算（预算 0=不限，恒 False）"""
    limit = daily_budget()
    if limit <= 0:
        return False
    return daily_token_usage(session) >= limit


def run_with_budget(
    make_attempt: Callable[[dict], dict],
    on_attempt: Callable[[dict, int], None],
    *,
    strict_on_second_json_retry: bool,
) -> tuple[Optional[dict], str, int]:
    """按失败分类执行重试预算。每次 attempt 调用 on_attempt(attempt, no) 记日志。
    返回 (data | None, 最后失败原因, 调用次数)。"""
    used = {"timeout": 0, "refusal": 0, "invalid_json": 0}
    last_reason = ""
    opts: dict = {}
    no = 0
    while True:
        no += 1
        attempt = make_attempt(opts)
        on_attempt(attempt, no)
        if attempt["ok"]:
            return attempt["data"], "", no
        reason = attempt.get("failure_reason") or "other"
        last_reason = reason
        budget = RETRY_BUDGET.get(reason, 0)
        if used.get(reason, 0) < budget:
            used[reason] = used.get(reason, 0) + 1
            if strict_on_second_json_retry and reason == "invalid_json" and used[reason] >= 2:
                opts["strict_json"] = True
        else:
            return None, reason, no
