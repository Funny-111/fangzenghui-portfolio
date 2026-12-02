"""orders-v2.1 combo dev version. Frozen orders-v2.0 artifacts are read-only inputs."""
import hashlib
import json
from pathlib import Path

from . import build_orders_v2
from .build_orders_v2 import case
from .reference import answer, plan_contract, validate_dataset

ROOT = Path(__file__).resolve().parent
FIXTURE = ROOT / 'orders_v2.1'


def combo_cases():
    return [
        case('C01','A','all','2025年成交额','gmv'),
        case('C02','B','all','2025年成交额和订单量',decision='clarify'),
        case('C03','A','all','2025年销售额和订单数',decision='clarify'),
        case('C04','B','all','2025年销售额和成交金额','gmv'),
        case('C05','A','north','2025年客单价和商品平均单价',decision='clarify'),
        case('C06','B','north','2025年商品平均单价和订单数',decision='clarify'),
        case('C07','A','all','2025年各品牌订单数和销售额',decision='clarify'),
        case('C08','B','north','2025年各地区销售额和成交金额','gmv',group_by='region'),
        case('C09','B','all','2025年销售额、订单数和销售件数',decision='clarify'),
        case('C10','A','north','2025年订单量','orders'),
    ]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def freeze():
    # The orders-v2.0 manifest must still verify: frozen artifacts are never modified here.
    base_manifest = build_orders_v2.verify_freeze()
    manifest = FIXTURE / 'freeze.json'
    if manifest.exists():
        raise ValueError('Already frozen. Create a new version instead of overwriting gold or cases.')
    dataset = validate_dataset(json.loads((build_orders_v2.FIXTURE/'dataset.json').read_text(encoding='utf-8')))
    splits = {'dev': build_orders_v2.cases()['dev'] + combo_cases(),
              'holdout': build_orders_v2.cases()['holdout']}
    all_cases = [item for items in splits.values() for item in items]
    assert len({c['id'] for c in all_cases}) == len(all_cases)
    assert not ({c['question'] for c in splits['dev']} & {c['question'] for c in splits['holdout']})
    (FIXTURE/'dataset.json').write_bytes((build_orders_v2.FIXTURE/'dataset.json').read_bytes())
    # Holdout files are byte-identical copies of the orders-v2.0 freeze, verified against its manifest.
    for name in ['holdout.jsonl', 'holdout.gold.json']:
        source = build_orders_v2.FIXTURE/name
        if sha(source) != base_manifest['files']['orders_v2/'+name]:
            raise ValueError('Holdout source drift: '+name)
        (FIXTURE/name).write_bytes(source.read_bytes())
    files = ['orders_v2.1/dataset.json', 'orders_v2.1/COMBO-CONTRACT.md', 'reference.py']
    dev_items = splits['dev']
    for item in all_cases:
        assert item['tenant'] in {'A','B'} and item['scope'] in {'all','north'}
        assert item['expect']['decision'] in {'answer','clarify','unsupported'}
        plan_contract(item)
    with (FIXTURE/'dev.jsonl').open('x', encoding='utf-8') as stream:
        stream.write('\n'.join(json.dumps(c, ensure_ascii=False) for c in dev_items)+'\n')
    with (FIXTURE/'dev.gold.json').open('x', encoding='utf-8') as stream:
        json.dump({c['id']: {'decision': c['expect']['decision'], 'plan': plan_contract(c), 'rows': answer(dataset,c)} for c in dev_items},stream,ensure_ascii=False,indent=2)
    files.extend(['orders_v2.1/dev.jsonl','orders_v2.1/dev.gold.json','orders_v2.1/holdout.jsonl','orders_v2.1/holdout.gold.json'])
    with manifest.open('x', encoding='utf-8') as stream:
        json.dump({'snapshot':dataset['snapshot'],'base_version':'orders-v2.0',
                   'independence':'holdout copied byte-identical from orders-v2.0; synthetic teaching data; internal frozen evaluation, not third-party or blind',
                   'files':{file:sha(ROOT/file) for file in files},'splits':{k:len(v) for k,v in splits.items()}},stream,ensure_ascii=False,indent=2)
    print('Frozen orders-v2.1: same 41 synthetic orders, dev 34 (24 regression + 10 combo), holdout 24 copied verbatim. No model calls.')


def verify_freeze():
    # Eval-time guarantee that the original orders-v2.0 freeze is still untouched.
    build_orders_v2.verify_freeze()
    manifest = json.loads((FIXTURE/'freeze.json').read_text(encoding='utf-8'))
    for relative, expected in manifest['files'].items():
        if sha(ROOT/relative) != expected:
            raise ValueError('Frozen artifact changed: '+relative)
    return manifest


if __name__ == '__main__':
    freeze()
