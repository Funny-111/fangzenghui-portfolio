"""Integration checks against the two synthetic MySQL databases. No credentials printed."""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from saas.query import Plan, check_profile, connect, execute
from saas.settings import runtime_dir


async def verify():
    catalog = json.loads((runtime_dir() / 'teaching-catalog.json').read_text(encoding='utf-8'))
    results = []
    for slot, factor in [('A', 1), ('B', 10)]:
        for scope, expected, orders, quantity in [('all', 900*factor, 3, 9), ('north', 300*factor, 2, 3)]:
            profile = catalog[slot][scope]
            await check_profile(profile)
            for metric, value in [('gmv', expected), ('orders', orders), ('quantity', quantity), ('aov', expected/orders)]:
                rows, _, _, _ = await execute(profile, Plan(metric=metric))
                assert rows == [{'value': float(value)}], (slot, scope, metric)
                results.append(f'{slot}/{scope}/{metric}: PASS')
            connection = await connect(profile)
            try:
                async with connection.cursor() as cur:
                    # Both denied probes are non-mutating even if a regression grants access.
                    for label, statement in [
                        ('write-denied', 'UPDATE fact_order SET order_amount=order_amount WHERE 1=0'),
                        ('raw-table-denied', f'SELECT * FROM teach_{slot.lower()}_raw.fact_order LIMIT 1'),
                        ('other-tenant-denied', f'SELECT * FROM teach_{"b" if slot == "A" else "a"}_all.fact_order LIMIT 1'),
                    ]:
                        denied = False
                        try:
                            await cur.execute(statement)
                            await cur.fetchall()
                        except Exception as error:
                            denied = getattr(error, 'args', [None])[0] in {1142, 1044, 1143}
                        assert denied, (slot, scope, label)
                        results.append(f'{slot}/{scope}/{label}: PASS')
            finally:
                connection.close()
            if scope == 'north':
                rows, _, _, _ = await execute(profile, Plan(metric='orders', region='华东'))
                assert rows == [{'value': 0}]
                results.append(f'{slot}/north/east-isolation: PASS')
                rows, _, _, _ = await execute(profile, Plan(metric='gmv', region='华北'))
                assert rows == [{'value': float(300*factor)}]
                results.append(f'{slot}/north/chinese-filter: PASS')
            else:
                rows, _, _, _ = await execute(profile, Plan(metric='gmv', group_by='region'))
                assert {row['dimension']: row['value'] for row in rows} == {'华北': float(300*factor), '华东': float(600*factor)}
                results.append(f'{slot}/all/chinese-dimensions: PASS')
    for result in results:
        print(result)
    print(f'{len(results)} MySQL assertions passed; synthetic fixtures only.')


if __name__ == '__main__':
    asyncio.run(verify())
