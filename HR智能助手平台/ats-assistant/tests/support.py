"""F4 测试辅助：创建已登录 admin(hr) 的 test_client、直连 DAO 的 Session"""
from __future__ import annotations

import tempfile
from typing import Optional

from backend import create_app, database
from backend import db as _db


def make_app(**extra) -> "object":
    cfg = {"DB_PATH": tempfile.mktemp(suffix=".db")}
    cfg.update(extra)
    return create_app(test_config=cfg)


def make_session(path: Optional[str] = None):
    """建库（含幂等迁移）并返回一个 SQLAlchemy Session，直传给 models/audit 等 DAO。

    数据层迁移后 DAO 的第一个参数是 SQLAlchemy Session（Engine 全局单例按
    当前库路径自动绑定/重建）；要 sqlite3 直连 SELECT 验证时另用
    db.get_connection(path)，两者互不干扰。
    """
    path = path or tempfile.mktemp(suffix=".db")
    _db.init_db(path)
    return database.SessionLocal()


def hr_client():
    """已登录 admin（hr 角色）的客户端——常规业务测试用"""
    app = make_app()
    c = app.test_client()
    r = c.post("/api/login", json={"username": "admin", "password": "admin123"})
    assert r.status_code == 200, r.get_data(as_text=True)
    return c


def viewer_client():
    """已登录 guest（viewer 只读角色）的客户端"""
    app = make_app()
    c = app.test_client()
    r = c.post("/api/login", json={"username": "guest", "password": "guest123"})
    assert r.status_code == 200, r.get_data(as_text=True)
    return c


def anon_client():
    """未登录的客户端——鉴权测试用"""
    return make_app().test_client()
