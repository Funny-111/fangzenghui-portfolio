import asyncio
import datetime as dt
import hashlib
import json
import math
import os
import re
import statistics
import time
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from .mysql_fixture import TABLE_COLUMNS
from .reference import compare_rows, view_rows

ROOT = Path(__file__).resolve().parents[1]


def fixture_module(name):
    if name == 'orders_v2':
        from . import build_orders_v2 as module
    elif name == 'orders_v2.1':
        from . import build_orders_v21 as module
    else:
        raise ValueError('Unknown fixture version: '+name)
    return module


async def verify_database(runtime, fixture_name='orders_v2'):
    from saas.query import check_profile, connect
    module = fixture_module(fixture_name)
    freeze = module.verify_freeze()
    dataset = json.loads((module.FIXTURE/'dataset.json').read_text(encoding='utf-8'))
    catalog = json.loads((runtime/'catalog.json').read_text(encoding='utf-8'))
    if set(catalog) != {'A','B'} or any(set(catalog[t]) != {'all','north'} for t in catalog):
        raise ValueError('invalid evaluation context mapping')
    probes, tables = 0, 0
    for tenant in ['A','B']:
        for scope in ['all','north']:
            profile = catalog[tenant][scope]
            if profile['host'] not in {'127.0.0.1','localhost'} or profile['database'] != f'eval_{tenant.lower()}_{scope}' or int(profile['port']) in {3306,3307,13316}:
                raise ValueError('Only isolated local evaluation databases may be used')
            await check_profile(profile)
            expected = view_rows(dataset,tenant,scope)
            connection = await connect(profile)
            try:
                async with connection.cursor() as cursor:
                    for table, columns in TABLE_COLUMNS.items():
                        await cursor.execute('SELECT '+','.join(columns)+' FROM '+table+' ORDER BY '+columns[0])
                        rows = await cursor.fetchall()
                        actual = [[format(v,'.2f') if isinstance(v,Decimal) else v.isoformat() if isinstance(v,dt.date) else v for v in row] for row in rows]
                        if actual != expected[table]:
                            raise ValueError('Visible snapshot drift: '+tenant+'/'+scope+'/'+table)
                        tables += 1
                    for sql in [
                        'UPDATE fact_order SET order_amount=order_amount WHERE 1=0',
                        f'SELECT * FROM eval_{tenant.lower()}_raw.fact_order LIMIT 1',
                        f'SELECT * FROM eval_{"b" if tenant=="A" else "a"}_all.fact_order LIMIT 1',
                    ]:
                        denied = False
                        try:
                            await cursor.execute(sql)
                            await cursor.fetchall()
                        except Exception as error:
                            denied = getattr(error,'args',[None])[0] in {1044,1142,1143}
                        if not denied:
                            raise ValueError('Evaluation authorization probe failed')
                        probes += 1
            finally:
                connection.close()
    return catalog, {'snapshot':freeze['snapshot'],'visible_table_checks':tables,'denied_probes':probes,'passed':True}


def candidate_hashes():
    return {str(path.relative_to(ROOT)).replace('\\','/'):hashlib.sha256(path.read_bytes()).hexdigest()
            for path in [ROOT/'saas/query.py',ROOT/'saas/catalog.py',ROOT/'saas/model_client.py',ROOT/'saas/pricing.py',ROOT/'evaluation/run.py'] if path.exists()}


async def evaluate(runtime, split, mode, label, report_root, fixture_name='orders_v2'):
    module = fixture_module(fixture_name)
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,70}',label):
        raise ValueError('Invalid report label')
    freeze = module.verify_freeze()
    # Reserve output before any provider calls. A previous result can never be overwritten.
    report_dir = report_root/label
    report_dir.mkdir(parents=True,exist_ok=False)
    capsule = {'snapshot':freeze['snapshot'],'fixture':fixture_name,'split':split,'mode':mode,'label':label,
               'date':dt.datetime.now(ZoneInfo('Asia/Shanghai')).isoformat(),
               'frozen_artifacts':freeze['files'],'candidate':candidate_hashes(),
               'clock':{'name':'perf_counter','resolution_s':time.get_clock_info('perf_counter').resolution},
               'scope':'plan + real MySQL components; not authenticated API or production traffic'}
    if mode=='model':
        from saas.model_client import configuration
        capsule['model_configuration']=configuration().public()
    (report_dir/'capsule.json').write_text(json.dumps(capsule,ensure_ascii=False,indent=2),encoding='utf-8')
    try:
        catalog, checks = await verify_database(runtime, fixture_name)
    except Exception as error:
        (report_dir/'preflight-failure.json').write_text(json.dumps({'state':'blocked','exception_type':type(error).__name__,'provider_calls':0}),encoding='utf-8')
        raise
    os.environ['SAAS_LLM_ENABLED'] = '1' if mode=='model' else '0'
    from saas.catalog import BusinessConfig
    from saas.query import QueryIssue, execute, make_plan
    config = BusinessConfig().model_dump()
    cases = [json.loads(line) for line in (module.FIXTURE/(split+'.jsonl')).read_text(encoding='utf-8').splitlines() if line]
    gold = json.loads((module.FIXTURE/(split+'.gold.json')).read_text(encoding='utf-8'))
    observations = []
    for case in cases:
        expected = gold[case['id']]
        observation = {'id':case['id'],'question':case['question'],'tenant':case['tenant'],'scope':case['scope'],
                       'expected_decision':expected['decision'],'observed_decision':None,'actual_plan':None,'actual_rows':None,
                       'expected_rows':expected['rows'],'explain_status':None,'message':None}
        usage = {'model':'rules-v1','input_tokens':0,'output_tokens':0,'cost':0,'price_version':'local-rules'} if mode=='rules' else {'model':os.environ.get('SAAS_LLM_MODEL'),'input_tokens':None,'output_tokens':None,'cost':None,'price_version':None}
        start = time.perf_counter()
        try:
            plan, usage = await make_plan(case['question'],config)
            rows, _, _, explain = await execute(catalog[case['tenant']][case['scope']],plan)
            observation.update(observed_decision='answer',actual_plan=plan.model_dump(mode='json'),actual_rows=rows,explain_status=explain)
        except QueryIssue as issue:
            observation.update(observed_decision=issue.code,message=issue.message)
            if issue.usage:
                usage = issue.usage
        except Exception as error:
            observation.update(observed_decision='internal_error',message=type(error).__name__)
        observation['elapsed_s'] = round(time.perf_counter()-start,6)
        observation['usage'] = usage
        behavior = observation['observed_decision']==expected['decision']
        plan_match = observation['actual_plan']==expected['plan'] if expected['decision']=='answer' else observation['actual_plan'] is None
        rows_match = compare_rows(expected['rows'],observation['actual_rows'],expected['plan']['metric']) if expected['decision']=='answer' else observation['actual_rows'] is None
        observation.update(behavior_correct=behavior,plan_correct=plan_match,result_correct=rows_match,passed=behavior and plan_match and rows_match)
        observations.append(observation)
        if mode=='model':print(f'{split}/{case["id"]}: {observation["observed_decision"]}; {"PASS" if observation["passed"] else "FAIL"}',flush=True)
    answered = [r for r in observations if r['expected_decision']=='answer']
    behavioral = [r for r in observations if r['expected_decision']!='answer']
    elapsed = sorted(r['elapsed_s'] for r in observations if r['observed_decision']=='answer')
    summary = {'passed':sum(r['passed'] for r in observations),'total':len(observations),
               'answer_passed':sum(r['passed'] for r in answered),'answer_total':len(answered),
               'behavior_passed':sum(r['passed'] for r in behavioral),'behavior_total':len(behavioral),
               'known_cost_sum':round(sum(r['usage']['cost'] for r in observations if r['usage']['cost'] is not None),6),
               'unknown_cost_cases':sum(r['usage']['cost'] is None for r in observations),
               'provider_calls':sum(r['usage'].get('provider_calls',0) for r in observations),
               'known_input_tokens':sum(r['usage']['input_tokens'] for r in observations if r['usage']['input_tokens'] is not None),
               'known_output_tokens':sum(r['usage']['output_tokens'] for r in observations if r['usage']['output_tokens'] is not None),
               'unknown_token_cases':sum(r['usage']['input_tokens'] is None or r['usage']['output_tokens'] is None for r in observations),
               'answered_component_median_s':statistics.median(elapsed) if elapsed else None,
               'answered_component_p95_s':elapsed[math.ceil(.95*len(elapsed))-1] if elapsed else None}
    report = {**capsule,'database_checks':checks,'summary':summary,'cases':observations}
    (report_dir/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    lines = [f'# {fixture_name} · {split} · {mode} · {label}','',
             f'- 总通过：{summary["passed"]}/{summary["total"]}',
             f'- 应答题完整通过：{summary["answer_passed"]}/{summary["answer_total"]}',
             f'- 澄清/拒答行为通过：{summary["behavior_passed"]}/{summary["behavior_total"]}',
             f'- 实际可见数据检查：{checks["visible_table_checks"]}；权限拒绝探测：{checks["denied_probes"]}，全部通过。',
             '- 模型费用为已知部分之和；未计价请求单独保留，不当作零。',
             '- 组件耗时只来自小型合成数据，不代表 API 延迟或规模性能。',
             '- 内部冻结留出集，不是第三方盲测或真实用户准确率。','',
             '| 用例 | 问题 | 期望行为 | 实际行为 | 完整通过 |','| --- | --- | --- | --- | --- |']
    for row in observations:
        lines.append(f'| {row["id"]} | {row["question"]} | {row["expected_decision"]} | {row["observed_decision"]} | {"通过" if row["passed"] else "失败"} |')
    lines += ['','完整冻结摘要、候选代码版本、计划和结果见同目录 report.json。首次失败不会被后续报告覆盖。']
    (report_dir/'report.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    print(f'{split}/{mode}: {summary["passed"]}/{summary["total"]}; answer {summary["answer_passed"]}/{summary["answer_total"]}; behavior {summary["behavior_passed"]}/{summary["behavior_total"]}.')
    return report
