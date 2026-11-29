"""政策问答任务链测试：意图分流、零召回拒答、引用校验回环、缓存命中与版本失效、
badcase 落库、llm_call_log 审计——全部用 FakeRetriever / FakeGateway，不打真实 ES/Qdrant/LLM"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402

from backend.graphs.qa_graph import (  # noqa: E402
    REFUSE_REPLY,
    SMALL_TALK_REPLY,
    citation_problems,
    run_qa,
)
from backend.knowledge2 import policy  # noqa: E402
from backend.knowledge2.qa_cache import QaCache  # noqa: E402
from backend.knowledge2.retriever import FakeRetriever, HybridRetriever  # noqa: E402
from backend.llm.gateway import GatewayError  # noqa: E402
from backend.llm.parsing import _AttemptError  # noqa: E402
from backend.orm import LlmCallLog, QaBadcase  # noqa: E402
from tests.support import make_session  # noqa: E402

# 固定政策片段与「合法回答」脚本（quote 是 chunk 原文的归一化子串）
CHUNK_TEXT = "员工累计工作已满1年不满10年的，年休假5天；已满10年不满20年的，年休假10天。"
CHUNK = {"text": CHUNK_TEXT, "doc_key": "annual_leave",
         "version_no": 2, "seq": 3, "ref": "annual_leave#2"}
GOOD_PAYLOAD = {
    "answer": "累计工作已满1年不满10年的，年休假5天。[来源:annual_leave#3]",
    "unsure": False,
    "quotes": [{"ref": "annual_leave#3", "quote": "已满1年不满10年的，年休假5天"}],
}
# 引用了不存在的片段（编造来源）→ 引用校验失败
BAD_PAYLOAD = {
    "answer": "不相关的内容。[来源:annual_leave#9]",
    "unsure": False,
    "quotes": [{"ref": "annual_leave#9", "quote": "编造的句子"}],
}
# 模型自认政策片段不足以回答
UNSURE_PAYLOAD = {
    "answer": REFUSE_REPLY,
    "unsure": True,
    "quotes": [],
}

QUESTION = "年假怎么休？"


class FakeGateway:
    """按脚本返回 chat JSON 的假网关（embed 可配置抛 GatewayError，模拟未配置）"""

    model = "fake-gateway"

    def __init__(self, payloads, embed_error=False):
        self.payloads = list(payloads)
        self.calls = 0
        self.embed_error = embed_error

    def chat(self, step, system, user, client=None):
        self.calls += 1
        payload = self.payloads[min(self.calls - 1, len(self.payloads) - 1)]
        if isinstance(payload, Exception):
            raise payload
        return json.dumps(payload, ensure_ascii=False), {"prompt_tokens": 10, "completion_tokens": 5}

    def embed(self, texts, *, step="embed", conn=None, **kw):
        if self.embed_error:
            raise GatewayError("Embedding 供应商未配置：请设置 LLM_PROVIDER_EMBED")
        return [[0.1, 0.2, 0.3] for _ in texts]


def _badcases(session):
    return session.execute(select(QaBadcase).order_by(QaBadcase.id)).scalars().all()


def _qa_logs(session):
    return session.execute(
        select(LlmCallLog).where(LlmCallLog.step == "policy_qa").order_by(LlmCallLog.id)
    ).scalars().all()


def _run(session, gateway, retriever=None):
    """统一入口：每个测试独立缓存实例，避免进程单例串场"""
    return run_qa(session, QUESTION, gateway=gateway,
                  retriever=retriever if retriever is not None else FakeRetriever(chunks=[CHUNK]),
                  cache=QaCache())


# ==================== 意图分流 ====================

def test_small_talk_short_circuits():
    """闲聊 → 固定话术直出：不检索、不调 LLM、不写缓存、不记 badcase"""
    session = make_session()
    fake = FakeGateway([GOOD_PAYLOAD])
    retriever = FakeRetriever(chunks=[CHUNK])
    cache = QaCache()
    out = run_qa(session, "你好", gateway=fake, retriever=retriever, cache=cache)
    assert out["answer"] == SMALL_TALK_REPLY
    assert out["refused"] is False and out["from_cache"] is False
    assert retriever.calls == 0 and fake.calls == 0
    assert cache.get("任意键") is None, "闲聊不走 finalize，不得写缓存"
    assert _badcases(session) == []
    session.close()


def test_policy_question_goes_through_pipeline():
    """含问候词但实质是政策问题 → 走检索链路（宁可多检索不闲聊硬答）"""
    session = make_session()
    fake = FakeGateway([GOOD_PAYLOAD])
    retriever = FakeRetriever(chunks=[CHUNK])
    out = run_qa(session, "你好，年假怎么休？", gateway=fake, retriever=retriever, cache=QaCache())
    assert retriever.calls == 1
    assert fake.calls == 1
    assert "年休假5天" in out["answer"]


# ==================== 正常链路与缓存 ====================

def test_policy_qa_success_path():
    """正常链路：回答 + 引用去重保序 + llm_call_log(step=policy_qa) 逐次落库"""
    session = make_session()
    fake = FakeGateway([GOOD_PAYLOAD])
    out = _run(session, fake)
    assert out["refused"] is False and out["from_cache"] is False
    assert out["badcase_recorded"] is False
    assert out["citations"] == ["annual_leave#3"]
    logs = _qa_logs(session)
    assert len(logs) == 1 and logs[0].step == "policy_qa"
    assert logs[0].status == "success"
    assert logs[0].trace_id.startswith("qa-")
    session.close()


def test_cache_hit_skips_llm_and_retriever():
    """第二次同问（政策版本未变）→ 缓存命中：from_cache=True，LLM/检索都不再调用"""
    session = make_session()
    fake = FakeGateway([GOOD_PAYLOAD])
    retriever = FakeRetriever(chunks=[CHUNK])
    cache = QaCache()
    first = run_qa(session, QUESTION, gateway=fake, retriever=retriever, cache=cache)
    assert first["from_cache"] is False and fake.calls == 1
    second = run_qa(session, QUESTION, gateway=fake, retriever=retriever, cache=cache)
    assert second["from_cache"] is True
    assert second["answer"] == first["answer"]
    assert fake.calls == 1 and retriever.calls == 1, "缓存命中后不得再调 LLM/检索"
    assert _qa_logs(session) and len(_qa_logs(session)) == 1, "缓存路径不产生新的 LLM 日志"
    session.close()


def test_cache_invalidated_by_new_policy_version():
    """版本失效：上传新版本政策 → 版本组合变化 → 旧缓存键自然失配 → 重新走 LLM"""
    session = make_session()
    fake = FakeGateway([GOOD_PAYLOAD])
    cache = QaCache()
    first = run_qa(session, QUESTION, gateway=fake,
                   retriever=FakeRetriever(chunks=[CHUNK]), cache=cache)
    assert first["from_cache"] is False
    # HR 上传「annual_leave」新版本 → version_map 变化
    policy.save_policy_version(session, "annual_leave", "年假制度",
                               "新版本正文\n\n第二个段落", ["新版本分块一"])
    second = run_qa(session, QUESTION, gateway=fake,
                    retriever=FakeRetriever(chunks=[CHUNK]), cache=cache)
    assert second["from_cache"] is False, "新版本后旧缓存必须失效"
    assert fake.calls == 2, "缓存失效后重新调 LLM"
    session.close()


# ==================== 拒答路径与 badcase ====================

def test_zero_recall_refuses_and_records_badcase():
    """零召回 → 规范拒答 + qa_badcase(reason=refuse)"""
    session = make_session()
    out = _run(session, FakeGateway([GOOD_PAYLOAD]), retriever=FakeRetriever(chunks=[]))
    assert out["refused"] is True
    assert out["answer"] == REFUSE_REPLY
    assert out["citations"] == [] and out["badcase_recorded"] is True
    rows = _badcases(session)
    assert len(rows) == 1
    assert rows[0].reason == "refuse" and rows[0].question == QUESTION
    session.close()


def test_model_unsure_refuses_and_records_badcase():
    """模型自认政策片段不足（unsure=true）→ 同款规范拒答 + badcase"""
    session = make_session()
    out = _run(session, FakeGateway([UNSURE_PAYLOAD]))
    assert out["refused"] is True and out["badcase_recorded"] is True
    rows = _badcases(session)
    assert len(rows) == 1 and rows[0].reason == "refuse"
    session.close()


def test_citation_fail_retries_then_refuses():
    """引用校验失败 → 重试 ≤2 → 仍失败：共 3 次 LLM 调用 + 拒答 + badcase(citation_fail)"""
    session = make_session()
    fake = FakeGateway([BAD_PAYLOAD])
    out = _run(session, fake)
    assert fake.calls == 3, "1 次首发 + 2 次重试"
    assert out["refused"] is True and out["badcase_recorded"] is True
    rows = _badcases(session)
    assert len(rows) == 1 and rows[0].reason == "citation_fail"
    assert "annual_leave#9" in rows[0].detail, "badcase 详情要能看出编造了哪个引用"
    logs = _qa_logs(session)
    assert len(logs) == 3 and [l.retry_count for l in logs] == [1, 2, 3], "每次重试一行日志"
    session.close()


def test_citation_retry_then_success():
    """重试后引用通过 → 正常回答，且不落 badcase（给模型改错的机会用掉了）"""
    session = make_session()
    fake = FakeGateway([BAD_PAYLOAD, GOOD_PAYLOAD])
    out = _run(session, fake)
    assert fake.calls == 2
    assert out["refused"] is False and out["citations"] == ["annual_leave#3"]
    assert _badcases(session) == []
    session.close()


def test_llm_call_failure_refuses_without_badcase():
    """AI 调用失败（超时等）→ 拒答但不记 badcase：服务故障不是知识库的锅"""
    session = make_session()
    out = _run(session, FakeGateway([_AttemptError("timeout", "[timeout] mock")]))
    assert out["refused"] is True
    assert out["badcase_recorded"] is False
    assert "AI 调用失败" in out["answer"] or out["answer"] == REFUSE_REPLY
    assert _badcases(session) == []
    logs = _qa_logs(session)
    assert len(logs) == 1 and logs[0].status == "failure" and logs[0].failure_reason == "timeout"
    session.close()


# ==================== Embedding 未配置冒泡 ====================

class OkEs:
    @staticmethod
    def es_enabled():
        return True

    @staticmethod
    def keyword_search(question, refs, top_k=10):
        return [dict(CHUNK)]


class OkQdrant:
    """enabled 的假 Qdrant（让向量路真正走到 embed 调用）"""

    @staticmethod
    def qdrant_enabled():
        return True

    @staticmethod
    def search(vector, refs, top_k=10):
        return []


def test_embedding_not_configured_bubbles_up():
    """Embedding 未配置 → GatewayError 从 retrieve_hybrid 冒泡（API 层转结构化错误）"""

    def embed(texts, session):
        raise GatewayError("Embedding 供应商未配置：请设置 LLM_PROVIDER_EMBED")

    r = HybridRetriever(embed_fn=embed, version_map_fn=lambda s: {"annual_leave": 2},
                        es=OkEs, qdrant=OkQdrant)
    session = make_session()
    try:
        run_qa(session, QUESTION, gateway=FakeGateway([GOOD_PAYLOAD]),
               retriever=r, cache=QaCache())
        raise AssertionError("GatewayError 应当冒泡到 run_qa 之外")
    except GatewayError:
        pass
    session.close()


# ==================== 引用校验纯函数（与模块一 evidence 同思路） ====================

def test_citation_problems_rules():
    """四条校验规则逐条验证：无标注 / 编造来源 / 摘句非原文子串 / 标注缺佐证"""
    chunks = [dict(CHUNK)]
    assert citation_problems(GOOD_PAYLOAD["answer"], GOOD_PAYLOAD, chunks) == []

    problems = citation_problems("完全没标注的回答", GOOD_PAYLOAD, chunks)
    assert any("没有任何" in p for p in problems)

    problems = citation_problems("内容[来源:other#99]", {"quotes": []}, chunks)
    assert any("不在召回" in p for p in problems)
    assert any("缺少 quotes" in p for p in problems)

    problems = citation_problems(
        "内容[来源:annual_leave#3]",
        {"quotes": [{"ref": "annual_leave#3", "quote": "这句根本不在原文里"}]},
        chunks,
    )
    assert any("子串" in p for p in problems)

    # 空白差异容忍：摘句换行/空格后仍能通过（与 evidence._normalize 同口径）
    problems = citation_problems(
        "内容[来源:annual_leave#3]",
        {"quotes": [{"ref": "annual_leave#3", "quote": "已满1年\n不满10年的， 年休假5天"}]},
        chunks,
    )
    assert problems == []


# ==================== API 层（权限与错误结构，经 Flask test_client） ====================

def test_api_qa_requires_login():
    from tests.support import anon_client

    c = anon_client()
    r = c.post("/api/qa", json={"question": QUESTION})
    assert r.status_code == 401


def test_api_qa_viewer_can_ask():
    """viewer 只读角色也能问答（问答是只读操作）；无政策时零召回拒答"""
    from tests.support import viewer_client

    c = viewer_client()
    r = c.post("/api/qa", json={"question": f"出差补贴怎么算-{id(c)}"})
    assert r.status_code == 200
    data = r.get_json()
    assert data["ok"] is True and data["refused"] is True


def test_api_qa_empty_question_400():
    from tests.support import hr_client

    c = hr_client()
    r = c.post("/api/qa", json={"question": "   "})
    assert r.status_code == 400
    assert r.get_json()["code"] == "EMPTY_QUESTION"


def test_api_policy_upload_permission():
    """viewer 传政策 → 403；hr 缺 content_md → 400"""
    from tests.support import hr_client, viewer_client

    v = viewer_client()
    r = v.post("/api/qa/policy", json={"doc_key": "x", "content_md": "正文"})
    assert r.status_code == 403

    h = hr_client()
    r = h.post("/api/qa/policy", json={"doc_key": "leave", "content_md": "  "})
    assert r.status_code == 400
    assert r.get_json()["code"] == "EMPTY_CONTENT"


def test_api_policy_list_and_qa_page_guard():
    """政策列表登录可读；/qa 页面未登录跳登录页"""
    from tests.support import anon_client, hr_client

    h = hr_client()
    r = h.get("/api/qa/policy")
    assert r.status_code == 200 and r.get_json()["policies"] == []

    a = anon_client()
    r = a.get("/qa")
    assert r.status_code == 302 and "/login" in r.headers["Location"]
