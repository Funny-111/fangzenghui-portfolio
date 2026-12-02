from contextlib import contextmanager
from contextvars import ContextVar
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from .models import Base

tenant_scope: ContextVar[str] = ContextVar("saas_tenant", default="")


class Database:
    def __init__(self, settings):
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        options = {"connect_args": {"check_same_thread": False, "timeout": 30}} if settings.database_url.startswith("sqlite") else {}
        self.engine = create_engine(settings.database_url, pool_pre_ping=True, **options)
        if self.engine.dialect.name == "sqlite":
            @event.listens_for(self.engine, "connect")
            def pragma(connection, _):
                connection.execute("PRAGMA foreign_keys=ON")
                connection.execute("PRAGMA journal_mode=WAL")
        self.factory = sessionmaker(self.engine, expire_on_commit=False)

    def create(self):
        Base.metadata.create_all(self.engine)

    def bind_tenant(self, session, tenant_id):
        if self.engine.dialect.name == "postgresql":
            session.execute(text("SELECT set_config('app.tenant_id', :tenant, true)"), {"tenant": tenant_id})

    @contextmanager
    def transaction(self, tenant_id=None):
        with self.factory() as session:
            if self.engine.dialect.name == "sqlite":
                session.execute(text("BEGIN IMMEDIATE"))
            else:
                session.begin()
                session.execute(text("SELECT set_config('app.tenant_id', :tenant, true)"), {"tenant": tenant_id or tenant_scope.get()})
            try:
                yield session
                session.commit()
            except BaseException:
                session.rollback()
                raise
