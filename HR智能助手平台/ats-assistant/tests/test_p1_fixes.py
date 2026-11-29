"""批次2 P1 测试：result.job_id 归属、llm_call_log 级联删除、busy_timeout"""
import sys
import tempfile
from pathlib import Path

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backend import db, models  # noqa: E402
from tests.support import hr_client, make_app, make_session  # noqa: E402


def _init_conn():
    """返回 SQLAlchemy Session（数据层迁移后 DAO/log_call 均接收 Session）"""
    return make_session()


def test_result_records_job_id():
    """分析结果写入 job_id（结果归属岗位）"""
    c = hr_client()
    job = c.get("/api/job").get_json()
    cid = c.get("/api/candidates").get_json()["candidates"][0]["id"]
    r = c.post(f"/api/candidates/{cid}/analyze", json={})
    assert r.status_code == 200
    assert r.get_json()["result"]["job_id"] == job["id"]


def test_stale_job_results_rerun_without_force():
    """换岗位（新 job 行）后旧结果视为过期：analyze-all 不带 force 也重筛"""
    c = hr_client()
    # 第一轮：种子结果挂在旧岗位
    r1 = c.post("/api/analyze-all", json={}).get_json()
    assert r1["analyzed"] >= 0
    # 保存新岗位 → job id 变化
    c.post("/api/job", json={"name": "新岗位", "exp_years": 3,
                             "edu_requirement": "本科", "threshold": 70,
                             "skills": [{"name": "Python", "type": "must"}],
                             "constraints": ""})
    r2 = c.post("/api/analyze-all", json={}).get_json()
    # 全部候选人结果算自旧岗位 → 全部重筛（种子 5 人）
    assert r2["analyzed"] >= 5
    assert r2["skipped"] == 0


def test_delete_candidate_clears_llm_logs():
    """删除候选人 → llm_call_log 中其调用记录一并删除（个人信息不留孤儿）"""
    session = _init_conn()
    cid = models.insert_candidate(session, "张明", "简历内容A")
    from backend.llm.log import log_call
    log_call(session, step="resume_screening", model="m", input_summary="s",
             output_raw="o", duration_ms=1, status="success",
             candidate_id=cid, job_id=None, trace_id="t1")
    log_call(session, step="resume_screening", model="m", input_summary="s",
             output_raw="o", duration_ms=1, status="success",
             candidate_id=None, job_id=None, trace_id="t2")  # 无主记录应保留
    n_before = session.execute(
        text("SELECT COUNT(*) FROM llm_call_log")
    ).scalar()
    assert n_before == 2
    models.delete_candidate(session, cid)
    rows = session.execute(
        text("SELECT candidate_id FROM llm_call_log")
    ).all()
    session.close()
    assert all(r[0] is None for r in rows), "被删候选人的日志应清空"


def test_clear_all_candidates_clears_llm_logs():
    """清空候选人 → llm_call_log 一并清空"""
    session = _init_conn()
    cid = models.insert_candidate(session, "张明", "简历内容A")
    from backend.llm.log import log_call
    log_call(session, step="resume_screening", model="m", input_summary="s",
             output_raw="o", duration_ms=1, status="success",
             candidate_id=cid, job_id=None, trace_id="t1")
    models.clear_all_candidates(session)
    n = session.execute(text("SELECT COUNT(*) FROM llm_call_log")).scalar()
    session.close()
    assert n == 0


def test_busy_timeout_pragma_set():
    """连接建立即带 busy_timeout（并发写等锁不立即报 database is locked）"""
    path = tempfile.mktemp(suffix=".db")
    conn = db.get_connection(path)
    val = conn.execute("PRAGMA busy_timeout").fetchone()[0]
    conn.close()
    assert val == 5000


def test_old_db_migrates_job_id_null():
    """旧库迁移：result 补 job_id 列且为 NULL（未知岗位，不谎报归属）"""
    path = tempfile.mktemp(suffix=".db")
    # 造一个没有 job_id 列的旧式 result 表
    raw = db.sqlite3.connect(path)
    raw.executescript("""
        CREATE TABLE candidate (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL, resume_text TEXT NOT NULL,
            resume_hash TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE job (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE result (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            candidate_id INTEGER NOT NULL UNIQUE REFERENCES candidate(id),
            score INTEGER NOT NULL, confidence TEXT NOT NULL,
            conclusion TEXT NOT NULL, created_at TEXT NOT NULL);
        INSERT INTO candidate VALUES (1, '旧', '简历', 'h', '2026-01-01');
        INSERT INTO job VALUES (1, '旧岗位', '2026-01-01');
        INSERT INTO result VALUES (1, 1, 80, '高', '通过', '2026-01-01');
    """)
    raw.commit()
    raw.close()
    # 迁移
    db.init_db(path)
    conn = db.get_connection(path)
    row = conn.execute("SELECT job_id, score FROM result WHERE id=1").fetchone()
    conn.close()
    assert row["job_id"] is None
    assert row["score"] == 80
