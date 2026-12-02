"""Combo-metric behavior tests. Expectations are hand-written here and share no logic with the parser."""
import asyncio
import json

import httpx
import pytest

from saas import query, model_client
from saas.catalog import BusinessConfig

CONFIG = BusinessConfig().model_dump()


def decision(question):
    try:
        plan = query.rule_plan(question, CONFIG)
        return plan.metric, plan.group_by, plan.region
    except query.QueryIssue as issue:
        return issue.code, issue.message


@pytest.mark.parametrize('question', [
    '2025年订单数和销售额',
    '2025年销售额和订单数',
    '2025年成交额和订单量',
    '2025年销售额、订单数和销售件数',
    '2025年各品牌订单数和销售额',
])
def test_combined_metrics_clarify_with_every_metric_and_definition(question):
    code, message = decision(question)
    assert code == 'clarify'
    # Each recognized metric and its documented口径 must be listed; none silently dropped.
    assert '成交金额（成交金额 = 订单金额之和）' in message
    assert '订单数（订单数 = 不同订单 ID 数）' in message
    assert '一次只能查询一个指标' in message


def test_combined_metrics_clarify_independent_of_metric_order():
    first = decision('2025年订单数和销售额')
    second = decision('2025年销售额和订单数')
    assert first[0] == second[0] == 'clarify'


@pytest.mark.parametrize('question,expected', [
    ('2025年销售额和成交金额', ('gmv', 'none', None)),
    ('2025年各地区销售额和成交金额', ('gmv', 'region', None)),
    ('2025年成交额', ('gmv', 'none', None)),
    ('2025年订单量', ('orders', 'none', None)),
    ('2025年第四季度客单价', ('aov', 'none', None)),
    ('2025年客单价', ('aov', 'none', None)),
])
def test_same_metric_aliases_and_single_metric_synonyms_answer(question, expected):
    assert decision(question) == expected


@pytest.mark.parametrize('question', ['2025年客单价和商品平均单价', '2025年商品平均单价和订单数'])
def test_conflicting_unit_clarifies_with_aov_definition(question):
    code, message = decision(question)
    assert code == 'clarify'
    assert '平均订单金额' in message and '商品平均单价' in message


def test_combo_guard_runs_before_model_path(provider):
    install, calls = provider
    install(payload(json.dumps({'metric': 'gmv'}), {'prompt_tokens': 50, 'completion_tokens': 10}))
    with pytest.raises(query.QueryIssue) as error:
        asyncio.run(query.make_plan('2025年订单数和销售额', CONFIG))
    assert error.value.code == 'clarify' and not calls


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.setenv('SAAS_LLM_ENABLED', '1')
    monkeypatch.setenv('SAAS_LLM_BASE_URL', 'https://synthetic.invalid/v1')
    monkeypatch.setenv('SAAS_LLM_MODEL', 'synthetic-model')
    monkeypatch.setenv('SAAS_LLM_API_KEY', 'synthetic-not-a-real-key')
    monkeypatch.setenv('SAAS_LLM_PROTOCOL', 'openai')
    monkeypatch.delenv('SAAS_LLM_THINKING', raising=False)
    monkeypatch.setattr(model_client,'_requests_started',0)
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


def payload(content, usage=None):
    return {'choices': [{'message': {'content': content}}], 'usage': usage}


def test_model_may_still_answer_same_metric_alias_conjunction(provider):
    install, calls = provider
    install(payload(json.dumps({'metric': 'gmv'}), {'prompt_tokens': 60, 'completion_tokens': 10}))
    plan, usage = asyncio.run(query.make_plan('2025年销售额和成交金额', CONFIG))
    assert plan.metric == 'gmv' and usage['input_tokens'] == 60
