"""数据层入口：Engine（全局单例）+ SessionLocal（会话工厂）+ 请求级会话 get_session()

为什么这么设计（面试讲点）：
1. 测试跑 SQLite、生产 PostgreSQL，SQLAlchemy 屏蔽方言差异
   - 测试用 SQLite（临时文件库）：秒级建库、跑完即删、互不污染，CI 上很快；
   - 生产用 PostgreSQL：并发写、事务隔离、字段类型与在线备份是 SQLite 给不了的；
   - 六张表只在 backend/orm.py 写一遍 Python 模型，建表与查询统一走 SQLAlchemy，
     换数据库只改 DATABASE_URL 这一个环境变量（docker 里指向 postgresql+psycopg），
     业务代码零改动。
2. Engine 全局单例
   - Engine = 连接池 + 方言，创建要解析 URL、初始化驱动，成本高，进程内一份就够；
   - Engine 本身线程安全，连接随取随还；真正"一次性的、频繁开关的"是 Session。
3. Session 请求级（Flask g）
   - Session 是"工作单元"：攒一批修改、一次提交；跨请求复用会把上一个请求的
     缓存/未提交数据带给下一个请求，必须一请求一会话，请求结束自动关闭；
   - 后台线程（SSE 批量分析）没有请求上下文，绝不复用请求会话——
     自己 SessionLocal() 开、with 块结束自动关（见 services/batch_runner.py）。
4. 测试多线程可用的 SQLite 细节
   - 选临时文件库而不是内存库：内存库跨线程要 StaticPool 退化成单连接，
     并发写反而更慢；文件库天然多连接；
   - check_same_thread=False：连接归还池后可能被其他线程复用，必须放开限制；
   - busy_timeout=5000：并发写时等锁，而不是立即抛 database is locked；
   - WAL：读写不互斥，SSE 后台线程写库时请求线程照样可读。

给代码新手的两个词：
- Engine：管连接的"工厂+池"，全局一个；
- Session：一次业务操作的"记事本"，谁用谁开、用完就关。
"""
from __future__ import annotations

import os
import threading
from pathlib import Path

from flask import g, has_request_context
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from .config import DB_PATH, PROJECT_ROOT

# 线程锁：多线程（SSE 后台线程 + 请求线程）同时首次触发 get_engine 时只建一个
_LOCK = threading.Lock()

# 进程级单例（模块私有；通过 get_engine() 访问）
_ENGINE: Engine | None = None
_ENGINE_URL: str | None = None

# 会话工厂：expire_on_commit=False → commit 后 ORM 对象属性仍可读（不用再查库）；
# autoflush=False → 关闭"查询前自动 flush"的隐式行为，读写心智更接近 sqlite3 的直白用法。
# bind 在 get_engine() 里 configure（测试轮换临时库时会换 engine 绑定）。
SessionLocal = sessionmaker(autoflush=False, expire_on_commit=False)


def resolve_url(db_path: str | Path | None = None) -> str:
    """决定连哪个库：环境变量 DATABASE_URL 优先（docker 连 PostgreSQL 用），
    否则回落 SQLite 文件库（Windows 用绝对路径拼 URL，不依赖启动目录）。

    哨兵值 off/none/disabled 表示"禁用外部 URL"——测试 conftest 用它压制
    .env 里的 DATABASE_URL（Windows 上设空字符串等于删除变量，压不住）。
    """
    url = os.getenv("DATABASE_URL", "").strip()
    if url and url.lower() not in ("off", "none", "disabled"):
        return url
    path = Path(db_path) if db_path else Path(DB_PATH)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    # as_posix() 把反斜杠换成正斜杠：sqlite:///C:/xx/yy 才是合法 URL
    return f"sqlite:///{path.as_posix()}"


def _sqlite_on_connect(dbapi_conn, _record) -> None:
    """每个 SQLite 新连接自动开启的 PRAGMA（等价旧 db.get_connection 的三个设置）"""
    cur = dbapi_conn.cursor()
    try:
        cur.execute("PRAGMA foreign_keys = ON")    # result→candidate 级联删除靠它
        cur.execute("PRAGMA busy_timeout = 5000")  # 并发写等锁，避免 database is locked
        cur.execute("PRAGMA journal_mode = WAL")   # 读写不互斥，SSE 并发更稳
    finally:
        cur.close()


def get_engine(db_path: str | Path | None = None) -> Engine:
    """取全局 Engine 单例；db_path 对应的 URL 变化时（测试换临时库）重建并重新绑定"""
    global _ENGINE, _ENGINE_URL
    url = resolve_url(db_path)
    with _LOCK:
        if _ENGINE is None or url != _ENGINE_URL:
            if _ENGINE is not None:
                _ENGINE.dispose()  # 旧库的连接池关掉，Windows 上避免文件被占用
            kwargs: dict = {}
            if url.startswith("sqlite"):
                kwargs["connect_args"] = {"check_same_thread": False}
            _ENGINE = create_engine(url, **kwargs)
            _ENGINE_URL = url
            if url.startswith("sqlite"):
                event.listen(_ENGINE, "connect", _sqlite_on_connect)
            SessionLocal.configure(bind=_ENGINE)
    return _ENGINE


def get_session():
    """当前请求的数据库会话（Flask g 请求级）：首个调用创建，请求结束由 close_session 关闭。

    请求上下文内直接用 SessionLocal()——Engine 此时已由 init_db(app.config["DB_PATH"])
    按"当前库路径"创建并绑定，绝不能再调无参 get_engine()（那会把全局 Engine
    重建回默认路径 data/app.db，测试/多库轮换时全部写错库）。
    极少数"无请求上下文"的调用（脚本/后台任务误用）才惰性创建默认 engine，
    并返回自管的新会话（调用方自己 close）；后台线程请直接用 SessionLocal()。
    """
    if has_request_context():
        if "db_session" not in g:
            g.db_session = SessionLocal()
        return g.db_session
    get_engine()
    return SessionLocal()


def close_session(_exc=None) -> None:
    """请求结束时关闭 g 里的会话（teardown 钩子调用）；本请求没碰过库则无事发生"""
    if has_request_context():
        session = g.pop("db_session", None)
        if session is not None:
            session.close()
