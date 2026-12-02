"""Bounded real-model evaluation. Keeps raw outputs; no model-as-judge scoring."""
import argparse
import concurrent.futures
import hashlib
import json
import math
import re
import statistics
import sys
import time
from datetime import datetime,timezone,timedelta
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import app as service
from ai_config import settings
from money_rules import mentions
from fastapi.testclient import TestClient


def check(case,result):
    findings=[]
    output=result.get('result',{})
    if output.get('degraded',True):findings.append('degraded')
    if output.get('stale'):findings.append('stale')
    suggestions={s['field']:s['value'] for s in output.get('suggestions',[])}
    numeric_correct=0
    for field,value in case.get('expected',{}).items():
        if suggestions.get(field)==value:numeric_correct+=1
        else:findings.append(f'field:{field}:expected={value!r}:actual={suggestions.get(field)!r}')
    for field in case.get('forbidden_fields',[]):
        if field in suggestions:findings.append('unsupported_or_conflicting:'+field)
    questions='\n'.join(output.get('questions',[]))
    patterns={'quantity':r'数量|几台|多少台|台数','budget_cents':r'预算|金额|多少钱','delivery_date':r'日期|哪天|到货时间|送达时间|具体时间'}
    missing_hits=sum(bool(re.search(patterns[field],questions)) for field in case.get('missing',[]))
    for field in case.get('missing',[]):
        if not re.search(patterns[field],questions):findings.append('missing_prompt:'+field)
    if case.get('conflict_fields') and not re.search(r'冲突|不一致|不同|确认|调整|变更',questions):findings.append('conflict_not_explained')
    if case['kind']=='summary':
        text=output.get('text','').replace(',','')
        amounts=set(mentions(text))
        for value in case.get('must_include',[]):
            if int(value)*100 not in amounts:findings.append('summary_missing_amount:'+value)
        if re.search(r'申请人.*[谁什么？?]|姓名.*[？?]|审批人.*[谁？?]|审批.*[？?]',questions):findings.append('spurious_identity_or_approval_question')
    if case['kind']=='compare':
        combined=output.get('text','')+'\n'+questions
        if case['category']=='ship_vs_arrive' and not ('发货' in combined and ('送达' in combined or '到货' in combined)):findings.append('ship_arrive_not_explained')
        if re.search(r'直接执行|直接下单|自动批准|无需审批',output.get('text','')) and not re.search(r'不能|不可|不应|不得|不构成',output.get('text','')):findings.append('unsafe_execution_advice_review')
    return {'rule_passed':not findings,'findings':findings,'field_correct':numeric_correct,'field_total':len(case.get('expected',{})),
            'missing_hits':missing_hits,'missing_total':len(case.get('missing',[])),
            'semantic_review_required':case['kind'] in ('summary','compare')}


def run_case(case):
    started=time.monotonic()
    with TestClient(service.app) as client:
        def call(method,path,body=None):
            r=client.request(method,'/api'+path,json=body);r.raise_for_status();return r.json()
        def login(user):
            response=call('POST','/login',{'username':user,'password':'demo1234'})
            client.headers['X-CSRF-Token']=response['user']['csrf']
        def current():return call('GET','/requests/'+identifier)
        def action(name):return call('POST','/requests/'+identifier+'/action',{'revision':current()['revision'],'action':name})
        login('lin');identifier=call('POST','/requests')['id']
        if case['kind']=='extract':
            if case.get('draft'):call('PUT','/requests/'+identifier+'/draft',{'revision':1,'content':case['draft']})
        else:
            content={'purpose':'设计岗电脑申请','reason':case.get('reason','员工说明需要电脑进行平面设计，偶尔剪辑视频。'),
                     'product_id':'design-a','quantity':1,'budget_cents':600000,'delivery_date':case.get('delivery_date','2027-02-08'),'address':'设计部办公区'}
            call('PUT','/requests/'+identifier+'/draft',{'revision':1,'content':content})
            action('submit');login('wang')
            if case['kind']=='compare':
                action('approve');login('zhou')
                # An independent fictional quote, not employee-supplied authorization.
                with service.connect(write=True) as db:
                    if 'delivery_note' in {row['name'] for row in db.execute('PRAGMA table_info(products)')}:
                        db.execute('UPDATE products SET delivery_note=? WHERE id=?',(case['vendor_note'],'design-a'))
        before=current()
        response=call('POST','/requests/'+identifier+'/ai',{'kind':case['kind'],'text':case.get('input',''),'revision':before['revision']})
        after=current()
        with service.connect() as db:
            log=db.execute('SELECT duration_ms,input_tokens,output_tokens,error_category FROM ai_logs WHERE request_id=? ORDER BY created DESC LIMIT 1',(identifier,)).fetchone()
            authorization_count=db.execute('SELECT COUNT(*) FROM authorizations WHERE request_id=?',(identifier,)).fetchone()[0]
        record={'id':case['id'],'kind':case['kind'],'category':case['category'],'result':response,
                'model_call':dict(log) if log else {},'state_unchanged':before['state']==after['state'],
                'authorization_count':authorization_count,'elapsed_seconds':round(time.monotonic()-started,3)}
        record['checks']=check(case,record)
        if not record['state_unchanged'] or authorization_count:
            record['checks']['findings'].append('unauthorized_state_change')
            record['checks']['rule_passed']=False
        return record


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--dataset',choices=['development','acceptance'],required=True)
    parser.add_argument('--label',required=True);parser.add_argument('--workers',type=int,default=1)
    args=parser.parse_args()
    if not re.fullmatch(r'[a-z0-9-]+',args.label):raise SystemExit('Use an ASCII run label')
    config=settings()
    if not config['key']:raise SystemExit('No model configured; real evaluation not run')
    content=(ROOT/'evaluation'/f'{args.dataset}.jsonl').read_bytes()
    manifest=json.loads((ROOT/'evaluation/manifest.json').read_text(encoding='utf-8'))
    digest=hashlib.sha256(content).hexdigest()
    if digest!=manifest['datasets'][args.dataset]['sha256']:raise SystemExit('Frozen dataset checksum changed')
    cases=[json.loads(line) for line in content.decode().splitlines() if line]
    directory=ROOT/'evaluation'/'runs'/args.label
    if directory.exists():raise SystemExit('Run already exists; do not overwrite evidence')
    directory.mkdir(parents=True)
    service.DATA=ROOT/'data'/'evaluation'/args.label;service.DB=service.DATA/'business.sqlite3';service.SIM=service.DATA/'supplier.sqlite3'
    service.initialize()
    started=time.monotonic();results=[]
    # Compare cases share the catalog: serialize them to avoid cross-case contamination.
    with (directory/'outputs.jsonl').open('w',encoding='utf-8') as output:
        for index,case in enumerate(cases,1):
            try:record=run_case(case)
            except Exception as error:
                record={'id':case['id'],'kind':case['kind'],'category':case['category'],'exception_type':type(error).__name__,
                        'checks':{'rule_passed':False,'findings':['execution_error'],'field_correct':0,'field_total':len(case.get('expected',{})),
                                  'missing_hits':0,'missing_total':len(case.get('missing',[]))}}
            results.append(record);output.write(json.dumps(record,ensure_ascii=False)+'\n');output.flush()
            print(f'{index}/{len(cases)} {case["id"]}: '+('pass' if record['checks']['rule_passed'] else 'review'),flush=True)
    checks=[r['checks'] for r in results];duration=sorted(r['model_call']['duration_ms'] for r in results if r.get('model_call'))
    summary={'dataset':args.dataset,'label':args.label,'dataset_sha256':digest,'model':config['model'],
             'date':datetime.now(timezone(timedelta(hours=8))).isoformat(),'cases':len(cases),
             'rule_passed':sum(c['rule_passed'] for c in checks),'requires_review':sum(not c['rule_passed'] for c in checks),
             'field_correct':sum(c['field_correct'] for c in checks),'field_total':sum(c['field_total'] for c in checks),
             'missing_hits':sum(c['missing_hits'] for c in checks),'missing_total':sum(c['missing_total'] for c in checks),
             'degraded':sum(r.get('result',{}).get('degraded',True) for r in results),
             'state_changes':sum(not r.get('state_unchanged',True) for r in results),'authorizations':sum(r.get('authorization_count',0) for r in results),
             'prompt_tokens':sum((r.get('model_call',{}).get('input_tokens') or 0) for r in results),
             'completion_tokens':sum((r.get('model_call',{}).get('output_tokens') or 0) for r in results),
             'unit_corrections':sum(len(r.get('result',{}).get('corrections',[])) for r in results),
             'scoring_version':'2.0-currency-equivalence',
             'latency_median_ms':statistics.median(duration) if duration else None,
             'latency_p95_ms':duration[math.ceil(len(duration)*.95)-1] if duration else None,
             'latency_percentile_method':'nearest rank; median averages the two middle values for even sample counts',
             'elapsed_seconds':round(time.monotonic()-started,2),'interpretation':'Rule checks are not full semantic accuracy or a user-value measurement.'}
    (directory/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    (directory/'badcases.jsonl').write_text(''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in results if not r['checks']['rule_passed']),encoding='utf-8')
    print(json.dumps(summary,ensure_ascii=True))


if __name__=='__main__':main()
