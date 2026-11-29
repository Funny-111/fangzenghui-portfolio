"""批次3 P2 测试：岗位载荷校验、LLM 日预算、analyze-all 失败原因"""
import json
import sys
from pathlib import Path

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backend.domain import budget  # noqa: E402
from tests.support import hr_client, make_session  # noqa: E402


def test_save_job_rejects_non_numeric_exp_years():
    """exp_years 非数字 → 400（原实现 int() 抛 ValueError 变 500）"""
    c = hr_client()
    r = c.post("/api/job", json={"name": "岗位", "exp_years": "abc",
                                 "threshold": 70,
                                 "skills": [{"name": "Python", "type": "must"}]})
    assert r.status_code == 400
    assert "exp_years" in r.get_json()["error"]


def test_save_job_rejects_bad_skills():
    """skills 非数组 / 缺 name → 400"""
    c = hr_client()
    r = c.post("/api/job", json={"name": "岗位", "skills": "not-a-list"})
    assert r.status_code == 400
    r2 = c.post("/api/job", json={"name": "岗位", "skills": [{"type": "must"}]})
    assert r2.status_code == 400


def test_save_job_accepts_string_numbers():
    """表单常见的字符串数字（"5"）应被接受并转整型"""
    c = hr_client()
    r = c.post("/api/job", json={"name": "岗位", "exp_years": "5",
                                 "threshold": "70", "conf_threshold": "0.7",
                                 "skills": [{"name": "Python", "type": "must"}]})
    assert r.status_code == 200
    job = c.get("/api/job").get_json()
    assert job["exp_years"] == 5
    assert job["conf_threshold"] == 0.7


def test_daily_budget_default_and_override(monkeypatch):
    """默认 50 万 token；env 可覆盖；0=不限"""
    monkeypatch.delenv("LLM_DAILY_TOKEN_BUDGET", raising=False)
    assert budget.daily_budget() == 500_000
    monkeypatch.setenv("LLM_DAILY_TOKEN_BUDGET", "1000")
    assert budget.daily_budget() == 1000
    monkeypatch.setenv("LLM_DAILY_TOKEN_BUDGET", "0")
    assert budget.daily_budget() == 0
    monkeypatch.setenv("LLM_DAILY_TOKEN_BUDGET", "not-a-number")
    assert budget.daily_budget() == 500_000


def test_budget_exhausted_from_llm_log(monkeypatch):
    """当日 llm_call_log 累计 token 达预算 → exhausted"""
    session = make_session()  # 建库 + 返回 SQLAlchemy Session
    from backend.llm.log import log_call
    from backend.db import now_str
    today = now_str()[:10]
    log_call(session, step="resume_screening", model="m", input_summary="s",
             output_raw="o", duration_ms=1, status="success",
             candidate_id=None, job_id=None, trace_id="t",
             token_usage={"total_tokens": 800})
    assert budget.daily_token_usage(session) == 800
    monkeypatch.setenv("LLM_DAILY_TOKEN_BUDGET", "1000")
    assert budget.budget_exhausted(session) is False  # 800 < 1000
    # 再记一笔 300 → 1100 >= 1000
    session.execute(
        text(
            "INSERT INTO llm_call_log (called_at, step, model, input_summary, "
            "output_raw, duration_ms, status, failure_reason, retry_count, "
            "token_usage, trace_id) VALUES (:called_at, 's', 'm', 'i', 'o', 1, "
            "'success', '', 1, :token_usage, 't2')"
        ),
        {"called_at": today + " 00:00:01",
         "token_usage": json.dumps({"total_tokens": 300})},
    )
    session.commit()
    assert budget.budget_exhausted(session) is True
    # 预算 0 = 不限
    monkeypatch.setenv("LLM_DAILY_TOKEN_BUDGET", "0")
    assert budget.budget_exhausted(session) is False
    session.close()


def test_analyze_all_reports_failure_reason():
    """岗位未确认时 analyze-all 失败，failed_detail 携带原因（不再只记 id）"""
    c = hr_client()
    c.post("/api/job", json={"name": "未确认", "status": "待确认"})
    r = c.post("/api/analyze-all", json={})
    body = r.get_json()
    assert body["analyzed"] == 0
    assert body["failed"]
    assert body["failed_detail"], "应返回逐人失败原因"
    assert "未确认" in body["failed_detail"][0]["reason"]
