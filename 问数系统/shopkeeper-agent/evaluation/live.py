"""Explicit in-memory reuse of the project's model configuration for bounded evaluation."""
import argparse
import ast
import asyncio
import json
import os
import re
from pathlib import Path

from .build_orders_v2 import FIXTURE,verify_freeze
from .run import ROOT,candidate_hashes,evaluate,verify_database

MODEL_KEYS={'LLM_API_KEY','LLM_BASE_URL','LLM_MODEL','LLM_PROVIDER','LLM_THINKING'}


def read_model_values(path):
    values={}
    for line in path.read_text(encoding='utf-8-sig').splitlines():
        line=line.strip()
        if line.startswith('export '):line=line[7:]
        if not line or line.startswith('#') or '=' not in line:continue
        name,value=line.split('=',1);name=name.strip()
        if name not in MODEL_KEYS:continue
        value=value.strip()
        if value[:1] in {'"',"'"}:
            try:value=ast.literal_eval(value)
            except (ValueError,SyntaxError):raise ValueError('Invalid quoted model setting') from None
        else:value=re.split(r'\s+#',value,maxsplit=1)[0].rstrip()
        if not isinstance(value,str):raise ValueError('Model setting must be text')
        values[name]=value
    return values


def configure(use_project=False,project_env=None):
    core=['SAAS_LLM_API_KEY','SAAS_LLM_BASE_URL','SAAS_LLM_MODEL']
    present=[bool(os.environ.get(name)) for name in core]
    source='explicit-saas-environment'
    if any(present) and not all(present):
        raise ValueError('Partial explicit configuration is not combined with a legacy credential')
    if not all(present):
        if not use_project:raise ValueError('No explicit model configuration; use --use-project-model intentionally')
        values=read_model_values(project_env or ROOT/'.env')
        if not all(values.get(k) for k in ['LLM_API_KEY','LLM_BASE_URL','LLM_MODEL']):raise ValueError('Project model configuration incomplete')
        protocol={'anthropic':'anthropic','openai':'openai','deepseek':'openai'}.get(values.get('LLM_PROVIDER','anthropic'))
        if not protocol:raise ValueError('Unsupported legacy protocol')
        for suffix in ['API_KEY','BASE_URL','MODEL']:os.environ['SAAS_LLM_'+suffix]=values['LLM_'+suffix]
        os.environ['SAAS_LLM_PROTOCOL']=protocol
        if 'LLM_THINKING' in values:os.environ['SAAS_LLM_THINKING']=values['LLM_THINKING']
        source='project-model-in-memory'
    from saas.model_client import configuration
    return {'configuration_source':source,**configuration().public()}


async def run_session(runtime,label,report_root,use_project=False,project_env=None,split='both',cap=40,smoke_only=False):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,45}',label) or not 1<=cap<=100:raise ValueError('Invalid session label or cap')
    verify_freeze()
    config=configure(use_project,project_env)
    from saas.catalog import BusinessConfig
    from saas.model_client import request_count
    from saas.query import QueryIssue,make_plan,preflight
    splits=['dev','holdout'] if split=='both' else [split]
    potential=1
    if not smoke_only:
        for group in splits:
            for line in (FIXTURE/(group+'.jsonl')).read_text(encoding='utf-8').splitlines():
                try:preflight(json.loads(line)['question'])
                except QueryIssue:continue
                potential+=1
    if potential>cap:raise ValueError('Requested evaluation exceeds the provider call cap')
    if request_count()!=0:raise ValueError('Start live evaluation in a fresh process')
    directory=report_root/(label+'-session')
    if directory.exists() or any((report_root/(label+'-'+group)).exists() for group in splits):raise FileExistsError('A session label must be new')
    directory.mkdir(parents=True)
    capsule={**config,'request_cap':cap,'maximum_planned_calls':potential,'candidate':candidate_hashes(),
             'prompt_data':'schema, fixed metric definitions and synthetic questions only',
             'price_policy':'matching reviewed price only; missing prices remain unknown'}
    (directory/'session.json').write_text(json.dumps(capsule,ensure_ascii=False,indent=2),encoding='utf-8')
    os.environ['SAAS_LLM_ENABLED']='1';os.environ['SAAS_EVAL_REQUEST_CAP']=str(cap)
    if not smoke_only:
        try:await verify_database(runtime)
        except Exception as error:
            (directory/'preflight-failure.json').write_text(json.dumps({'exception_type':type(error).__name__,'provider_calls':0}),encoding='utf-8')
            raise
    print(f'Live model: {config["requested_model"]}; {config["protocol"]}; thinking={config["thinking"]}; at most {potential} requests.',flush=True)
    smoke={'question':'2025年成交金额','passed':False,'plan':None,'usage':None}
    try:
        plan,usage=await make_plan(smoke['question'],BusinessConfig().model_dump())
        smoke.update(passed=plan.metric=='gmv' and plan.group_by=='none' and plan.region is None,plan=plan.model_dump(mode='json'),usage=usage)
    except QueryIssue as issue:smoke.update(code=issue.code,message=issue.message,usage=issue.usage)
    (directory/'smoke.json').write_text(json.dumps(smoke,ensure_ascii=False,indent=2),encoding='utf-8')
    if not smoke['passed']:
        print('Live smoke failed; no batch was called. Original diagnostic retained.',flush=True)
        return False
    print('Live smoke passed; no SQL was executed for the smoke question.',flush=True)
    results={}
    if not smoke_only:
        for group in splits:
            results[group]=(await evaluate(runtime,group,'model',label+'-'+group,report_root))['summary']
    summary={'smoke_passed':True,'provider_calls':request_count(),'request_cap':cap,'splits':results}
    (directory/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    print('Live session complete; provider calls: '+str(request_count()),flush=True)
    return True


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--runtime',type=Path,default=ROOT/'.saas-eval-v2')
    parser.add_argument('--report-dir',type=Path,default=ROOT/'evaluation/reports/orders_v2')
    parser.add_argument('--label',required=True)
    parser.add_argument('--use-project-model',action='store_true')
    parser.add_argument('--project-env',type=Path)
    parser.add_argument('--split',choices=['dev','holdout','both'],default='both')
    parser.add_argument('--max-provider-calls',type=int,default=40)
    parser.add_argument('--smoke-only',action='store_true')
    args=parser.parse_args()
    if args.project_env and not args.use_project_model:parser.error('--project-env requires --use-project-model')
    try:
        ok=asyncio.run(run_session(args.runtime.resolve(),args.label,args.report_dir.resolve(),args.use_project_model,args.project_env,args.split,args.max_provider_calls,args.smoke_only))
        raise SystemExit(0 if ok else 1)
    except Exception as error:
        print('Live evaluation stopped safely: '+type(error).__name__)
        raise SystemExit(1)
