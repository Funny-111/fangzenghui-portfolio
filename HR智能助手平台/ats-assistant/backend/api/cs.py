"""模块三 API：求职者 AI 客服（公开接口，不需要登录）

- POST /api/cs/chat   公开：求职者提问（JD 咨询 / 凭查询码查进度）
- GET  /api/cs/code   hr 专用：按候选人 id 取查询码（导入后告知求职者用）

为什么公开而不走登录：求职者不在 hr/viewer 账号体系里，AI 客服只读两类
事实（JD、进度），公开 + 凭查询码查进度即可守住隐私边界（见 auth.py
PUBLIC_API 白名单与 cs_graph 的 progress_query）。

防滥用：公开 LLM 接口最大的风险是被刷（烧钱/灌垃圾会话），这里做两层：
- 每 IP 每分钟 10 次的进程级滑动窗口限流（单机部署够用，分布式才需要 Redis）；
- 单条消息长度上限 500 字（省 token，也防塞超长文本干扰意图识别）。

错误返回统一结构 {"ok": False, "error": 人话原因, "code": 机器可判码}。
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

from flask import jsonify, request

from . import bp
from .deps import get_conn
from ..auth import require_hr
from .. import models
from ..graphs.cs_graph import run_cs

# ---------- 每 IP 限流（进程级滑动窗口） ----------

_RATE_LIMIT = 10          # 每分钟允许的请求数
_RATE_WINDOW = 60.0       # 窗口秒数
_RATE_LOCK = threading.Lock()
_RATE_HITS: dict[str, deque] = defaultdict(deque)


def _rate_limited(ip: str) -> bool:
    """滑动窗口限流：窗口内超过 _RATE_LIMIT 次 → True（old hits 顺手清理）"""
    now = time.monotonic()
    with _RATE_LOCK:
        hits = _RATE_HITS[ip]
        while hits and now - hits[0] >= _RATE_WINDOW:
            hits.popleft()
        if len(hits) >= _RATE_LIMIT:
            return True
        hits.append(now)
        return False


def _reset_rate_limit() -> None:
    """清空限流记录（仅供测试隔离用，生产不调用）"""
    with _RATE_LOCK:
        _RATE_HITS.clear()


MAX_MESSAGE_LEN = 500


@bp.post("/api/cs/chat")
def api_cs_chat():
    """求职者 AI 客服对话：body {"message", "query_code"?, "session_key"?}

    - message 必填；query_code 可选（查进度时凭码确认身份）；
    - session_key 由前端生成（UUID），同一求职者多轮消息共用，便于串联；
    - user / assistant 消息各落一行 cs_message（trace_id 串联 llm_call_log）。
    """
    ip = (request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
          or request.remote_addr or "")
    if _rate_limited(ip):
        return jsonify({"ok": False, "error": "提问太频繁了，请稍后再试",
                        "code": "RATE_LIMITED"}), 429
    data = request.get_json(silent=True) or {}
    message = (data.get("message") or "").strip()
    if not message:
        return jsonify({"ok": False, "error": "消息不能为空", "code": "EMPTY_MESSAGE"}), 400
    if len(message) > MAX_MESSAGE_LEN:
        return jsonify({"ok": False,
                        "error": f"消息太长了（最多 {MAX_MESSAGE_LEN} 字）",
                        "code": "MESSAGE_TOO_LONG"}), 400
    query_code = (data.get("query_code") or "").strip()
    session_key = (data.get("session_key") or "").strip()[:64]
    conn = get_conn()
    result = run_cs(conn, message, query_code=query_code)
    trace_id = result["trace_id"]
    # 会话记录：user 问 / assistant 答各一行（落库失败不影响回答，尽力而为）
    try:
        models.log_cs_message(conn, session_key=session_key, role="user",
                              content=message, trace_id=trace_id)
        models.log_cs_message(conn, session_key=session_key, role="assistant",
                              content=result["reply"], intent=result["intent"],
                              intent_source=result["intent_source"],
                              refused=result["refused"], trace_id=trace_id)
    except Exception:  # noqa: BLE001 —— 会话流水是旁路记录，不挡主流程
        pass
    return jsonify({"ok": True, **result})


@bp.get("/api/cs/code/<int:candidate_id>")
@require_hr
def api_cs_code(candidate_id: int):
    """查询码读取（hr 专用）：导入候选人后把码告知求职者"""
    conn = get_conn()
    cand = models.get_candidate(conn, candidate_id)
    if not cand:
        return jsonify({"ok": False, "error": "候选人不存在", "code": "NOT_FOUND"}), 404
    return jsonify({"ok": True, "candidate_id": candidate_id,
                    "name": cand["name"], "query_code": cand.get("query_code", "")})
