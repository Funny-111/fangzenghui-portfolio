"""请求级依赖：每请求一个 SQLAlchemy Session、播种、姓名/简历切分工具"""
from __future__ import annotations

import re
import threading

from flask import g, current_app

from .. import database, db, models

# 已完成建表的 DB 路径（进程级）：init_db 含整套 DDL + 迁移扫描，
# 每请求重跑是纯浪费；同一路径只在首个请求初始化一次
_INITED_PATHS: set[str] = set()
_INIT_LOCK = threading.Lock()


def parse_name(resume_text: str) -> str:
    """从简历首行解析候选人姓名（首行 "张明 | AI产品经理" 取 "张明"）"""
    first_line = next(
        (l.strip() for l in (resume_text or "").splitlines() if l.strip()), ""
    )
    if not first_line:
        return "未知候选人"
    return _NAME_SEP.split(first_line)[0].strip() or "未知候选人"


_NAME_SEP = re.compile(r"[|｜]")


def split_resumes(text: str) -> list[str]:
    """把多段简历文本切成列表：以独立的 --- 行或连续空行分隔"""
    normalized = (text or "").replace("\r\n", "\n").strip()
    if not normalized:
        return []
    if re.search(r"-{3,}", normalized):
        parts = re.split(r"^\s*-{3,}\s*$", normalized, flags=re.MULTILINE)
    else:
        parts = re.split(r"\n\s*\n+", normalized)
    return [p.strip() for p in parts if len(p.strip()) >= 10]


def _ensure_seed(conn) -> None:
    """空库首次启动时写入默认岗位 + 5 条示例候选人 + 技能同义词库"""
    from ..knowledge.synonyms import ensure_seeded

    ensure_seeded(conn)
    if models.get_job(conn) is None:
        from ..routes import _analyze_candidate
        from ..seed import DEFAULT_JOB, SEED_RESUMES

        models.save_job(conn, DEFAULT_JOB)
        for name, resume in SEED_RESUMES:
            models.insert_candidate(conn, name, resume)
        # 顺带为种子候选人做一次规则分析，demo 打开即有结果
        for c in models.list_candidates(conn, with_resume=False):
            cand = models.get_candidate(conn, c["id"])
            if cand and models.get_result_by_candidate(conn, cand["id"]) is None:
                try:
                    _analyze_candidate(conn, cand)
                except Exception:  # noqa: BLE001
                    pass


def get_conn():
    """当前请求的数据库会话（每请求一个；建表每路径只做一次，首次自动播种）

    历史名 get_conn / 变量名 conn 保留（调用方零改动），实际返回的是
    SQLAlchemy Session——由 backend/database.get_session() 在 Flask g 上管理，
    请求结束经 close_conn 自动关闭。
    """
    if "db_session" not in g:
        path = current_app.config["DB_PATH"]
        if path not in _INITED_PATHS:
            with _INIT_LOCK:
                if path not in _INITED_PATHS:
                    db.init_db(path)
                    _INITED_PATHS.add(path)
        _ensure_seed(database.get_session())
    return database.get_session()


def close_conn(exc):  # noqa: ANN001
    """请求 teardown：关闭并移出 g 里的会话（管理职责在 database 模块）"""
    database.close_session(exc)
