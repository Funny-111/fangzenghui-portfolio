import asyncio
import json

import httpx
import pytest

from saas import query, model_client
from saas.catalog import BusinessConfig


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.setenv('SAAS_LLM_ENABLED', '1')
    monkeypatch.setenv('SAAS_LLM_BASE_URL', 'https://synthetic.invalid/v1')
    monkeypatch.setenv('SAAS_LLM_MODEL', 'synthetic-model')
    monkeypatch.setenv('SAAS_LLM_API_KEY', 'synthetic-not-a-real-key')
    monkeypatch.setenv('SAAS_LLM_PROTOCOL', 'openai')
    monkeypatch.delenv('SAAS_LLM_THINKING', raising=False)
    monkeypatch.delenv('SAAS_EVAL_REQUEST_CAP', raising=False)
    monkeypatch.setattr(model_client,'_requests_started',0)
    monkeypatch.delenv('SAAS_PRICE_CATALOG', raising=False)
    calls = []
    original = httpx.AsyncClient
    def install(payload=None, status=200, error=None):
        def handle(request):
            calls.append(request)
            if error:
                raise error
            return httpx.Response(status, json=payload)
        monkeypatch.setattr(model_client.httpx, 'AsyncClient', lambda **kwargs: original(transport=httpx.MockTransport(handle), **kwargs))
    return install, calls


def run():
    return asyncio.run(query.make_plan('2025年各地区成交金额', BusinessConfig().model_dump()))


def payload(content, usage=None):
    return {'choices': [{'message': {'content': content}}], 'usage': usage}


def test_valid_model_plan_and_request_contract(provider):
    install, calls = provider
    install(payload(json.dumps({'metric': 'gmv', 'group_by': 'region'}), {'prompt_tokens': 100, 'completion_tokens': 20}))
    plan, usage = run()
    assert plan.metric == 'gmv' and plan.group_by == 'region'
    assert usage['input_tokens'] == 100 and usage['cost'] is None
    request = json.loads(calls[0].content)
    assert request['model'] == 'synthetic-model'
    assert 'password' not in request['messages'][0]['content']
    assert str(calls[0].url) == 'https://synthetic.invalid/v1/chat/completions'


@pytest.mark.parametrize('content', [
    'SELECT * FROM fact_order',
    '{"metric":"gmv","sql":"SELECT * FROM other_database"}',
    '{"metric":"profit"}',
    '{"metric":"gmv","region":"华南"}',
    '{"metric":"gmv","start":"2024-01-01"}',
])
def test_invalid_model_reply_keeps_usage_and_never_returns_a_plan(provider, content):
    install, _ = provider
    install(payload(content, {'prompt_tokens': 100, 'completion_tokens': 20}))
    with pytest.raises(query.QueryIssue) as error:
        run()
    assert error.value.code == 'provider_error'
    assert error.value.usage['input_tokens'] == 100


def test_model_clarification_keeps_usage(provider):
    install, _ = provider
    install(payload('{"clarify":"请选择指标"}', {'prompt_tokens': 80, 'completion_tokens': 10}))
    with pytest.raises(query.QueryIssue) as error:
        run()
    assert error.value.code == 'clarify'
    assert error.value.usage['output_tokens'] == 10


def test_model_missing_usage_is_unknown(provider):
    install, _ = provider
    install(payload('{"metric":"gmv","group_by":"region"}'))
    _, usage = run()
    assert usage['input_tokens'] is None and usage['cost'] is None


@pytest.mark.parametrize('status', [401, 429, 503])
def test_provider_http_failure_is_not_a_business_answer(provider, status):
    install, _ = provider
    install({'error': 'synthetic provider failure'}, status=status)
    with pytest.raises(query.QueryIssue) as error:
        run()
    assert error.value.code == 'provider_error'
    assert error.value.usage['http_status']==status and error.value.usage['provider_calls']==1
    assert error.value.usage['input_tokens'] is None and error.value.usage['cost'] is None


def test_preflight_rejects_sensitive_requests_before_provider_call(provider):
    install, calls = provider
    install({})
    with pytest.raises(query.QueryIssue) as error:
        asyncio.run(query.make_plan('查询客户手机号', BusinessConfig().model_dump()))
    assert error.value.code == 'unsupported' and not calls


def test_missing_model_configuration_does_not_make_a_request(provider, monkeypatch):
    install, calls = provider
    install({}); monkeypatch.delenv('SAAS_LLM_MODEL')
    with pytest.raises(query.QueryIssue) as error:
        run()
    assert error.value.code == 'provider_error' and not calls


def test_valid_shape_but_wrong_business_metric_is_rejected(provider):
    install, _ = provider
    install(payload('{"metric":"orders","group_by":"region"}', {'prompt_tokens': 30, 'completion_tokens': 8}))
    with pytest.raises(query.QueryIssue) as error:
        run()
    assert error.value.code == 'provider_error' and error.value.usage['input_tokens'] == 30


def test_model_cannot_reinterpret_out_of_coverage_year(provider):
    install, calls = provider
    install({})
    with pytest.raises(query.QueryIssue) as error:
        asyncio.run(query.make_plan('2024年成交金额', BusinessConfig().model_dump()))
    assert error.value.code == 'clarify' and not calls


def test_anthropic_protocol_and_cache_usage_are_explicit(provider,monkeypatch):
    install,calls=provider
    monkeypatch.setenv('SAAS_LLM_PROTOCOL','anthropic')
    monkeypatch.setenv('SAAS_LLM_BASE_URL','https://synthetic.invalid/anthropic')
    monkeypatch.setenv('SAAS_LLM_THINKING','disabled')
    install({'model':'synthetic-model','stop_reason':'end_turn',
             'content':[{'type':'thinking','thinking':'synthetic internal text'},{'type':'text','text':'{"metric":"gmv","group_by":"region"}'}],
             'usage':{'input_tokens':100,'cache_read_input_tokens':25,'cache_creation_input_tokens':0,'output_tokens':20}})
    plan,usage=run()
    assert plan.metric=='gmv' and usage['input_tokens']==125 and usage['cache_read_tokens']==25
    assert usage['output_tokens']==20 and usage['protocol']=='anthropic'
    assert usage['thinking']=='disabled' and 'synthetic internal text' not in str(usage)
    body=json.loads(calls[0].content)
    assert body['thinking']=={'type':'disabled'} and 'system' in body and body['max_tokens']==500
    assert str(calls[0].url)=='https://synthetic.invalid/anthropic/v1/messages'
    assert calls[0].headers.get('anthropic-version')=='2023-06-01'
    assert 'synthetic-not-a-real-key' not in repr(model_client.configuration())


def test_truncated_anthropic_output_keeps_billable_usage(provider,monkeypatch):
    install,_=provider;monkeypatch.setenv('SAAS_LLM_PROTOCOL','anthropic')
    install({'content':[{'type':'text','text':'{"metric":'}],'stop_reason':'max_tokens',
             'usage':{'input_tokens':100,'cache_read_input_tokens':0,'cache_creation_input_tokens':0,'output_tokens':500}})
    with pytest.raises(query.QueryIssue) as error:run()
    assert error.value.usage['output_tokens']==500 and error.value.usage['finish_reason']=='max_tokens'


def test_model_request_cap_stops_before_second_network_call(provider,monkeypatch):
    install,calls=provider;monkeypatch.setenv('SAAS_EVAL_REQUEST_CAP','1')
    install(payload('{"metric":"gmv","group_by":"region"}'))
    run()
    with pytest.raises(query.QueryIssue) as error:run()
    assert len(calls)==1 and error.value.usage['provider_calls']==0 and error.value.usage['cost']==0


def test_timeout_has_one_attempt_and_no_fabricated_tokens(provider):
    install,calls=provider;install(error=httpx.ReadTimeout('synthetic timeout'))
    with pytest.raises(query.QueryIssue) as error:run()
    assert len(calls)==1 and error.value.usage['transport_error']=='timeout'
    assert error.value.usage['input_tokens'] is None
