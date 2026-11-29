"""F4 鉴权测试：登录会话、hr/viewer 最小权限、页面守卫"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tests.support import anon_client, hr_client, viewer_client  # noqa: E402


def test_login_success_and_me():
    """登录成功 → 会话建立，/api/me 返回 admin/hr"""
    c = anon_client()
    r = c.post("/api/login", json={"username": "admin", "password": "admin123"})
    assert r.status_code == 200
    assert r.get_json()["role"] == "hr"
    me = c.get("/api/me").get_json()
    assert me["ok"] is True
    assert me["username"] == "admin"
    assert me["role"] == "hr"


def test_login_wrong_password():
    """密码错误 → 401 统一提示，不区分账号/密码"""
    c = anon_client()
    r = c.post("/api/login", json={"username": "admin", "password": "wrong"})
    assert r.status_code == 401
    body = r.get_json()
    assert body["ok"] is False
    assert body["code"] == "INVALID_CREDENTIALS"
    assert "账号或密码错误" in body["message"]


def test_login_non_ascii_password(monkeypatch):
    """非 ASCII（中文）密码可正常登录——compare_digest 须先编码为 bytes

    回归：原实现 hmac.compare_digest(str, str) 对含中文的密码抛 TypeError → 500。
    """
    monkeypatch.setenv("HR_PASSWORD", "中文密码123")
    c = anon_client()
    r = c.post("/api/login", json={"username": "admin", "password": "中文密码123"})
    assert r.status_code == 200
    assert r.get_json()["role"] == "hr"
    # 错误的中文密码仍走 401，不 500
    c2 = anon_client()
    r2 = c2.post("/api/login", json={"username": "admin", "password": "错误密码"})
    assert r2.status_code == 401


def test_anonymous_write_rejected():
    """未登录调用写接口 → 401 UNAUTHORIZED"""
    c = anon_client()
    r = c.post("/api/analyze-all", json={})
    assert r.status_code == 401
    assert r.get_json()["code"] == "UNAUTHORIZED"


def test_anonymous_read_rejected():
    """未登录读取业务数据（简历材料）→ 401（材料访问权限）"""
    c = anon_client()
    assert c.get("/api/candidates").status_code == 401


def test_viewer_can_read():
    """viewer 登录后可正常查看列表"""
    c = viewer_client()
    r = c.get("/api/candidates?include_result=1")
    assert r.status_code == 200
    assert "candidates" in r.get_json()


def test_viewer_decision_forbidden():
    """viewer 人工判定 → 403 FORBIDDEN（最小权限）"""
    c = viewer_client()
    rid = c.get("/api/candidates?include_result=1").get_json()["candidates"][0]["result"]["id"]
    r = c.post(f"/api/results/{rid}/decision", json={"decision": "通过"})
    assert r.status_code == 403
    body = r.get_json()
    assert body["ok"] is False
    assert body["code"] == "FORBIDDEN"


def test_viewer_delete_and_analyze_forbidden():
    """viewer 删除候选人 / 发起分析 / 清空 → 403"""
    c = viewer_client()
    cid = c.get("/api/candidates").get_json()["candidates"][0]["id"]
    assert c.delete(f"/api/candidates/{cid}").status_code == 403
    assert c.post(f"/api/candidates/{cid}/analyze", json={}).status_code == 403
    assert c.delete("/api/candidates").status_code == 403


def test_hr_can_decide():
    """hr 判定正常写入（对照组）"""
    c = hr_client()
    rid = c.get("/api/candidates?include_result=1").get_json()["candidates"][0]["result"]["id"]
    r = c.post(f"/api/results/{rid}/decision", json={"decision": "待复核"})
    assert r.status_code == 200
    assert r.get_json()["ok"] is True


def test_page_requires_login():
    """未登录访问业务页面 → 跳转 /login；登录页本身公开"""
    c = anon_client()
    assert c.get("/").status_code == 302
    assert c.get("/login").status_code == 200
    # 登录后可访问
    c.post("/api/login", json={"username": "admin", "password": "admin123"})
    assert c.get("/").status_code == 200
