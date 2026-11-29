"""F4/F5 评测字段测试：degraded、error_category、ai_adopted"""
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tests.support import hr_client, make_app  # noqa: E402


def _patch_suggestion(app, result_id, suggested):
    """直接改库：给结果补一个 AI 建议（规则路径不产生建议，测试需要构造）"""
    conn = sqlite3.connect(app.config["DB_PATH"])
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT verdicts_json FROM result WHERE id = ?", (result_id,)
    ).fetchone()
    payload = json.loads(row["verdicts_json"] or "{}")
    if not isinstance(payload, dict):
        payload = {"verdicts": payload, "risks": []}
    payload["suggested_result"] = suggested
    conn.execute(
        "UPDATE result SET verdicts_json = ? WHERE id = ?",
        (json.dumps(payload, ensure_ascii=False), result_id),
    )
    conn.commit()
    conn.close()


def test_degraded_flag_when_no_llm():
    """测试环境无 LLM → 规则降级路径：degraded=1、error_category=no_llm"""
    c = hr_client()
    cid = c.get("/api/candidates").get_json()["candidates"][0]["id"]
    r = c.post(f"/api/candidates/{cid}/analyze", json={})
    assert r.status_code == 200
    result = r.get_json()["result"]
    assert result["degraded"] == 1
    assert result["error_category"] == "no_llm"
    assert result["engine"] == "rule"


def test_short_resume_category():
    """超短简历（<30字）→ error_category=short_resume 兜底，不调 LLM"""
    c = hr_client()
    imp = c.post("/api/candidates", json={
        "name": "短简历", "resume_text": "短简历 | 产品",
    }).get_json()
    r = c.post(f"/api/candidates/{imp['id']}/analyze", json={})
    assert r.status_code == 200
    result = r.get_json()["result"]
    assert result["degraded"] == 1
    assert result["error_category"] == "short_resume"


def test_ai_adopted_when_human_agrees():
    """人工终判与 AI 建议一致 → ai_adopted=1"""
    app = make_app()
    c = app.test_client()
    c.post("/api/login", json={"username": "admin", "password": "admin123"})
    cand = c.get("/api/candidates?include_result=1").get_json()["candidates"][0]
    rid = cand["result"]["id"]
    _patch_suggestion(app, rid, "建议通过")
    assert c.post(f"/api/results/{rid}/decision",
                  json={"decision": "通过"}).status_code == 200
    updated = c.get("/api/candidates?include_result=1").get_json()["candidates"]
    target = [x for x in updated if x["id"] == cand["id"]][0]
    assert target["result"]["ai_adopted"] == 1


def test_ai_adopted_when_human_disagrees():
    """人工终判与 AI 建议不一致 → ai_adopted=0"""
    app = make_app()
    c = app.test_client()
    c.post("/api/login", json={"username": "admin", "password": "admin123"})
    cand = c.get("/api/candidates?include_result=1").get_json()["candidates"][0]
    rid = cand["result"]["id"]
    _patch_suggestion(app, rid, "建议通过")
    c.post(f"/api/results/{rid}/decision", json={"decision": "淘汰"})
    updated = c.get("/api/candidates?include_result=1").get_json()["candidates"]
    target = [x for x in updated if x["id"] == cand["id"]][0]
    assert target["result"]["ai_adopted"] == 0


def test_ai_adopted_null_without_suggestion_and_after_clear():
    """无 AI 建议 → NULL（不适用）；撤销判定 → ai_adopted 复位 NULL"""
    c = hr_client()
    cand = c.get("/api/candidates?include_result=1").get_json()["candidates"][0]
    rid = cand["result"]["id"]
    # 规则路径无建议：判定后仍为 NULL
    c.post(f"/api/results/{rid}/decision", json={"decision": "通过"})
    updated = c.get("/api/candidates?include_result=1").get_json()["candidates"]
    target = [x for x in updated if x["id"] == cand["id"]][0]
    assert target["result"]["ai_adopted"] is None
    # 撤销后复位
    c.post(f"/api/results/{rid}/clear")
    updated = c.get("/api/candidates?include_result=1").get_json()["candidates"]
    target = [x for x in updated if x["id"] == cand["id"]][0]
    assert target["result"]["human_decision"] is None
    assert target["result"]["ai_adopted"] is None
