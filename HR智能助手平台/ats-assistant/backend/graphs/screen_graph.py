"""智能筛选 LangGraph 任务链（替代原 screening 手写 while 循环）

图拓扑（与 PRD 五-正常流程 / 五-异常流程逐条对应）：

    START → precheck ─┬─(短简历)──→ short_resume ─────────────→ END
                      ├─(无LLM)──→ degrade ────────────────────→ END
                      └─(ok)─────→ llm_screen ─┬─(有预算失败)──→ llm_screen（回环）
                                               ├─(预算耗尽)────→ degrade
                                               └─(成功)────────→ evidence_check ─┬─(bad且<2次)→ evidence_retry ─┬─(仍bad且<2次)→ evidence_retry
                                                                                 └─(通过)────→ guardrail ←─────────┴─(失败/达上限)──┘
                                                                    guardrail → score → finalize → END

职责边界（严格按原 screening.py 语义，测试 test_f3_chain 17 条为行为基准）：
- 重试预算：timeout/refusal 各 1 次、invalid_json 2 次（第 2 次起 strict_json）
- evidence 回环 ≤2 次；回环中 attempt 失败 → 保留现有结果继续（break 语义）
- 越权黑名单：条目越权作废该条 / 顶层越权整条转人工（两种后果不同）
- 分数由 domain.scoring 规则合成，LLM 不出分；置信度按岗位 conf_threshold 分流
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from .. import matcher, schemas
from ..domain.budget import RETRY_BUDGET
from ..domain.evidence import evidence_failures
from ..domain.guardrail import clean_risks, terminal_violations
from ..domain.recall import synonym_hints
from ..knowledge.synonyms import load_buckets
from ..llm.log import log_attempt

# 置信度分流阈值（默认 0.6，page1 可按岗位 conf_threshold 调整）
DEFAULT_CONF_THRESHOLD = 0.6
# 简历截断上限（超长截断后正常分析，打「内容不完整」标签）
RESUME_MAX_CHARS = 12000

_INPUT_SUMMARY_TPL = "[screen] job={job_name} | resume前500字={head}"
_EVIDENCE_RETRY_SUFFIX = " | evidence回环重试"


class ScreenState(TypedDict, total=False):
    # 输入
    job: dict
    candidate: dict
    resume: str                 # 截断后送 LLM 的简历
    labels: list[str]           # 超长等标注
    trace_id: str
    # 技能同义词知识库（precheck 一次性载入）
    buckets: dict               # recall 召回桶（规则降级路径用）
    hints: dict                 # Prompt 同义词参考（LLM 路径用）
    # 重试预算
    used: dict[str, int]
    calls: int
    strict_json: bool
    strict_evidence: bool
    evidence_retries: int
    gate: str                   # 条件边路由标记
    degrade_reason: str
    # LLM 输出与校验
    data: Optional[dict]
    fail_reason: str
    verdicts: list[dict]
    bad_evidence: list[str]
    # guardrail
    violations: list[str]
    blacklisted: list[str]
    top_violated: bool
    risks: list[dict]
    model_reasons: list[str]
    need_human_flag: bool
    suggested_result: str
    suggestion_reasons: list[str]
    suggested_invalid: bool
    # 分数与分流
    score: int
    conclusion: str
    conf_value: float
    conf_display: str
    reasons: list[str]
    queue: str
    need_human: int
    # 终态
    result: Optional[dict]


@dataclass
class ScreenContext:
    """运行时依赖（与 State 分离，对齐问数系统的 Runtime 模式）"""
    conn: object
    llm: object


# ==================== 节点 ====================

def precheck(state: ScreenState, runtime: Runtime[ScreenContext]) -> dict:
    """短简历 / 截断 / 知识库载入 / 无 LLM 分流。短简历不调 LLM（PRD 异常流程）"""
    original = state["candidate"].get("resume_text") or ""
    if len(original.strip()) < 30:
        return {"gate": "short"}

    labels: list[str] = []
    resume = original
    if len(resume) > RESUME_MAX_CHARS:
        resume = resume[:RESUME_MAX_CHARS]
        labels.append("【简历超长，内容不完整】")

    buckets = load_buckets(runtime.context.conn)
    if runtime.context.llm is None:
        return {"resume": resume, "labels": labels, "buckets": buckets,
                "gate": "degrade", "degrade_reason": "未配置LLM"}
    # 当日 token 预算耗尽 → 当天后续全部降级（费用护栏）
    from ..domain.budget import budget_exhausted
    if budget_exhausted(runtime.context.conn):
        return {"resume": resume, "labels": labels, "buckets": buckets,
                "gate": "degrade", "degrade_reason": "AI日预算耗尽"}
    return {"resume": resume, "labels": labels, "buckets": buckets,
            "hints": synonym_hints(state["job"], buckets), "gate": "ok"}


def short_resume(state: ScreenState) -> dict:
    """<30 字简历：规则兜底 + 强制优先，不调 LLM"""
    result = matcher.rule_match(state["job"], state["candidate"].get("resume_text") or "")
    result.update({
        "candidate_id": state["candidate"]["id"],
        "engine": "rule",
        "queue": "priority",
        "need_human": 1,
        "verdicts": [],
        "risks": [],
        "degraded": 1,
        "error_category": "short_resume",
        "reason": f"（系统兜底）{result.get('reason', '')}",
    })
    return {"result": result}


def llm_screen(state: ScreenState, runtime: Runtime[ScreenContext]) -> dict:
    """单次三态判定调用 + 落审计日志；失败按预算决定回环或降级"""
    ctx = runtime.context
    job, resume = state["job"], state["resume"]
    # 同义词参考注入 Prompt（job 副本，不改 state 里的原岗位）
    hints = state.get("hints") or {}
    prompt_job = {**job, "synonym_hints": hints} if hints else job
    attempt = ctx.llm.attempt_screen(
        prompt_job, resume,
        strict_json=bool(state.get("strict_json")),
        strict_evidence=bool(state.get("strict_evidence")),
    )
    calls = state.get("calls", 0) + 1
    log_attempt(
        ctx.conn, ctx.llm, attempt,
        step="resume_screening",
        input_summary=_INPUT_SUMMARY_TPL.format(
            job_name=job.get("name", ""), head=resume[:500]
        ),
        retry_count=calls,
        trace_id=state["trace_id"],
        candidate_id=state["candidate"]["id"],
        job_id=job.get("id"),
    )
    if attempt["ok"]:
        return {"data": attempt["data"], "fail_reason": "", "calls": calls, "gate": "ok"}

    reason = attempt.get("failure_reason") or "other"
    used = dict(state.get("used") or {"timeout": 0, "refusal": 0, "invalid_json": 0})
    budget = RETRY_BUDGET.get(reason, 0)
    if used.get(reason, 0) < budget:
        used[reason] = used.get(reason, 0) + 1
        strict_json = bool(state.get("strict_json"))
        if reason == "invalid_json" and used[reason] >= 2:
            strict_json = True  # 第 2 次重试起加严格格式约束
        return {"used": used, "strict_json": strict_json,
                "fail_reason": reason, "calls": calls, "gate": "retry"}
    return {"fail_reason": reason, "calls": calls,
            "gate": "degrade", "degrade_reason": f"AI调用失败({reason})"}


def evidence_check(state: ScreenState) -> dict:
    """清洗三态判定并校验 evidence 原文；未过且回环预算未用尽 → 打回"""
    data = state.get("data") or {}
    raw = data.get("judgments") if isinstance(data.get("judgments"), list) else []
    verdicts = schemas.clean_verdicts(raw)
    bad = evidence_failures(verdicts, state["resume"])
    retries = state.get("evidence_retries", 0)
    gate = "retry" if (bad and retries < 2) else "ok"
    return {"verdicts": verdicts, "bad_evidence": bad, "gate": gate}


def evidence_retry(state: ScreenState, runtime: Runtime[ScreenContext]) -> dict:
    """证据强化重试；attempt 失败保留现有结果继续（原 while 循环的 break 语义）"""
    ctx = runtime.context
    job, resume = state["job"], state["resume"]
    hints = state.get("hints") or {}
    prompt_job = {**job, "synonym_hints": hints} if hints else job
    retries = state.get("evidence_retries", 0) + 1
    calls = state.get("calls", 0) + 1
    attempt = ctx.llm.attempt_screen(prompt_job, resume, strict_evidence=True)
    log_attempt(
        ctx.conn, ctx.llm, attempt,
        step="resume_screening",
        input_summary=_INPUT_SUMMARY_TPL.format(
            job_name=job.get("name", ""), head=resume[:500]
        ) + _EVIDENCE_RETRY_SUFFIX,
        retry_count=calls,
        trace_id=state["trace_id"],
        candidate_id=state["candidate"]["id"],
        job_id=job.get("id"),
    )
    if not attempt["ok"]:
        # break：沿用现有 data/verdicts/bad_evidence 走后续流程
        return {"evidence_retries": retries, "calls": calls, "gate": "ok"}

    data = attempt["data"]
    raw = data.get("judgments") if isinstance(data.get("judgments"), list) else []
    verdicts = schemas.clean_verdicts(raw)
    bad = evidence_failures(verdicts, resume)
    gate = "retry" if (bad and retries < 2) else "ok"
    return {"data": data, "verdicts": verdicts, "bad_evidence": bad,
            "evidence_retries": retries, "calls": calls, "gate": gate}


def _reason_list(raw) -> list[str]:
    """模型自报依据归一：字符串整句包成单元素列表（防止 for 遍历按字符拆分），过滤空项"""
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        return []
    return [str(x).strip() for x in raw if str(x).strip()]


def guardrail(state: ScreenState) -> dict:
    """越权黑名单 + 风险项 + 模型建议枚举校验（系统条件不信任模型自报）"""
    data = state.get("data") if isinstance(state.get("data"), dict) else {}
    violations = terminal_violations(data)
    blacklisted = [v for v in violations if not v.startswith("顶层越权字段")]
    top_violated = any(v.startswith("顶层越权字段") for v in violations)

    risks = clean_risks(data.get("risks"))
    model_reasons = _reason_list(data.get("review_reasons"))
    need_human_flag = bool(data.get("need_human_review"))

    raw_suggested = data.get("suggested_result")
    suggested_result = ""
    suggested_invalid = False
    if isinstance(raw_suggested, str) and raw_suggested.strip():
        sval = raw_suggested.strip()
        if sval in schemas.SUGGESTED_RESULTS:
            suggested_result = sval
        else:
            suggested_invalid = True
    suggestion_reasons = _reason_list(data.get("suggestion_reasons"))
    return {
        "violations": violations,
        "blacklisted": blacklisted,
        "top_violated": top_violated,
        "risks": risks,
        "model_reasons": model_reasons,
        "need_human_flag": need_human_flag,
        "suggested_result": suggested_result,
        "suggestion_reasons": suggestion_reasons,
        "suggested_invalid": suggested_invalid,
    }


def score(state: ScreenState) -> dict:
    """规则合成分数（LLM 不出分）+ 固定档位结论 + 置信度归一"""
    job = state["job"]
    verdicts = state.get("verdicts") or []
    score_val = matcher.score_from_judgments(job, verdicts)
    conclusion = schemas.conclusion_from_score(score_val)

    conf_thr = float(job.get("conf_threshold") or DEFAULT_CONF_THRESHOLD)
    data = state.get("data") if isinstance(state.get("data"), dict) else {}
    conf_value = schemas.clean_confidence_value(data.get("confidence"))
    conf_display = "高" if conf_value >= conf_thr else "低"
    return {"score": score_val, "conclusion": conclusion,
            "conf_value": conf_value, "conf_display": conf_display}


def finalize(state: ScreenState) -> dict:
    """复核原因汇总 → 置信度分流 → 组装 chain 结果"""
    job, verdicts = state["job"], state.get("verdicts") or []
    labels = state.get("labels") or []
    bad_evidence = state.get("bad_evidence") or []
    blacklisted = state.get("blacklisted") or []
    risks = state.get("risks") or []
    conf_thr = float(job.get("conf_threshold") or DEFAULT_CONF_THRESHOLD)
    conf_value = state.get("conf_value", 0.0)

    score_val = state.get("score", 0)
    conclusion = state.get("conclusion") or schemas.conclusion_from_score(score_val)
    suggested_short = (state.get("suggested_result") or "").replace("建议", "")
    # 「建议待复核」不算冲突——HR 页面本身就是复核入口，无需模型提醒（2026-11-22 反馈）
    hard_mismatch = (
        bool(suggested_short) and suggested_short in ("通过", "淘汰")
        and suggested_short != conclusion
    )
    must_pending = [
        str(v["item"]) for v in verdicts
        if v.get("type") == "must" and v.get("verdict") != "matched"
    ]

    # 理由素材（供自然语言与依据明细两层共用）：模型自报里与 must 缺口/风险项
    # 复读的行过滤掉——缺口与风险在散文句和「逐项核对/风险项」区另有表达
    reasons: list[str] = []
    for m in state.get("model_reasons") or []:
        if any(k in str(m) for k in ("must", "必备", "风险")):
            continue
        reasons.append(str(m))
    if bad_evidence:
        reasons.append("有证据在简历里找不到原文（重试后依然如此）：" + "、".join(bad_evidence))
    if blacklisted:
        reasons.append("AI 越权输出了结论词，该条判定已作废：" + "、".join(blacklisted))
    if state.get("top_violated"):
        reasons.append("AI 越权输出了结论字段，整条结果已转人工")
    if state.get("suggested_invalid"):
        reasons.append("AI 的综合建议格式不对，已作废")
    if hard_mismatch:
        reasons.append(f"AI 建议「{suggested_short}」与分数结论「{conclusion}」不一致")
    reasons.extend(labels)
    reasons = list(dict.fromkeys(reasons))  # 去重保序

    force_priority = bool(
        bad_evidence or blacklisted or state.get("top_violated")
        or state.get("suggested_invalid")
        or any(r["verdict"] == "违规" for r in risks)
        or conf_value < conf_thr
    )
    queue = "priority" if force_priority else "batch"
    # P0-2 分级触发：仅硬情况标复核——must 缺口、违规风险、低置信、模型建议与
    # 档位结论不一致、输出完整性问题（evidence/越权/非法建议）。bonus 缺口、
    # 措辞存疑、模型自报 need_human_review 一律只留 reason 文案，不进复核队列
    need_human = 1 if (
        must_pending
        or any(r["verdict"] == "违规" for r in risks)
        or conf_value < conf_thr
        or hard_mismatch
        or bad_evidence or blacklisted or state.get("top_violated")
        or state.get("suggested_invalid")
    ) else 0

    skill_matches = schemas.verdicts_to_skill_matches(verdicts)
    exp_found, edu_found = _extract_exp_edu(verdicts, job)

    must_total = sum(1 for s in (job.get("skills") or []) if s.get("type") == "must")
    must_ok = sum(1 for v in verdicts if v.get("type") == "must" and v.get("verdict") == "matched")
    bonus_total = sum(1 for s in (job.get("skills") or []) if s.get("type") == "bonus")
    bonus_ok = sum(1 for v in verdicts if v.get("type") == "bonus" and v.get("verdict") == "matched")

    # 双层理由（P1 验收反馈）：reason = 自然语言人话（常显）；
    # reason_detail = 依据明细（数字/条目/核查记录，前端收纳折叠）
    insuff = [str(v["item"]) for v in verdicts
              if v.get("type") == "must" and v.get("verdict") == "insufficientEvidence"]
    unmatch = [str(v["item"]) for v in verdicts
               if v.get("type") == "must" and v.get("verdict") == "unmatched"]
    viol = [str(r["item"]) for r in risks if r.get("verdict") == "违规"]

    prose: list[str] = []
    prose.append(
        f"整体来看，{must_total} 项必备条件命中 {must_ok} 项，"
        f"{bonus_total} 项加分项命中 {bonus_ok} 项，"
        f"综合 {score_val} 分，按档位属于「{conclusion}」。"
    )
    if unmatch:
        prose.append("简历明确不符合的必备条件：" + "、".join(f"「{x}」" for x in unmatch) + "。")
    if insuff:
        prose.append(
            "简历里没提到、无法判断的必备条件："
            + "、".join(f"「{x}」" for x in insuff[:5])
            + ("等" if len(insuff) > 5 else "") + "。"
        )
    for s in reasons:
        prose.append(s if s.endswith(("。", "！", "？")) else s + "。")
    if viol:
        prose.append("发现硬性风险「" + "、".join(viol) + "」，需优先处理。")
    elif risks:
        prose.append(
            f"另有 {len(risks)} 项风险存疑，已在上方风险区列出，建议向候选人确认。"
        )
    if need_human:
        prose.append("建议人工确认后再做最终决定。")
    reason_text = "".join(prose)

    detail = [f"匹配：必备条件 {must_ok}/{must_total}、加分项 {bonus_ok}/{bonus_total}。"]
    if must_pending:
        detail.append("必备条件未达标（证据不足或不匹配）：" + "、".join(must_pending) + "。")
    if reasons:
        detail.append(
            ("需要人工确认：" if need_human else "提示：") + "；".join(reasons) + "。"
        )
    if risks:
        detail.append(
            "风险项：" + "；".join(
                f"{r['item']}({r['verdict']})"
                + (f"：{r['evidence']}" if r.get("evidence") else "")
                for r in risks
            ) + "。"
        )
    detail.append(
        f"分数 {score_val}（结论「{conclusion}」）；"
        f"AI 把握 {conf_value:.2f}（{state.get('conf_display', '低')}）。"
    )
    reason_detail = "".join(detail)

    result = {
        "candidate_id": state["candidate"]["id"],
        "score": score_val,
        "confidence": state.get("conf_display", "低"),
        "conclusion": conclusion,
        "skill_matches": skill_matches,
        "reason": reason_text,
        "reason_detail": reason_detail,
        "engine": "chain",
        "exp_found": exp_found,
        "edu_found": edu_found,
        "queue": queue,
        "need_human": need_human,
        "verdicts": verdicts,
        "risks": risks,
        "suggested_result": state.get("suggested_result", ""),
        "suggestion_reasons": state.get("suggestion_reasons") or [],
        "degraded": 0,
        "error_category": "",
    }
    return {"result": result, "reasons": reasons, "queue": queue, "need_human": need_human}


def degrade(state: ScreenState) -> dict:
    """降级路径：规则打分（带同义词召回）+ 强制优先队列 + need_human（PRD 异常表兜底）"""
    result = matcher.rule_match(
        state["job"], state["candidate"].get("resume_text") or "",
        synonym_buckets=state.get("buckets"),
    )
    degrade_reason = state.get("degrade_reason", "")
    # F5 评测字段：失败分类 no_llm / ai_timeout / ai_refusal / ai_invalid_json ...
    if degrade_reason == "未配置LLM":
        error_category = "no_llm"
    elif degrade_reason == "AI日预算耗尽":
        error_category = "ai_budget_exhausted"
    elif degrade_reason.startswith("AI调用失败(") and degrade_reason.endswith(")"):
        error_category = "ai_" + degrade_reason[len("AI调用失败("):-1]
    else:
        error_category = "degraded"
    parts = [
        f"AI链路失败已降级规则打分（{degrade_reason}）。",
        result.get("reason", ""),
    ]
    parts.extend(state.get("labels") or [])
    result.update({
        "candidate_id": state["candidate"]["id"],
        "engine": "rule",
        "queue": "priority",
        "need_human": 1,
        "verdicts": [],
        "risks": [],
        "degraded": 1,
        "error_category": error_category,
        "reason": " ".join(p for p in parts if p),
    })
    return {"result": result}


def _extract_exp_edu(verdicts: list[dict], job: dict) -> tuple[Optional[int], Optional[str]]:
    exp_found: Optional[int] = None
    edu_found: Optional[str] = None
    for v in verdicts:
        if v.get("type") == "exp" and isinstance(v.get("years_in_resume"), int):
            exp_found = v["years_in_resume"]
        if v.get("type") == "edu":
            found = matcher._parse_education(v.get("evidence") or "")
            if found != "不限":
                edu_found = found
    return exp_found, edu_found


# ==================== 条件边 ====================

def route_by_gate(state: ScreenState) -> str:
    """条件边统一路由：返回 path_map 的键（即各节点写入的 gate 值）"""
    return state["gate"]


# ==================== 组装 ====================

def _build_graph() -> object:
    g = StateGraph(ScreenState, context_schema=ScreenContext)
    g.add_node("precheck", precheck)
    g.add_node("short_resume", short_resume)
    g.add_node("llm_screen", llm_screen)
    g.add_node("evidence_check", evidence_check)
    g.add_node("evidence_retry", evidence_retry)
    g.add_node("guardrail", guardrail)
    g.add_node("score", score)
    g.add_node("finalize", finalize)
    g.add_node("degrade", degrade)

    g.add_edge(START, "precheck")
    g.add_conditional_edges(
        "precheck", route_by_gate,
        {"short": "short_resume", "degrade": "degrade", "ok": "llm_screen"},
    )
    g.add_conditional_edges(
        "llm_screen", route_by_gate,
        {"ok": "evidence_check", "retry": "llm_screen", "degrade": "degrade"},
    )
    g.add_conditional_edges(
        "evidence_check", route_by_gate,
        {"retry": "evidence_retry", "ok": "guardrail"},
    )
    g.add_conditional_edges(
        "evidence_retry", route_by_gate,
        {"retry": "evidence_retry", "ok": "guardrail"},
    )
    g.add_edge("guardrail", "score")
    g.add_edge("score", "finalize")
    g.add_edge("short_resume", END)
    g.add_edge("degrade", END)
    g.add_edge("finalize", END)
    return g.compile()


GRAPH = _build_graph()


def run_screen(conn, job: dict, candidate: dict, llm) -> dict:
    """执行一位候选人的智能筛选，返回可落库的 result dict（不落库）。"""
    original_resume = candidate.get("resume_text") or ""
    trace_id = (job.get("trace_id") or "").strip() or f"manual-{job.get('id', 0)}"
    initial: ScreenState = {
        "job": job,
        "candidate": candidate,
        "resume": original_resume,
        "labels": [],
        "trace_id": trace_id,
        "used": {"timeout": 0, "refusal": 0, "invalid_json": 0},
        "calls": 0,
        "strict_json": False,
        "strict_evidence": False,
        "evidence_retries": 0,
        "gate": "",
        "degrade_reason": "",
        "data": None,
        "fail_reason": "",
        "verdicts": [],
        "bad_evidence": [],
    }
    final = GRAPH.invoke(initial, context=ScreenContext(conn=conn, llm=llm))
    return final["result"]
