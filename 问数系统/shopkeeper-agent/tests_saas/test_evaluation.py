import asyncio
import copy
import json
from pathlib import Path

import pytest

from evaluation import build_orders_v2 as frozen
from evaluation import run
from evaluation.mysql_fixture import prepare
from evaluation.reference import answer, compare_rows, validate_dataset, view_rows


@pytest.fixture
def dataset():
    return json.loads((frozen.FIXTURE/'dataset.json').read_text(encoding='utf-8'))


def spec(metric='gmv', tenant='A', scope='all', **options):
    return {'tenant':tenant,'scope':scope,'expect':{'decision':'answer','metric':metric,**options}}


def test_reference_manual_anchors_and_date_guards(dataset):
    assert answer(dataset,spec('orders'))==[{'value':19}]
    assert answer(dataset,spec('orders',tenant='B'))==[{'value':18}]
    assert answer(dataset,spec(start='2025-01-01',end='2025-02-01'))==[{'value':'139.90'}]
    assert answer(dataset,spec(tenant='B',start='2025-04-01',end='2025-05-01'))==[{'value':'666.66'}]
    assert answer(dataset,spec('aov',tenant='B',start='2025-04-01',end='2025-05-01'))==[{'value':'333.330000000000'}]


def test_reference_distinguishes_zero_empty_scalar_and_empty_groups(dataset):
    assert answer(dataset,spec(tenant='B',region='华东',start='2025-04-01',end='2025-05-01'))==[{'value':'0.00'}]
    assert answer(dataset,spec(tenant='B',start='2025-08-01',end='2025-09-01'))==[{'value':None}]
    assert answer(dataset,spec('orders',tenant='B',start='2025-08-01',end='2025-09-01'))==[{'value':0}]
    assert answer(dataset,spec(scope='north',region='华东',group_by='month'))==[]


def test_reference_authorized_views_exclude_unused_dimensions(dataset):
    north=view_rows(dataset,'A','north')
    assert north['dim_region']==[[1,'华北']]
    assert 4 not in {row[0] for row in north['dim_product']}
    assert 4 not in {row[0] for row in north['dim_customer']}
    assert any(row[3]==20241231 for row in north['fact_order'])


@pytest.mark.parametrize('defect',['duplicate_order','duplicate_dimension','missing_key','null_amount','negative_amount','fractional_cent','invalid_date','zero_quantity'])
def test_invalid_dataset_is_rejected_before_loading(dataset,defect):
    if defect=='duplicate_order': dataset['orders']['A'].append(dataset['orders']['A'][0][:])
    elif defect=='duplicate_dimension': dataset['products'].append(dataset['products'][0][:])
    elif defect=='missing_key': dataset['orders']['A'][0][4]=999
    elif defect=='null_amount': dataset['orders']['A'][0][6]=None
    elif defect=='negative_amount': dataset['orders']['A'][0][6]='-1.00'
    elif defect=='fractional_cent': dataset['orders']['A'][0][6]='0.005'
    elif defect=='invalid_date': dataset['orders']['A'][0][1]='2025-02-29'
    elif defect=='zero_quantity': dataset['orders']['A'][0][5]=0
    with pytest.raises(ValueError): validate_dataset(dataset)


def test_compare_does_not_equate_null_zero_or_duplicate_rows():
    assert not compare_rows([{'value':None}],[{'value':0}],'gmv')
    assert not compare_rows([{'value':0}],[],'orders')
    assert compare_rows([{'dimension':'华北','value':'0.00'}],[{'dimension':'华北','value':0}],'gmv')
    assert not compare_rows([{'dimension':'a','value':1},{'dimension':'b','value':1}],
                            [{'dimension':'a','value':1},{'dimension':'a','value':1}],'orders')
    assert not compare_rows([{'value':1}],[{'wrong_column':1}],'orders')


def test_frozen_splits_have_distinct_questions_and_fixed_gold():
    manifest=frozen.verify_freeze()
    assert manifest['splits']=={'dev':24,'holdout':24}
    splits=frozen.cases()
    assert not {c['question'] for c in splits['dev']} & {c['question'] for c in splits['holdout']}
    for split in ['dev','holdout']:
        items=[json.loads(line) for line in (frozen.FIXTURE/(split+'.jsonl')).read_text(encoding='utf-8').splitlines()]
        gold=json.loads((frozen.FIXTURE/(split+'.gold.json')).read_text(encoding='utf-8'))
        assert set(gold)=={case['id'] for case in items}


def test_frozen_hash_rejects_even_semantically_equivalent_edits(tmp_path,monkeypatch):
    manifest=frozen.verify_freeze()
    for relative in manifest['files']:
        destination=tmp_path/relative;destination.parent.mkdir(parents=True,exist_ok=True)
        destination.write_bytes((frozen.ROOT/relative).read_bytes())
    (tmp_path/'orders_v2/freeze.json').write_bytes((frozen.FIXTURE/'freeze.json').read_bytes())
    monkeypatch.setattr(frozen,'ROOT',tmp_path);monkeypatch.setattr(frozen,'FIXTURE',tmp_path/'orders_v2')
    frozen.verify_freeze()
    with (tmp_path/'orders_v2/dataset.json').open('a',encoding='utf-8') as stream: stream.write('\n')
    with pytest.raises(ValueError): frozen.verify_freeze()


def test_immutable_report_labels_preserve_first_preflight_failure(tmp_path,monkeypatch):
    calls=[]
    async def fail(_, fixture_name='orders_v2'):
        calls.append(1);raise ValueError('synthetic snapshot mismatch')
    monkeypatch.setattr(run,'verify_database',fail)
    with pytest.raises(ValueError): asyncio.run(run.evaluate(tmp_path,'dev','rules','first',tmp_path/'reports'))
    with pytest.raises(FileExistsError): asyncio.run(run.evaluate(tmp_path,'dev','rules','first',tmp_path/'reports'))
    assert calls==[1]
    assert json.loads((tmp_path/'reports/first/preflight-failure.json').read_text())['provider_calls']==0


def test_evaluation_preparation_never_overwrites_an_existing_runtime(tmp_path):
    prepare(tmp_path,13317)
    before=(tmp_path/'catalog.json').read_bytes()
    with pytest.raises(ValueError): prepare(tmp_path,13317)
    unchanged=(tmp_path/'catalog.json').read_bytes()==before
    assert unchanged
