from conftest import create, open_tenant, register
from saas import query
from saas.store import db
from test_api import ask


def test_reattach_cannot_bypass_connection_check_using_old_published_config(client, monkeypatch):
    register(client); tid = create(client); open_tenant(client, tid, monkeypatch)
    assert client.post(f'/api/tenants/{tid}/source').status_code == 200
    response = client.post(f'/api/tenants/{tid}/acceptance')
    assert response.status_code == 409
    assert client.get(f'/api/tenants/{tid}/overview').json()['tenant']['ready'] == 0


def test_reattach_same_credentials_invalidates_old_result_and_idempotent_replay(client, monkeypatch):
    register(client); tid = create(client); open_tenant(client, tid, monkeypatch)
    result = ask(client, tid).json()
    assert result['source_version'] == 1
    client.post(f'/api/tenants/{tid}/source')
    client.post(f'/api/tenants/{tid}/source/check')
    assert client.post(f'/api/tenants/{tid}/acceptance').json()['passed']
    assert client.get(f'/api/tenants/{tid}/queries/{result["query_id"]}').status_code == 409
    assert ask(client, tid).status_code == 409
    assert ask(client, tid, 'new-source-query').json()['source_version'] == 2
    assert client.get(f'/api/tenants/{tid}/usage').json()['used'] == 2


def test_acceptance_cannot_publish_stale_source_revision(client, monkeypatch):
    register(client); tid = create(client); open_tenant(client, tid, monkeypatch)
    async def rebind(profile, plan):
        with db() as c:
            c.execute("UPDATE sources SET version=version+1,status='unchecked' WHERE tenant_id=?", (tid,))
            c.execute('UPDATE tenants SET ready=0 WHERE id=?', (tid,))
        return [{'value': 0}], 'SELECT permitted', {}, 'unavailable_restricted_view'
    monkeypatch.setattr(query, 'execute', rebind)
    assert client.post(f'/api/tenants/{tid}/acceptance').status_code == 409
    assert client.get(f'/api/tenants/{tid}/overview').json()['source_status'] == 'unchecked'


def test_connection_check_cannot_verify_new_source_using_old_check(client, monkeypatch):
    register(client); tid = create(client); client.post(f'/api/tenants/{tid}/source')
    async def rebind(_):
        with db() as c:
            c.execute('UPDATE sources SET version=version+1 WHERE tenant_id=?', (tid,))
    monkeypatch.setattr(query, 'check_profile', rebind)
    assert client.post(f'/api/tenants/{tid}/source/check').status_code == 409
    assert client.get(f'/api/tenants/{tid}/overview').json()['source_status'] == 'unchecked'


def test_source_change_after_execution_discards_result_without_charging(client, monkeypatch):
    register(client); tid = create(client); open_tenant(client, tid, monkeypatch)
    async def rebind(*_):
        with db() as c:
            # Even a same-credential rebind and rapid re-verification changes revision.
            c.execute('UPDATE sources SET version=version+1 WHERE tenant_id=?', (tid,))
        return [{'value': 900}], 'SELECT permitted', {}, 'unavailable_restricted_view'
    monkeypatch.setattr(query, 'execute', rebind)
    assert ask(client, tid).json()['status'] == 'source_changed'
    assert client.get(f'/api/tenants/{tid}/usage').json()['used'] == 0


def test_legacy_schema_upgrade_preserves_history_but_does_not_trust_unversioned_results(client, monkeypatch):
    from saas.store import init_store
    register(client); tid = create(client); open_tenant(client, tid, monkeypatch)
    previous = ask(client, tid).json()
    with db() as c:
        c.execute('ALTER TABLE sources DROP COLUMN version')
        c.execute('ALTER TABLE queries DROP COLUMN source_version')
    init_store()
    assert client.get('/api/session').status_code == 200
    assert client.get(f'/api/tenants/{tid}/queries/{previous["query_id"]}').status_code == 409
    assert client.get(f'/api/tenants/{tid}/usage').json()['used'] == 1
    assert ask(client, tid, 'after-migration').json()['status'] == 'success'


def test_old_connection_failure_cannot_disable_a_new_source_revision(client, monkeypatch):
    register(client); tid = create(client); open_tenant(client, tid, monkeypatch)
    async def replace_then_fail(*_):
        with db() as c:
            c.execute('UPDATE sources SET version=version+1 WHERE tenant_id=?', (tid,))
        raise query.QueryIssue('connection_failed', 'synthetic old connection failed')
    monkeypatch.setattr(query, 'execute', replace_then_fail)
    assert ask(client, tid).json()['status'] == 'connection_failed'
    info = client.get(f'/api/tenants/{tid}/overview').json()
    assert info['source_version'] == 2 and info['source_status'] == 'verified' and info['tenant']['ready'] == 1


def test_final_settlement_rechecks_source_atomically(client, monkeypatch):
    from saas import api
    register(client); tid = create(client); open_tenant(client, tid, monkeypatch)
    original = api.source_state
    reads = 0
    def change_after_last_precheck(tid):
        nonlocal reads
        state = original(tid)
        reads += 1
        if reads == 2:
            with db() as c:
                c.execute('UPDATE sources SET version=version+1 WHERE tenant_id=?', (tid,))
        return state
    monkeypatch.setattr(api, 'source_state', change_after_last_precheck)
    answer = ask(client, tid).json()
    assert answer['status'] == 'source_changed' and 'rows' not in answer
    assert client.get(f'/api/tenants/{tid}/usage').json()['used'] == 0


def test_acceptance_connection_failure_closes_workspace(client, monkeypatch):
    register(client); tid = create(client); open_tenant(client, tid, monkeypatch)
    async def fail(*_):
        raise query.QueryIssue('connection_failed', 'synthetic failure')
    monkeypatch.setattr(query, 'execute', fail)
    assert client.post(f'/api/tenants/{tid}/acceptance').status_code == 409
    info = client.get(f'/api/tenants/{tid}/overview').json()
    assert info['tenant']['ready'] == 0 and info['source_status'] == 'failed'
