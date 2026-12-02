import time

from conftest import create, open_tenant, register
from saas.store import db
from test_api import ask
from test_history import login


def test_cleanup_scrubs_expired_payload_and_feedback_without_refunding_current_quota(client, monkeypatch):
    register(client); tid = create(client); open_tenant(client, tid, monkeypatch)
    result = ask(client, tid).json(); qid = result['query_id']
    client.post(f'/api/tenants/{tid}/queries/{qid}/feedback', json={'rating': 'down', 'reason': 'synthetic detailed feedback'})
    with db() as c:
        c.execute('UPDATE queries SET created=? WHERE id=?', (time.time()-31*86400, qid))
    preview = client.get(f'/api/tenants/{tid}/retention').json()
    assert preview['expired_results'] == 1 and preview['expired_feedback_reasons'] == 1
    response = client.post(f'/api/tenants/{tid}/retention/cleanup', json={'confirmation': 'expired-only'})
    assert response.status_code == 200
    assert client.get(f'/api/tenants/{tid}/usage').json()['used'] == 1
    assert client.get(f'/api/tenants/{tid}/queries/{qid}').status_code == 410
    with db() as c:
        assert c.execute('SELECT result FROM queries WHERE id=?', (qid,)).fetchone()[0] is None
        feedback = c.execute('SELECT rating,reason FROM feedback WHERE query_id=?', (qid,)).fetchone()
        assert tuple(feedback) == ('down', '')
    assert client.post(f'/api/tenants/{tid}/queries/{qid}/feedback', json={'rating':'up'}).status_code == 410


def test_cleanup_is_tenant_scoped_and_preserves_unexpired_records(client, monkeypatch):
    register(client); a = create(client); open_tenant(client, a, monkeypatch)
    expired_a = ask(client, a).json()['query_id']
    fresh_a = ask(client, a, 'still-current').json()['query_id']
    b = create(client, 'B'); open_tenant(client, b, monkeypatch)
    expired_b = ask(client, b).json()['query_id']
    with db() as c:
        c.execute('UPDATE queries SET created=? WHERE id IN (?,?)', (time.time()-31*86400, expired_a, expired_b))
    client.post(f'/api/tenants/{a}/retention/cleanup', json={'confirmation':'expired-only'})
    with db() as c:
        assert c.execute('SELECT result FROM queries WHERE id=?', (expired_a,)).fetchone()[0] is None
        assert c.execute('SELECT result FROM queries WHERE id=?', (expired_b,)).fetchone()[0] is not None
    assert client.get(f'/api/tenants/{a}/queries/{fresh_a}').json()['status'] == 'success'


def test_metadata_retention_removes_old_feedback_and_audit_but_not_current_month_ledger(client, monkeypatch):
    register(client); tid = create(client); open_tenant(client, tid, monkeypatch)
    old = ask(client, tid).json()['query_id']
    protected = ask(client, tid, 'protected-period').json()['query_id']
    client.post(f'/api/tenants/{tid}/queries/{old}/feedback', json={'rating':'up'})
    with db() as c:
        c.execute('UPDATE queries SET created=? WHERE tenant_id=?', (time.time()-400*86400, tid))
        c.execute("UPDATE queries SET period='2000-01' WHERE id=?", (old,))
        c.execute('UPDATE audit SET created=? WHERE tenant_id=?', (time.time()-400*86400, tid))
    preview = client.get(f'/api/tenants/{tid}/retention').json()
    assert preview['expired_query_records'] == 1 and preview['expired_audit_records'] > 0
    client.post(f'/api/tenants/{tid}/retention/cleanup', json={'confirmation':'expired-only'})
    with db() as c:
        assert not c.execute('SELECT 1 FROM queries WHERE id=?', (old,)).fetchone()
        assert not c.execute('SELECT 1 FROM feedback WHERE query_id=?', (old,)).fetchone()
        assert c.execute('SELECT charged FROM queries WHERE id=?', (protected,)).fetchone()[0] == 1
        assert not list(c.execute('PRAGMA foreign_key_check'))
        assert c.execute('SELECT event FROM audit WHERE tenant_id=?', (tid,)).fetchone()[0] == 'retention_cleanup'
    assert client.get(f'/api/tenants/{tid}/usage').json()['used'] == 1


def test_cleanup_does_not_remove_inflight_queries(client, monkeypatch):
    register(client); tid = create(client); open_tenant(client, tid, monkeypatch)
    qid = ask(client, tid).json()['query_id']
    with db() as c:
        c.execute("UPDATE queries SET status='running',reserved=1,created=?,period='2000-01' WHERE id=?", (time.time()-400*86400, qid))
    client.post(f'/api/tenants/{tid}/retention/cleanup', json={'confirmation':'expired-only'})
    with db() as c:
        row = c.execute('SELECT status,reserved FROM queries WHERE id=?', (qid,)).fetchone()
    assert tuple(row) == ('running', 1)


def test_cleanup_requires_admin_and_explicit_confirmation(client, monkeypatch):
    owner = register(client); tid = create(client); open_tenant(client, tid, monkeypatch)
    assert client.post(f'/api/tenants/{tid}/retention/cleanup', json={}).status_code == 422
    register(client,'member@example.test'); login(client,owner['user']['email'])
    client.put(f'/api/tenants/{tid}/members', json={'email':'member@example.test','role':'member','scope':'north','editor':False})
    login(client,'member@example.test')
    assert client.get(f'/api/tenants/{tid}/retention').status_code == 403
    assert client.post(f'/api/tenants/{tid}/retention/cleanup', json={'confirmation':'expired-only'}).status_code == 403


def test_cleanup_cutoff_cannot_be_overridden_by_caller(client, monkeypatch):
    register(client); tid = create(client); open_tenant(client, tid, monkeypatch)
    result = ask(client, tid).json()
    assert client.post(f'/api/tenants/{tid}/retention/cleanup', json={'confirmation':'expired-only', 'now': time.time()+1000*86400}).status_code == 422
    assert client.get(f'/api/tenants/{tid}/queries/{result["query_id"]}').json()['status'] == 'success'
