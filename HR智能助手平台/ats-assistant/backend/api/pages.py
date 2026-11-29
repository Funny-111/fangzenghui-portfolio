"""页面入口、健康检查、frontend 静态文件（F4：页面需登录，/login 公开）"""
from __future__ import annotations

from pathlib import Path

from flask import current_app, jsonify, redirect, send_from_directory

from . import bp
from .. import auth
from ..routes import _llm_client


def _page_guard():
    """未登录访问业务页面 → 跳登录页；已登录 None 放行"""
    if auth.current_user() is None:
        return redirect("/login")
    return None


@bp.get("/login")
def login_page():
    """登录页（唯一无需会话的业务页面）"""
    return send_from_directory(current_app.config["FRONTEND_DIR"], "login.html")


@bp.get("/")
def index():
    """页面1 入口（frontend/page1.html）"""
    guard = _page_guard()
    if guard:
        return guard
    return send_from_directory(current_app.config["FRONTEND_DIR"], "page1.html")


@bp.get("/qa")
def qa_page():
    """页面3 入口（frontend/page3.html）：员工政策智能问答（登录可见）"""
    guard = _page_guard()
    if guard:
        return guard
    return send_from_directory(current_app.config["FRONTEND_DIR"], "page3.html")


@bp.get("/cs")
def cs_page():
    """AI 客服页入口（frontend/page4.html）：求职者自助咨询（公开，无需登录）"""
    return send_from_directory(current_app.config["FRONTEND_DIR"], "page4.html")


@bp.get("/api/health")
def health():
    return jsonify({"ok": True, "engine": "llm" if _llm_client() else "rule"})


@bp.get("/<path:filename>")
def serve_frontend(filename: str):
    """把 frontend 目录下的 css/js/html 静态文件直接供出（仅限 frontend 内）"""
    frontend_dir = Path(current_app.config["FRONTEND_DIR"]).resolve()
    target = (frontend_dir / filename).resolve()
    if not str(target).startswith(str(frontend_dir)):
        return jsonify({"error": "禁止访问"}), 403
    if not target.is_file():
        return jsonify({"error": "文件不存在"}), 404
    # HTML 业务页面需登录（login.html 除外）；css/js 等资源放行，由页面脚本自行鉴权
    if target.suffix.lower() == ".html" and filename != "login.html":
        guard = _page_guard()
        if guard:
            return guard
    return send_from_directory(frontend_dir, filename)
