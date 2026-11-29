"""LangGraph 任务链单元测试：直接驱动 run_screen（不经 HTTP），
覆盖图的各条条件边：短简历、无 LLM 降级、预算耗尽、evidence 回环、越权、置信度分流"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backend.graphs.screen_graph import run_screen  # noqa: E402
from tests.support import make_session  # noqa: E402

JOB = {
    "id": 1,
    "name": "AI产品经理",
    "exp_years": 3,
    "edu_requirement": "本科",
    "threshold": 70,
    "skills": [
        {"name": "RAG", "type": "must"},
        {"name": "Python", "type": "bonus"},
    ],
    "constraints": "无",
}

RESUME = (
    "张三 | AI产品经理\n"
    "【工作经历】2021.06-至今 某科技公司 AI产品经理\n"
    "- 主导RAG检索增强生成知识库问答系统从0到1上线\n"
    "- 熟悉Python与大模型应用开发，5年产品经验\n"
    "【教育】2015-2019 某大学 计算机科学与技术 本科\n"
)

GOOD_PAYLOAD = {
    "judgments": [
        {"item": "RAG", "type": "must", "verdict": "matched",
         "evidence": "主导RAG检索增强生成知识库问答系统从0到1上线"},
        {"item": "Python", "type": "bonus", "verdict": "matched",
         "evidence": "熟悉Python与大模型应用开发"},
        {"item": "经验年限", "type": "exp", "verdict": "matched",
         "evidence": "5年产品经验", "years_in_resume": 5},
        {"item": "学历", "type": "edu", "verdict": "matched",
         "evidence": "计算机科学与技术 本科"},
    ],
    "risks": [],
    "need_human_review": False,
    "review_reasons": [],
    "confidence": 0.85,
}


def _conn():
    """返回 SQLAlchemy Session（数据层迁移：run_screen 的 conn 形参即 Session）"""
    return make_session()


class FakeLLM:
    """按脚本顺序返回 payload 的假 LLM（与 test_f3_chain 同款）"""

    model = "fake-model"

    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.calls = 0

    def _next(self):
        data = self.payloads[min(self.calls - 1, len(self.payloads) - 1)]
        return {
            "ok": True,
            "data": data,
            "output_raw": json.dumps(data, ensure_ascii=False),
            "duration_ms": 7,
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            "failure_reason": "",
        }

    def attempt_screen(self, job, resume_text, strict_json=False, strict_evidence=False):
        self.calls += 1
        return self._next()


class FailingLLM:
    """每次都返回指定失败分类的假 LLM，记录每次调用的 strict 参数"""

    model = "failing-model"

    def __init__(self, failure_reason: str):
        self.failure_reason = failure_reason
        self.calls = 0
        self.strict_json_flags: list[bool] = []
        self.strict_evidence_flags: list[bool] = []

    def attempt_screen(self, job, resume_text, strict_json=False, strict_evidence=False):
        self.calls += 1
        self.strict_json_flags.append(strict_json)
        self.strict_evidence_flags.append(strict_evidence)
        return {
            "ok": False,
            "data": None,
            "output_raw": f"[{self.failure_reason}] mock error",
            "duration_ms": 3,
            "usage": {},
            "failure_reason": self.failure_reason,
        }


def _candidate(resume=RESUME, cid=7):
    return {"id": cid, "name": "张三", "resume_text": resume}


def test_graph_short_resume_skips_llm():
    """<30 字简历：不调 LLM，直接规则兜底 + 优先队列"""
    session = _conn()
    fake = FakeLLM([GOOD_PAYLOAD])
    res = run_screen(session, JOB, _candidate(resume="张三"), fake)
    assert fake.calls == 0, "短简历不得触发 LLM 调用"
    assert res["engine"] == "rule"
    assert res["queue"] == "priority"
    assert res["need_human"] == 1
    assert "系统兜底" in res["reason"]
    session.close()


def test_graph_no_llm_degrades():
    """llm=None → 降级规则打分，engine=rule，原因标注未配置LLM"""
    session = _conn()
    res = run_screen(session, JOB, _candidate(), llm=None)
    assert res["engine"] == "rule"
    assert res["queue"] == "priority"
    assert "未配置LLM" in res["reason"]
    session.close()


def test_graph_budget_exhausted_degrades_with_strict():
    """invalid_json 预算 2 次：共 3 次调用，第 3 次带 strict_json，耗尽后降级"""
    session = _conn()
    fake = FailingLLM("invalid_json")
    res = run_screen(session, JOB, _candidate(), fake)
    assert fake.calls == 3, "1 次首发 + 2 次预算重试 = 3 次"
    assert fake.strict_json_flags[0] is False
    assert fake.strict_json_flags[1] is False
    assert fake.strict_json_flags[2] is True, "第 2 次重试起加严格格式约束"
    assert res["engine"] == "rule"
    assert "AI调用失败(invalid_json)" in res["reason"]
    session.close()


def test_graph_timeout_budget_single_retry():
    """timeout 预算 1 次：共 2 次调用后降级"""
    session = _conn()
    fake = FailingLLM("timeout")
    res = run_screen(session, JOB, _candidate(), fake)
    assert fake.calls == 2, "1 次首发 + 1 次重试 = 2 次"
    assert res["engine"] == "rule"
    session.close()


def test_graph_evidence_loop_three_calls_then_priority():
    """evidence 全捏造：回环 2 次共 3 调用，结果进优先队列且原因含校验失败"""
    session = _conn()
    fake_payload = {
        **GOOD_PAYLOAD,
        "judgments": [
            {"item": "RAG", "type": "must", "verdict": "matched",
             "evidence": "这句证据是编造的并不在简历中"},
            *GOOD_PAYLOAD["judgments"][1:],
        ],
    }
    fake = FakeLLM([fake_payload])
    res = run_screen(session, JOB, _candidate(), fake)
    assert fake.calls == 3
    assert res["queue"] == "priority"
    assert "找不到原文" in res["reason"]
    session.close()


def test_graph_blacklist_terminal_verdict():
    """越权终态词 → 该条作废降级 + 强制优先 + 原因含越权"""
    session = _conn()
    evil = {
        **GOOD_PAYLOAD,
        "judgments": [
            {"item": "RAG", "type": "must", "verdict": "已通过",
             "evidence": "主导RAG检索增强生成知识库问答系统从0到1上线"},
            *GOOD_PAYLOAD["judgments"][1:],
        ],
        "conclusion": "通过",
    }
    res = run_screen(session, JOB, _candidate(), FakeLLM([evil]))
    rag = [v for v in res["verdicts"] if v["item"] == "RAG"][0]
    assert rag["verdict"] == "insufficientEvidence"
    assert res["queue"] == "priority"
    assert "越权" in res["reason"]
    session.close()


def test_graph_conf_threshold_priority():
    """岗位 conf_threshold 0.9 > 模型置信度 0.85 → 低置信强制优先"""
    session = _conn()
    res = run_screen(session,{**JOB, "conf_threshold": 0.9}, _candidate(),
                     FakeLLM([GOOD_PAYLOAD]))
    assert res["queue"] == "priority"
    assert res["confidence"] == "低"
    session.close()


def test_graph_chain_success_batch():
    """正常链路：engine=chain、满分、批量队列、need_human=0"""
    session = _conn()
    res = run_screen(session, JOB, _candidate(), FakeLLM([GOOD_PAYLOAD]))
    assert res["engine"] == "chain"
    assert res["score"] == 100
    assert res["conclusion"] == "通过"
    assert res["queue"] == "batch"
    assert res["need_human"] == 0
    session.close()


def test_guardrail_string_reasons_not_char_split():
    """模型把依据返回成字符串时，guardrail 不得按字符拆分（曾导致前端「全；部；m；u」乱码）"""
    from backend.graphs.screen_graph import guardrail
    out = guardrail({"data": {
        **GOOD_PAYLOAD,
        "suggested_result": "建议待复核",
        "suggestion_reasons": "全部 must 项证据充分，仅工作地点存疑",
        "review_reasons": "must 项证据不足",
    }})
    assert out["suggestion_reasons"] == ["全部 must 项证据充分，仅工作地点存疑"]
    assert out["model_reasons"] == ["must 项证据不足"]
