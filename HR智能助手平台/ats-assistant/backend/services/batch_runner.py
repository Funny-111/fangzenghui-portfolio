"""批量分析后台线程 + SSE 事件生产（对齐问数系统 progress/result/error 三类消息）

要点：
- 模块级 {run_id: {queue, status}} 注册表；每个 run 一个 daemon 线程
- 线程内用 SessionLocal() 自开会话、with 块结束自动关闭
  （绝不复用请求的 g.db_session——teardown 会把它关掉，且跨线程共享会话不安全）
- 线程内 push app context：routes._llm_client 依赖 current_app
- 墙钟超时由消费端（SSE generator）负责；线程只管把事件写完
"""
from __future__ import annotations

import queue
import threading
import time
import uuid
from typing import Optional

from .. import database, models
from ..database import SessionLocal
from ..routes import _analyze_candidate  # 函数体的 _llm_client 查找在 routes 命名空间，patch 生效

# 消费端墙钟超时（秒）：批量任务超过即向 SSE 下发 TIMEOUT 错误帧
RUN_TIMEOUT_SECONDS = 1800

_REGISTRY: dict[str, dict] = {}
_LOCK = threading.Lock()


def start_run(app, db_path: str, force: bool) -> str:
    """启动一次后台批量分析，返回 run_id"""
    run_id = uuid.uuid4().hex[:12]
    q: "queue.Queue[dict]" = queue.Queue()
    state = {"queue": q, "status": "running", "started": time.monotonic()}
    thread = threading.Thread(
        target=_run, args=(app, db_path, force, q, state),
        name=f"batch-{run_id}", daemon=True,
    )
    with _LOCK:
        _REGISTRY[run_id] = state
    thread.start()
    return run_id


def get_run(run_id: str) -> Optional[dict]:
    with _LOCK:
        return _REGISTRY.get(run_id)


def discard(run_id: str) -> None:
    with _LOCK:
        _REGISTRY.pop(run_id, None)


def _finished_frame(analyzed: int, failed: list, total: int) -> dict:
    return {
        "type": "progress",
        "done": total,
        "total": total,
        "finished": True,
        "analyzed": analyzed,
        "failed": failed,
    }


def _run(app, db_path: str, force: bool, q: "queue.Queue[dict]", state: dict) -> None:
    """线程主体：所有事件（含终帧）必须入队，消费端靠 finished 帧收尾"""
    analyzed: list = []
    failed: list = []
    try:
        with app.app_context():
            # 确保 Engine 已指向本任务的库（测试轮换临时库时同步重建），再开会话
            database.get_engine(db_path)
            with SessionLocal() as session:
                _execute(session, force, q, analyzed, failed)
    except Exception as e:  # noqa: BLE001 — 兜底：崩溃也必须发终帧
        q.put({"type": "error", "code": "BATCH_CRASH", "message": str(e)})
        q.put(_finished_frame(len(analyzed), failed, len(analyzed) + len(failed)))
    finally:
        state["status"] = "done"


def _execute(conn, force: bool, q, analyzed: list, failed: list) -> None:
    """与 POST /api/analyze-all 同语义的执行体，事件逐条入队"""
    job = models.get_job(conn)
    if not job:
        q.put({
            "type": "error", "code": "NO_JOB",
            "message": "尚未保存岗位要求，请先到页面1 配置并保存",
        })
        q.put(_finished_frame(0, [], 0))
        return

    cands = models.list_candidates(conn, with_resume=False)
    existing = {r["candidate_id"]: r for r in models.list_results(conn)}
    job_id = job.get("id")
    # 与 POST /api/analyze-all 同语义：无结果或结果算自旧岗位 → 重筛
    targets = [
        c for c in cands
        if force
        or c["id"] not in existing
        or existing[c["id"]].get("job_id") != job_id
    ]
    total = len(targets)
    q.put({"type": "progress", "done": 0, "total": total, "finished": False})

    for i, c in enumerate(targets, 1):
        cand = models.get_candidate(conn, c["id"])
        try:
            result = _analyze_candidate(conn, cand)
            analyzed.append(result)
            q.put({"type": "result", "result": result})
        except Exception as e:  # noqa: BLE001 — 单人失败不中断整批
            failed.append(c["id"])
            q.put({
                "type": "error", "code": "ANALYZE_FAILED",
                "candidate_id": c["id"], "message": str(e),
            })
        q.put({
            "type": "progress", "done": i, "total": total, "finished": False,
            "analyzed": len(analyzed), "failed": list(failed),
        })

    q.put(_finished_frame(len(analyzed), failed, total))
