"""SQLite 连接与建表（数据层 SQLAlchemy 迁移的兼容壳）

- 建表/迁移入口 init_db 已切换到 SQLAlchemy：ORM metadata.create_all（幂等）
  + 原 ALTER TABLE 兜底迁移逐条执行（列已存在报错被忽略，可重复调用）。
- get_connection 仍保留：给"未迁移到 Session 的调用点"过渡期用
  （测试里直接 SELECT 验证落库结果等）。核心数据路径请用
  backend/database.py 的 Session 与 backend/orm.py 的模型。
"""
import hashlib
import json
import secrets
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import or_, select, text
from sqlalchemy.exc import OperationalError, ProgrammingError

from . import database, orm


def now_str() -> str:
    """本地时间字符串，如 2026-09-07 21:30:00"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def make_resume_hash(name: str, resume_text: str) -> str:
    """基于姓名+简历内容生成内容指纹（防重复导入的身份证号）

    同一份简历粘两次 → 相同 hash → 跳过
    不同简历同名 → 不同 hash → 正常导入（两个不同候选人）
    """
    payload = (name.strip() + "\n" + resume_text.strip()).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


def make_query_code() -> str:
    """生成 AI 客服进度查询码（8 位大写字母数字，剔除易混字符 0/O/1/I）

    用 secrets 而不是 uuid：查询码是求职者手动输入的凭证，
    要短、可读、不可猜测遍历（随机熵足够，8 位 32 字符集 ≈ 40 bit）。
    """
    alphabet = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
    return "".join(secrets.choice(alphabet) for _ in range(8))


def get_connection(db_path: str | Path) -> sqlite3.Connection:
    """建立连接：开启 WAL、外键、busy_timeout；行按 sqlite3.Row 访问

    过渡期兼容保留：仅给未迁移调用点/测试直连验证使用，业务代码请用 Session。
    """
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    # 并发写（SSE 后台线程 + 请求线程）时等待锁而非立即抛 database is locked
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


# 旧库增量迁移：补新列/索引（已存在则报错忽略）。新库由 ORM create_all
# 直接建成完整表，这些语句全部"列已存在"失败被跳过，不影响新库
_MIGRATION_STATEMENTS = [
    "ALTER TABLE candidate ADD COLUMN resume_hash TEXT DEFAULT ''",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_candidate_hash ON candidate(resume_hash)",
    "ALTER TABLE job ADD COLUMN jd_raw TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE job ADD COLUMN parse_json TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE job ADD COLUMN status TEXT NOT NULL DEFAULT '已确认'",
    "ALTER TABLE job ADD COLUMN trace_id TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE job ADD COLUMN conf_threshold REAL NOT NULL DEFAULT 0.6",
    "ALTER TABLE result ADD COLUMN queue TEXT NOT NULL DEFAULT 'batch'",
    "ALTER TABLE result ADD COLUMN need_human INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE result ADD COLUMN verdicts_json TEXT NOT NULL DEFAULT '[]'",
    "ALTER TABLE result ADD COLUMN degraded INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE result ADD COLUMN error_category TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE result ADD COLUMN ai_adopted INTEGER",
    # AI 客服进度查询码：旧库补列后所有历史行为空，下方统一回填
    "ALTER TABLE candidate ADD COLUMN query_code TEXT NOT NULL DEFAULT ''",
    # job_id：结果归属岗位（业务正确性）。旧库迁移为 NULL=未知岗位，
    # 不回填最新 job——历史结果可能算自旧岗位，谎报归属比未知更糟
    "ALTER TABLE result ADD COLUMN job_id INTEGER REFERENCES job(id) ON DELETE SET NULL",
    # llm_call_log.kind：区分 chat / embed 用量（日预算只统计 chat）。
    # 旧库补列时所有历史行默认 'chat'，行为不变；重复执行报 duplicate column 被忽略
    "ALTER TABLE llm_call_log ADD COLUMN kind TEXT NOT NULL DEFAULT 'chat'",
]


def init_db(db_path: str | Path) -> None:
    """建表 + 旧库迁移。幂等，可重复调用

    流程：ORM create_all 建缺的表 → 逐条 ALTER 兜底补旧库缺的列 →
    旧库已有候选人补算 resume_hash（SQLite/PG 都没有内置 sha256）。
    """
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = database.get_engine(path)
    orm.Base.metadata.create_all(engine)  # 已存在的表自动跳过（幂等）

    # ALTER 每条独立事务：PostgreSQL 里一条失败会让整个事务作废，
    # 单独包 begin() 才能让"列已存在"的失败不拖垮后面的语句
    with engine.connect() as conn:
        for stmt in _MIGRATION_STATEMENTS:
            try:
                with conn.begin():
                    conn.execute(text(stmt))
            except (OperationalError, ProgrammingError):
                pass  # 列/索引已存在，跳过（SQLite 报 OperationalError，PG 报 ProgrammingError）

    # 用 Python 补算已有行的 hash（SQLite 无内置 sha256 函数）
    with database.SessionLocal() as session:
        rows = session.execute(
            select(orm.Candidate)
            .where(or_(orm.Candidate.resume_hash == "", orm.Candidate.resume_hash.is_(None)))
        ).scalars().all()
        for obj in rows:
            obj.resume_hash = make_resume_hash(obj.name, obj.resume_text)
        if rows:
            session.commit()

    # AI 客服：旧库已有候选人补发查询码（空行才补，幂等可重复调用）
    with database.SessionLocal() as session:
        rows = session.execute(
            select(orm.Candidate)
            .where(or_(orm.Candidate.query_code == "", orm.Candidate.query_code.is_(None)))
        ).scalars().all()
        for obj in rows:
            obj.query_code = make_query_code()
        if rows:
            session.commit()


# ---------- 通用 JSON 序列化辅助 ----------
def dumps(obj: Any) -> str:
    """对象转 JSON 字符串（落库用）"""
    return json.dumps(obj, ensure_ascii=False)


def loads(text_: Optional[str], default: Any = None) -> Any:
    """JSON 字符串转对象（读库用），空/坏则返回 default"""
    if not text_:
        return default
    try:
        return json.loads(text_)
    except (ValueError, TypeError):
        return default
