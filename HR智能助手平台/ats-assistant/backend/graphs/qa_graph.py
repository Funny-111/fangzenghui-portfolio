"""员工政策智能问答 LangGraph 任务链（模块二 RAG，与模块一 screen_graph 同风格）

图拓扑（与 PRD 模块二流程逐条对应）：

    START → cache_check ─┬─(hit)────→ END（缓存命中直接返回，from_cache=True）
                         └─(miss)──→ intent_gate ─┬─(chat)────→ small_talk → END
                                                  └─(policy)─→ retrieve_hybrid ─┬─(empty)→ refuse → END
                                                                              └─(hits)─→ answer_llm ─┬─(格式非法且<2次)→ evidence_retry ─┐
                                                                                                                     ├─(check)→ citation_check ─┬─(ok)───→ finalize → END
                                                                                                                     ├─(refuse)→ refuse ←──────┴─(仍失败)──┘
                                                                                                                     └────────────────────────（retry 也回 evidence_retry）

设计动机（为什么每一步长这样）：
- 先查缓存再干活：键 = sha256(问题 + 全部政策当前版本组合)。任何一个政策上传
  新版本，旧键的 hash 自然对不上新键 → 旧答案永远不会被错误复用（版本失效），
  无需遍历清理。命中则零 LLM 调用，费用与延迟双赢。
- 意图分流用规则白名单而不是 LLM：闲聊（你好/谢谢/再见）不值得花一次 LLM
  调用；规则可预期、可测试、零成本。拿不准的一律进政策链路——「下个月几号
  发工资」没有命中任何关键词，但它就是政策问题，宁可多检索也不闲聊硬答。
- 零召回直接拒答：RAG 的可信度来自「政策原文在手」。库里没有任何相关片段还
  硬答 = 编造，宁可规范拒答并落 qa_badcase，给知识库运营留线索。
- 引用必须校验（与模块一 evidence 逐字校验同思路）：LLM 会编造来源编号与
  「看起来像原文」的句子。回答里每个 [来源:doc_key#seq] 必须真的在召回片段里，
  quotes 摘句必须是片段原文的子串（去空白归一化后 in 校验），缺一不可。
- 校验失败重试 ≤2 次：给模型一次「看着错误反馈改答案」的机会；仍失败说明
  大概率答不了，转规范拒答 + badcase(reason=citation_fail)，绝不带病上线。
- LLM 调用每次落 llm_call_log（step=policy_qa）：与模块一口径一致，重试一次
  = 一行，审计能看全链路的调用次数、耗时与 token。
"""
from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass
from typing import Optional, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from ..config import get_config
from ..llm.gateway import GatewayError, get_gateway
from ..llm.log import INPUT_SUMMARY_LIMIT, log_call
from ..llm.parsing import _AttemptError, _extract_json
from ..knowledge2 import badcase, policy, qa_cache
from ..knowledge2.qa_cache import normalize_question
from ..knowledge2.retriever import HybridRetriever

# 规范拒答话术（零召回 / 引用失败 / 模型自认不足 统一口径，前端好识别）
REFUSE_REPLY = "抱歉，当前政策资料中没有找到能回答该问题的内容，请联系 HR 确认。"
# 闲聊固定话术
SMALL_TALK_REPLY = (
    "您好！我是员工政策智能问答助手，负责回答公司规章制度类问题"
    "（如考勤休假、报销流程、入职离职等）。请问有什么政策问题需要帮您查询？"
)
# 引用校验重试上限（与模块一 evidence 回环一致）
MAX_RETRIES = 2

# 闲聊白名单：整句只有问候/寒暄词才算闲聊（政策问题里混个「你好」不影响）
_SMALL_TALK_RE = re.compile(
    r"^(你好|您好|hi|hello|嗨|哈喽|在吗|在么|谢谢|多谢|麻烦了|再见|拜拜|"
    r"早上好|中午好|下午好|晚上好|辛苦了)[!！?？.。，,~\s]*$",
    re.IGNORECASE,
)
# 来源标注：[来源:doc_key#seq]，doc_key 允许中文/字母/数字/符号（不含 ] 与 #）
_REF_RE = re.compile(r"\[来源[:：]\s*([^\]#]+?)#(\d+)\s*\]")


class QaState(TypedDict, total=False):
    # 输入
    question: str
    trace_id: str
    cache_key: str
    gate: str                    # 条件边路由标记
    # 检索
    chunks: list[dict]           # 召回片段（text/doc_key/version_no/seq）
    # LLM 输出与引用校验
    data: Optional[dict]         # {"answer", "unsure", "quotes"}
    answer: str
    citations: list[str]         # 去重保序的 ["doc_key#seq", ...]
    citation_problems: list[str]  # 校验失败原因（重试时反馈给模型）
    retries: int
    calls: int
    # 终态
    refused: bool
    refuse_reason: str
    record_badcase: bool
    badcase_kind: str            # refuse / citation_fail
    final: Optional[dict]        # {"answer", "citations", "from_cache", "refused", "badcase_recorded"}


@dataclass
class QaContext:
    """运行时依赖（与 State 分离，对齐 screen_graph 的 Runtime 模式）"""
    session: object      # SQLAlchemy Session（llm_call_log / qa_badcase 落库用）
    gateway: object      # backend.llm.gateway.Gateway（chat + embed 唯一出口）
    retriever: object    # retriever.Retriever 协议实现
    cache: object        # qa_cache.QaCache


# ==================== 系统提示词 ====================

ANSWER_SYSTEM = (
    "你是公司员工政策问答助手。回答规则：\n"
    "1. 只依据用户消息中的「政策原文片段」回答，禁止使用片段之外的任何知识；\n"
    "2. 回答里每个论断末尾标注来源，格式：[来源:doc_key#seq]"
    "（doc_key 与 seq 取自片段标头「来源:」字样）；\n"
    "3. JSON 的 quotes 数组里为每个用到的来源给出原文摘句，"
    "quote 必须逐字摘自对应片段原文；\n"
    "4. 政策片段不足以回答该问题时，不要编造：answer 输出固定话术"
    "「抱歉，当前政策资料中没有找到能回答该问题的内容，请联系 HR 确认。」"
    "并把 unsure 置为 true；\n"
    "5. 只输出一个 JSON 对象，格式：\n"
    '{"answer": "……[来源:leave#1]……", "unsure": false, '
    '"quotes": [{"ref": "leave#1", "quote": "原文摘句"}]}'
)


def _build_user_prompt(question: str, chunks: list[dict], problems=()) -> str:
    """组装 user 消息：问题 + 召回原文（+ 重试时附上一版的问题清单）"""
    parts = [f"【员工问题】\n{question}", "【政策原文片段】（回答只能依据以下内容）"]
    for i, c in enumerate(chunks, start=1):
        parts.append(f"[片段{i}] 来源:{c['doc_key']}#{c['seq']}\n{c['text']}")
    if problems:
        parts.append(
            "【上一版回答的问题（必须全部修正）】\n"
            + "\n".join(f"- {p}" for p in problems)
        )
    parts.append("请按系统提示只输出一个 JSON 对象。")
    return "\n\n".join(parts)


# ==================== 节点 ====================

def cache_check(state: QaState, runtime: Runtime[QaContext]) -> dict:
    """缓存查询：键 = sha256(问题 + 全部政策当前版本组合)；命中直接终态"""
    ctx = runtime.context
    version_map = policy.version_map(ctx.session)
    key = qa_cache.build_key(state["question"], version_map)
    hit = ctx.cache.get(key)
    if hit is not None:
        # 命中：缓存里存的是 {answer, citations, refused}，补齐展示字段后直接结束
        final = {
            "answer": hit.get("answer", ""),
            "citations": hit.get("citations") or [],
            "from_cache": True,
            "refused": bool(hit.get("refused")),
            "badcase_recorded": False,
        }
        return {"cache_key": key, "final": final, "gate": "hit"}
    return {"cache_key": key, "gate": "miss"}


def is_small_talk(question: str) -> bool:
    """闲聊判定：整句只有问候/寒暄词才算（规则白名单，不花 LLM 调用）"""
    q = normalize_question(question)
    return bool(q) and bool(_SMALL_TALK_RE.match(q))


def intent_gate(state: QaState) -> dict:
    """意图分流：闲聊 → 固定话术；其余一律进政策链路（宁可多检索不硬答）"""
    if is_small_talk(state["question"]):
        return {"gate": "chat"}
    return {"gate": "policy"}


def small_talk(state: QaState) -> dict:
    """闲聊固定话术：不检索、不调 LLM、不写缓存、不记 badcase"""
    return {"final": {
        "answer": SMALL_TALK_REPLY, "citations": [],
        "from_cache": False, "refused": False, "badcase_recorded": False,
    }}


def retrieve_hybrid(state: QaState, runtime: Runtime[QaContext]) -> dict:
    """混合检索（ES keyword + Qdrant ANN + RRF）；零召回 → 规范拒答

    Embedding 未配置 → GatewayError 原样向上抛（本链路核心能力缺失，
    不做半残降级）；API 层捕获后返回结构化错误。
    """
    chunks = runtime.context.retriever.retrieve(state["question"], runtime.context.session)
    if not chunks:
        return {"chunks": [], "gate": "empty", "record_badcase": True,
                "badcase_kind": "refuse", "refuse_reason": "知识库零召回"}
    return {"chunks": chunks, "gate": "hits"}


def refuse(state: QaState, runtime: Runtime[QaContext]) -> dict:
    """规范拒答终态：按需落 qa_badcase（零召回=refuse、引用失败=citation_fail）"""
    recorded = bool(state.get("record_badcase"))
    if recorded:
        badcase.record_badcase(
            runtime.context.session, state["question"],
            state.get("badcase_kind", "refuse"), state.get("refuse_reason", ""),
        )
    return {"refused": True, "final": {
        "answer": REFUSE_REPLY, "citations": [],
        "from_cache": False, "refused": True, "badcase_recorded": recorded,
    }}


def _model_name(gateway) -> str:
    """llm_call_log 的 model 字段：替身对象用其 model 属性，真网关用供应商名"""
    m = getattr(gateway, "model", "")
    if m:
        return str(m)
    return get_config("LLM_PROVIDER_CHAT", "") or "gateway"


def answer_llm(state: QaState, runtime: Runtime[QaContext]) -> dict:
    """单次回答调用 + 落 llm_call_log（每次调用一行，与模块一口径一致）

    - 调用失败（超时/拒答/网络）→ 规范拒答但不记 badcase（服务故障不是
      知识库的锅，落坏例会污染补库数据）；
    - 返回不是合法 JSON / 缺 answer → 视为格式问题，走重试，耗尽后拒答并
      记 citation_fail（模型输出不可用本质是「答案不可信」）。
    """
    ctx = runtime.context
    calls = state.get("calls", 0) + 1
    user = _build_user_prompt(
        state["question"], state.get("chunks") or [],
        problems=state.get("citation_problems") or [],
    )
    started = time.monotonic()
    try:
        content, usage = ctx.gateway.chat(step="policy_qa", system=ANSWER_SYSTEM, user=user)
        ok, fail_reason = True, ""
    except _AttemptError as exc:
        content, usage, ok, fail_reason = "", {}, False, exc.reason
    log_call(
        ctx.session,
        step="policy_qa",
        model=_model_name(ctx.gateway),
        input_summary=user[:INPUT_SUMMARY_LIMIT],
        output_raw=content or f"[{fail_reason}]",
        duration_ms=int((time.monotonic() - started) * 1000),
        status="success" if ok else "failure",
        failure_reason=fail_reason,
        retry_count=calls,
        token_usage=usage or "",
        trace_id=state["trace_id"],
    )
    if not ok:
        return {"calls": calls, "refuse_reason": f"AI 调用失败({fail_reason})",
                "record_badcase": False, "gate": "refuse"}
    data = _extract_json(content)
    if not isinstance(data, dict) or not isinstance(data.get("answer"), str):
        problems = ["AI 返回不是要求的 JSON 格式（缺少 answer 字符串字段）"]
        if state.get("retries", 0) < MAX_RETRIES:
            return {"calls": calls, "data": None,
                    "citation_problems": problems, "gate": "retry"}
        return {"calls": calls, "refuse_reason": "AI 返回格式非法（重试后仍失败）",
                "record_badcase": True, "badcase_kind": "citation_fail", "gate": "refuse"}
    return {"calls": calls, "data": data, "gate": "check"}


def citation_problems(answer_text: str, data: Optional[dict], chunks: list[dict]) -> list[str]:
    """引用校验（纯函数，单测直接驱动）：返回问题清单，空列表 = 全部通过

    四条规则（缺一不可，全部对齐「宁可拒答不编造」的底线）：
    1. answer 里必须有 [来源:doc_key#seq] 标注（要求每个论断标注）；
    2. 每个标注必须真的在召回片段里（防编造来源编号）；
    3. quotes 摘句必须逐字摘自对应片段原文（去空白归一化后子串校验，
       与模块一 domain/evidence.py 同思路，容忍换行/空格差异）；
    4. 每个标注在 quotes 里有摘句佐证（防「标了来源却拿不出原文」）。
    """
    problems: list[str] = []
    chunk_map = {f"{c['doc_key']}#{c['seq']}": c for c in chunks}
    refs = _REF_RE.findall(answer_text or "")
    ref_keys = [f"{dk}#{seq}" for dk, seq in refs]
    if not ref_keys:
        problems.append("回答没有任何 [来源:doc_key#seq] 来源标注")
    for key in dict.fromkeys(ref_keys):
        if key not in chunk_map:
            problems.append(f"引用 [来源:{key}] 不在召回的政策片段中（疑似编造）")

    quotes = (data or {}).get("quotes")
    quoted_refs: set[str] = set()
    for q in quotes if isinstance(quotes, list) else []:
        if not isinstance(q, dict):
            continue
        ref = str(q.get("ref") or "").strip()
        quote = str(q.get("quote") or "")
        quoted_refs.add(ref)
        base = chunk_map.get(ref)
        if base is None:
            problems.append(f"摘句来源 {ref} 不在召回片段中（疑似编造）")
        elif not re.sub(r"\s+", "", quote):
            problems.append(f"摘句 {ref} 内容为空")
        elif re.sub(r"\s+", "", quote) not in re.sub(r"\s+", "", base["text"]):
            problems.append(f"摘句 {ref} 不是对应片段原文的子串（疑似编造）")
    for key in dict.fromkeys(ref_keys):
        if key not in quoted_refs:
            problems.append(f"标注 [来源:{key}] 缺少 quotes 里的原文摘句佐证")
    return problems


def citation_check(state: QaState) -> dict:
    """模型自认不足（unsure）→ 拒答；引用校验通过 → 收尾；失败 → 重试或拒答"""
    data = state.get("data") or {}
    answer = str(data.get("answer") or "")
    if data.get("unsure") is True or not answer.strip():
        # 模型看了片段后自认答不了 → 与零召回同款规范话术，记 badcase
        return {"refuse_reason": "政策片段不足以回答该问题", "record_badcase": True,
                "badcase_kind": "refuse", "gate": "refuse"}
    problems = citation_problems(answer, data, state.get("chunks") or [])
    if not problems:
        # 组装 citations（标注出现顺序去重保序）：["doc_key#seq", ...]
        keys = [f"{dk}#{seq}" for dk, seq in _REF_RE.findall(answer)]
        return {"answer": answer, "citations": list(dict.fromkeys(keys)), "gate": "ok"}
    if state.get("retries", 0) < MAX_RETRIES:
        return {"citation_problems": problems, "gate": "retry"}
    return {"refuse_reason": "引用校验重试后仍失败：" + "；".join(problems),
            "record_badcase": True, "badcase_kind": "citation_fail", "gate": "refuse"}


def evidence_retry(state: QaState) -> dict:
    """证据强化重试：计数 +1，带着 citation_problems 回 answer_llm 重新生成"""
    return {"retries": state.get("retries", 0) + 1}


def finalize(state: QaState, runtime: Runtime[QaContext]) -> dict:
    """成功终态：写缓存（版本失效机制见 qa_cache）→ 返回最终结果"""
    value = {
        "answer": state.get("answer", ""),
        "citations": state.get("citations") or [],
        "refused": False,
    }
    runtime.context.cache.put(state["cache_key"], value)
    return {"final": {
        "answer": value["answer"], "citations": value["citations"],
        "from_cache": False, "refused": False, "badcase_recorded": False,
    }}


# ==================== 条件边与组装 ====================

def route_by_gate(state: QaState) -> str:
    """条件边统一路由：返回 path_map 的键（即各节点写入的 gate 值）"""
    return state["gate"]


def _build_graph() -> object:
    g = StateGraph(QaState, context_schema=QaContext)
    g.add_node("cache_check", cache_check)
    g.add_node("intent_gate", intent_gate)
    g.add_node("small_talk", small_talk)
    g.add_node("retrieve_hybrid", retrieve_hybrid)
    g.add_node("answer_llm", answer_llm)
    g.add_node("citation_check", citation_check)
    g.add_node("evidence_retry", evidence_retry)
    g.add_node("refuse", refuse)
    g.add_node("finalize", finalize)

    g.add_edge(START, "cache_check")
    g.add_conditional_edges(
        "cache_check", route_by_gate, {"hit": END, "miss": "intent_gate"},
    )
    g.add_conditional_edges(
        "intent_gate", route_by_gate, {"chat": "small_talk", "policy": "retrieve_hybrid"},
    )
    g.add_edge("small_talk", END)
    g.add_conditional_edges(
        "retrieve_hybrid", route_by_gate, {"empty": "refuse", "hits": "answer_llm"},
    )
    g.add_conditional_edges(
        "answer_llm", route_by_gate,
        {"check": "citation_check", "retry": "evidence_retry", "refuse": "refuse"},
    )
    g.add_conditional_edges(
        "citation_check", route_by_gate,
        {"ok": "finalize", "retry": "evidence_retry", "refuse": "refuse"},
    )
    g.add_edge("evidence_retry", "answer_llm")  # 重试回环：≤2 次（citation_check 里拦截）
    g.add_edge("refuse", END)
    g.add_edge("finalize", END)
    return g.compile()


GRAPH = _build_graph()


def _default_retriever() -> HybridRetriever:
    """生产检索器：问题向量化走网关（Embedding 未配置时 GatewayError 冒泡）"""
    gw = get_gateway()

    def embed(texts, session=None):
        return gw.embed(texts, step="policy_qa_retrieve", conn=session)

    return HybridRetriever(embed_fn=embed)


def run_qa(session, question: str, gateway=None, retriever=None, cache=None) -> dict:
    """执行一次政策问答，返回最终结果 dict（llm_call_log / qa_badcase 已落库）

    gateway / retriever / cache 供测试注入替身；生产用单例与默认实现。
    Embedding 未配置 → GatewayError 向上抛；API 层转结构化错误。
    """
    ctx = QaContext(
        session=session,
        gateway=gateway if gateway is not None else get_gateway(),
        retriever=retriever if retriever is not None else _default_retriever(),
        cache=cache if cache is not None else qa_cache.get_cache(),
    )
    initial: QaState = {
        "question": question,
        "trace_id": f"qa-{uuid.uuid4().hex[:12]}",
        "cache_key": "",
        "gate": "",
        "chunks": [],
        "data": None,
        "answer": "",
        "citations": [],
        "citation_problems": [],
        "retries": 0,
        "calls": 0,
        "refused": False,
        "refuse_reason": "",
        "record_badcase": False,
        "badcase_kind": "refuse",
    }
    final = GRAPH.invoke(initial, context=ctx)
    return final["final"]
