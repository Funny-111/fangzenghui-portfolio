import asyncio
import datetime as dt
import json
import os
import secrets
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from . import query as engine
from .catalog import BusinessConfig, public_catalog
from .settings import ROOT, runtime_dir
from .store import audit, db, decrypt, digest, encrypt, init_store, password_hash, password_matches
from .history import METADATA_DAYS, RESULT_DAYS, cleanup, history_page, retention_preview

@asynccontextmanager
async def lifespan(_):
    init_store()
    yield


app = FastAPI(title='经营问数 · SaaS 教学验证版', docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
tenant_locks: dict[str, asyncio.Lock] = {}


def current_period():
    return dt.datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y-%m')


async def cancellable(awaitable, request):
    task = asyncio.create_task(awaitable)
    try:
        while not task.done():
            if await request.is_disconnected():
                raise engine.QueryIssue('cancelled', '请求已取消；供应商已发生成本仍可能计费。')
            await asyncio.wait({task}, timeout=0.15)
        return await task
    finally:
        if not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass


@app.middleware('http')
async def same_origin(request: Request, call_next):
    origin = request.headers.get('origin')
    if request.method not in {'GET', 'HEAD', 'OPTIONS'} and origin:
        allowed = {str(request.base_url).rstrip('/'), os.environ.get('SAAS_FRONTEND_ORIGIN', 'http://localhost:5173')}
        if origin not in allowed:
            from fastapi.responses import JSONResponse
            return JSONResponse({'detail': '来源不允许'}, status_code=403)
    response = await call_next(request)
    response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'same-origin'
    return response


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Credentials(StrictModel):
    email: str = Field(min_length=3, max_length=120, pattern=r'^[^\s@]+@[^\s@]+\.[^\s@]+$')
    password: str = Field(min_length=10, max_length=128)


def actor(request: Request):
    token = request.cookies.get('saas_session', '')
    with db() as c:
        row = c.execute('SELECT s.*,u.email FROM sessions s JOIN users u ON u.id=s.user_id WHERE token=? AND expires>?', (digest(token), time.time())).fetchone()
    if not row:
        raise HTTPException(401, '请先登录')
    user = dict(row)
    if request.method not in {'GET', 'HEAD'} and not secrets.compare_digest(request.headers.get('x-csrf-token', ''), user['csrf']):
        raise HTTPException(403, '请求验证失效，请刷新后重试')
    return user


def membership(tenant_id, user, admin=False, edit=False):
    with db() as c:
        row = c.execute('SELECT * FROM members WHERE tenant_id=? AND user_id=?', (tenant_id, user['user_id'])).fetchone()
    if not row:
        raise HTTPException(404, '企业不存在或无权访问')
    member = dict(row)
    if admin and member['role'] != 'admin':
        raise HTTPException(403, '需要企业管理员权限')
    if edit and member['role'] != 'admin' and not member['editor']:
        raise HTTPException(403, '没有配置编辑权限')
    return member


def auth_result(user_id, csrf):
    with db() as c:
        email = c.execute('SELECT email FROM users WHERE id=?', (user_id,)).fetchone()['email']
        rows = c.execute('SELECT t.id,t.name,t.slot,t.ready,m.role,m.scope,m.editor FROM tenants t JOIN members m ON m.tenant_id=t.id WHERE m.user_id=? ORDER BY t.name', (user_id,)).fetchall()
    return {'user': {'id': user_id, 'email': email}, 'csrf': csrf, 'tenants': [dict(r) for r in rows]}


@app.post('/api/auth/{action}')
def authenticate(action: str, body: Credentials, response: Response, request: Request):
    if action not in {'register', 'login'}:
        raise HTTPException(404)
    email = body.email.strip().lower()
    identity = digest(email + '|' + (request.client.host if request.client else 'local'))
    with db() as c:
        c.execute('DELETE FROM attempts WHERE created<?', (time.time()-300,))
        count = c.execute('SELECT COUNT(*) FROM attempts WHERE identity=?', (identity,)).fetchone()[0]
        if count >= 10:
            raise HTTPException(429, '尝试过于频繁，请五分钟后重试')
        c.execute('INSERT INTO attempts VALUES(?,?)', (identity, time.time()))
    with db() as c:
        row = c.execute('SELECT * FROM users WHERE email=?', (email,)).fetchone()
        if action == 'register':
            if row:
                raise HTTPException(409, '无法注册，请检查邮箱或尝试登录')
            uid = str(uuid4())
            c.execute('INSERT INTO users VALUES(?,?,?)', (uid, email, password_hash(body.password)))
        else:
            if not row or not password_matches(body.password, row['password']):
                raise HTTPException(401, '邮箱或密码错误')
            uid = row['id']
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        c.execute('INSERT INTO sessions VALUES(?,?,?,?)', (digest(token), uid, csrf, time.time()+8*3600))
    response.set_cookie('saas_session', token, httponly=True, samesite='strict', secure=os.environ.get('SAAS_SECURE_COOKIE') == '1', max_age=8*3600)
    return auth_result(uid, csrf)


@app.get('/api/session')
def session(user=Depends(actor)):
    return auth_result(user['user_id'], user['csrf'])


@app.post('/api/logout')
def logout(response: Response, user=Depends(actor)):
    with db() as c:
        c.execute('DELETE FROM sessions WHERE token=?', (user['token'],))
    response.delete_cookie('saas_session')
    return {'ok': True}


class TenantBody(StrictModel):
    name: str = Field(min_length=2, max_length=50)
    slot: str = Field(pattern='^[AB]$')


@app.post('/api/tenants')
def create_tenant(body: TenantBody, user=Depends(actor)):
    tid = str(uuid4())
    try:
        with db() as c:
            c.execute('INSERT INTO tenants(id,name,slot,period) VALUES(?,?,?,?)', (tid, body.name.strip(), body.slot, current_period()))
            c.execute('INSERT INTO members VALUES(?,?,?,?,?,?)', (tid, user['user_id'], 'admin', 'all', 1, 1))
            config = BusinessConfig().model_dump()
            c.execute('INSERT INTO configs VALUES(?,?,?,?,?)', (tid, 1, json.dumps(config, ensure_ascii=False), 0, time.time()))
            audit(c, tid, user['user_id'], 'tenant_created', '虚构教学企业 ' + body.slot)
    except sqlite3.IntegrityError:
        raise HTTPException(409, '此教学数据槽已分配；请由所属企业管理员添加成员') from None
    return {'id': tid}


def current_config(c, tid, published=False):
    row = c.execute('SELECT * FROM configs WHERE tenant_id=? ' + ('AND published=1 ' if published else '') + 'ORDER BY version DESC LIMIT 1', (tid,)).fetchone()
    if not row:
        raise HTTPException(409, '请先发布业务配置')
    return dict(row)


@app.get('/api/tenants/{tid}/overview')
def overview(tid: str, user=Depends(actor)):
    member = membership(tid, user)
    with db() as c:
        tenant = dict(c.execute('SELECT * FROM tenants WHERE id=?', (tid,)).fetchone())
        source = c.execute('SELECT status,version FROM sources WHERE tenant_id=?', (tid,)).fetchone()
        config = current_config(c, tid, published=member['role'] != 'admin' and not member['editor'])
    return {'tenant': tenant, 'member': member, 'source_status': source['status'] if source else 'not_connected',
            'source_version': source['version'] if source else None,
            'catalog': public_catalog(json.loads(config['body'])), 'config_version': config['version'], 'published': bool(config['published']),
            'mode': 'model-plan' if os.environ.get('SAAS_LLM_ENABLED') == '1' else 'rules-v1'}


@app.post('/api/tenants/{tid}/source')
def attach_source(tid: str, user=Depends(actor)):
    membership(tid, user, admin=True)
    catalog_path = runtime_dir() / 'teaching-catalog.json'
    if not catalog_path.exists():
        raise HTTPException(409, '请先执行教学数据初始化脚本')
    with db() as c:
        slot = c.execute('SELECT slot FROM tenants WHERE id=?', (tid,)).fetchone()['slot']
        profiles = json.loads(catalog_path.read_text(encoding='utf-8'))[slot]
        # Catalog is operator-owned. No arbitrary host or credentials accepted from callers.
        c.execute("INSERT INTO sources(tenant_id,secret,status,version) VALUES(?,?,'unchecked',1) ON CONFLICT(tenant_id) DO UPDATE SET secret=excluded.secret,status='unchecked',version=sources.version+1", (tid, encrypt(profiles)))
        c.execute('UPDATE tenants SET ready=0 WHERE id=?', (tid,))
        audit(c, tid, user['user_id'], 'source_attached', 'teaching-mysql')
    return {'status': 'unchecked'}


def source_state(tid):
    with db() as c:
        row = c.execute('SELECT * FROM sources WHERE tenant_id=?', (tid,)).fetchone()
    if not row:
        raise HTTPException(409, '尚未接入教学数据源')
    return decrypt(row['secret']), row['version'], row['status']


def source_profiles(tid):
    return source_state(tid)[0]


@app.post('/api/tenants/{tid}/source/check')
async def check_source(tid: str, user=Depends(actor)):
    membership(tid, user, admin=True)
    profiles, revision, _ = source_state(tid)
    try:
        for scope in ['all', 'north']:
            await asyncio.wait_for(engine.check_profile(profiles[scope]), 8)
    except Exception:
        with db() as c:
            updated = c.execute("UPDATE sources SET status='failed' WHERE tenant_id=? AND version=?", (tid, revision))
            if updated.rowcount:
                c.execute('UPDATE tenants SET ready=0 WHERE id=?', (tid,))
        raise HTTPException(409, '连接或只读授权验证失败；检查 MySQL 服务和初始化状态') from None
    with db() as c:
        updated = c.execute("UPDATE sources SET status='verified' WHERE tenant_id=? AND version=?", (tid, revision))
        if not updated.rowcount:
            raise HTTPException(409, '检查期间数据源已变化，请重新检查连接')
        audit(c, tid, user['user_id'], 'source_verified')
    return {'status': 'verified', 'source_version': revision}


@app.put('/api/tenants/{tid}/config')
def save_config(tid: str, body: BusinessConfig, user=Depends(actor)):
    membership(tid, user, edit=True)
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        version = current_config(c, tid)['version'] + 1
        c.execute('INSERT INTO configs VALUES(?,?,?,?,?)', (tid, version, body.model_dump_json(), 0, time.time()))
        audit(c, tid, user['user_id'], 'config_drafted', str(version))
    return {'version': version}


@app.post('/api/tenants/{tid}/config/publish')
def publish_config(tid: str, user=Depends(actor)):
    membership(tid, user, admin=True)
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        config = current_config(c, tid)
        if not json.loads(config['body'])['confirmed']:
            raise HTTPException(409, '请先确认指标粒度、公式和数据覆盖期')
        source = c.execute('SELECT status FROM sources WHERE tenant_id=?', (tid,)).fetchone()
        if not source or source['status'] != 'verified':
            raise HTTPException(409, '请先完成连接与只读权限检查')
        c.execute('UPDATE configs SET published=1 WHERE tenant_id=? AND version=?', (tid, config['version']))
        c.execute('UPDATE tenants SET ready=0 WHERE id=?', (tid,))
        audit(c, tid, user['user_id'], 'config_published', str(config['version']))
    return {'version': config['version'], 'next': 'acceptance'}


@app.post('/api/tenants/{tid}/acceptance')
async def acceptance(tid: str, user=Depends(actor)):
    membership(tid, user, admin=True)
    profiles, revision, source_status = source_state(tid)
    if source_status != 'verified':
        raise HTTPException(409, '请先重新检查连接和只读授权，再运行验收')
    with db() as c:
        version = current_config(c, tid, True)['version']
        slot = c.execute('SELECT slot FROM tenants WHERE id=?', (tid,)).fetchone()['slot']
    factor = 1 if slot == 'A' else 10
    checks = []
    try:
        for scope, expected in [('all', 900*factor), ('north', 300*factor)]:
            rows, _, _, _ = await engine.execute(profiles[scope], engine.Plan(metric='gmv'))
            checks.append({'scope': scope, 'check': '成交金额参考结果', 'passed': rows == [{'value': float(expected)}]})
        rows, _, _, _ = await engine.execute(profiles['north'], engine.Plan(metric='orders', region='华东'))
        checks.append({'scope': 'north', 'check': '华北账号查询华东不得返回订单', 'passed': rows == [{'value': 0}]})
    except engine.QueryIssue as issue:
        with db() as c:
            c.execute('BEGIN IMMEDIATE')
            current = c.execute('SELECT version FROM sources WHERE tenant_id=?', (tid,)).fetchone()
            if current and current['version'] == revision:
                c.execute('UPDATE tenants SET ready=0 WHERE id=?', (tid,))
                if issue.code == 'connection_failed':
                    c.execute("UPDATE sources SET status='failed' WHERE tenant_id=?", (tid,))
                audit(c, tid, user['user_id'], 'acceptance_error', issue.code)
        raise HTTPException(409, '验收查询失败，企业尚未开放') from None
    ok = all(check['passed'] for check in checks)
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        if current_config(c, tid, True)['version'] != version:
            raise HTTPException(409, '配置已变化，请重新验收')
        latest_source = c.execute('SELECT version,status FROM sources WHERE tenant_id=?', (tid,)).fetchone()
        if latest_source['version'] != revision or latest_source['status'] != 'verified':
            raise HTTPException(409, '验收期间数据源已变化，请重新检查连接和验收')
        c.execute('UPDATE tenants SET ready=? WHERE id=?', (int(ok), tid))
        audit(c, tid, user['user_id'], 'acceptance_passed' if ok else 'acceptance_failed', json.dumps(checks, ensure_ascii=False))
    return {'passed': ok, 'checks': checks, 'source_version': revision}


class MemberBody(StrictModel):
    email: str = Field(max_length=120)
    role: str = Field(pattern='^(admin|member)$')
    scope: str = Field(pattern='^(all|north)$')
    editor: bool = False


@app.get('/api/tenants/{tid}/members')
def members(tid: str, user=Depends(actor)):
    membership(tid, user, admin=True)
    with db() as c:
        return [dict(r) for r in c.execute('SELECT u.email,m.role,m.scope,m.editor,m.version FROM members m JOIN users u ON u.id=m.user_id WHERE tenant_id=?', (tid,))]


@app.put('/api/tenants/{tid}/members')
def update_member(tid: str, body: MemberBody, user=Depends(actor)):
    membership(tid, user, admin=True)
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        target = c.execute('SELECT id FROM users WHERE email=?', (body.email.strip().lower(),)).fetchone()
        if not target:
            raise HTTPException(404, '请该成员先自行注册，再由管理员添加')
        old = c.execute('SELECT * FROM members WHERE tenant_id=? AND user_id=?', (tid, target['id'])).fetchone()
        if old and old['role'] == 'admin' and body.role != 'admin':
            count = c.execute("SELECT COUNT(*) FROM members WHERE tenant_id=? AND role='admin'", (tid,)).fetchone()[0]
            if count <= 1:
                raise HTTPException(409, '不能移除最后一位管理员')
        c.execute('INSERT INTO members VALUES(?,?,?,?,?,1) ON CONFLICT(tenant_id,user_id) DO UPDATE SET role=excluded.role,scope=excluded.scope,editor=excluded.editor,version=members.version+1', (tid, target['id'], body.role, body.scope, int(body.editor)))
        audit(c, tid, user['user_id'], 'member_policy_changed', target['id'])
    return {'ok': True}


class QueryBody(StrictModel):
    question: str = Field(min_length=1, max_length=500)
    idempotency_key: str = Field(min_length=8, max_length=80, pattern=r'^[A-Za-z0-9_-]+$')


def result_for(row, user):
    with db() as c:
        c.execute('BEGIN')
        member = c.execute('SELECT version FROM members WHERE tenant_id=? AND user_id=?', (row['tenant_id'], user['user_id'])).fetchone()
        source = c.execute('SELECT version FROM sources WHERE tenant_id=?', (row['tenant_id'],)).fetchone()
    if not member or row['user_id'] != user['user_id'] or row['policy_version'] != member['version']:
        raise HTTPException(403, '无权读取该查询，或权限已更新，请重新查询')
    if not source or row['source_version'] != source['version']:
        raise HTTPException(409, '数据源版本已变化，旧结果不能继续复用，请重新查询')
    if row['created'] < time.time() - RESULT_DAYS * 86400:
        raise HTTPException(410, '查询结果已超过保留期，请发起新查询；历史计量不会因此扣减')
    if row['status'] == 'running':
        return {'query_id': row['id'], 'status': 'running'}
    if row['status'] == 'success' and not row['result']:
        raise HTTPException(410, '查询结果已不可用，请发起新查询')
    result = json.loads(row['result']) if row['result'] else {'query_id': row['id'], 'status': row['status']}
    return {**result, 'created_at': row['created']}


@app.post('/api/tenants/{tid}/query')
async def query(tid: str, body: QueryBody, request: Request, user=Depends(actor)):
    member = membership(tid, user)
    lock = tenant_locks.setdefault(tid, asyncio.Lock())
    if lock.locked():
        raise HTTPException(429, '企业已有查询执行中，请稍后重试')
    async with lock:
        started = time.monotonic()
        created_at = time.time()
        qid = str(uuid4())
        period = current_period()
        with db() as c:
            c.execute('BEGIN IMMEDIATE')
            previous = c.execute('SELECT * FROM queries WHERE tenant_id=? AND user_id=? AND idempotency=?', (tid, user['user_id'], body.idempotency_key)).fetchone()
            if previous:
                if previous['request_hash'] != digest(body.question):
                    raise HTTPException(409, '同一请求标识不能用于不同问题')
                return result_for(previous, user)
            tenant = c.execute('SELECT * FROM tenants WHERE id=?', (tid,)).fetchone()
            if not tenant['ready']:
                raise HTTPException(409, '企业尚未完成连接、配置发布和首查验收')
            config = current_config(c, tid, True)
            source = c.execute('SELECT version,status FROM sources WHERE tenant_id=?', (tid,)).fetchone()
            if not source or source['status'] != 'verified':
                raise HTTPException(409, '请先完成数据源检查')
            source_revision = source['version']
            used = c.execute('SELECT COALESCE(SUM(charged+reserved),0) FROM queries WHERE tenant_id=? AND period=?', (tid, period)).fetchone()[0]
            if used >= tenant['quota']:
                raise HTTPException(429, '本月企业查询额度已用完')
            recent = c.execute('SELECT COUNT(*) FROM queries WHERE tenant_id=? AND created>?', (tid, time.time()-300)).fetchone()[0]
            if recent >= 60:
                raise HTTPException(429, '五分钟请求数已达教学版上限，澄清和失败也计入频率限制')
            c.execute('INSERT INTO queries(id,tenant_id,user_id,idempotency,request_hash,status,period,config_version,policy_version,created,source_version) VALUES(?,?,?,?,?,?,?,?,?,?,?)', (qid, tid, user['user_id'], body.idempotency_key, digest(body.question), 'running', period, config['version'], member['version'], created_at, source_revision))
        result = {'query_id': qid, 'status': 'failed'}
        usage = ({'model': os.environ.get('SAAS_LLM_MODEL'), 'input_tokens': None, 'output_tokens': None, 'cost': None, 'price_version': None}
                 if os.environ.get('SAAS_LLM_ENABLED') == '1' else
                 {'model': 'rules-v1', 'input_tokens': 0, 'output_tokens': 0, 'cost': 0, 'price_version': 'local-rules'})
        charged = 0
        cancelled = False
        try:
            plan, usage = await cancellable(engine.make_plan(body.question, json.loads(config['body'])), request)
            latest = membership(tid, user)
            if latest['version'] != member['version']:
                raise engine.QueryIssue('policy_changed', '权限已更新，请重新查询。')
            profiles, latest_source_revision, source_status = source_state(tid)
            if latest_source_revision != source_revision or source_status != 'verified':
                raise engine.QueryIssue('source_changed', '数据源已更新，请重新检查和验收。')
            rows, sql, params, explain_status = await cancellable(engine.execute(profiles[latest['scope']], plan), request)
            if membership(tid, user)['version'] != member['version']:
                raise engine.QueryIssue('policy_changed', '权限已更新，本次结果不再展示。')
            with db() as c:
                ready = c.execute('SELECT ready FROM tenants WHERE id=?', (tid,)).fetchone()['ready']
            _, latest_source_revision, source_status = source_state(tid)
            if not ready or latest_source_revision != source_revision or source_status != 'verified':
                raise engine.QueryIssue('source_changed', '数据源或配置已更新，请完成验收后重新查询。')
            charged = 1
            result = {'query_id': qid, 'status': 'success', 'rows': rows, 'sql': sql, 'parameters': params,
                      'metric': public_catalog({})['metrics'][plan.metric], 'plan': plan.model_dump(mode='json'),
                      'scope': '全部授权地区' if latest['scope'] == 'all' else '仅华北', 'config_version': config['version'],
                      'policy_version': member['version'], 'coverage': '2025-01-01 至 2025-12-31',
                      'source_version': source_revision,
                      'created_at': created_at,
                      'metric_contract_version': 'orders-v1', 'data_snapshot': 'teaching-orders-v1',
                      'checks': ['服务端身份授权', '受限视图与只读账号', 'SQL AST 白名单', '数据库侧执行时间限制'],
                      'explain_status': explain_status,
                      'note': ('受限视图账号缺少底表权限，普通 EXPLAIN 未检查；未扩大授权。' if explain_status != 'checked' else '普通 EXPLAIN 已检查，但不证明授权或业务结果正确。') + '未指定日期时查询整个教学覆盖期。'}
        except engine.QueryIssue as issue:
            if issue.usage is not None:
                usage = issue.usage
            result.update(status=issue.code, message=issue.message)
        except asyncio.CancelledError:
            cancelled = True
            result.update(status='cancelled', message='请求已取消；已发生成本仍记录。')
        except Exception:
            result.update(status='internal_error', message='查询未完成，请凭查询 ID 联系管理员。')
        finally:
            with db() as c:
                c.execute('BEGIN IMMEDIATE')
                if charged:
                    # Check and settle under the same write transaction as policy/source changes.
                    final_member = c.execute('SELECT version FROM members WHERE tenant_id=? AND user_id=?', (tid, user['user_id'])).fetchone()
                    final_source = c.execute('SELECT s.version,s.status,t.ready FROM sources s JOIN tenants t ON t.id=s.tenant_id WHERE s.tenant_id=?', (tid,)).fetchone()
                    if not final_member or final_member['version'] != member['version']:
                        charged = 0
                        result = {'query_id': qid, 'status': 'policy_changed', 'message': '权限已更新，本次结果不再展示。'}
                    elif not final_source or final_source['version'] != source_revision or final_source['status'] != 'verified' or not final_source['ready']:
                        charged = 0
                        result = {'query_id': qid, 'status': 'source_changed', 'message': '数据源或配置已更新，本次结果不再展示。'}
                c.execute('UPDATE queries SET status=?,reserved=0,charged=?,elapsed=?,result=?,model=?,input_tokens=?,output_tokens=?,cost=?,price_version=?,usage_json=? WHERE id=?',
                          (result['status'], charged, round(time.monotonic()-started, 3), json.dumps(result, ensure_ascii=False, default=str), usage['model'], usage['input_tokens'], usage['output_tokens'], usage['cost'], usage['price_version'], json.dumps(usage,ensure_ascii=False), qid))
                if result['status'] == 'connection_failed':
                    updated = c.execute("UPDATE sources SET status='failed' WHERE tenant_id=? AND version=?", (tid, source_revision))
                    if updated.rowcount:
                        c.execute('UPDATE tenants SET ready=0 WHERE id=?', (tid,))
        if cancelled:
            raise asyncio.CancelledError()
        return result


@app.get('/api/tenants/{tid}/queries')
def queries(tid: str, limit: int = Query(20, ge=1, le=50), cursor: str | None = Query(None, max_length=200), user=Depends(actor)):
    membership(tid, user)
    with db() as c:
        c.execute('BEGIN')
        member = c.execute('SELECT version FROM members WHERE tenant_id=? AND user_id=?', (tid, user['user_id'])).fetchone()
        if not member:
            raise HTTPException(404, '企业不存在或无权访问')
        return history_page(c, tid, user['user_id'], member, limit, cursor)


@app.get('/api/tenants/{tid}/queries/{qid}')
def query_detail(tid: str, qid: str, user=Depends(actor)):
    membership(tid, user)
    with db() as c:
        row = c.execute('SELECT * FROM queries WHERE tenant_id=? AND id=?', (tid, qid)).fetchone()
    if not row:
        raise HTTPException(404, '查询不存在')
    return result_for(row, user)


class FeedbackBody(StrictModel):
    rating: str = Field(pattern='^(up|down)$')
    reason: str = Field(default='', max_length=300)


@app.post('/api/tenants/{tid}/queries/{qid}/feedback')
def feedback(tid: str, qid: str, body: FeedbackBody, user=Depends(actor)):
    query_detail(tid, qid, user)
    if body.rating == 'down' and not body.reason.strip():
        raise HTTPException(422, '请填写问题原因')
    with db() as c:
        c.execute('INSERT INTO feedback VALUES(?,?,?,?,?) ON CONFLICT(query_id,user_id) DO UPDATE SET rating=excluded.rating,reason=excluded.reason', (tid, qid, user['user_id'], body.rating, body.reason))
    return {'ok': True}


@app.get('/api/tenants/{tid}/usage')
def usage(tid: str, user=Depends(actor)):
    membership(tid, user, admin=True)
    period = current_period()
    with db() as c:
        quota = c.execute('SELECT quota FROM tenants WHERE id=?', (tid,)).fetchone()['quota']
        rows = [dict(r) for r in c.execute('SELECT id,status,charged,reserved,elapsed,model,input_tokens,output_tokens,cost,price_version,config_version,created,usage_json FROM queries WHERE tenant_id=? AND period=? ORDER BY created DESC', (tid, period))]
        for row in rows:
            raw=row.pop('usage_json')
            row['model_usage']=json.loads(raw) if raw else None
        events = [dict(r) for r in c.execute('SELECT event,detail,created FROM audit WHERE tenant_id=? AND created>=? ORDER BY id DESC LIMIT 50', (tid, time.time()-METADATA_DAYS*86400))]
    return {'period': period, 'plan': '教学标准版', 'quota': quota, 'used': sum(r['charged'] for r in rows),
            'reserved': sum(r['reserved'] for r in rows), 'requests': rows, 'audit': events,
            'cost_note': '模型计费未知时为 null；零仅表示确定未使用付费模型。基础设施成本另计。'}


class QuotaBody(StrictModel):
    quota: int = Field(ge=1, le=10000)


class CleanupBody(StrictModel):
    confirmation: str = Field(pattern='^expired-only$')


@app.get('/api/tenants/{tid}/retention')
def retention(tid: str, user=Depends(actor)):
    membership(tid, user, admin=True)
    with db() as c:
        return retention_preview(c, tid)


@app.post('/api/tenants/{tid}/retention/cleanup')
def retention_cleanup(tid: str, body: CleanupBody, user=Depends(actor)):
    membership(tid, user, admin=True)
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        current = c.execute('SELECT role FROM members WHERE tenant_id=? AND user_id=?', (tid, user['user_id'])).fetchone()
        if not current or current['role'] != 'admin':
            raise HTTPException(403, '需要企业管理员权限')
        counts = cleanup(c, tid)
        audit(c, tid, user['user_id'], 'retention_cleanup', json.dumps(counts))
    return counts


@app.put('/api/tenants/{tid}/quota')
def quota(tid: str, body: QuotaBody, user=Depends(actor)):
    membership(tid, user, admin=True)
    with db() as c:
        c.execute('UPDATE tenants SET quota=? WHERE id=?', (body.quota, tid))
        audit(c, tid, user['user_id'], 'teaching_quota_adjusted', str(body.quota))
    return {'ok': True, 'note': '仅教学环境允许企业管理员调整；生产套餐应由平台运营管理。'}


@app.get('/api/health')
def health():
    return {'status': 'ok', 'edition': 'teaching', 'database_validation': 'run acceptance per tenant'}


dist = ROOT / 'frontend' / 'dist'
if dist.exists():
    app.mount('/assets', StaticFiles(directory=dist / 'assets'), name='assets')

    @app.get('/')
    def index():
        return FileResponse(dist / 'index.html')
