import json

from saas.pricing import estimate_cost


def test_provider_model_and_cache_specific_prices(tmp_path, monkeypatch):
    path = tmp_path / 'prices.json'
    path.write_text(json.dumps({'https://synthetic.example/v1|test-model': {'currency': 'CNY', 'version': 'synthetic-v1', 'input': 2, 'cached_input': 0.2, 'output': 4}}))
    monkeypatch.setenv('SAAS_PRICE_CATALOG', str(path))
    usage = {'prompt_tokens': 1000, 'completion_tokens': 100, 'prompt_tokens_details': {'cached_tokens': 500}}
    assert estimate_cost('https://synthetic.example/v1', 'test-model', usage) == (0.0015, 'synthetic-v1')
    assert estimate_cost('https://different.example/v1', 'test-model', usage) == (None, None)
    assert estimate_cost('https://synthetic.example/v1', 'other-model', usage) == (None, None)
    assert estimate_cost('https://synthetic.example/v1', 'test-model', {'prompt_tokens': 1000, 'completion_tokens': 100}) == (None, 'synthetic-v1')


def test_unconfigured_usage_is_unknown_not_zero(monkeypatch):
    monkeypatch.delenv('SAAS_PRICE_CATALOG', raising=False)
    assert estimate_cost('https://synthetic.example/v1', 'test', {}) == (None, None)
