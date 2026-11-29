"""模块二 API：员工政策智能问答（viewer 可问 / hr 上传政策）

- POST /api/qa          登录即可问（viewer 只读角色也能用——问答本身是只读操作）
- POST /api/qa/policy   hr 专用：上传/更新政策 markdown，触发 ingest 全链路

错误返回统一结构 {"ok": False, "error": 人话原因, "code": 机器可判码}：
- EMBEDDING_NOT_CONFIGURED  Embedding 未配置（503）——问答与入库的硬前提
- POLICY_CONTENT_INVALID    政策内容为空/无法分块（400）
- SEARCH_BACKEND_UNAVAILABLE ES/Qdrant 写入失败（503）——旧版本政策照常服务
"""
from __future__ import annotations

from flask import jsonify, request

from . import bp
from .deps import get_conn
from ..auth import require_hr, require_login
from .. import audit
from ..graphs.qa_graph import run_qa
from ..knowledge2.badcase import REASONS as BADCASE_REASONS, list_badcases
from ..knowledge2.es_client import EsError
from ..knowledge2.ingest import IngestError, ingest_policy
from ..knowledge2.policy import list_active_docs
from ..knowledge2.qdrant_client import QdrantError
from ..llm.gateway import GatewayError

_CODE = {
    GatewayError: "EMBEDDING_NOT_CONFIGURED",
    IngestError: "POLICY_CONTENT_INVALID",
    EsError: "SEARCH_BACKEND_UNAVAILABLE",
    QdrantError: "SEARCH_BACKEND_UNAVAILABLE",
}


def _structured_error(exc: Exception):
    """知识层异常 → 统一结构化错误（code 让前端/调用方能程序化处理）"""
    code = _CODE.get(type(exc), "INTERNAL_ERROR")
    status = 400 if code == "POLICY_CONTENT_INVALID" else 503
    return jsonify({"ok": False, "error": str(exc), "code": code}), status


@bp.post("/api/qa")
@require_login
def api_qa():
    """政策问答：body {"question": "..."} → {answer, citations, from_cache, refused, badcase_recorded}"""
    data = request.get_json(silent=True) or {}
    question = (data.get("question") or "").strip()
    if not question:
        return jsonify({"ok": False, "error": "问题不能为空", "code": "EMPTY_QUESTION"}), 400
    conn = get_conn()
    try:
        result = run_qa(conn, question)
    except (GatewayError, EsError, QdrantError, IngestError) as exc:
        return _structured_error(exc)
    return jsonify({"ok": True, **result})


@bp.post("/api/qa/policy")
@require_hr
def api_upload_policy():
    """上传/更新政策 markdown（hr 专用）：body {doc_key, title, content_md}

    触发 ingest：分块 → 向量化 → 写 ES/Qdrant → 新版本 active、旧版本 archived
    → 问答缓存失效。任何一路索引失败 → 本地不提交（旧版本继续服务）。
    """
    data = request.get_json(silent=True) or {}
    doc_key = (data.get("doc_key") or "").strip()
    title = (data.get("title") or "").strip()
    content_md = (data.get("content_md") or "").strip()
    if not doc_key:
        return jsonify({"ok": False, "error": "doc_key 不能为空", "code": "EMPTY_DOC_KEY"}), 400
    if not content_md:
        return jsonify({"ok": False, "error": "政策内容（content_md）不能为空",
                        "code": "EMPTY_CONTENT"}), 400
    conn = get_conn()
    try:
        doc = ingest_policy(conn, doc_key, title, content_md)
    except (GatewayError, EsError, QdrantError, IngestError) as exc:
        ok_flag = False
        audit.log_action(conn, "upload_policy", "policy_doc", doc_key,
                         {"title": title}, ok=ok_flag, reason=str(exc)[:200])
        return _structured_error(exc)
    # 入库成功：chunks 数不带全量原文回传（policy_chunk 里可查），只回统计
    audit.log_action(conn, "upload_policy", "policy_doc", doc_key,
                     {"title": title, "version_no": doc["version_no"],
                      "chunks": len(doc["chunks"])}, ok=True)
    return jsonify({"ok": True, "doc": {k: doc[k] for k in
                                        ("id", "title", "doc_key", "version_no", "status")},
                    "chunks": len(doc["chunks"])})


@bp.get("/api/qa/policy")
@require_login
def api_list_policy():
    """当前生效的政策版本列表（登录可读，供问答页展示知识库状态）"""
    conn = get_conn()
    docs = list_active_docs(conn)
    return jsonify({"ok": True, "policies": [
        {k: d[k] for k in ("id", "title", "doc_key", "version_no", "created_at")}
        for d in docs
    ]})


@bp.get("/api/qa/badcases")
@require_hr
def api_list_badcases():
    """问答坏例列表（hr 专用，供知识库运营补齐）"""
    conn = get_conn()
    try:
        limit = min(500, max(1, int(request.args.get("limit", 100))))
    except (TypeError, ValueError):
        limit = 100
    return jsonify({"ok": True, "badcases": list_badcases(conn, limit=limit),
                    "reasons": list(BADCASE_REASONS)})
