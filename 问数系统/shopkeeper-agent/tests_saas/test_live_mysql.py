"""Opt-in ASGI → real MySQL acceptance, separate from mocked component tests."""
import os
from pathlib import Path

import pytest

from conftest import create, register
from saas import settings

pytestmark = pytest.mark.skipif(not os.environ.get('SAAS_MYSQL_CATALOG'), reason='requires generated teaching MySQL fixtures')


def test_real_onboarding_query_isolation_and_quota(client):
    actual = Path(os.environ['SAAS_MYSQL_CATALOG']).read_text(encoding='utf-8')
    (settings.RUNTIME / 'teaching-catalog.json').write_text(actual, encoding='utf-8')
    register(client)
    ids = {}
    for slot, expected in [('A', 900), ('B', 9000)]:
        tid = create(client, slot); ids[slot] = tid
        assert client.post(f'/api/tenants/{tid}/source').status_code == 200
        assert client.post(f'/api/tenants/{tid}/source/check').status_code == 200
        config = client.get(f'/api/tenants/{tid}/overview').json()['catalog']['config']
        config['confirmed'] = True
        assert client.put(f'/api/tenants/{tid}/config', json=config).status_code == 200
        assert client.post(f'/api/tenants/{tid}/config/publish').status_code == 200
        acceptance = client.post(f'/api/tenants/{tid}/acceptance')
        assert acceptance.status_code == 200 and acceptance.json()['passed']
        answer = client.post(f'/api/tenants/{tid}/query', json={'question': '2025年成交金额', 'idempotency_key': f'live-{slot}-first'})
        assert answer.status_code == 200 and answer.json()['status'] == 'success'
        assert answer.json()['rows'] == [{'value': float(expected)}]
        assert answer.json()['explain_status'] == 'unavailable_restricted_view'
        assert client.get(f'/api/tenants/{tid}/usage').json()['used'] == 1
    # Same person can belong to two tenants; source selection still follows tenant context.
    a_query = client.post(f'/api/tenants/{ids["A"]}/query', json={'question': '2025年各月成交金额', 'idempotency_key': 'live-months'}).json()
    assert a_query['rows'] == [{'dimension': '2025-01', 'value': 100.0}, {'dimension': '2025-02', 'value': 200.0}, {'dimension': '2025-03', 'value': 600.0}]
    assert client.get(f'/api/tenants/{ids["B"]}/queries/{a_query["query_id"]}').status_code == 404
    regional = client.post(f'/api/tenants/{ids["A"]}/query', json={'question': '2025年华北成交金额', 'idempotency_key': 'live-chinese-region'}).json()
    assert regional['rows'] == [{'value': 300.0}]
    grouped = client.post(f'/api/tenants/{ids["B"]}/query', json={'question': '2025年各地区成交金额', 'idempotency_key': 'live-grouped-region'}).json()
    assert {r['dimension']: r['value'] for r in grouped['rows']} == {'华北': 3000.0, '华东': 6000.0}
