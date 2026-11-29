"""路由 API 端到端测试"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tests.support import hr_client as _client


def test_health():
    c = _client()
    r = c.get("/api/health").get_json()
    assert r["ok"] is True
    assert r["engine"] in ("rule", "llm")


def test_stats_empty():
    c = _client()
    s = c.get("/api/stats").get_json()
    assert s["jobs"] >= 1  # 种子数据有 job
    assert s["candidates"] >= 1
    assert s["results"] >= 1


def test_save_job_and_read():
    c = _client()
    job = {"name": "测试岗位", "exp_years": 5, "edu_requirement": "硕士",
           "threshold": 75, "skills": [{"name": "Python", "type": "must"}],
           "constraints": "无"}
    r = c.post("/api/job", json=job).get_json()
    assert r["ok"] is True
    read_back = c.get("/api/job").get_json()
    assert read_back["name"] == "测试岗位"
    assert read_back["threshold"] == 75


def test_import_and_analyze():
    c = _client()
    resumes = [
        "张明 | AI产品经理\n【工作经历】2021-至今 某AI公司\n- RAG产品落地\n- 负责PRD撰写\n- 将业务需求拆解为算法任务\n【教育】本科",
        "李雪 | 产品经理\n【工作经历】2020-至今 某公司\n- 负责PRD撰写\n【教育】本科",
    ]
    imp = c.post("/api/candidates/batch", json={"resumes": resumes}).get_json()
    assert imp["imported"] == 2
    assert imp["skipped_dup"] == 0
    ana = c.post("/api/analyze-all", json={}).get_json()
    assert ana["analyzed"] >= 2
    cands = c.get("/api/candidates?include_result=1").get_json()["candidates"]
    analyzed = [x for x in cands if x["result"]]
    assert len(analyzed) >= 2
    for x in analyzed:
        assert x["result"]["score"] >= 0
        assert x["result"]["conclusion"] in ("通过", "待复核", "淘汰")


def test_human_decision_and_clear():
    c = _client()
    cands = c.get("/api/candidates?include_result=1").get_json()["candidates"]
    first = cands[0]
    rid = first["result"]["id"]
    # 设决策
    r = c.post(f"/api/results/{rid}/decision", json={"decision": "淘汰"}).get_json()
    assert r["ok"] is True
    # 撤销决策
    r2 = c.post(f"/api/results/{rid}/clear").get_json()
    assert r2["ok"] is True
    # 复查
    updated = c.get("/api/candidates?include_result=1").get_json()["candidates"]
    match = [x for x in updated if x["id"] == first["id"]][0]
    assert match["result"]["human_decision"] is None


def test_delete_candidate():
    c = _client()
    cands = c.get("/api/candidates").get_json()["candidates"]
    target_id = cands[0]["id"]
    r = c.delete(f"/api/candidates/{target_id}").get_json()
    assert r["ok"] is True
    remaining = c.get("/api/candidates").get_json()["candidates"]
    assert all(x["id"] != target_id for x in remaining)


def test_clear_all_candidates():
    c = _client()
    r = c.delete("/api/candidates").get_json()
    assert r["ok"] is True
    remaining = c.get("/api/candidates").get_json()["candidates"]
    assert len(remaining) == 0
    # job 应保留
    job = c.get("/api/job").get_json()
    assert "name" in job


def test_batch_dedup():
    c = _client()
    resumes = ["测试A | 产品\n工作经历：3年AI产品\n教育：本科"]
    r1 = c.post("/api/candidates/batch", json={"resumes": resumes}).get_json()
    r2 = c.post("/api/candidates/batch", json={"resumes": resumes}).get_json()
    assert r1["imported"] == 1
    assert r2["skipped_dup"] == 1


def test_pages_serve():
    c = _client()
    assert c.get("/").status_code == 200
    assert c.get("/page2.html").status_code == 200
    assert c.get("/style.css").status_code == 200
    assert c.get("/app.js").status_code == 200


def test_candidate_list_strips_resume_by_default():
    """列表默认不带简历全文（减小载荷）；include_resume=1 或详情端点可取回"""
    c = _client()
    listed = c.get("/api/candidates").get_json()
    assert listed["candidates"], "种子候选人应存在"
    assert "resume_text" not in listed["candidates"][0]
    # 分页元数据
    assert listed["total"] >= len(listed["candidates"])
    assert listed["page"] == 1
    # 显式带上
    with_resume = c.get("/api/candidates?include_resume=1").get_json()
    assert "resume_text" in with_resume["candidates"][0]
    # 详情端点（前端按需拉简历用）
    cid = listed["candidates"][0]["id"]
    detail = c.get(f"/api/candidates/{cid}").get_json()
    assert detail["ok"] is True
    assert detail["candidate"]["resume_text"]
    # 不存在的 id → 404
    assert c.get("/api/candidates/999999").status_code == 404


def test_candidate_list_pagination():
    """page_size 截断生效，total 保持全量计数"""
    c = _client()
    page1 = c.get("/api/candidates?page=1&page_size=2").get_json()
    assert len(page1["candidates"]) <= 2
    assert page1["total"] >= len(page1["candidates"])
    # 非法参数不 500，回落默认
    bad = c.get("/api/candidates?page=abc&page_size=-5").get_json()
    assert bad["page"] == 1
    assert bad["page_size"] == 0
