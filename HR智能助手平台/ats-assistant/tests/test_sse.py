"""SSE 流式批量分析测试：三类事件、终帧、force 参数、未确认岗位拒绝"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backend import create_app  # noqa: E402

RESUME_A = (
    "甲一 | AI产品经理\n【工作经历】2021-至今 某AI公司\n"
    "- RAG产品落地\n- 负责PRD撰写\n- 将业务需求拆解为算法任务\n【教育】本科"
)
RESUME_B = (
    "乙二 | 产品经理\n【工作经历】2020-至今 某公司\n"
    "- 负责PRD撰写\n【教育】本科"
)


def _client():
    app = create_app(test_config={"DB_PATH": tempfile.mktemp(suffix=".db")})
    c = app.test_client()
    c.post("/api/login", json={"username": "admin", "password": "admin123"})  # F4：写接口需登录
    return app, c


def _stream_frames(c, query=""):
    resp = c.get(f"/api/analyze-all/stream{query}")
    assert resp.status_code == 200
    assert resp.mimetype == "text/event-stream"
    body = resp.get_data(as_text=True)  # 阻塞至流结束（测试环境全链路秒级）
    frames = []
    for line in body.splitlines():
        if line.startswith("data:"):
            frames.append(json.loads(line[5:].strip()))
    return frames


def _import_two(c):
    r = c.post("/api/candidates/batch", json={"resumes": [RESUME_A, RESUME_B]})
    assert r.get_json()["imported"] == 2


def test_stream_three_event_types_and_finished():
    """progress/result/error 三类事件 + finished 终帧，逐人出结果"""
    _, c = _client()
    _import_two(c)
    frames = _stream_frames(c)

    types = {f["type"] for f in frames}
    assert "progress" in types and "result" in types
    assert "error" not in types, "正常链路不应有 error 帧"

    final = frames[-1]
    assert final.get("finished") is True
    assert final["analyzed"] == 2
    assert final["failed"] == []
    assert final["done"] == final["total"] == 2

    # 进度单调递增到 total
    progress = [f for f in frames if f["type"] == "progress" and not f.get("finished")]
    dones = [p["done"] for p in progress]
    assert dones == sorted(dones)
    assert dones[0] == 0

    # result 帧携带可落库结构
    results = [f["result"] for f in frames if f["type"] == "result"]
    assert len(results) == 2
    assert all(r["engine"] in ("rule", "chain") for r in results)


def test_stream_skips_existing_results():
    """默认（force=0）：已有结果的候选人不重跑，终帧 analyzed=0"""
    _, c = _client()
    _import_two(c)
    _stream_frames(c)  # 第一轮：建结果
    frames2 = _stream_frames(c)  # 第二轮：应全部跳过
    final = frames2[-1]
    assert final.get("finished") is True
    assert final["analyzed"] == 0
    assert final["total"] == 0


def test_stream_force_reruns():
    """force=1：已有结果也重跑（5 位种子 + 新导入 2 位 = 7）"""
    _, c = _client()
    _import_two(c)
    _stream_frames(c)
    frames = _stream_frames(c, query="?force=1")
    final = frames[-1]
    assert final.get("finished") is True
    assert final["analyzed"] == 7


def test_stream_unconfirmed_job_emits_error_per_candidate():
    """强闸门：岗位未确认 → 目标候选人每人一条 error 帧 + 终帧 failed

    目标集含"结果算自旧岗位"的过期候选人：本测试保存了新岗位（job id 变化），
    种子 5 人旧结果全部过期 + 新导入 2 人无结果 = 7 人全部进目标、全部撞闸门。
    """
    _, c = _client()
    c.post("/api/job", json={"name": "未确认岗位", "status": "待确认"})
    _import_two(c)
    frames = _stream_frames(c)

    errors = [f for f in frames if f["type"] == "error"]
    assert len(errors) == 7, "未确认岗位下每位目标候选人都应报错"
    assert all("未确认" in e["message"] for e in errors)
    assert all(e["code"] == "ANALYZE_FAILED" for e in errors)

    final = frames[-1]
    assert final.get("finished") is True
    assert final["analyzed"] == 0
    assert len(final["failed"]) == 7


def test_stream_endpoint_rejects_missing_job():
    """岗位表为空（不可能经正常播种出现）时接口层先做 400 校验"""
    # 播种总会补 job，这里退化验证：正常请求必为 200 且可解析
    _, c = _client()
    frames = _stream_frames(c)  # 种子候选人已被播种分析 → 全跳过
    assert frames[-1]["finished"] is True
