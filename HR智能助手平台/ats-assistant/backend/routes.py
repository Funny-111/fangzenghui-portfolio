"""业务编排兼容层：_llm_client / _analyze_candidate 定义于本模块

tests/test_f3_chain 用 patch("backend.routes._llm_client") 注入 FakeLLM——
函数体里的全局名必须在 routes 命名空间查找，这两个函数不可搬去其他模块。
HTTP 端点已拆至 backend/api/*，经本模块调用编排函数。
"""
from __future__ import annotations

from flask import current_app

from . import ai_client, models, screening


def _llm_client():
    """从 app 配置构造 LLM 客户端；未配置则 None（走规则）"""
    cfg = current_app.config
    base_url = cfg.get("OPENAI_BASE_URL") or ""
    api_key = cfg.get("OPENAI_API_KEY") or ""
    model = cfg.get("OPENAI_MODEL") or ""
    if not (base_url and api_key and model):
        return None
    return ai_client.LLMClient(base_url, api_key, model)


def _analyze_candidate(conn, candidate: dict) -> dict:
    """对一位候选人执行智能筛选并落库，返回存好的 result dict

    F3 链路（PRD 五-正常流程）：LLM 三态判定 → evidence 校验回环 → 规则合成分数
    → 置信度分流；LLM 不可用/预算耗尽 → 降级规则打分并强制优先队列（screening 编排）。
    强闸门：job 状态≠已确认 → 直接拒绝（PRD 七-5 高风险阻断）。
    """
    job = models.get_job(conn)
    if not job:
        raise RuntimeError("尚未保存岗位要求，请先到页面1 配置并保存")
    if job.get("status", "已确认") != "已确认":
        raise RuntimeError("岗位要求未确认，禁止发起筛选（强闸门）")

    result = screening.screen_candidate(conn, job, candidate, _llm_client())
    result["candidate_id"] = candidate["id"]
    result["job_id"] = job.get("id")  # 结果归属岗位：换岗位后旧结果可识别为过期
    models.upsert_result(conn, result)
    return models.get_result_by_candidate(conn, candidate["id"])
