"""AI 客服任务链测试：意图识别（LLM 分类 + 规则兜底）、JD 模板直出、
进度查询（无码/无效码/四种状态口径）、范围外拒答、cs_message 落库、
公开接口鉴权与限流——全部用 FakeGateway / make_session，不打真实 LLM"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402

from backend import models  # noqa: E402
from backend.api.cs import _reset_rate_limit  # noqa: E402
from backend.graphs.cs_graph import (  # noqa: E402
    ASK_CODE_REPLY,
    GREETING_REPLY,
    INTENT_JD,
    INTENT_OUT,
    INVALID_CODE_REPLY,
    REFUSE_REPLY,
    REPLY_NO_RESULT,
    REPLY_PASSED,
    REPLY_PROCESS_ENDED,
    REPLY_WAITING_HR,
    classify_by_rule,
    run_cs,
)
from backend.llm.parsing import _AttemptError  # noqa: E402
from backend.orm import Candidate, CsMessage, LlmCallLog, Result  # noqa: E402
from tests.support import anon_client, make_session  # noqa: E402


class FakeGateway:
    """按脚本返回意图 JSON 的假网关（异常项模拟 LLM 不可用，走规则兜底）"""

    model = "fake-gateway"

    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.calls = 0

    def chat(self, step, system, user, client=None):
        self.calls += 1
        payload = self.payloads[min(self.calls - 1, len(self.payloads) - 1)]
        if isinstance(payload, Exception):
            raise payload
        return json.dumps(payload, ensure_ascii=False), {}


def _seed_candidate(session, name="张明", resume="张明 | 产品经理\n5 年经验"):
    return models.insert_candidate(session, name, resume)


def _set_result(session, candidate_id, *, conclusion="待复核", human_decision=None):
    models.upsert_result(session, {"candidate_id": candidate_id, "score": 72,
                                   "conclusion": conclusion, "engine": "rule"})
    if human_decision is not None:
        res = session.execute(
            select(Result).where(Result.candidate_id == candidate_id)
        ).scalar_one()
        models.set_human_decision(session, res.id, human_decision)


# ==================== 意图识别 ====================

def test_rule_intent_classification():
    """规则兜底：问候/岗位/进度/范围外四类各归其位；不命中一律 out"""
    assert classify_by_rule("你好")[0] == "chat"
    assert classify_by_rule("岗位有什么要求")[0] == "jd"
    assert classify_by_rule("我的简历审核到哪一步了")[0] == "progress"
    assert classify_by_rule("帮我写一份周报")[0] == "out"
    assert classify_by_rule("工资多少")[0] == "out"  # 不命中任何白名单 → 拒答不硬答


def test_llm_intent_and_fallback_to_rule():
    """LLM 分类成功走 llm 来源；LLM 挂掉/返回非法 JSON 降级规则来源"""
    session = make_session()
    gw = FakeGateway([{"intent": "progress"}])          # LLM 说出规则判不出的意图
    r = run_cs(session, "我上周投的那份怎么样了", gateway=gw)
    assert r["intent"] == "progress" and r["intent_source"] == "llm"
    assert gw.calls == 1  # 确认真的调了 LLM

    gw2 = FakeGateway([{"intent": "jd"}])
    r2 = run_cs(session, "岗位要求是什么", gateway=gw2)
    assert r2["intent"] == "jd" and r2["intent_source"] == "llm"

    gw3 = FakeGateway([_AttemptError("timeout", "超时")])
    r3 = run_cs(session, "岗位要求是什么", gateway=gw3)
    assert r3["intent"] == "jd" and r3["intent_source"] == "rule"  # 降级规则，业务不中断

    gw4 = FakeGateway([{"intent": "周报"}])             # 非法取值 → 规则兜底
    r4 = run_cs(session, "你好", gateway=gw4)
    assert r4["intent"] == "chat" and r4["intent_source"] == "rule"


def test_intent_call_logged():
    """意图识别的 LLM 调用落 llm_call_log（step=cs_intent，trace_id 可串联）"""
    session = make_session()
    gw = FakeGateway([{"intent": "chat"}])
    r = run_cs(session, "你好", gateway=gw)
    logs = session.execute(
        select(LlmCallLog).where(LlmCallLog.step == "cs_intent")
    ).scalars().all()
    assert len(logs) == 1
    assert logs[0].trace_id == r["trace_id"] and logs[0].status == "success"


# ==================== JD 咨询 ====================

def test_jd_query_template_reply():
    """JD 咨询：模板直出已确认岗位要求；无岗位如实告知"""
    session = make_session()
    r = run_cs(session, "岗位有什么要求", gateway=FakeGateway([{"intent": "jd"}]))
    assert r["intent"] == "jd" and r["refused"] is False
    assert "当前暂无在招岗位信息" in r["reply"]  # 空库：无岗位如实说

    models.save_job(session, {"name": "电商运营专员", "exp_years": 2,
                              "edu_requirement": "本科", "skills": ["选品", "投放"],
                              "constraints": "能接受大促加班"})
    r2 = run_cs(session, "岗位有什么要求", gateway=FakeGateway([{"intent": "jd"}]))
    assert "电商运营专员" in r2["reply"]
    assert "2 年以上" in r2["reply"] and "本科" in r2["reply"]
    assert "选品、投放" in r2["reply"] and "大促加班" in r2["reply"]
    assert "HR 已确认" in r2["reply"]


# ==================== 进度查询 ====================

def test_progress_requires_code():
    """进度查询：无码不报状态、无效码明说，绝不模糊回应"""
    session = make_session()
    r = run_cs(session, "我的简历审核到哪一步了", gateway=FakeGateway([{"intent": "progress"}]))
    assert r["reply"] == ASK_CODE_REPLY and r["refused"] is False

    r2 = run_cs(session, "帮我查下进度", query_code="ZZZZZZZZ",
                gateway=FakeGateway([{"intent": "progress"}]))
    assert r2["reply"] == INVALID_CODE_REPLY


def test_progress_status_mapping():
    """四种已记录状态 → 求职者口径：不透出分数/评语，淘汰不由 AI 宣判"""
    session = make_session()
    cid = _seed_candidate(session)
    cand = session.get(Candidate, cid)
    code = cand.query_code
    assert code and len(code) == 8

    # 未进入初筛
    r = run_cs(session, "进度如何", query_code=code,
               gateway=FakeGateway([{"intent": "progress"}]))
    assert r["reply"] == REPLY_NO_RESULT

    # AI 初筛完成，待 HR 复核
    _set_result(session, cid, conclusion="待复核")
    r2 = run_cs(session, "进度如何", query_code=code.lower(),  # 小写输入也能查到（归一化）
                gateway=FakeGateway([{"intent": "progress"}]))
    assert r2["reply"] == REPLY_WAITING_HR

    # HR 复核通过
    _set_result(session, cid, human_decision="通过")
    r3 = run_cs(session, "我通过了吗", query_code=code,
                gateway=FakeGateway([{"intent": "progress"}]))
    assert r3["reply"] == REPLY_PASSED

    # HR 判定淘汰：流程结束口径，不由 AI 宣判淘汰
    _set_result(session, cid, human_decision="淘汰")
    r4 = run_cs(session, "结果出了吗", query_code=code,
                gateway=FakeGateway([{"intent": "progress"}]))
    assert r4["reply"] == REPLY_PROCESS_ENDED
    assert "淘汰" not in r4["reply"] and "分数" not in r4["reply"]


# ==================== 范围外拒答与闲聊 ====================

def test_out_of_scope_refusal_and_greeting():
    session = make_session()
    r = run_cs(session, "帮我写一份周报", gateway=FakeGateway([{"intent": "out"}]))
    assert r["reply"] == REFUSE_REPLY and r["refused"] is True and r["intent"] == "out"
    r2 = run_cs(session, "你好", gateway=FakeGateway([{"intent": "chat"}]))
    assert r2["reply"] == GREETING_REPLY and r2["refused"] is False


# ==================== API 层 ====================

def test_cs_api_public_and_logging():
    """公开接口无需登录；user/assistant 各落一行 cs_message；trace_id 串联"""
    _reset_rate_limit()
    c = anon_client()
    r = c.post("/api/cs/chat", json={"message": "岗位有什么要求", "session_key": "sk-1"})
    assert r.status_code == 200
    body = r.get_json()
    assert body["ok"] is True and body["intent"] in (INTENT_JD, INTENT_OUT)  # 规则路径
    session = make_session(c.application.config["DB_PATH"])
    msgs = session.execute(
        select(CsMessage).where(CsMessage.session_key == "sk-1").order_by(CsMessage.id)
    ).scalars().all()
    assert [m.role for m in msgs] == ["user", "assistant"]
    assert msgs[1].trace_id == body["trace_id"]
    assert msgs[1].intent_source in ("llm", "rule")


def test_cs_api_validation_and_rate_limit():
    """空消息 400；超长消息 400；同 IP 超限 429（限流在校验之前，400 也占额度）"""
    _reset_rate_limit()
    c = anon_client()
    assert c.post("/api/cs/chat", json={"message": ""}).status_code == 400
    assert c.post("/api/cs/chat", json={"message": "好" * 501}).status_code == 400
    for i in range(8):  # 已耗 2 次，再 8 次正好到 10 次上限，全部放行
        assert c.post("/api/cs/chat", json={"message": f"你好{i}"}).status_code == 200
    assert c.post("/api/cs/chat", json={"message": "你好10"}).status_code == 429
    _reset_rate_limit()


def test_cs_code_api_requires_hr():
    """查询码读取：hr 可读、匿名 401（登录守卫沿用现有体系）"""
    from tests.support import make_app

    app = make_app()
    session = make_session(app.config["DB_PATH"])
    cid = _seed_candidate(session)
    c = app.test_client()
    assert c.get(f"/api/cs/code/{cid}").status_code == 401  # 匿名
    assert c.post("/api/login", json={"username": "admin", "password": "admin123"}).status_code == 200
    r = c.get(f"/api/cs/code/{cid}")
    assert r.status_code == 200 and len(r.get_json()["query_code"]) == 8


def test_cs_page_public():
    """/cs 页面公开可访问（求职者无需登录）；page4.html 静态直连仍被守卫"""
    c = anon_client()
    r = c.get("/cs")
    assert r.status_code == 200 and b"csInput" in r.data
