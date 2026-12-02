"""Operator-only commands. Use worker/migration credentials, never expose via HTTP."""
import argparse
from sqlalchemy import delete, select, text
from .config import Settings
from .db import Database
from .models import Event, Evidence, Invitation, Ledger, LoginAttempt, Report, Session, Step, Task, Tenant
from .service import finish, now, quota_lock

SCOPED_TABLES = ("saas_documents", "saas_chunks", "saas_tasks", "saas_events", "saas_steps", "saas_evidence", "saas_reports", "saas_ledger")


def init(db):
    db.create()
    if db.engine.dialect.name == "postgresql":
        with db.engine.begin() as connection:
            for table in SCOPED_TABLES:
                connection.execute(text(f'ALTER TABLE {table} ENABLE ROW LEVEL SECURITY'))
                connection.execute(text(f'ALTER TABLE {table} FORCE ROW LEVEL SECURITY'))
                connection.execute(text(f'DROP POLICY IF EXISTS tenant_boundary ON {table}'))
                connection.execute(text(f"CREATE POLICY tenant_boundary ON {table} USING (tenant_id = current_setting('app.tenant_id', true)) WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"))
            connection.execute(text("GRANT USAGE ON SCHEMA public TO saas_web, saas_worker"))
            connection.execute(text("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO saas_web, saas_worker"))


def adjust(db, tenant_id, amount, key, reason):
    with db.transaction(tenant_id) as session:
        tenant = quota_lock(session, tenant_id)
        if not tenant:
            raise ValueError("Space not found")
        prior = session.scalar(select(Ledger).where(Ledger.key == "operator:" + key))
        if prior:
            if prior.tenant_id != tenant_id or prior.amount != amount or prior.reason != reason:
                raise ValueError("Idempotency mismatch")
            return
        if tenant.available + amount < 0:
            raise ValueError("Insufficient available balance")
        tenant.available += amount
        session.add(Ledger(tenant_id=tenant_id, actor_id="operator", operation="adjust", amount=amount, key="operator:" + key, reason=reason, created=now()))


def reconcile(db, task_id, charged, reason):
    with db.transaction() as session:
        task = session.get(Task, task_id)
        if not task:
            raise ValueError("Task not found")
        tenant_id = task.tenant_id
    with db.transaction(tenant_id) as session:
        quota_lock(session, tenant_id)
        task = session.scalar(select(Task).where(Task.id == task_id).with_for_update())
        if task.settled:
            return
        if task.state != "reconciling":
            raise ValueError("Task is not pending reconciliation")
        finish(session, task, "failed" if charged == 0 else "cancelled", "运营者人工对账：" + reason, charge_override=charged)


def purge(db, days):
    if days < 1:
        raise ValueError("Retention must be positive")
    cutoff = now() - days * 86400
    with db.transaction() as session:
        ids = list(session.scalars(select(Task.id).where(Task.settled.is_(True), Task.finished < cutoff)))
        for model in (Report, Evidence, Step, Event):
            session.execute(delete(model).where(model.task_id.in_(ids)))
        session.execute(delete(Task).where(Task.id.in_(ids)))
        session.execute(delete(Ledger).where(Ledger.created < cutoff))
        session.execute(delete(Session).where(Session.expires < now()))
        session.execute(delete(Invitation).where(Invitation.expires < now()))
        session.execute(delete(LoginAttempt).where(LoginAttempt.until < now()))
    return len(ids)


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    sub.add_parser("pending")
    grant = sub.add_parser("adjust")
    grant.add_argument("--tenant", required=True)
    grant.add_argument("--amount", type=int, required=True)
    grant.add_argument("--key", required=True)
    grant.add_argument("--reason", required=True)
    resolution = sub.add_parser("reconcile")
    resolution.add_argument("--task", required=True)
    resolution.add_argument("--charge", type=int, required=True)
    resolution.add_argument("--reason", required=True)
    cleanup = sub.add_parser("purge")
    cleanup.add_argument("--days", type=int, default=90)
    args = parser.parse_args()
    db = Database(Settings.env())
    if args.command == "init":
        init(db)
        print("Schema v1 initialized; PostgreSQL RLS enabled when applicable.")
    elif args.command == "adjust":
        adjust(db, args.tenant, args.amount, args.key, args.reason)
        print("Adjustment recorded (idempotent).")
    elif args.command == "reconcile":
        reconcile(db, args.task, args.charge, args.reason)
        print("Reconciliation recorded; reservation released once.")
    elif args.command == "purge":
        print(f"Expired settled tasks removed: {purge(db, args.days)}")
    else:
        with db.transaction() as session:
            for task in session.scalars(select(Task).where(Task.state == "reconciling", Task.settled.is_(False))):
                print(f"task={task.id} tenant={task.tenant_id} budget={task.budget} known_credits={task.consumed} created={task.created}")


if __name__ == "__main__":
    main()
