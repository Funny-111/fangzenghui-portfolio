"""Operator-supplied, provider+model-specific estimates; never an assumed universal price."""
import json
import os
from decimal import Decimal
from pathlib import Path


def estimate_cost(base_url, model, usage):
    path = os.environ.get('SAAS_PRICE_CATALOG')
    if not path:
        return None, None
    try:
        prices = json.loads(Path(path).read_text(encoding='utf-8'))
        price = prices[base_url.rstrip('/') + '|' + model]
        version = price['version']
        if price['currency'] != 'CNY' or not version:
            return None, None
        input_tokens = usage['prompt_tokens']
        output_tokens = usage['completion_tokens']
        cached = usage.get('prompt_tokens_details', {}).get('cached_tokens')
        if cached is None:
            cached = usage.get('prompt_cache_hit_tokens')
        if cached is None:
            if price['input'] != price['cached_input']:
                return None, version
            cached = 0
        if not all(isinstance(v, int) and v >= 0 for v in [input_tokens, output_tokens, cached]) or cached > input_tokens:
            return None, version
        rates = [Decimal(str(price[k])) for k in ['input', 'cached_input', 'output']]
        if any(rate < 0 or not rate.is_finite() for rate in rates):
            return None, version
        amount = ((input_tokens-cached)*rates[0] + cached*rates[1] + output_tokens*rates[2]) / Decimal(1_000_000)
        return float(amount.quantize(Decimal('0.000001'))), version
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError):
        return None, None
