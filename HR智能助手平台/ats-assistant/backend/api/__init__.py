"""API 蓝图装配：bp 必须先于子模块创建（子模块 `from . import bp`）"""
from flask import Blueprint

bp = Blueprint("api", __name__)

from . import (  # noqa: E402,F401
    analyze,
    audit,
    auth,
    candidates,
    cs,
    deps,
    jobs,
    pages,
    qa,
    results,
    skills,
)

bp.teardown_request(deps.close_conn)

__all__ = ["bp"]
