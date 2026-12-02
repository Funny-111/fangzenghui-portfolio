"""Generate an operator SQL repair for synthetic fixtures only; never reads credentials.

Only needed for installations initialized before SET NAMES utf8mb4 was explicit.
"""
from pathlib import Path


def literal(value):
    return 'CONVERT(0x' + value.encode('utf-8').hex() + ' USING utf8mb4)'


if __name__ == '__main__':
    root = Path(__file__).resolve().parents[1]
    statements = ['SET NAMES utf8mb4;']
    for slot in ['A', 'B']:
        schema = 'teach_' + slot.lower() + '_raw'
        for rid, name in [(1, '华北'), (2, '华东')]:
            statements.append(f'UPDATE {schema}.dim_region SET region_name={literal(name)} WHERE region_id={rid};')
        for pid, label in [(1, '甲'), (2, '乙')]:
            statements.append(f'UPDATE {schema}.dim_product SET product_name={literal(f"教学{slot}-商品{label}")},brand={literal(f"教学{slot}-品牌{label}")} WHERE product_id={pid};')
        for cid, level in [(1, '普通'), (2, '会员')]:
            statements.append(f'UPDATE {schema}.dim_customer SET membership_level={literal(level)} WHERE customer_id={cid};')
    out = root / '.test-runs' / 'fixture-encoding.sql'
    out.parent.mkdir(exist_ok=True)
    out.write_text('\n'.join(statements), encoding='ascii')
    print('Synthetic fixture repair SQL generated; no credentials included.')
