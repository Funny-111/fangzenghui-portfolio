"""F4 操作日志（audit_log）测试：谁、何时、对什么、结果如何"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tests.support import anon_client, hr_client, viewer_client  # noqa: E402


def _actions(c, action):
    """取指定 action 的日志记录"""
    recs = c.get("/api/audit").get_json()["records"]
    return [r for r in recs if r["action"] == action]


def test_decision_logged():
    """判定成功 → audit_log 记录操作者/对象/前后值"""
    c = hr_client()
    cand = c.get("/api/candidates?include_result=1").get_json()["candidates"][0]
    rid = cand["result"]["id"]
    r = c.post(f"/api/results/{rid}/decision", json={"decision": "通过"})
    assert r.get_json()["audit_id"]

    recs = _actions(c, "decision")
    assert recs, "判定操作应落日志"
    rec = recs[0]
    assert rec["ok"] is True
    assert rec["username"] == "admin"
    assert rec["role"] == "hr"
    assert rec["object_type"] == "result"
    assert rec["object_id"] == str(rid)
    assert rec["detail"]["after"] == "通过"
    assert rec["created_at"]  # 有时间戳


def test_failed_decision_logged():
    """判定失败（结果不存在）→ 也落日志且 ok=False 带原因"""
    c = hr_client()
    r = c.post("/api/results/999999/decision", json={"decision": "通过"})
    assert r.status_code == 404
    recs = [x for x in _actions(c, "decision") if x["ok"] is False]
    assert recs, "失败操作应落日志"
    assert "不存在" in recs[0]["reason"]


def test_permission_denied_logged():
    """viewer 越权 → permission_denied 落日志"""
    c = viewer_client()
    rid = c.get("/api/candidates?include_result=1").get_json()["candidates"][0]["result"]["id"]
    assert c.post(f"/api/results/{rid}/decision",
                  json={"decision": "通过"}).status_code == 403
    recs = _actions(c, "permission_denied")
    assert recs
    assert recs[0]["username"] == "guest"
    assert recs[0]["ok"] is False


def test_anonymous_access_logged():
    """未登录访问业务 API → api_access_denied 落日志"""
    c = anon_client()
    assert c.get("/api/candidates").status_code == 401
    c.post("/api/login", json={"username": "admin", "password": "admin123"})
    recs = _actions(c, "api_access_denied")
    assert recs
    assert recs[0]["detail"]["method"] == "GET"


def test_import_and_delete_logged():
    """导入与删除候选人 → 各落一条日志"""
    c = hr_client()
    c.post("/api/candidates", json={
        "name": "日志测试", "resume_text": "日志测试 | 产品\n工作经历：3年\n教育：本科",
    })
    imports = _actions(c, "import_candidate")
    assert imports and imports[0]["detail"]["name"] == "日志测试"

    cid = imports[0]["object_id"]
    c.delete(f"/api/candidates/{cid}")
    deletes = _actions(c, "delete_candidate")
    assert deletes and deletes[0]["object_id"] == str(cid)
    assert deletes[0]["detail"]["name"] == "日志测试"
