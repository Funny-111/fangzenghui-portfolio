import argparse
import json
import threading
import time
from sqlalchemy import or_, select
from .config import Settings
from .db import Database
from .documents import process_document
from .models import Chunk, Document, Evidence, Member, Report, Step, Task, Tenant, uid
from .providers import ProviderFailure, Providers, UnknownConsumption, credits, rank_chunks
from .service import TERMINAL, canonical, emit, finish, membership, now, quota_lock


class LostLease(Exception):
    pass


class Stopped(Exception):
    pass


class Worker:
    def __init__(self, db, settings, providers=None):
        self.db, self.settings = db, settings
        self.id = uid()
        self.providers = providers or Providers(settings)

    def claim(self):
        with self.db.transaction() as session:
            statement = select(Task).where(or_(Task.state == "queued", (Task.state == "running") & (Task.lease < now()))).order_by(Task.created).with_for_update(skip_locked=True).limit(1)
            task = session.scalar(statement)
            if not task:
                return None
            task.worker, task.lease, task.state = self.id, now() + self.settings.lease_seconds, "running"
            task.fence += 1
            task.attempts += 1
            task.started = task.started or now()
            emit(session, task, "running", "worker 已领取任务" if task.attempts == 1 else "正在从持久化步骤恢复")
            return task.id, task.tenant_id, task.fence

    def locked(self, session, claim):
        task_id, tenant_id, fence = claim
        quota_lock(session, tenant_id)
        task = session.scalar(select(Task).where(Task.id == task_id, Task.tenant_id == tenant_id).with_for_update())
        if not task or task.worker != self.id or task.fence != fence or task.state != "running":
            raise LostLease()
        return task

    def guard(self, session, task):
        active = session.scalar(select(Member).where(Member.tenant_id == task.tenant_id, Member.user_id == task.owner_id, Member.active.is_(True)))
        if task.cancel or not active:
            raise Stopped()
        if now() - task.started > self.settings.task_seconds:
            raise ProviderFailure("研究超过总时长上限，已停止后续调用")
        if self.settings.mode == "live" and not session.get(Tenant, task.tenant_id).model_allowed:
            raise ProviderFailure("管理员已关闭外部模型处理，任务已停止")

    def heartbeat(self, claim, stop):
        while not stop.wait(15):
            try:
                with self.db.transaction(claim[1]) as session:
                    task = self.locked(session, claim)
                    task.lease = now() + self.settings.lease_seconds
            except LostLease:
                return

    def step(self, claim, name, maximum, run, external=False):
        with self.db.transaction(claim[1]) as session:
            task = self.locked(session, claim)
            self.guard(session, task)
            existing = session.scalar(select(Step).where(Step.tenant_id == task.tenant_id, Step.task_id == task.id, Step.name == name))
            if existing and existing.state == "complete":
                return json.loads(existing.payload)
            if existing and external:
                raise UnknownConsumption("中断时有未确认的外部调用，未自动重试；请先对账")
            if task.consumed + maximum > task.budget:
                raise ProviderFailure("剩余额度不足以安全执行下一步，已停止并退回用户额度")
            if not existing:
                session.add(Step(tenant_id=task.tenant_id, task_id=task.id, name=name, state="started", credits=0))
            task.phase = name
            task.lease = now() + self.settings.lease_seconds
            emit(session, task, "step", name)
            detached_task = task
        try:
            payload, metrics = run(detached_task)
        except ProviderFailure as exc:
            if exc.metrics:
                with self.db.transaction(claim[1]) as session:
                    task = self.locked(session, claim)
                    existing = session.scalar(select(Step).where(Step.tenant_id == task.tenant_id, Step.task_id == task.id, Step.name == name))
                    existing.state, existing.metrics, existing.credits = "failed", canonical(exc.metrics), credits(exc.metrics)
                    task.consumed += existing.credits
            raise
        charge = credits(metrics)
        with self.db.transaction(claim[1]) as session:
            task = self.locked(session, claim)
            existing = session.scalar(select(Step).where(Step.tenant_id == task.tenant_id, Step.task_id == task.id, Step.name == name))
            existing.state, existing.payload, existing.metrics, existing.credits = "complete", canonical(payload), canonical(metrics), charge
            task.consumed += charge
            if name in {"网页证据", "团队资料"}:
                for item in payload:
                    session.add(Evidence(**item, tenant_id=task.tenant_id, task_id=task.id, created=now()))
            emit(session, task, "step_complete", f"{name}完成")
        if charge > maximum:
            raise UnknownConsumption("供应商返回用量超出单步预估，等待人工对账")
        return payload

    def knowledge(self, task):
        with self.db.transaction(task.tenant_id) as session:
            rows = session.execute(select(Chunk, Document).join(Document, (Document.id == Chunk.document_id) & (Document.tenant_id == Chunk.tenant_id)).where(Chunk.tenant_id == task.tenant_id, Document.state == "ready").limit(2000)).all()
            matches = rank_chunks(task.query, rows)
            return [{"id": uid(), "source": "kb", "title": d.name, "locator": f"文档版本 {d.id} · SHA256 {d.digest[:12]} · 分块 {c.position + 1}", "excerpt": c.content[:1100]} for c, d in matches], {"total_tokens": 0, "retrieval": "tenant-scoped lexical-v1"}

    def execute(self, claim):
        stop = threading.Event()
        heartbeat = threading.Thread(target=self.heartbeat, args=(claim, stop), daemon=True)
        heartbeat.start()
        try:
            if self.settings.mode == "live":
                with self.db.transaction(claim[1]) as session:
                    task = self.locked(session, claim)
                    unresolved = session.scalar(select(Step).where(Step.task_id == task.id, Step.tenant_id == task.tenant_id, Step.state == "started", Step.name.in_(["研究计划", "网页证据", "汇总与引用校验"])))
                    if unresolved:
                        raise UnknownConsumption("重启时存在未确认的外部调用，先对账再释放额度")
            plan = self.step(claim, "研究计划", 8, lambda t: self.providers.plan(t), external=self.settings.mode == "live")
            with self.db.transaction(claim[1]) as session:
                task = self.locked(session, claim)
                sources = task.sources.split(",")
            evidence = []
            if "web" in sources:
                evidence += self.step(claim, "网页证据", 5, lambda t: self.providers.web(t.public_brief), external=self.settings.mode == "live")
            if "kb" in sources:
                evidence += self.step(claim, "团队资料", 0, self.knowledge)
            draft = self.step(claim, "汇总与引用校验", 24, lambda t: self.providers.report(t, plan, evidence), external=self.settings.mode == "live")
            with self.db.transaction(claim[1]) as session:
                task = self.locked(session, claim)
                self.guard(session, task)
                session.add(Report(tenant_id=task.tenant_id, task_id=task.id, author_id=task.owner_id, title=draft["title"], body=canonical(draft), created=now()))
                finish(session, task, "partial" if draft["gaps"] else "succeeded")
        except LostLease:
            pass
        except UnknownConsumption:
            self.end(claim, "reconciling", "外部调用结果或用量不明，额度保留待对账；不会自动重复调用")
        except Stopped:
            self.end(claim, "cancelled")
        except Exception as exc:
            message = str(exc) if isinstance(exc, ProviderFailure) else "内部处理失败，用户额度已退回；请重试或联系管理员"
            self.end(claim, "failed", message)
        finally:
            stop.set()
            heartbeat.join(timeout=2)

    def end(self, claim, state, message=""):
        try:
            with self.db.transaction(claim[1]) as session:
                task = self.locked(session, claim)
                if state == "reconciling":
                    task.state, task.phase, task.error, task.lease = state, "等待对账", message, 0
                    emit(session, task, state, message)
                else:
                    finish(session, task, state, message)
        except LostLease:
            pass

    def once(self):
        # DB locks serialize each document; pending ingestion survives process exit.
        with self.db.transaction() as session:
            row = session.execute(select(Document.id, Document.tenant_id).where(Document.state == "pending").limit(1)).first()
        if row:
            process_document(self.db, self.settings, row[0], row[1])
        claim = self.claim()
        if claim:
            self.execute(claim)
        return bool(row or claim)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    settings = Settings.env()
    settings.validate()
    db = Database(settings)
    if db.engine.dialect.name == "sqlite":
        db.create()
    worker = Worker(db, settings)
    if args.once:
        worker.once()
    else:
        while True:
            if not worker.once():
                time.sleep(2)


if __name__ == "__main__":
    main()
