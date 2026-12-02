import json
import pytest

from conftest import create, open_tenant, register
from saas import query
from saas.store import db


def ask(client, tid, key='request-001', question='2025年成交金额'):
    return client.post(f'/api/tenants/{tid}/query', json={'question': question, 'idempotency_key': key})


def test_identity_csrf_and_legacy_routes(client):
    assert client.post('/api/query', json={'query': 'hello'}).status_code == 404
    assert client.get('/api/session').status_code == 401
    register(client)
    token = client.headers.pop('x-csrf-token')
    assert client.post('/api/tenants', json={'name': '虚构 A', 'slot': 'A'}).status_code == 403
    client.headers['x-csrf-token'] = token
    assert client.post('/api/tenants', headers={'Origin': 'https://attacker.test'}, json={'name': '虚构 A', 'slot': 'A'}).status_code == 403


def test_cross_tenant_source_config_members_usage_and_query(client):
    register(client, 'a@example.test'); a = create(client)
    register(client, 'b@example.test'); b = create(client, 'B')
    for path in ['overview', 'members', 'usage']:
        assert client.get(f'/api/tenants/{a}/{path}').status_code == 404
    assert client.post(f'/api/tenants/{a}/source').status_code == 404
    assert ask(client, a).status_code == 404
    assert client.get(f'/api/tenants/{b}/overview').status_code == 200


def test_onboarding_requires_verified_source_confirmed_contract_and_acceptance(client, monkeypatch):
    register(client); tid = create(client)
    assert ask(client, tid).status_code == 409
    assert client.post(f'/api/tenants/{tid}/config/publish').status_code == 409
    open_tenant(client, tid, monkeypatch)
    assert client.get(f'/api/tenants/{tid}/overview').json()['tenant']['ready'] == 1


def test_success_idempotency_failure_and_quota_accounting(client, monkeypatch):
    register(client); tid = create(client); open_tenant(client, tid, monkeypatch)
    first = ask(client, tid).json()
    assert first['status'] == 'success'
    assert ask(client, tid).json()['query_id'] == first['query_id']
    assert ask(client, tid, question='2025年订单数').status_code == 409
    assert ask(client, tid, 'request-002', '今年销售额').json()['status'] == 'clarify'
    usage = client.get(f'/api/tenants/{tid}/usage').json()
    assert usage['used'] == 1 and usage['reserved'] == 0 and len(usage['requests']) == 2
    client.put(f'/api/tenants/{tid}/quota', json={'quota': 1})
    assert ask(client, tid, 'request-003').status_code == 429


def test_member_scope_enforced_and_revoked_results_not_readable(client, monkeypatch):
    owner = register(client); tid = create(client); open_tenant(client, tid, monkeypatch)
    register(client, 'member@example.test')
    client.post('/api/auth/login', json={'email': owner['user']['email'], 'password': 'synthetic-test-password'})
    session = client.get('/api/session').json(); client.headers['x-csrf-token'] = session['csrf']
    response = client.put(f'/api/tenants/{tid}/members', json={'email': 'member@example.test', 'role': 'member', 'scope': 'north', 'editor': False})
    assert response.status_code == 200
    response = client.post('/api/auth/login', json={'email': 'member@example.test', 'password': 'synthetic-test-password'})
    client.headers['x-csrf-token'] = response.json()['csrf']
    result = ask(client, tid).json()
    assert result['rows'] == [{'value': 300}] and result['scope'] == '仅华北'
    assert client.get(f'/api/tenants/{tid}/usage').status_code == 403
    assert client.post(f'/api/tenants/{tid}/source').status_code == 403
    with db() as c:
        c.execute('UPDATE members SET version=version+1 WHERE tenant_id=?', (tid,))
    assert client.get(f'/api/tenants/{tid}/queries/{result["query_id"]}').status_code == 403


def test_feedback_object_ownership_and_no_raw_question_logs(client, monkeypatch):
    owner = register(client); a = create(client); open_tenant(client, a, monkeypatch)
    result = ask(client, a).json()
    assert client.post(f'/api/tenants/{a}/queries/{result["query_id"]}/feedback', json={'rating': 'down', 'reason': ''}).status_code == 422
    assert client.post(f'/api/tenants/{a}/queries/{result["query_id"]}/feedback', json={'rating': 'up'}).status_code == 200
    register(client, 'other@example.test'); b = create(client, 'B')
    assert client.get(f'/api/tenants/{b}/queries/{result["query_id"]}').status_code == 404
    assert client.post(f'/api/tenants/{a}/queries/{result["query_id"]}/feedback', json={'rating': 'up'}).status_code == 404
    with db() as c:
        row = dict(c.execute('SELECT * FROM queries').fetchone())
    assert 'question' not in row and len(row['request_hash']) == 64


def test_connection_failure_releases_quota_and_closes_workspace(client, monkeypatch):
    register(client); tid = create(client); open_tenant(client, tid, monkeypatch)
    async def fail(*_):
        raise query.QueryIssue('connection_failed', 'test failure')
    monkeypatch.setattr(query, 'execute', fail)
    assert ask(client, tid).json()['status'] == 'connection_failed'
    assert client.get(f'/api/tenants/{tid}/usage').json()['used'] == 0
    assert client.get(f'/api/tenants/{tid}/overview').json()['tenant']['ready'] == 0


def test_policy_change_during_plan_blocks_execution(client, monkeypatch):
    register(client); tid = create(client); open_tenant(client, tid, monkeypatch)
    async def change_policy(*_):
        with db() as c:
            c.execute('UPDATE members SET version=version+1 WHERE tenant_id=?', (tid,))
        return query.Plan(metric='gmv'), {'model': 'test', 'input_tokens': 0, 'output_tokens': 0, 'cost': 0, 'price_version': 'test'}
    monkeypatch.setattr(query, 'make_plan', change_policy)
    assert ask(client, tid).json()['status'] == 'policy_changed'
    assert client.get(f'/api/tenants/{tid}/usage').json()['used'] == 0


def test_source_credentials_are_encrypted_and_not_returned(client, monkeypatch):
    register(client); tid = create(client)
    client.post(f'/api/tenants/{tid}/source')
    with db() as c:
        encrypted = c.execute('SELECT secret FROM sources WHERE tenant_id=?', (tid,)).fetchone()[0]
    assert 'test-only' not in encrypted and 'password' not in encrypted
    assert 'test-only' not in client.get(f'/api/tenants/{tid}/overview').text


def test_configuration_republish_closes_access_until_acceptance(client, monkeypatch):
    register(client); tid = create(client); open_tenant(client, tid, monkeypatch)
    body = client.get(f'/api/tenants/{tid}/overview').json()['catalog']['config']
    body['aliases']['gmv'].append('教学销售金额')
    client.put(f'/api/tenants/{tid}/config', json=body)
    # An unpublished draft does not interrupt queries using the published contract.
    assert ask(client, tid).json()['status'] == 'success'
    client.post(f'/api/tenants/{tid}/config/publish')
    assert ask(client, tid, 'request-new').status_code == 409


def test_last_admin_cannot_be_removed(client):
    owner = register(client); tid = create(client)
    assert client.put(f'/api/tenants/{tid}/members', json={'email': owner['user']['email'], 'role': 'member', 'scope': 'north', 'editor': False}).status_code == 409


def test_query_api_does_not_accept_arbitrary_sql_or_source(client, monkeypatch):
    register(client); tid = create(client); open_tenant(client, tid, monkeypatch)
    assert client.post(f'/api/tenants/{tid}/query', json={'question': '2025年成交金额', 'idempotency_key': 'test-injection', 'sql': 'SELECT * FROM anything'}).status_code == 422


def test_concurrent_request_does_not_double_reserve_or_charge(client, monkeypatch):
    import asyncio
    import threading
    from concurrent.futures import ThreadPoolExecutor
    register(client); tid = create(client); open_tenant(client, tid, monkeypatch)
    started, release = threading.Event(), threading.Event()
    async def slow_execute(*_):
        started.set()
        await asyncio.to_thread(release.wait, 3)
        return [{'value': 900}], 'SELECT permitted', {}, 'unavailable_restricted_view'
    monkeypatch.setattr(query, 'execute', slow_execute)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(ask, client, tid)
        assert started.wait(2)
        try:
            assert ask(client, tid, 'parallel-002').status_code == 429
            usage = client.get(f'/api/tenants/{tid}/usage').json()
            assert usage['reserved'] == 1 and usage['used'] == 0
        finally:
            release.set()
        assert first.result().json()['status'] == 'success'
    usage = client.get(f'/api/tenants/{tid}/usage').json()
    assert usage['used'] == 1 and usage['reserved'] == 0


def test_policy_change_during_execution_discards_result(client, monkeypatch):
    register(client); tid = create(client); open_tenant(client, tid, monkeypatch)
    async def revoke(*_):
        with db() as c:
            c.execute('UPDATE members SET version=version+1 WHERE tenant_id=?', (tid,))
        return [{'value': 900}], 'SELECT permitted', {}, 'unavailable_restricted_view'
    monkeypatch.setattr(query, 'execute', revoke)
    assert ask(client, tid).json()['status'] == 'policy_changed'
    assert client.get(f'/api/tenants/{tid}/usage').json()['used'] == 0


def test_failed_model_call_keeps_measured_cost_without_charging_query_quota(client, monkeypatch):
    register(client); tid = create(client); open_tenant(client, tid, monkeypatch)
    async def failed_model(*_):
        raise query.QueryIssue('clarify', 'synthetic clarification', usage={'model': 'synthetic-model', 'input_tokens': 100, 'output_tokens': 20, 'cost': 0.0001, 'price_version': 'synthetic-v1'})
    monkeypatch.setattr(query, 'make_plan', failed_model)
    assert ask(client, tid).json()['status'] == 'clarify'
    usage = client.get(f'/api/tenants/{tid}/usage').json()
    assert usage['used'] == 0
    assert usage['requests'][0]['input_tokens'] == 100
    assert usage['requests'][0]['cost'] == 0.0001


def test_model_usage_details_are_retained_for_tenant_admin(client,monkeypatch):
    register(client);tid=create(client);open_tenant(client,tid,monkeypatch)
    async def measured(*_):
        return query.Plan(metric='gmv'),{'model':'synthetic-model','input_tokens':125,'output_tokens':20,'cost':None,'price_version':None,'protocol':'anthropic','cache_read_tokens':25,'provider_calls':1,'prompt_hash':'synthetic-hash'}
    monkeypatch.setattr(query,'make_plan',measured)
    assert ask(client,tid).json()['status']=='success'
    usage=client.get(f'/api/tenants/{tid}/usage').json()['requests'][0]['model_usage']
    assert usage['protocol']=='anthropic' and usage['cache_read_tokens']==25 and usage['cost'] is None
