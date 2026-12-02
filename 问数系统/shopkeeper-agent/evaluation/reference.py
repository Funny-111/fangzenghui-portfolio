"""Reference arithmetic over frozen rows; never imports saas or its SQL compiler."""
import datetime as dt
from decimal import Decimal, InvalidOperation

METRICS = {'gmv', 'orders', 'quantity', 'aov'}
GROUPS = {'none', 'region', 'brand', 'month'}


def validate_dataset(data):
    for key in ['regions', 'products', 'customers']:
        rows = data[key]
        ids = [r[0] for r in rows]
        if len(ids) != len(set(ids)) or not rows:
            raise ValueError('duplicate or empty dimension: ' + key)
    regions, products, customers = ({r[0] for r in data[k]} for k in ['regions', 'products', 'customers'])
    for slot, rows in data['orders'].items():
        if slot not in {'A', 'B'}:
            raise ValueError('unknown synthetic tenant')
        ids = set()
        for oid, date, region, customer, product, quantity, amount in rows:
            if oid in ids or type(oid) is not int or oid < 1:
                raise ValueError('duplicate or invalid order identity')
            ids.add(oid)
            dt.date.fromisoformat(date)
            if region not in regions or customer not in customers or product not in products:
                raise ValueError('missing foreign key')
            if type(quantity) is not int or quantity <= 0:
                raise ValueError('invalid order quantity')
            try:
                value = Decimal(amount)
                if not isinstance(amount, str) or not value.is_finite() or value < 0 or value.as_tuple().exponent < -2:
                    raise ValueError('invalid two-decimal nonnegative order amount')
            except (TypeError, InvalidOperation):
                raise ValueError('invalid order amount') from None
    return data


def plan_contract(case):
    expected = case['expect']
    if expected['decision'] != 'answer':
        return None
    plan = {'metric': expected['metric'], 'group_by': expected.get('group_by', 'none'), 'region': expected.get('region'),
            'start': expected.get('start', '2025-01-01'), 'end': expected.get('end', '2026-01-01')}
    if plan['metric'] not in METRICS or plan['group_by'] not in GROUPS or not '2025-01-01' <= plan['start'] < plan['end'] <= '2026-01-01':
        raise ValueError('invalid reference contract')
    dt.date.fromisoformat(plan['start']); dt.date.fromisoformat(plan['end'])
    if plan['region'] not in {None,'华北','华东'}:
        raise ValueError('invalid reference region')
    return plan


def answer(data, case):
    plan = plan_contract(case)
    if plan is None:
        return None
    regions = {r[0]: r[1] for r in data['regions']}
    products = {r[0]: r for r in data['products']}
    rows = [r for r in data['orders'][case['tenant']]
            if plan['start'] <= r[1] < plan['end'] and (case['scope'] == 'all' or r[2] == 1)
            and (plan['region'] is None or regions[r[2]] == plan['region'])]
    buckets = {}
    if plan['group_by'] == 'none':
        buckets[None] = rows
    else:
        for row in rows:
            key = {'region': regions[row[2]], 'brand': products[row[4]][2], 'month': row[1][:7]}[plan['group_by']]
            buckets.setdefault(key, []).append(row)
    result = []
    for key, group in buckets.items():
        count = len({row[0] for row in group})
        total = sum((Decimal(row[6]) for row in group), Decimal('0'))
        metric = plan['metric']
        if metric == 'orders':
            value = count
        elif metric == 'quantity':
            value = sum(row[5] for row in group) if group else None
        elif metric == 'gmv':
            value = str(total) if group else None
        else:
            value = str((total / count).quantize(Decimal('0.000000000001'))) if count else None
        result.append(({'dimension': key} if key is not None else {}) | {'value': value})
    return sorted(result, key=lambda r: r.get('dimension', ''))


def compare_rows(expected, actual, metric):
    if not isinstance(actual, list) or len(expected) != len(actual):
        return False
    expected = sorted(expected, key=lambda r: r.get('dimension', ''))
    try:
        actual = sorted(actual, key=lambda r: r.get('dimension', ''))
        for want, got in zip(expected, actual):
            if set(want) != set(got) or want.get('dimension') != got.get('dimension'):
                return False
            a, b = want['value'], got['value']
            if a is None or b is None:
                if a is not None or b is not None:
                    return False
            else:
                tolerance = Decimal('0') if metric in {'orders', 'quantity'} else Decimal('0.000001')
                x, y = Decimal(str(a)), Decimal(str(b))
                if not x.is_finite() or not y.is_finite() or abs(x-y) > tolerance:
                    return False
        return True
    except (InvalidOperation, TypeError, KeyError, AttributeError):
        return False


def view_rows(data, tenant, scope):
    """Expected visible tables, including date guard rows outside the query coverage."""
    orders = [r for r in data['orders'][tenant] if scope == 'all' or r[2] == 1]
    date_ids = {r[1]: int(r[1].replace('-', '')) for r in orders}
    return {
        'fact_order': sorted([[r[0], r[3], r[4], date_ids[r[1]], r[2], r[5], r[6]] for r in orders]),
        'dim_region': sorted([r for r in data['regions'] if r[0] in {o[2] for o in orders}]),
        'dim_customer': sorted([r for r in data['customers'] if r[0] in {o[3] for o in orders}]),
        'dim_product': sorted([r for r in data['products'] if r[0] in {o[4] for o in orders}]),
        'dim_date': sorted([[identifier, date] for date, identifier in date_ids.items()]),
    }
