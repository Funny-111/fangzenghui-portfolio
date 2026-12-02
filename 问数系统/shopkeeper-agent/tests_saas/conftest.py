import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from saas import settings
from saas.api import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, 'RUNTIME', tmp_path)
    monkeypatch.setenv('SAAS_LLM_ENABLED', '0')
    profiles = {slot: {scope: {'host': '127.0.0.1', 'port': 1, 'user': 'test', 'password': 'test-only', 'database': f'{slot}_{scope}'} for scope in ['all', 'north']} for slot in ['A', 'B']}
    (tmp_path / 'teaching-catalog.json').write_text(json.dumps(profiles), encoding='utf-8')
    with TestClient(app) as c:
        yield c


def register(client, email='owner@example.test'):
    response = client.post('/api/auth/register', json={'email': email, 'password': 'synthetic-test-password'})
    assert response.status_code == 200
    client.headers['x-csrf-token'] = response.json()['csrf']
    return response.json()


def create(client, slot='A'):
    response = client.post('/api/tenants', json={'name': '虚构教学 ' + slot, 'slot': slot})
    assert response.status_code == 200
    return response.json()['id']


def open_tenant(client, tid, monkeypatch):
    from saas import query
    async def check(_):
        return None
    async def execute(profile, plan):
        factor = 1 if profile['database'].startswith('A') else 10
        value = (300 if profile['database'].endswith('north') else 900)*factor
        if plan.region == '华东' and profile['database'].endswith('north'):
            value = 0
        return [{'value': value}], 'SELECT permitted', {}, 'unavailable_restricted_view'
    monkeypatch.setattr(query, 'check_profile', check)
    monkeypatch.setattr(query, 'execute', execute)
    assert client.post(f'/api/tenants/{tid}/source').status_code == 200
    assert client.post(f'/api/tenants/{tid}/source/check').status_code == 200
    body = client.get(f'/api/tenants/{tid}/overview').json()['catalog']['config']
    body['confirmed'] = True
    assert client.put(f'/api/tenants/{tid}/config', json=body).status_code == 200
    assert client.post(f'/api/tenants/{tid}/config/publish').status_code == 200
    assert client.post(f'/api/tenants/{tid}/acceptance').json()['passed']
