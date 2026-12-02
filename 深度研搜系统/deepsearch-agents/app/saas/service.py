import json
import time
from sqlalchemy import select
from .models import Event, Ledger, Member, Task, Tenant
from .security import fail

TERMINAL = {"succeeded", "partial", "failed", "cancelled", "reconciling"}


def now():
    return int(time.time())


def membership(session, tenant_id, user_id, admin=False):
    member = session.scalar(select(Member).where(Member.tenant_id == tenant_id, Member.user_id == user_id, Member.active.is_(True)))
    if not member:
        fail(404, "SPACE_NOT_FOUND", "空间不存在或无访问权限")
    if admin and member.role != "admin":
        fail(403, "ADMIN_REQUIRED", "仅空间管理员可执行此操作")
    return member


def own_task(session, tenant_id, user_id, task_id):
    task = session.scalar(select(Task).where(Task.id == task_id, Task.tenant_id == tenant_id, Task.owner_id == user_id))
    if not task:
        fail(404, "TASK_NOT_FOUND", "任务不存在或无访问权限")
    return task


def emit(session, task, kind, message):
    task.event_seq += 1
    session.add(Event(tenant_id=task.tenant_id, task_id=task.id, seq=task.event_seq, kind=kind, message=message, created=now()))


def quota_lock(session, tenant_id):
    return session.scalar(select(Tenant).where(Tenant.id == tenant_id).with_for_update())


def finish(session, task, state, message="", charge_override=None):
    if task.settled:
        return
    tenant = quota_lock(session, task.tenant_id)
    charged = 0 if state == "failed" else min(task.consumed, task.budget)
    if charge_override is not None:
        if not 0 <= charge_override <= task.budget:
            raise ValueError("Invalid reconciliation charge")
        charged = charge_override
    tenant.reserved -= task.budget
    tenant.available += task.budget - charged
    session.add(Ledger(tenant_id=task.tenant_id, actor_id=task.owner_id, task_id=task.id, operation="settle", amount=-charged, key=f"settle:{task.id}", reason=state, created=now()))
    task.settled = True
    task.state, task.error, task.finished = state, message, now()
    task.phase, task.lease = "已结束", 0
    emit(session, task, state, message or {"succeeded": "研究初稿已生成，请复核引用", "partial": "初稿已生成，仍有资料缺口", "cancelled": "任务已取消"}.get(state, "任务结束"))


def task_view(task):
    return {key: getattr(task, key) for key in ("id", "query", "public_brief", "sources", "state", "phase", "error", "budget", "consumed", "settled", "cancel", "created", "started", "finished", "attempts")}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
