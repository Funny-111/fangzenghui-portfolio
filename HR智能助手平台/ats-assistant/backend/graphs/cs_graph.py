"""求职者 AI 客服任务链（模块三：JD 咨询 + 审核进度查询，与模块一/二同风格）

图拓扑：

    START → intent_node ─┬─(jd)──────→ jd_query → END
                         ├─(progress)→ progress_query → END
                         ├─(chat)────→ small_talk → END
                         └─(out)─────→ refuse → END

设计动机（为什么每一步长这样）：
- 意图识别走 LLM 结构化输出 + 规则兜底：求职者的说法千变万化（「我的简历
  过了吗」「你们招什么人」），规则白名单覆盖不了「换个说法的范围外问题」，
  容易误答；LLM 一次分类调用便宜且准。LLM 不可用（网关未配置/超时/返回
  非法 JSON）时降级规则白名单——与模块一「AI 失效业务不中断」同一思路。
- 回答全部模板化、不生成：JD 与进度都是「查库就有的事实」，模板直出
  零幻觉风险。这里不安排任何「写答案」的 LLM 调用，AI 只做一件事：听懂
  求职者想问哪一类。
- 只同步事实，不代 HR 下结论：进度答复只映射 result 表里已记录的状态；
  「淘汰」这类敏感结论不由 AI 宣判，统一引导到 HR 官方通知（口径红线）。
- 进度查询必须凭查询码：求职者没有账号，凭投递回执的 8 位查询码确认
  「查的是自己的进度」；无码不报状态、码无效明说，绝不模糊回应。
- LLM 调用落 llm_call_log（step=cs_intent）：与模块一/二口径一致，
  trace_id 串起 cs_message 与 llm_call_log 就是全链路审计。
"""
from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass
from typing import Optional, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from sqlalchemy import select

from ..llm.gateway import GatewayError, get_gateway
from ..llm.log import INPUT_SUMMARY_LIMIT, log_call
from ..llm.parsing import _AttemptError, _extract_json
from ..knowledge2.qa_cache import normalize_question
from ..models import get_candidate_by_query_code, get_job, get_result_by_candidate
from ..orm import Result

# ---------- 固定话术（前端好识别，口径统一可测试） ----------

GREETING_REPLY = (
    "您好！我是招聘智能客服助手，可以帮您：\n"
    "1. 查询在招岗位的 JD 要求（直接问我「岗位有什么要求」）；\n"
    "2. 查询简历审核进度（请提供您投递回执上的 8 位查询码）。\n"
    "请问有什么可以帮您？"
)
REFUSE_REPLY = (
    "抱歉，我只能回答两类问题：在招岗位的 JD 要求、简历审核进度。"
    "其他问题（如薪酬谈判、面试安排）请联系 HR 确认。"
)
NO_JOB_REPLY = "当前暂无在招岗位信息，请稍后再来查看。"
ASK_CODE_REPLY = "查询审核进度需要您投递回执上的 8 位查询码，请提供查询码后再问我。"
INVALID_CODE_REPLY = "该查询码没有匹配到记录，请核对回执上的查询码后重试。"

# 进度状态 → 求职者可见口径（只报已记录的事实，不透出评分/评语/内部结论）
REPLY_NO_RESULT = "您的简历已收到，还没有进入 AI 初筛环节，请耐心等待。"
REPLY_WAITING_HR = "您的简历已完成 AI 初筛，正在等待 HR 复核，请耐心等待。"
REPLY_PASSED = "HR 已完成复核：您的简历已通过初筛，HR 会尽快与您联系，请保持通讯畅通。"
REPLY_PROCESS_ENDED = "该岗位本批次的筛选流程已经结束，正式结果请以 HR 的官方通知为准。"

# 意图常量（llm 提示词与规则兜底共用同一套取值，避免两边口径漂移）
INTENT_JD = "jd"
INTENT_PROGRESS = "progress"
INTENT_CHAT = "chat"
INTENT_OUT = "out"
VALID_INTENTS = (INTENT_JD, INTENT_PROGRESS, INTENT_CHAT, INTENT_OUT)

# 规则兜底（LLM 不可用时）：与 qa_graph 的 intent_gate 同思路
_RULE_CHAT_RE = re.compile(
    r"^(你好|您好|hi|hello|嗨|哈喽|在吗|在么|谢谢|多谢|麻烦了|再见|拜拜)[!！?？.。，,~\s]*$",
    re.IGNORECASE,
)
_RULE_JD_RE = re.compile(r"岗位|jd|职位|招聘|招什么|任职|要求", re.IGNORECASE)
_RULE_PROGRESS_RE = re.compile(
    r"进度|状态|审核|筛选|结果|过了吗|通过了吗|查询码|简历.*了吗|到哪一步|走到哪|到哪了|有没有消息"
)


class CsState(TypedDict, total=False):
    # 输入
    message: str
    query_code: str             # 可选：求职者提供的进度查询码
    trace_id: str
    gate: str                   # 条件边路由标记
    intent: str                 # jd / progress / chat / out
    intent_source: str          # llm / rule（识别来源，落 cs_message 供指标统计）
    # 终态
    reply: str
    refused: bool
    final: Optional[dict]       # {"reply", "intent", "intent_source", "refused"}


@dataclass
class CsContext:
    """运行时依赖（与 State 分离，对齐 screen_graph / qa_graph 的 Runtime 模式）"""
    session: object      # SQLAlchemy Session（查 job/candidate/result）
    gateway: object      # backend.llm.gateway.Gateway（意图识别唯一出口）


# ==================== 意图识别 ====================

INTENT_SYSTEM = (
    "你是招聘智能客服的意图分类器。把求职者的消息分成四类之一：\n"
    "- jd：询问在招岗位的要求（岗位、职责、技能、学历、经验等）；\n"
    "- progress：询问自己简历的审核/筛选进度或结果；\n"
    "- chat：纯问候寒暄（你好/谢谢/再见等）；\n"
    "- out：以上三类之外的一切问题（薪酬、面试安排、闲聊话题等）。\n"
    "只输出一个 JSON 对象，格式：{\"intent\": \"jd\"}"
)


def classify_by_rule(message: str) -> tuple[str, str]:
    """规则兜底分类：整句只有问候词才算 chat；岗位/进度各按关键词命中；
    什么都不命中一律 out——宁可拒答引导，也不硬答范围外问题。"""
    q = normalize_question(message)
    if not q:
        return INTENT_OUT, "rule"
    if _RULE_CHAT_RE.match(q):
        return INTENT_CHAT, "rule"
    if _RULE_JD_RE.search(q):
        return INTENT_JD, "rule"
    if _RULE_PROGRESS_RE.search(q):
        return INTENT_PROGRESS, "rule"
    return INTENT_OUT, "rule"


def _log_intent(state: CsState, ctx: CsContext, prompt: str, content: str,
                usage: dict, ok: bool, fail_reason: str, started: float) -> None:
    """意图识别调用落 llm_call_log（每次一行，与模块一/二口径一致）"""
    m = getattr(ctx.gateway, "model", "")
    model = str(m) if m else "gateway"
    log_call(
        ctx.session,
        step="cs_intent",
        model=model,
        input_summary=prompt[:INPUT_SUMMARY_LIMIT],
        output_raw=content or f"[{fail_reason}]",
        duration_ms=int((time.monotonic() - started) * 1000),
        status="success" if ok else "failure",
        failure_reason=fail_reason,
        retry_count=1,
        token_usage=usage or "",
        trace_id=state["trace_id"],
    )


def intent_node(state: CsState, runtime: Runtime[CsContext]) -> dict:
    """意图识别：LLM 结构化输出分类，失败降级规则白名单

    LLM 分类失败（未配置/超时/返回非法）不是客服的「核心能力缺失」——
    规则兜底后客服依然可用，因此这里不抛 GatewayError，降级继续。
    """
    ctx = runtime.context
    prompt = f"【求职者消息】\n{state['message']}"
    if (state.get("query_code") or "").strip():
        prompt += "\n（求职者已提供查询码）"
    fallback_intent, _ = classify_by_rule(state["message"])
    started = time.monotonic()
    try:
        content, usage = ctx.gateway.chat(step="cs_intent", system=INTENT_SYSTEM, user=prompt)
    except _AttemptError as exc:
        _log_intent(state, ctx, prompt, "", {}, False, exc.reason, started)
        return {"intent": fallback_intent, "intent_source": "rule", "gate": fallback_intent}
    except GatewayError:
        # 配置类错误同样降级（意图识别不是硬前提，客服不因 LLM 缺席而不可用）
        return {"intent": fallback_intent, "intent_source": "rule", "gate": fallback_intent}
    _log_intent(state, ctx, prompt, content, usage, True, "", started)
    data = _extract_json(content)
    intent = str(data.get("intent") or "").strip().lower() if isinstance(data, dict) else ""
    if intent not in VALID_INTENTS:
        return {"intent": fallback_intent, "intent_source": "rule", "gate": fallback_intent}
    return {"intent": intent, "intent_source": "llm", "gate": intent}


# ==================== 四个应答节点（全部模板直出，零生成） ====================

def _final(state: CsState, intent: str, reply: str, *, refused: bool) -> dict:
    """统一终态结构（API 层直接返回给前端，cs_message 落库用同一份）"""
    return {
        "reply": reply, "intent": intent,
        "intent_source": state.get("intent_source", "rule"),
        "refused": refused,
    }


def jd_query(state: CsState, runtime: Runtime[CsContext]) -> dict:
    """JD 咨询：读 HR 已确认的岗位配置，模板直出；无岗位/未确认如实告知"""
    job = get_job(runtime.context.session)
    if not job or job.get("status") != "已确认":
        return {"reply": NO_JOB_REPLY, "refused": False,
                "final": _final(state, INTENT_JD, NO_JOB_REPLY, refused=False)}
    exp = f"{job.get('exp_years')} 年以上" if job.get("exp_years") else "不限"
    lines = [
        f"当前在招岗位：【{job.get('name')}】",
        f"- 经验要求：{exp}",
        f"- 学历要求：{job.get('edu_requirement') or '不限'}",
    ]
    skills = job.get("skills") or []
    # skills 元素两种形态：手敲是字符串，JD 拆解是 {name, type, source} 对象——
    # 客服只报技能名，不透出内部判定结构（type/source 是筛选口径，非岗位要求）
    names = [s if isinstance(s, str) else str(s.get("name") or "") for s in skills]
    names = [n.strip() for n in names if n.strip()]
    if names:
        lines.append(f"- 技能要求：{'、'.join(names)}")
    constraints = (job.get("constraints") or "").strip()
    if constraints:
        lines.append(f"- 其他说明：{constraints}")
    lines.append("以上为 HR 已确认的岗位要求，期待您的投递。")
    reply = "\n".join(lines)
    return {"reply": reply, "refused": False,
            "final": _final(state, INTENT_JD, reply, refused=False)}


def progress_query(state: CsState, runtime: Runtime[CsContext]) -> dict:
    """进度查询：凭查询码确认身份后映射已记录的状态；无码/码无效如实告知

    口径红线：不透出评分、评语、AI 结论细节；「淘汰」不由 AI 宣判，
    统一引导到 HR 官方通知。
    """
    session = runtime.context.session
    code = (state.get("query_code") or "").strip()
    if not code:
        return {"reply": ASK_CODE_REPLY, "refused": False,
                "final": _final(state, INTENT_PROGRESS, ASK_CODE_REPLY, refused=False)}
    cand = get_candidate_by_query_code(session, code)
    if not cand:
        return {"reply": INVALID_CODE_REPLY, "refused": False,
                "final": _final(state, INTENT_PROGRESS, INVALID_CODE_REPLY, refused=False)}
    result = get_result_by_candidate(session, cand["id"])
    if not result:
        reply = REPLY_NO_RESULT
    elif result.get("human_decision") == "通过":
        reply = REPLY_PASSED
    elif result.get("human_decision") == "淘汰":
        reply = REPLY_PROCESS_ENDED
    else:
        # 无人工判定 / 待复核 / AI 结论任一状态：对外都只说「等待 HR 复核」
        reply = REPLY_WAITING_HR
    return {"reply": reply, "refused": False,
            "final": _final(state, INTENT_PROGRESS, reply, refused=False)}


def small_talk(state: CsState) -> dict:
    """问候寒暄固定话术：不查库、不调 LLM，顺带把客服能力范围讲清楚"""
    return {"reply": GREETING_REPLY, "refused": False,
            "final": _final(state, INTENT_CHAT, GREETING_REPLY, refused=False)}


def refuse(state: CsState) -> dict:
    """范围外规范拒答：能力范围之外一律引导到 HR，绝不硬答（refused=True 供统计）"""
    return {"reply": REFUSE_REPLY, "refused": True,
            "final": _final(state, INTENT_OUT, REFUSE_REPLY, refused=True)}


# ==================== 条件边与组装 ====================

def route_by_gate(state: CsState) -> str:
    """条件边统一路由：返回各节点写入的 gate 值（与 qa_graph 同模式）"""
    return state["gate"]


def _build_graph() -> object:
    g = StateGraph(CsState, context_schema=CsContext)
    g.add_node("intent_node", intent_node)
    g.add_node("jd_query", jd_query)
    g.add_node("progress_query", progress_query)
    g.add_node("small_talk", small_talk)
    g.add_node("refuse", refuse)

    g.add_edge(START, "intent_node")
    g.add_conditional_edges(
        "intent_node", route_by_gate,
        {INTENT_JD: "jd_query", INTENT_PROGRESS: "progress_query",
         INTENT_CHAT: "small_talk", INTENT_OUT: "refuse"},
    )
    g.add_edge("jd_query", END)
    g.add_edge("progress_query", END)
    g.add_edge("small_talk", END)
    g.add_edge("refuse", END)
    return g.compile()


GRAPH = _build_graph()


def run_cs(session, message: str, query_code: str = "", gateway=None) -> dict:
    """执行一轮 AI 客服对话，返回最终结果 dict（llm_call_log 已落库，
    cs_message 由 API 层补落——user/assistant 两行都要记，图里只管回答）

    gateway 供测试注入替身；生产用单例。
    """
    ctx = CsContext(
        session=session,
        gateway=gateway if gateway is not None else get_gateway(),
    )
    initial: CsState = {
        "message": message,
        "query_code": query_code or "",
        "trace_id": f"cs-{uuid.uuid4().hex[:12]}",
        "gate": "",
        "intent": "",
        "intent_source": "rule",
        "reply": "",
        "refused": False,
    }
    final = GRAPH.invoke(initial, context=ctx)
    return {"trace_id": initial["trace_id"], **final["final"]}
