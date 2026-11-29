"""Flask 应用工厂"""
from __future__ import annotations

import logging
import os
import sys

from flask import Flask, got_request_exception

from .config import DB_PATH, ensure_data_dir, get_config, get_debug, PROJECT_ROOT
from .db import init_db


def _warn_if_multi_worker() -> None:
    """SSE 批量分析的 run 注册表在进程内存里——多 worker 下会失效

    检测常见多进程部署信号并打印警告（不阻断启动）。
    """
    signals = []
    if os.getenv("WEB_CONCURRENCY") or os.getenv("GUNICORN_CMD_ARGS"):
        signals.append("检测到 WEB_CONCURRENCY/GUNICORN_CMD_ARGS 环境变量")
    if "gunicorn" in " ".join(sys.argv).lower():
        signals.append("当前以 gunicorn 启动")
    if signals:
        print(
            "[警告] 疑似多进程部署，但 SSE 批量分析（/api/analyze-all/stream）"
            "依赖单进程内存注册表：跨 worker 会超时失败。\n"
            "  处理：固定 workers=1，或批量分析改走同步 POST /api/analyze-all。\n"
            f"  依据：{signals[0]}",
            file=sys.stderr,
            flush=True,
        )


def _log_unhandled_exception(sender: Flask, exception: Exception, **_extra) -> None:
    """got_request_exception 信号：真正未处理的异常打一条结构化错误日志

    只在异常未被任何 errorhandler 消化、由 Flask 兜底转 500 时触发；
    401/403/404 等 HTTPException 走正常响应路径，不进这里（测试不打噪音）。
    """
    sender.logger.error("未处理异常：%s", exception, exc_info=exception)


def create_app(test_config: dict | None = None) -> Flask:
    """应用工厂。测试可用 test_config 注入 DB_PATH / 关闭外键等"""
    # 结构化日志替代 print（LLM_VERBOSE 档位仍由 backend.llm 自行判断）
    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )

    app = Flask(__name__)

    # 默认配置
    app.config.from_mapping(
        DB_PATH=str(DB_PATH),
        FRONTEND_DIR=str(PROJECT_ROOT / "frontend"),
        # OpenAI 兼容三件套（.env 里配了才启用 AI；留空则全部走规则打分）
        OPENAI_BASE_URL=get_config("OPENAI_BASE_URL", ""),
        OPENAI_API_KEY=get_config("OPENAI_API_KEY", ""),
        OPENAI_MODEL=get_config("OPENAI_MODEL", ""),
        # F4 会话签名密钥：生产必须在 .env 覆盖（见 .env.example）
        SECRET_KEY=get_config("SECRET_KEY", "f4-dev-secret-change-me"),
    )
    if test_config:
        app.config.update(test_config)

    if not test_config:  # 测试不打噪音
        _warn_if_multi_worker()

    from .auth import guard_public_api

    app.before_request(guard_public_api)

    # 启动时确保 data 目录与表存在
    ensure_data_dir()
    init_db(app.config["DB_PATH"])

    from .api import bp

    app.register_blueprint(bp)

    # 最小可观测：启动打一条（测试注入 test_config 时不打噪音）；
    # 未处理异常经 got_request_exception 信号再打一条（HTTPException 不触发）
    got_request_exception.connect(_log_unhandled_exception, app)
    if not test_config:
        app.logger.info(
            "应用启动：db=%s，前端=%s，debug=%s",
            app.config["DB_PATH"], app.config["FRONTEND_DIR"], get_debug(),
        )

    return app
