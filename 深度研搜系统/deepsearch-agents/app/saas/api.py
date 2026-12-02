import hashlib
import hmac
import io
import json
import secrets
from contextlib import asynccontextmanager
from html import escape
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, File, Header, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from .config import Settings
from .db import Database, tenant_scope
from .documents import MAX_FILE, path_for, validate_file
from .models import Chunk, Document, Event, Evidence, Invitation, Ledger, LoginAttempt, Member, Report, Session, Task, Tenant, User, uid
from .security import digest, email, fail, password_hash, password_valid, public_query, safe_url
from .service import TERMINAL, canonical, emit, finish, membership, now, own_task, quota_lock, task_view


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Credentials(Input):
    email: str = Field(max_length=254)
    password: str = Field(max_length=128)


class Register(Credentials):
    space_name: str = Field(min_length=1, max_length=80)


class Invite(Input):
    email: str = Field(max_length=254)


class Accept(Input):
    token: str = Field(min_length=32, max_length=128)


class Join(Accept):
    password: str = Field(min_length=10, max_length=128)


class Research(Input):
    query: str = Field(min_length=5, max_length=3000)
    public_brief: str = Field(default="", max_length=300)
    sources: list[Literal["web", "kb"]] = Field(min_length=1, max_length=2)
    budget: Literal[40, 80] = 40
    public_confirmed: bool = False


class Share(Input):
    shared: bool


class Policy(Input):
    model_allowed: bool


def create_app(settings=None):
    settings = settings or Settings.env()
    settings.validate()
    db = Database(settings)

    @asynccontextmanager
    async def lifespan(_):
        if db.engine.dialect.name == "sqlite":
            db.create()
        yield
        db.engine.dispose()

    app = FastAPI(title="深度研搜 · 团队研究工作台", lifespan=lifespan)
    app.state.db, app.state.settings = db, settings

    @app.exception_handler(RequestValidationError)
    async def invalid(_, __):
        return JSONResponse(status_code=422, content={"code": "INVALID_INPUT", "message": "输入不符合要求，请检查字段长度、来源及预算"})

    @app.exception_handler(IntegrityError)
    async def conflict(_, __):
        return JSONResponse(status_code=409, content={"code": "CONFLICT", "message": "请求冲突，请刷新后重试"})

    from fastapi import HTTPException
    @app.exception_handler(HTTPException)
    async def http_error(_, exc):
        detail = exc.detail if isinstance(exc.detail, dict) else {"code": "REQUEST_ERROR", "message": str(exc.detail)}
        return JSONResponse(status_code=exc.status_code, content=detail)

    @app.middleware("http")
    async def browser_boundary(request, call_next):
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            if request.headers.get("origin") not in settings.origins:
                return JSONResponse(status_code=403, content={"code": "ORIGIN_DENIED", "message": "请求来源不被允许"})
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    def auth(request: Request):
        token = request.cookies.get("saas_session", "")
        with db.transaction() as session:
            login = session.get(Session, digest(token))
            if not login or login.expires <= now():
                fail(401, "LOGIN_REQUIRED", "请先登录")
            if request.method not in {"GET", "HEAD"} and not hmac.compare_digest(login.csrf, digest(request.headers.get("x-csrf-token", ""))):
                fail(403, "CSRF_DENIED", "页面凭证失效，请刷新")
            return login.user_id

    async def space(x_space_id: str = Header(default=""), user_id=Depends(auth)):
        with db.transaction() as session:
            membership(session, x_space_id, user_id)
        token = tenant_scope.set(x_space_id)
        try:
            yield x_space_id, user_id
        finally:
            tenant_scope.reset(token)

    def set_login(session, response, user):
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        session.add(Session(token=digest(token), user_id=user.id, csrf=digest(csrf), expires=now() + 7 * 86400))
        response.set_cookie("saas_session", token, httponly=True, secure=settings.secure_cookie, samesite="strict", max_age=7 * 86400, path="/")
        response.set_cookie("saas_csrf", csrf, httponly=False, secure=settings.secure_cookie, samesite="strict", max_age=7 * 86400, path="/")
        return {"user": {"id": user.id, "email": user.email}, "csrf": csrf}

    def throttle(request, address):
        limited = False
        with db.transaction() as session:
            for value, limit in ((f"ip:{request.client.host}", 30), (f"email:{address}", 10)):
                key = digest(value)
                record = session.scalar(select(LoginAttempt).where(LoginAttempt.key == key).with_for_update())
                if not record:
                    record = LoginAttempt(key=key, count=0, until=now() + 900)
                    session.add(record)
                if record.until < now():
                    record.count, record.until = 0, now() + 900
                record.count += 1
                limited |= record.count > limit
        if limited:
            fail(429, "TOO_MANY_ATTEMPTS", "尝试过多，请稍后再试")

    @app.get("/api/health")
    def health():
        return {"status": "ok", "mode": settings.mode, "billing": "模拟额度，无真实扣款"}

    @app.post("/api/auth/register", status_code=201)
    def register(body: Register, request: Request, response: Response):
        address = email(body.email)
        if not body.space_name.strip():
            fail(422, "SPACE_NAME", "请填写空间名称")
        throttle(request, address)
        hashed = password_hash(body.password)
        with db.transaction() as session:
            if session.scalar(select(User).where(User.email == address)):
                fail(409, "ACCOUNT_UNAVAILABLE", "该账号不可注册，请尝试登录")
            user = User(email=address, password=hashed)
            tenant = Tenant(name=body.space_name.strip(), available=1000, reserved=0)
            session.add_all([user, tenant])
            session.flush()
            db.bind_tenant(session, tenant.id)
            session.add(Member(tenant_id=tenant.id, user_id=user.id, role="admin"))
            session.add(Ledger(tenant_id=tenant.id, actor_id=user.id, operation="grant", amount=1000, key=f"initial:{tenant.id}", reason="试用研究积分，不产生扣款", created=now()))
            return set_login(session, response, user)

    @app.post("/api/auth/login")
    def login(body: Credentials, request: Request, response: Response):
        address = email(body.email)
        throttle(request, address)
        with db.transaction() as session:
            user = session.scalar(select(User).where(User.email == address))
            # Spend the same password work for unknown accounts.
            stored = user.password if user else "scrypt:" + "00" * 16 + ":" + "00" * 64
            if not password_valid(body.password, stored) or not user:
                fail(401, "BAD_CREDENTIALS", "邮箱或密码错误")
            return set_login(session, response, user)

    @app.post("/api/auth/logout")
    def logout(request: Request, response: Response, _=Depends(auth)):
        with db.transaction() as session:
            session.execute(delete(Session).where(Session.token == digest(request.cookies.get("saas_session", ""))))
        response.delete_cookie("saas_session", path="/")
        response.delete_cookie("saas_csrf", path="/")
        return {"ok": True}

    @app.get("/api/me")
    def me(user_id=Depends(auth)):
        with db.transaction() as session:
            user = session.get(User, user_id)
            rows = session.execute(select(Tenant, Member).join(Member, Member.tenant_id == Tenant.id).where(Member.user_id == user_id, Member.active.is_(True))).all()
            return {"user": {"id": user.id, "email": user.email}, "mode": settings.mode, "spaces": [{"id": t.id, "name": t.name, "role": m.role, "model_allowed": t.model_allowed} for t, m in rows]}

    @app.get("/api/members")
    def members(identity=Depends(space)):
        tenant_id, user_id = identity
        with db.transaction() as session:
            membership(session, tenant_id, user_id, admin=True)
            rows = session.execute(select(Member, User).join(User, User.id == Member.user_id).where(Member.tenant_id == tenant_id, Member.active.is_(True))).all()
            return [{"id": m.id, "email": u.email, "role": m.role, "self": u.id == user_id} for m, u in rows]

    @app.delete("/api/members/{member_id}")
    def remove_member(member_id: str, identity=Depends(space)):
        tenant_id, user_id = identity
        with db.transaction() as session:
            # Lock the space before inspecting administrators, preventing last-admin races.
            quota_lock(session, tenant_id)
            membership(session, tenant_id, user_id, admin=True)
            member = session.scalar(select(Member).where(Member.id == member_id, Member.tenant_id == tenant_id, Member.active.is_(True)))
            if not member:
                fail(404, "MEMBER_NOT_FOUND", "成员不存在")
            if member.role == "admin":
                fail(409, "KEEP_ADMIN", "首版不支持移除管理员，避免空间失去管理者")
            member.active = False
            for task in session.scalars(select(Task).where(Task.tenant_id == tenant_id, Task.owner_id == member.user_id, Task.settled.is_(False)).with_for_update()):
                task.cancel = True
                if task.state == "queued":
                    finish(session, task, "cancelled")
            return {"ok": True}

    @app.post("/api/invitations", status_code=201)
    def invite(body: Invite, identity=Depends(space)):
        tenant_id, user_id = identity
        token = secrets.token_urlsafe(32)
        with db.transaction() as session:
            membership(session, tenant_id, user_id, admin=True)
            session.add(Invitation(tenant_id=tenant_id, token=digest(token), email=email(body.email), expires=now() + 3 * 86400))
        return {"token": token, "expires_in": 3 * 86400, "instruction": "链接仅展示一次，请通过可信渠道发送给受邀者"}

    @app.post("/api/invitations/accept")
    def accept(body: Accept, user_id=Depends(auth)):
        with db.transaction() as session:
            invitation = session.scalar(select(Invitation).where(Invitation.token == digest(body.token)).with_for_update())
            if not invitation or invitation.used or invitation.expires <= now():
                fail(400, "INVITE_INVALID", "邀请无效或已过期")
            if session.get(User, user_id).email != invitation.email:
                fail(403, "INVITE_EMAIL", "请用受邀邮箱登录")
            existing = session.scalar(select(Member).where(Member.tenant_id == invitation.tenant_id, Member.user_id == user_id))
            if existing:
                existing.active = True
            else:
                session.add(Member(tenant_id=invitation.tenant_id, user_id=user_id, role="member"))
            invitation.used = True
            return {"ok": True}

    @app.post("/api/invitations/join", status_code=201)
    def join(body: Join, request: Request, response: Response):
        throttle(request, digest(body.token))
        hashed = password_hash(body.password)
        with db.transaction() as session:
            invitation = session.scalar(select(Invitation).where(Invitation.token == digest(body.token)).with_for_update())
            if not invitation or invitation.used or invitation.expires <= now():
                fail(400, "INVITE_INVALID", "邀请无效或已过期")
            if session.scalar(select(User).where(User.email == invitation.email)):
                fail(409, "LOGIN_TO_JOIN", "受邀邮箱已有账号，请登录后接受邀请")
            user = User(email=invitation.email, password=hashed)
            session.add(user)
            session.flush()
            session.add(Member(tenant_id=invitation.tenant_id, user_id=user.id, role="member"))
            invitation.used = True
            return set_login(session, response, user)

    @app.patch("/api/policy")
    def policy(body: Policy, identity=Depends(space)):
        tenant_id, user_id = identity
        with db.transaction() as session:
            membership(session, tenant_id, user_id, admin=True)
            quota_lock(session, tenant_id).model_allowed = body.model_allowed
        return {"ok": True}

    @app.get("/api/documents")
    def documents(identity=Depends(space)):
        with db.transaction() as session:
            rows = session.scalars(select(Document).where(Document.tenant_id == identity[0], Document.state != "deleted").order_by(Document.created.desc()))
            return [{"id": d.id, "name": d.name, "state": d.state, "error": d.error, "created": d.created} for d in rows]

    @app.post("/api/documents", status_code=201)
    async def upload(file: UploadFile = File(...), identity=Depends(space)):
        tenant_id, user_id = identity
        with db.transaction() as session:
            membership(session, tenant_id, user_id, admin=True)
        content = await file.read(MAX_FILE + 1)
        try:
            suffix = validate_file(file.filename or "", content, settings.mode)
        except (ValueError, UnicodeError, OSError):
            fail(422, "UNSAFE_FILE", "文件格式、编码或大小不符合要求；演示模式仅支持 md/txt")
        document_id = uid()
        target = path_for(settings, tenant_id, document_id)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            target.write_bytes(content)
            with db.transaction() as session:
                membership(session, tenant_id, user_id, admin=True)
                quota_lock(session, tenant_id)
                count = session.scalar(select(func.count()).select_from(Document).where(Document.tenant_id == tenant_id, Document.state != "deleted"))
                if count >= 100:
                    fail(409, "LIBRARY_LIMIT", "首版每空间最多 100 份资料，请清理后再上传")
                session.add(Document(id=document_id, tenant_id=tenant_id, name=Path(file.filename.replace("\\", "/")).name[:180], suffix=suffix, digest=hashlib.sha256(content).hexdigest(), created=now()))
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        return {"id": document_id, "state": "pending"}

    @app.get("/api/documents/{document_id}/content")
    def document_content(document_id: str, identity=Depends(space)):
        with db.transaction() as session:
            doc = session.scalar(select(Document).where(Document.id == document_id, Document.tenant_id == identity[0], Document.state == "ready"))
            if not doc:
                fail(404, "DOCUMENT_NOT_FOUND", "文档不可用")
            chunks = session.scalars(select(Chunk).where(Chunk.document_id == doc.id, Chunk.tenant_id == identity[0]).order_by(Chunk.position))
            return {"name": doc.name, "content": "\n\n".join(c.content for c in chunks)}

    @app.delete("/api/documents/{document_id}")
    def remove_document(document_id: str, identity=Depends(space)):
        tenant_id, user_id = identity
        with db.transaction() as session:
            membership(session, tenant_id, user_id, admin=True)
            doc = session.scalar(select(Document).where(Document.id == document_id, Document.tenant_id == tenant_id).with_for_update())
            if not doc:
                fail(404, "DOCUMENT_NOT_FOUND", "文档不存在")
            doc.state = "deleted"
            session.execute(delete(Chunk).where(Chunk.document_id == doc.id, Chunk.tenant_id == tenant_id))
        path_for(settings, tenant_id, document_id).unlink(missing_ok=True)
        return {"ok": True, "note": "已停止检索并移除原文件；既有报告证据快照按保留策略保存"}

    @app.post("/api/tasks", status_code=201)
    def create_task(body: Research, idempotency_key: str = Header(min_length=8, max_length=80), identity=Depends(space)):
        tenant_id, user_id = identity
        payload = body.model_dump()
        payload["sources"] = sorted(set(body.sources))
        if "web" in body.sources:
            if not body.public_confirmed:
                fail(422, "CONFIRM_PUBLIC", "请确认公开检索主题不含团队秘密与个人信息")
            payload["public_brief"] = public_query(body.public_brief)
        fingerprint = digest(canonical(payload))
        with db.transaction() as session:
            tenant = quota_lock(session, tenant_id)
            membership(session, tenant_id, user_id)
            existing = session.scalar(select(Task).where(Task.tenant_id == tenant_id, Task.owner_id == user_id, Task.request_key == idempotency_key))
            if existing:
                if existing.fingerprint != fingerprint:
                    fail(409, "IDEMPOTENCY_MISMATCH", "相同请求键不能用于不同研究")
                return task_view(existing)
            if settings.mode == "live" and not tenant.model_allowed:
                fail(403, "MODEL_POLICY", "请由管理员确认外部模型处理策略后开始")
            if tenant.available < body.budget:
                fail(409, "QUOTA_EXCEEDED", "空间可用额度不足")
            task = Task(tenant_id=tenant_id, owner_id=user_id, request_key=idempotency_key, fingerprint=fingerprint, query=body.query.strip(), public_brief=payload["public_brief"], sources=",".join(payload["sources"]), budget=body.budget, created=now())
            session.add(task)
            session.flush()
            tenant.available -= body.budget
            tenant.reserved += body.budget
            session.add(Ledger(tenant_id=tenant_id, actor_id=user_id, task_id=task.id, operation="reserve", amount=body.budget, key=f"reserve:{task.id}", reason="研究任务预占积分", created=now()))
            emit(session, task, "queued", "任务已排队，额度已预占")
            return task_view(task)

    @app.get("/api/tasks")
    def tasks(identity=Depends(space)):
        with db.transaction() as session:
            return [task_view(t) for t in session.scalars(select(Task).where(Task.tenant_id == identity[0], Task.owner_id == identity[1]).order_by(Task.created.desc()).limit(100))]

    @app.get("/api/tasks/{task_id}")
    def task(task_id: str, identity=Depends(space)):
        with db.transaction() as session:
            return task_view(own_task(session, *identity, task_id))

    @app.get("/api/tasks/{task_id}/events")
    def events(task_id: str, after: int = 0, identity=Depends(space)):
        with db.transaction() as session:
            t = own_task(session, *identity, task_id)
            rows = session.scalars(select(Event).where(Event.tenant_id == identity[0], Event.task_id == task_id, Event.seq > max(0, after)).order_by(Event.seq).limit(200))
            return {"state": t.state, "events": [{"seq": e.seq, "kind": e.kind, "message": e.message, "created": e.created} for e in rows]}

    @app.post("/api/tasks/{task_id}/cancel")
    def cancel(task_id: str, identity=Depends(space)):
        with db.transaction() as session:
            quota_lock(session, identity[0])
            t = own_task(session, *identity, task_id)
            if t.state not in TERMINAL:
                t.cancel = True
                if t.state == "queued":
                    finish(session, t, "cancelled")
                else:
                    emit(session, t, "cancel_requested", "已请求取消；远端已受理调用可能继续产生消耗")
            return task_view(t)

    def accessible_report(session, identity, report_id):
        r = session.scalar(select(Report).where(Report.id == report_id, Report.tenant_id == identity[0]))
        if not r or (r.author_id != identity[1] and not r.shared):
            fail(404, "REPORT_NOT_FOUND", "报告不存在或无访问权限")
        return r

    @app.get("/api/reports")
    def reports(shared: bool = False, identity=Depends(space)):
        with db.transaction() as session:
            query = select(Report).where(Report.tenant_id == identity[0], Report.shared.is_(True)) if shared else select(Report).where(Report.tenant_id == identity[0], Report.author_id == identity[1])
            return [{"id": r.id, "task_id": r.task_id if r.author_id == identity[1] else None, "title": r.title, "shared": r.shared, "created": r.created, "own": r.author_id == identity[1]} for r in session.scalars(query.order_by(Report.created.desc()).limit(100))]

    def report_payload(session, r):
        body = json.loads(r.body)
        refs = {ref for claim in body["claims"] for ref in claim["refs"]}
        evidence = session.scalars(select(Evidence).where(Evidence.tenant_id == r.tenant_id, Evidence.task_id == r.task_id, Evidence.id.in_(refs)))
        return {"id": r.id, "title": r.title, "shared": r.shared, "created": r.created, "body": body, "evidence": [{"id": e.id, "source": e.source, "title": e.title, "locator": e.locator, "excerpt": e.excerpt, "created": e.created} for e in evidence]}

    @app.get("/api/reports/{report_id}")
    def report(report_id: str, identity=Depends(space)):
        with db.transaction() as session:
            r = accessible_report(session, identity, report_id)
            return {**report_payload(session, r), "own": r.author_id == identity[1]}

    @app.patch("/api/reports/{report_id}/share")
    def share(report_id: str, body: Share, identity=Depends(space)):
        with db.transaction() as session:
            r = accessible_report(session, identity, report_id)
            if r.author_id != identity[1]:
                fail(403, "AUTHOR_REQUIRED", "仅作者可分享或撤回")
            r.shared = body.shared
            return {"ok": True}

    @app.get("/api/reports/{report_id}/export")
    def export(report_id: str, format: Literal["md", "pdf"] = "md", identity=Depends(space)):
        with db.transaction() as session:
            r = accessible_report(session, identity, report_id)
            payload = report_payload(session, r)
        lines = [f"# {payload['title']}", "研究初稿，引用与关键判断需复核。" + ("包含示例资料，不代表真实竞品信息。" if payload["body"].get("demo") else "")]
        refs = {e["id"]: i + 1 for i, e in enumerate(payload["evidence"])}
        for c in payload["body"]["claims"]:
            lines.append(c["text"] + " " + " ".join(f"[{refs[ref]}]" for ref in c["refs"]))
        lines += ["## 缺口与冲突", *payload["body"]["gaps"], "## 来源"]
        lines += [f"[{i + 1}] {e['title']} — {e['locator']}\n{e['excerpt']}" for i, e in enumerate(payload["evidence"])]
        if format == "md":
            content, media = "\n\n".join(lines).encode("utf-8"), "text/markdown; charset=utf-8"
        else:
            from reportlab.lib.styles import ParagraphStyle
            from reportlab.pdfbase import pdfmetrics
            from reportlab.pdfbase.cidfonts import UnicodeCIDFont
            from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer
            pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
            buffer = io.BytesIO()
            style = ParagraphStyle("CN", fontName="STSong-Light", fontSize=10, leading=16, wordWrap="CJK")
            flow = []
            for line in lines:
                flow.extend([Paragraph(escape(line).replace("\n", "<br/>"), style), Spacer(1, 10)])
            SimpleDocTemplate(buffer).build(flow)
            content, media = buffer.getvalue(), "application/pdf"
        return StreamingResponse(io.BytesIO(content), media_type=media, headers={"Content-Disposition": f'attachment; filename="report-{report_id}.{format}"'})

    @app.get("/api/usage")
    def usage(identity=Depends(space)):
        with db.transaction() as session:
            member = membership(session, *identity)
            tenant = session.get(Tenant, identity[0])
            query = select(Ledger).where(Ledger.tenant_id == identity[0])
            if member.role != "admin":
                query = query.where(Ledger.actor_id == identity[1])
            rows = session.scalars(query.order_by(Ledger.created.desc()).limit(200))
            # No private task title, query, evidence or report is returned here.
            return {"available": tenant.available, "reserved": tenant.reserved, "unit": "研究积分（仅计量，不扣款）", "ledger": [{"id": l.id, "member_id": l.actor_id, "operation": l.operation, "amount": l.amount, "reason": l.reason, "created": l.created} for l in rows]}

    return app


app = create_app()
