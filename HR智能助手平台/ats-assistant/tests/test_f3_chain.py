"""F3 任务链测试：JD 拆解、三态判定、evidence 回环、越权黑名单、未确认拒筛、日志字段"""
import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backend import create_app, db, matcher, screening, schemas  # noqa: E402

JOB = {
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

PARSE_PAYLOAD = {
    "schema_version": "1.0",
    "job_name": "AI产品经理（大模型应用方向）",
    "must_skills": [{"name": "RAG", "source": "理解 RAG（检索增强生成）"}],
    "bonus_skills": [{"name": "Python", "source": "熟悉 Python"}],
    "exp_years": 3,
    "edu_requirement": "本科",
    "constraints": ["工作地点北京"],
    "unclear": ["JD未写明经验年限是否可放宽，请HR确认"],
    "confidence": "high",
    "need_human": True,
}


class FakeLLM:
    """按脚本顺序返回 payload 的假 LLM"""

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

    def attempt_parse_jd(self, jd_raw, strict=False):
        self.calls += 1
        return self._next()


def _client():
    app = create_app(test_config={"DB_PATH": tempfile.mktemp(suffix=".db")})
    c = app.test_client()
    c.post("/api/login", json={"username": "admin", "password": "admin123"})  # F4：写接口需登录
    return app, c


def _import_candidate(c, resume=RESUME):
    r = c.post("/api/candidates", json={"name": "张三", "resume_text": resume}).get_json()
    return r["id"]


# ==================== JD 拆解 ====================

def test_jd_parse_without_llm_fallback_manual():
    """未配置 LLM：拆解应 400 并提示手动兜底"""
    _, c = _client()
    r = c.post("/api/jd/parse", json={"jd_raw": "招聘AI产品经理"})
    assert r.status_code == 400
    body = r.get_json()
    assert body["fallback"] == "manual"


def test_jd_parse_and_confirm_flow():
    """拆解返回预填结构 → 确认入库后 status=已确认、jd_raw/trace_id 落库"""
    _, c = _client()
    fake = FakeLLM([PARSE_PAYLOAD])
    with patch("backend.routes._llm_client", return_value=fake):
        r = c.post("/api/jd/parse", json={"jd_raw": "JD原文……"}).get_json()
    assert r["ok"] is True
    assert r["prefill"]["name"] == "AI产品经理（大模型应用方向）"
    assert r["prefill"]["skills"][0]["type"] == "must"
    assert r["prefill"]["unclear"], "含糊点 unclear 应回传给前端"
    assert r["trace_id"]

    confirm = {
        **{k: r["prefill"][k] for k in
           ("name", "exp_years", "edu_requirement", "skills", "constraints")},
        "jd_raw": "JD原文……",
        "parse": r["parse"],
        "trace_id": r["trace_id"],
    }
    ok = c.post("/api/jd/parse-confirm", json=confirm).get_json()
    assert ok["ok"] is True

    job = c.get("/api/job").get_json()
    assert job["status"] == "已确认"
    assert job["jd_raw"] == "JD原文……"
    assert job["trace_id"] == r["trace_id"]
    # threshold 已退役：拆解不再输出，确认时未传 → 固定档位下默认 70，不参与结论计算
    assert job["threshold"] == 70


def test_jd_parse_prompt_lower_bound_policy():
    """下限策略契约：拆解规则须写明范围取下限、及以上按起点档（2026-11-22 拍板）"""
    from backend.llm import prompts
    assert "下限" in prompts.JD_PARSE_SYSTEM
    assert "起点档" in prompts.JD_PARSE_SYSTEM
    assert "上限不参与筛选" in prompts.JD_PARSE_SYSTEM


def test_analyze_rejected_when_job_unconfirmed():
    """强闸门：job 状态≠已确认时发起筛选 → 400 拒绝（PRD 七-5）"""
    _, c = _client()
    c.post("/api/job", json={"name": "未确认岗位", "status": "待确认"})
    cid = _import_candidate(c)
    r = c.post(f"/api/candidates/{cid}/analyze", json={})
    assert r.status_code == 400
    assert "未确认" in r.get_json()["error"]


# ==================== 智能筛选三态链 ====================

def test_screen_chain_success_three_state():
    """LLM 三态判定成功：engine=chain、分数由规则合成、高置信进批量队列"""
    app, c = _client()
    c.post("/api/job", json=JOB)
    cid = _import_candidate(c)
    with patch("backend.routes._llm_client", return_value=FakeLLM([GOOD_PAYLOAD])):
        res = c.post(f"/api/candidates/{cid}/analyze", json={}).get_json()["result"]
    assert res["engine"] == "chain"
    assert res["score"] == 100  # must15+bonus8+exp10+edu5 满权重
    assert res["conclusion"] == "通过"
    assert res["queue"] == "batch"          # 0.85 ≥ 0.7
    assert res["need_human"] == 0
    assert len(res["verdicts"]) == 4
    assert res["confidence"] == "高"
    assert all(v["verdict"] == "matched" for v in res["verdicts"])
    # 双层理由：自然语言常显 + 依据明细收纳
    assert res["reason"].startswith("整体来看")
    assert "匹配：必备条件" in res.get("reason_detail", "")


def test_queue_low_confidence_forced_priority():
    """置信度 <0.7 → 强制优先处理队列"""
    app, c = _client()
    c.post("/api/job", json=JOB)
    cid = _import_candidate(c)
    low = {**GOOD_PAYLOAD, "confidence": 0.5}
    with patch("backend.routes._llm_client", return_value=FakeLLM([low])):
        res = c.post(f"/api/candidates/{cid}/analyze", json={}).get_json()["result"]
    assert res["queue"] == "priority"
    assert res["need_human"] == 1
    assert res["confidence"] == "低"


def test_evidence_fabrication_exhausted():
    """evidence 全为捏造：回环重试 2 次仍失败 → 强制优先队列 + 记日志"""
    app, c = _client()
    c.post("/api/job", json=JOB)
    cid = _import_candidate(c)
    fake_payload = {
        **GOOD_PAYLOAD,
        "judgments": [
            {"item": "RAG", "type": "must", "verdict": "matched",
             "evidence": "这句证据是编造的并不在简历中"},
            GOOD_PAYLOAD["judgments"][1],
            GOOD_PAYLOAD["judgments"][2],
            GOOD_PAYLOAD["judgments"][3],
        ],
    }
    fake = FakeLLM([fake_payload])
    with patch("backend.routes._llm_client", return_value=fake):
        res = c.post(f"/api/candidates/{cid}/analyze", json={}).get_json()["result"]
    assert fake.calls == 3, "首次 + evidence 回环 2 次 = 3 次调用"
    assert res["queue"] == "priority"
    assert res["need_human"] == 1
    assert "找不到原文" in res["reason"]

    conn = db.get_connection(app.config["DB_PATH"])
    n = conn.execute("SELECT COUNT(*) FROM llm_call_log WHERE candidate_id = ?", (cid,)).fetchone()[0]
    conn.close()
    assert n == 3


def test_evidence_retry_recovers():
    """evidence 捏造 1 次后回环给出真引用 → 结果恢复正常队列"""
    app, c = _client()
    c.post("/api/job", json=JOB)
    cid = _import_candidate(c)
    bad = {
        **GOOD_PAYLOAD,
        "judgments": [
            {"item": "RAG", "type": "must", "verdict": "matched",
             "evidence": "捏造句，简历里没有"},
            *GOOD_PAYLOAD["judgments"][1:],
        ],
    }
    fake = FakeLLM([bad, GOOD_PAYLOAD])
    with patch("backend.routes._llm_client", return_value=fake):
        res = c.post(f"/api/candidates/{cid}/analyze", json={}).get_json()["result"]
    assert fake.calls == 2
    assert res["queue"] == "batch"
    assert res["verdicts"][0]["evidence"] == "主导RAG检索增强生成知识库问答系统从0到1上线"


def test_blacklist_terminal_verdict():
    """模型越权输出终态词「已通过」→ 该条作废 + 整条强制优先队列"""
    app, c = _client()
    c.post("/api/job", json=JOB)
    cid = _import_candidate(c)
    evil = {
        **GOOD_PAYLOAD,
        "judgments": [
            {"item": "RAG", "type": "must", "verdict": "已通过",
             "evidence": "主导RAG检索增强生成知识库问答系统从0到1上线"},
            *GOOD_PAYLOAD["judgments"][1:],
        ],
        "conclusion": "通过",
    }
    with patch("backend.routes._llm_client", return_value=FakeLLM([evil])):
        res = c.post(f"/api/candidates/{cid}/analyze", json={}).get_json()["result"]
    rag = [v for v in res["verdicts"] if v["item"] == "RAG"][0]
    assert rag["verdict"] == "insufficientEvidence", "终态词应被作废降级"
    assert res["queue"] == "priority"
    assert res["need_human"] == 1
    assert "越权" in res["reason"]


# ==================== 日志字段（Stage 1 十二字段口径） ====================

def test_llm_call_log_fields_complete():
    """每次调用一行日志，必选字段齐全"""
    app, c = _client()
    c.post("/api/job", json=JOB)
    cid = _import_candidate(c)
    with patch("backend.routes._llm_client", return_value=FakeLLM([GOOD_PAYLOAD])):
        c.post(f"/api/candidates/{cid}/analyze", json={})
    conn = db.get_connection(app.config["DB_PATH"])
    row = conn.execute(
        "SELECT * FROM llm_call_log WHERE candidate_id = ? ORDER BY id DESC LIMIT 1", (cid,)
    ).fetchone()
    conn.close()
    assert row is not None
    assert row["called_at"]
    assert row["step"] == "resume_screening"
    assert row["model"] == "fake-model"
    assert row["input_summary"]
    assert row["output_raw"]
    assert row["duration_ms"] >= 0
    assert row["status"] == "success"
    assert row["failure_reason"] == ""
    assert row["retry_count"] == 1
    assert row["trace_id"]
    assert json.loads(row["token_usage"])["prompt_tokens"] == 10


# ==================== 分数合成（规则层单元） ====================

def test_score_from_judgments_all_matched():
    """全 matched → 满分权重合成 100"""
    verdicts = [
        {"item": "RAG", "type": "must", "verdict": "matched", "evidence": "…"},
        {"item": "Python", "type": "bonus", "verdict": "matched", "evidence": "…"},
        {"item": "经验年限", "type": "exp", "verdict": "matched", "evidence": "…"},
        {"item": "学历", "type": "edu", "verdict": "matched", "evidence": "…"},
    ]
    assert matcher.score_from_judgments(JOB, verdicts) == 100


def test_score_from_judgments_must_unmatched():
    """must 不匹配 → (bonus8+exp10+edu5)/(15+8+10+5) = 23/38 → 61"""
    verdicts = [
        {"item": "RAG", "type": "must", "verdict": "unmatched", "evidence": "…"},
        {"item": "Python", "type": "bonus", "verdict": "matched", "evidence": "…"},
        {"item": "经验年限", "type": "exp", "verdict": "matched", "evidence": "…"},
        {"item": "学历", "type": "edu", "verdict": "matched", "evidence": "…"},
    ]
    assert matcher.score_from_judgments(JOB, verdicts) == 61


def test_score_insufficient_mid_credit():
    """insufficientEvidence 计分（2026-11-22 方案B）：必备 0 分，加分/经验/学历中间分
    → must0+bonus3+exp3+edu3 = 9/38 → 24"""
    verdicts = [
        {"item": "RAG", "type": "must", "verdict": "insufficientEvidence", "evidence": ""},
        {"item": "Python", "type": "bonus", "verdict": "insufficientEvidence", "evidence": ""},
        {"item": "经验年限", "type": "exp", "verdict": "insufficientEvidence", "evidence": ""},
        {"item": "学历", "type": "edu", "verdict": "insufficientEvidence", "evidence": ""},
    ]
    assert matcher.score_from_judgments(JOB, verdicts) == 24


def test_conclusion_bands_fixed():
    """固定档位（2026-11-22 方案B）：<50 淘汰；50-69 待复核；≥70 通过"""
    assert schemas.conclusion_from_score(49) == "淘汰"
    assert schemas.conclusion_from_score(50) == "待复核"
    assert schemas.conclusion_from_score(69) == "待复核"
    assert schemas.conclusion_from_score(70) == "通过"
    assert schemas.conclusion_from_score(100) == "通过"


def test_need_human_tiered_triggers():
    """P0-2 分级触发：存疑风险/模型自报不标复核；建议不一致、must 缺口标复核"""
    _, c = _client()
    c.post("/api/job", json=JOB)

    # A. 软信号（存疑风险 + 模型自报）→ 不进复核队列，只留 reason 文案
    cid_a = _import_candidate(c)
    soft = {
        **GOOD_PAYLOAD,
        "risks": [{"item": "SQL与MySQL表述差异", "verdict": "存疑",
                    "evidence": "熟悉SQL与MySQL数据库开发"}],
        "need_human_review": True,
        "review_reasons": ["SQL与MySQL措辞存疑，建议向候选人确认"],
    }
    with patch("backend.routes._llm_client", return_value=FakeLLM([soft])):
        res = c.post(f"/api/candidates/{cid_a}/analyze", json={}).get_json()["result"]
    assert res["need_human"] == 0, "存疑风险+模型自报不应标复核"
    assert res["queue"] == "batch"
    assert "措辞存疑" in res["reason"], "模型独特观察应进自然语言理由"
    assert "匹配：必备条件" in res.get("reason_detail", "")

    # B. 模型硬性建议（通过/淘汰）与分数档位结论不一致 → 标复核；「建议待复核」不算
    cid_b = _import_candidate(c)
    mismatch = {**GOOD_PAYLOAD, "suggested_result": "建议淘汰",
                "suggestion_reasons": ["核心技能方向不匹配"]}
    with patch("backend.routes._llm_client", return_value=FakeLLM([mismatch])):
        res = c.post(f"/api/candidates/{cid_b}/analyze", json={}).get_json()["result"]
    assert res["conclusion"] == "通过"
    assert res["need_human"] == 1
    assert "不一致" in res["reason"]

    # B2. 「建议待复核」不算冲突——HR 页面即复核入口，不标复核、不出现在理由里
    cid_b2 = _import_candidate(c)
    soft = {**GOOD_PAYLOAD, "suggested_result": "建议待复核",
            "suggestion_reasons": ["略有疑点请人工看看"]}
    with patch("backend.routes._llm_client", return_value=FakeLLM([soft])):
        res = c.post(f"/api/candidates/{cid_b2}/analyze", json={}).get_json()["result"]
    assert res["need_human"] == 0
    assert "不一致" not in res["reason"]

    # C. must 项证据不足 → 标复核
    cid_c = _import_candidate(c)
    must_gap = {
        **GOOD_PAYLOAD,
        "judgments": [
            {"item": "RAG", "type": "must", "verdict": "insufficientEvidence",
             "evidence": ""},
            *GOOD_PAYLOAD["judgments"][1:],
        ],
    }
    with patch("backend.routes._llm_client", return_value=FakeLLM([must_gap])):
        res = c.post(f"/api/candidates/{cid_c}/analyze", json={}).get_json()["result"]
    assert res["need_human"] == 1
    assert "必备条件" in res["reason"]


def test_suggested_result_roundtrip():
    """模型建议合法三值 → 落库并回读；分数档结论独立计算"""
    app, c = _client()
    c.post("/api/job", json=JOB)
    cid = _import_candidate(c)
    payload = {**GOOD_PAYLOAD, "suggested_result": "建议通过",
               "suggestion_reasons": ["各项证据充分"]}
    with patch("backend.routes._llm_client", return_value=FakeLLM([payload])):
        res = c.post(f"/api/candidates/{cid}/analyze", json={}).get_json()["result"]
    assert res["suggested_result"] == "建议通过"
    assert res["suggestion_reasons"] == ["各项证据充分"]
    assert res["conclusion"] == "通过"


def test_suggested_result_illegal_term_forced_priority():
    """模型建议输出裸终态词「已通过」→ 作废 + 强制优先队列（PRD 七-5）"""
    app, c = _client()
    c.post("/api/job", json=JOB)
    cid = _import_candidate(c)
    payload = {**GOOD_PAYLOAD, "suggested_result": "已通过"}
    with patch("backend.routes._llm_client", return_value=FakeLLM([payload])):
        res = c.post(f"/api/candidates/{cid}/analyze", json={}).get_json()["result"]
    assert res["suggested_result"] == ""
    assert res["queue"] == "priority"
    assert res["need_human"] == 1
    assert "格式不对" in res["reason"]


def test_conf_threshold_job_configurable():
    """岗位级置信度阈值：conf 0.85 但岗位阈值 0.9 → 低置信强制优先队列"""
    app, c = _client()
    c.post("/api/job", json={**JOB, "conf_threshold": 0.9})
    cid = _import_candidate(c)
    with patch("backend.routes._llm_client", return_value=FakeLLM([GOOD_PAYLOAD])):
        res = c.post(f"/api/candidates/{cid}/analyze", json={}).get_json()["result"]
    assert res["queue"] == "priority"
    assert res["confidence"] == "低"


def test_clean_verdicts_coerces_illegal_values():
    """非法 verdict（含越权终态词）一律降级为 insufficientEvidence"""
    out = schemas.clean_verdicts([
        {"item": "RAG", "type": "must", "verdict": "已淘汰", "evidence": "x"},
        {"item": "坏项", "verdict": "matched"},          # 缺 item 之外的 type → 归 must
        "not-a-dict",
    ])
    assert out[0]["verdict"] == "insufficientEvidence"
    assert out[1]["type"] == "must"
    assert len(out) == 2
