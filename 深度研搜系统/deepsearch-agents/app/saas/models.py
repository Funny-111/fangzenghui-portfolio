import uuid
from sqlalchemy import Boolean, CheckConstraint, ForeignKey, ForeignKeyConstraint, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def uid():
    return uuid.uuid4().hex


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "saas_users"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    password: Mapped[str] = mapped_column(Text)


class Session(Base):
    __tablename__ = "saas_sessions"
    token: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("saas_users.id"))
    csrf: Mapped[str] = mapped_column(String(64))
    expires: Mapped[int] = mapped_column(Integer)


class LoginAttempt(Base):
    __tablename__ = "saas_login_attempts"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    count: Mapped[int] = mapped_column(Integer, default=0)
    until: Mapped[int] = mapped_column(Integer)


class Tenant(Base):
    __tablename__ = "saas_tenants"
    __table_args__ = (CheckConstraint("available >= 0 AND reserved >= 0", name="nonnegative_quota"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String(80))
    model_allowed: Mapped[bool] = mapped_column(Boolean, default=False)
    available: Mapped[int] = mapped_column(Integer, default=1000)
    reserved: Mapped[int] = mapped_column(Integer, default=0)


class Member(Base):
    __tablename__ = "saas_members"
    __table_args__ = (UniqueConstraint("tenant_id", "user_id"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("saas_tenants.id"))
    user_id: Mapped[str] = mapped_column(ForeignKey("saas_users.id"))
    role: Mapped[str] = mapped_column(String(10), default="member")
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Invitation(Base):
    __tablename__ = "saas_invitations"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("saas_tenants.id"))
    token: Mapped[str] = mapped_column(String(64), unique=True)
    email: Mapped[str] = mapped_column(String(254))
    expires: Mapped[int] = mapped_column(Integer)
    used: Mapped[bool] = mapped_column(Boolean, default=False)


class Document(Base):
    __tablename__ = "saas_documents"
    __table_args__ = (UniqueConstraint("tenant_id", "id"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("saas_tenants.id"))
    name: Mapped[str] = mapped_column(String(180))
    suffix: Mapped[str] = mapped_column(String(10))
    digest: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(20), default="pending")
    error: Mapped[str] = mapped_column(String(200), default="")
    created: Mapped[int] = mapped_column(Integer)


class Chunk(Base):
    __tablename__ = "saas_chunks"
    __table_args__ = (ForeignKeyConstraint(["tenant_id", "document_id"], ["saas_documents.tenant_id", "saas_documents.id"]),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(32))
    document_id: Mapped[str] = mapped_column(String(32))
    position: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)


class Task(Base):
    __tablename__ = "saas_tasks"
    __table_args__ = (UniqueConstraint("tenant_id", "owner_id", "request_key"), UniqueConstraint("tenant_id", "id"))
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("saas_tenants.id"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("saas_users.id"))
    request_key: Mapped[str] = mapped_column(String(80))
    fingerprint: Mapped[str] = mapped_column(String(64))
    query: Mapped[str] = mapped_column(Text)
    public_brief: Mapped[str] = mapped_column(Text)
    sources: Mapped[str] = mapped_column(String(30))
    state: Mapped[str] = mapped_column(String(20), default="queued")
    phase: Mapped[str] = mapped_column(String(30), default="等待执行")
    error: Mapped[str] = mapped_column(String(200), default="")
    budget: Mapped[int] = mapped_column(Integer)
    consumed: Mapped[int] = mapped_column(Integer, default=0)
    settled: Mapped[bool] = mapped_column(Boolean, default=False)
    cancel: Mapped[bool] = mapped_column(Boolean, default=False)
    created: Mapped[int] = mapped_column(Integer)
    started: Mapped[int] = mapped_column(Integer, default=0)
    finished: Mapped[int] = mapped_column(Integer, default=0)
    lease: Mapped[int] = mapped_column(Integer, default=0)
    worker: Mapped[str] = mapped_column(String(32), default="")
    fence: Mapped[int] = mapped_column(Integer, default=0)
    event_seq: Mapped[int] = mapped_column(Integer, default=0)
    attempts: Mapped[int] = mapped_column(Integer, default=0)


class Event(Base):
    __tablename__ = "saas_events"
    __table_args__ = (UniqueConstraint("task_id", "seq"), ForeignKeyConstraint(["tenant_id", "task_id"], ["saas_tasks.tenant_id", "saas_tasks.id"]))
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(32))
    task_id: Mapped[str] = mapped_column(String(32))
    seq: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(30))
    message: Mapped[str] = mapped_column(String(200))
    created: Mapped[int] = mapped_column(Integer)


class Step(Base):
    __tablename__ = "saas_steps"
    __table_args__ = (UniqueConstraint("task_id", "name"), ForeignKeyConstraint(["tenant_id", "task_id"], ["saas_tasks.tenant_id", "saas_tasks.id"]))
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(32))
    task_id: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(40))
    state: Mapped[str] = mapped_column(String(20))
    credits: Mapped[int] = mapped_column(Integer)
    payload: Mapped[str] = mapped_column(Text, default="{}")
    metrics: Mapped[str] = mapped_column(Text, default="{}")


class Evidence(Base):
    __tablename__ = "saas_evidence"
    __table_args__ = (UniqueConstraint("tenant_id", "task_id", "id"), ForeignKeyConstraint(["tenant_id", "task_id"], ["saas_tasks.tenant_id", "saas_tasks.id"]))
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(32))
    task_id: Mapped[str] = mapped_column(String(32))
    source: Mapped[str] = mapped_column(String(10))
    title: Mapped[str] = mapped_column(String(180))
    locator: Mapped[str] = mapped_column(Text)
    excerpt: Mapped[str] = mapped_column(Text)
    created: Mapped[int] = mapped_column(Integer)


class Report(Base):
    __tablename__ = "saas_reports"
    __table_args__ = (ForeignKeyConstraint(["tenant_id", "task_id"], ["saas_tasks.tenant_id", "saas_tasks.id"]), UniqueConstraint("task_id"))
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(32))
    task_id: Mapped[str] = mapped_column(String(32))
    author_id: Mapped[str] = mapped_column(ForeignKey("saas_users.id"))
    title: Mapped[str] = mapped_column(String(180))
    body: Mapped[str] = mapped_column(Text)
    shared: Mapped[bool] = mapped_column(Boolean, default=False)
    created: Mapped[int] = mapped_column(Integer)


class Ledger(Base):
    __tablename__ = "saas_ledger"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("saas_tenants.id"))
    actor_id: Mapped[str] = mapped_column(String(32))
    task_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    operation: Mapped[str] = mapped_column(String(20))
    amount: Mapped[int] = mapped_column(Integer)
    key: Mapped[str] = mapped_column(String(100), unique=True)
    reason: Mapped[str] = mapped_column(String(200), default="")
    created: Mapped[int] = mapped_column(Integer)


Index("saas_tasks_claim", Task.state, Task.lease, Task.created)
Index("saas_tasks_owner", Task.tenant_id, Task.owner_id, Task.created)
Index("saas_documents_queue", Document.state, Document.created)
Index("saas_chunks_scope", Chunk.tenant_id, Chunk.document_id)
Index("saas_ledger_scope", Ledger.tenant_id, Ledger.created)
