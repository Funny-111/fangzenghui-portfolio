"""数据库 CRUD 测试"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backend import db, models  # noqa: E402
from tests.support import make_session  # noqa: E402


def test_init_db():
    """建表成功（sqlite3 直连验证：确认 ORM create_all 建出的表对旧客户端可见）"""
    path = tempfile.mktemp(suffix=".db")
    db.init_db(path)
    conn = db.get_connection(path)
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()]
    conn.close()
    assert "job" in tables
    assert "candidate" in tables
    assert "result" in tables


def test_job_cover_save():
    """岗位覆盖保存：写两次只保留最新"""
    session = make_session()
    job1 = {"name": "岗位A", "exp_years": 2, "edu_requirement": "本科",
            "threshold": 60, "skills": [{"name": "RAG", "type": "must"}], "constraints": "无"}
    job2 = {"name": "岗位B", "exp_years": 5, "edu_requirement": "硕士",
            "threshold": 80, "skills": [{"name": "Agent", "type": "must"}], "constraints": "严格"}
    models.save_job(session, job1)
    models.save_job(session, job2)
    job = models.get_job(session)
    session.close()
    assert job["name"] == "岗位B"
    assert job["exp_years"] == 5


def test_candidate_insert_and_list():
    """候选人增删查"""
    session = make_session()
    cid1 = models.insert_candidate(session, "张明", "简历内容A")
    cid2 = models.insert_candidate(session, "李雪", "简历内容B")
    cands = models.list_candidates(session)
    assert len(cands) == 2
    c = models.get_candidate(session, cid1)
    assert c["name"] == "张明"
    assert c["resume_text"] == "简历内容A"
    session.close()


def test_candidate_delete_cascade():
    """删除候选人级联删除 result"""
    session = make_session()
    cid = models.insert_candidate(session, "张明", "简历A")
    models.upsert_result(session, {"candidate_id": cid, "score": 80,
                                   "confidence": "高", "conclusion": "通过",
                                   "skill_matches": [], "reason": "ok",
                                   "engine": "rule"})
    res = models.get_result_by_candidate(session, cid)
    assert res is not None
    models.delete_candidate(session, cid)
    assert models.get_candidate(session, cid) is None
    assert models.get_result_by_candidate(session, cid) is None
    session.close()


def test_result_upsert_overwrite():
    """result 覆盖写：同一候选人重筛覆盖旧结果"""
    session = make_session()
    cid = models.insert_candidate(session, "张明", "简历A")
    r1 = {"candidate_id": cid, "score": 60, "confidence": "中", "conclusion": "待复核",
          "skill_matches": [], "reason": "首次", "engine": "rule"}
    r2 = {"candidate_id": cid, "score": 90, "confidence": "高", "conclusion": "通过",
          "skill_matches": [{"name": "RAG", "type": "must", "hit": True, "evidence": "命中"}],
          "reason": "重筛", "engine": "llm"}
    models.upsert_result(session, r1)
    models.upsert_result(session, r2)
    res = models.get_result_by_candidate(session, cid)
    session.close()
    assert res["score"] == 90
    assert res["conclusion"] == "通过"
    assert res["engine"] == "llm"


def test_hash_dedup():
    """resume_hash 去重：同内容不能插入两次"""
    session = make_session()
    models.insert_candidate(session, "张明", "简历内容A")
    # 插入相同内容应触发 UNIQUE 约束
    try:
        models.insert_candidate(session, "张明", "简历内容A")
        assert False, "应抛出 UNIQUE 约束异常"
    except Exception:
        pass  # 预期行为（SQLAlchemy IntegrityError，等价旧 sqlite3.IntegrityError）
    cands = models.list_candidates(session)
    assert len(cands) == 1
    session.close()


def test_human_decision():
    """人工决策写入"""
    session = make_session()
    cid = models.insert_candidate(session, "张明", "简历A")
    models.upsert_result(session, {"candidate_id": cid, "score": 50,
                                   "confidence": "低", "conclusion": "待复核",
                                   "skill_matches": [], "reason": "信息不足", "engine": "rule"})
    res = models.get_result_by_candidate(session, cid)
    assert res["human_decision"] is None
    models.set_human_decision(session, res["id"], "通过")
    res2 = models.get_result_by_candidate(session, cid)
    assert res2["human_decision"] == "通过"
    session.close()
