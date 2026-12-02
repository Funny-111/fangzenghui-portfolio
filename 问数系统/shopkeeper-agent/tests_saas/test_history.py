import base64
import json
import time

import pytest

from conftest import create, open_tenant, register
from saas.store import db
from test_api import ask


def login(client, email):
    response = client.post('/api/auth/login', json={'email': email, 'password': 'synthetic-test-password'})
    assert response.status_code == 200
    client.headers['x-csrf-token'] = response.json()['csrf']


def test_history_restores_same_result_without_additional_charge(client, monkeypatch):
    register(client); tid = create(client); open_tenant(client, tid, monkeypatch)
    first = ask(client, tid).json()
    history = client.get(f'/api/tenants/{tid}/queries').json()
    assert len(history['items']) == 1 and history['items'][0]['available']
    assert history['items'][0]['title'] == '成交金额'
    assert 'rows' not in history['items'][0] and 'sql' not in history['items'][0]
    restored = client.get(f'/api/tenants/{tid}/queries/{first["query_id"]}').json()
    assert restored['rows'] == first['rows'] and restored['created_at'] == first['created_at']
    assert client.get(f'/api/tenants/{tid}/usage').json()['used'] == 1


def test_history_is_scoped_to_tenant_and_author_even_for_admin(client, monkeypatch):
    owner = register(client); tid = create(client); open_tenant(client, tid, monkeypatch)
    a = ask(client, tid).json()
    register(client, 'member@example.test')
    login(client, owner['user']['email'])
    client.put(f'/api/tenants/{tid}/members', json={'email': 'member@example.test', 'role': 'member', 'scope': 'north', 'editor': False})
    login(client, 'member@example.test')
    assert client.get(f'/api/tenants/{tid}/queries').json()['items'] == []
    b = ask(client, tid).json()
    assert client.get(f'/api/tenants/{tid}/queries/{a["query_id"]}').status_code == 403
    login(client, owner['user']['email'])
    assert [r['query_id'] for r in client.get(f'/api/tenants/{tid}/queries').json()['items']] == [a['query_id']]
    assert client.get(f'/api/tenants/{tid}/queries/{b["query_id"]}').status_code == 403
    register(client, 'other@example.test'); other = create(client, 'B')
    assert client.get(f'/api/tenants/{tid}/queries').status_code == 404
    assert client.get(f'/api/tenants/{other}/queries').json()['items'] == []


def test_cursor_pagination_handles_tied_timestamps_without_duplicates(client, monkeypatch):
    register(client); tid = create(client); open_tenant(client, tid, monkeypatch)
    ids = {ask(client, tid, f'page-key-{n}').json()['query_id'] for n in range(5)}
    with db() as c:
        c.execute('UPDATE queries SET created=? WHERE tenant_id=?', (time.time(), tid))
    seen, cursor = [], None
    for _ in range(3):
        path = f'/api/tenants/{tid}/queries?limit=2' + ('&cursor=' + cursor if cursor else '')
        page = client.get(path).json()
        seen += [r['query_id'] for r in page['items']]
        cursor = page['next_cursor']
    assert set(seen) == ids and len(seen) == 5 and cursor is None


@pytest.mark.parametrize('query', ['limit=0', 'limit=51', 'cursor=bad!!!', 'cursor=' + base64.urlsafe_b64encode(b'[NaN,"id"]').decode(), 'cursor=' + base64.urlsafe_b64encode(b'[1]').decode()])
def test_invalid_history_pagination_is_rejected(client, query):
    register(client); tid = create(client)
    assert client.get(f'/api/tenants/{tid}/queries?{query}').status_code == 422


@pytest.mark.parametrize('change,reason', [('policy', 'policy_changed'), ('source', 'source_changed'), ('age', 'expired')])
def test_stale_history_hides_metric_and_cannot_restore(client, monkeypatch, change, reason):
    register(client); tid = create(client); open_tenant(client, tid, monkeypatch)
    result = ask(client, tid).json()
    with db() as c:
        if change == 'policy':
            c.execute('UPDATE members SET version=version+1 WHERE tenant_id=?', (tid,))
        elif change == 'source':
            c.execute('UPDATE sources SET version=version+1 WHERE tenant_id=?', (tid,))
        else:
            c.execute('UPDATE queries SET created=? WHERE tenant_id=?', (time.time()-31*86400, tid))
    item = client.get(f'/api/tenants/{tid}/queries').json()['items'][0]
    assert not item['available'] and item['unavailable_reason'] == reason
    assert item['title'] == '历史查询'
    assert client.get(f'/api/tenants/{tid}/queries/{result["query_id"]}').status_code in {403,409,410}
    if change == 'age':
        assert ask(client, tid).status_code == 410
        assert client.get(f'/api/tenants/{tid}/usage').json()['used'] == 1


def test_records_beyond_metadata_retention_are_hidden_before_manual_cleanup(client, monkeypatch):
    register(client); tid = create(client); open_tenant(client, tid, monkeypatch)
    ask(client, tid)
    with db() as c:
        c.execute('UPDATE queries SET created=? WHERE tenant_id=?', (time.time()-366*86400, tid))
    assert client.get(f'/api/tenants/{tid}/queries').json()['items'] == []
    with db() as c:
        assert c.execute('SELECT COUNT(*) FROM queries WHERE tenant_id=?', (tid,)).fetchone()[0] == 1
