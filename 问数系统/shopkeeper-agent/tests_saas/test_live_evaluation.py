import asyncio
import json

import httpx
import pytest

from evaluation import live
from saas import model_client


@pytest.fixture
def fake_model(monkeypatch):
    for key,value in {'SAAS_LLM_API_KEY':'synthetic-key','SAAS_LLM_BASE_URL':'https://synthetic.invalid/v1','SAAS_LLM_MODEL':'synthetic-model',
                      'SAAS_LLM_PROTOCOL':'openai','SAAS_LLM_THINKING':'disabled','SAAS_LLM_ENABLED':'1','SAAS_EVAL_REQUEST_CAP':'40'}.items():monkeypatch.setenv(key,value)
    monkeypatch.delenv('SAAS_PRICE_CATALOG',raising=False)
    monkeypatch.setattr(model_client,'_requests_started',0)
    original=httpx.AsyncClient;calls=[]
    def reply(status=200):
        def handle(request):
            calls.append(request)
            return httpx.Response(status,json={'choices':[{'message':{'content':'{"metric":"gmv"}'},'finish_reason':'stop'}],
                                              'usage':{'prompt_tokens':100,'completion_tokens':20}})
        monkeypatch.setattr(model_client.httpx,'AsyncClient',lambda **kwargs:original(transport=httpx.MockTransport(handle),**kwargs))
    return reply,calls


def test_project_loader_only_exports_model_settings_and_hides_key(tmp_path,monkeypatch,fake_model):
    for key in ['SAAS_LLM_API_KEY','SAAS_LLM_BASE_URL','SAAS_LLM_MODEL']:monkeypatch.setenv(key,'')
    path=tmp_path/'project.env'
    path.write_text('LLM_API_KEY="synthetic-project-key"\nLLM_BASE_URL=https://synthetic.invalid/anthropic\nLLM_MODEL=synthetic-model\nLLM_PROVIDER=anthropic\nLLM_THINKING=disabled\nDB_PASSWORD=synthetic-db-password\n',encoding='utf-8')
    public=live.configure(True,path)
    assert public['protocol']=='anthropic' and public['configuration_source']=='project-model-in-memory'
    assert 'synthetic-project-key' not in str(public) and 'synthetic-db-password' not in str(public)
    assert 'synthetic-project-key' not in repr(model_client.configuration())


def test_partial_explicit_config_is_not_mixed_with_project_key(monkeypatch,fake_model):
    monkeypatch.setenv('SAAS_LLM_BASE_URL','')
    with pytest.raises(ValueError):live.configure(True)


def test_smoke_report_contains_usage_but_no_credential(tmp_path,fake_model):
    reply,calls=fake_model;reply()
    assert asyncio.run(live.run_session(tmp_path,'smoke',tmp_path/'reports',smoke_only=True))
    report=json.loads((tmp_path/'reports/smoke-session/smoke.json').read_text(encoding='utf-8'))
    assert report['passed'] and report['usage']['provider_calls']==1 and len(calls)==1
    for path in (tmp_path/'reports').rglob('*.json'):assert 'synthetic-key' not in path.read_text(encoding='utf-8')


def test_failed_smoke_prevents_all_batch_calls(tmp_path,monkeypatch,fake_model):
    reply,calls=fake_model;reply(401)
    async def verify(_):return {},{}
    async def forbidden(*args,**kwargs):raise AssertionError('Batch must not be invoked')
    monkeypatch.setattr(live,'verify_database',verify);monkeypatch.setattr(live,'evaluate',forbidden)
    assert not asyncio.run(live.run_session(tmp_path,'failed',tmp_path/'reports'))
    assert len(calls)==1
    report=json.loads((tmp_path/'reports/failed-session/smoke.json').read_text(encoding='utf-8'))
    assert report['usage']['http_status']==401 and report['usage']['input_tokens'] is None


def test_request_cap_is_checked_before_any_network_call(tmp_path,fake_model):
    reply,calls=fake_model;reply()
    with pytest.raises(ValueError):asyncio.run(live.run_session(tmp_path,'small-cap',tmp_path/'reports',cap=1))
    assert not calls


def test_anthropic_cache_write_does_not_silently_use_read_price(tmp_path,monkeypatch):
    prices=tmp_path/'prices.json'
    prices.write_text(json.dumps({'https://synthetic.invalid/anthropic|synthetic-model':{'currency':'CNY','version':'synthetic','input':2,'cached_input':0.2,'output':4}}))
    monkeypatch.setenv('SAAS_PRICE_CATALOG',str(prices))
    config=model_client.ModelConfig('https://synthetic.invalid/anthropic','synthetic-model','synthetic-key','anthropic','disabled')
    payload={'usage':{'input_tokens':100,'cache_read_input_tokens':25,'cache_creation_input_tokens':0,'output_tokens':10}}
    assert model_client.normalize_usage(payload,config,'test')['cost']==0.000245
    payload['usage']['cache_creation_input_tokens']=20
    normalized=model_client.normalize_usage(payload,config,'test')
    assert normalized['input_tokens']==145 and normalized['cost'] is None


def test_missing_anthropic_cache_counters_are_unknown():
    config=model_client.ModelConfig('https://synthetic.invalid/anthropic','synthetic-model','synthetic-key','anthropic','disabled')
    usage=model_client.normalize_usage({'usage':{'input_tokens':100,'output_tokens':10}},config,'test')
    assert usage['input_uncached_tokens']==100 and usage['input_tokens'] is None
