"""Bounded model transport. No keys, response reasoning, or provider error bodies are logged."""
import asyncio
import hashlib
import json
import os
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx

from .pricing import estimate_cost

_requests_started = 0


class ModelFailure(Exception):
    def __init__(self, message, usage):
        super().__init__(message)
        self.usage = usage


@dataclass(frozen=True)
class ModelConfig:
    base: str
    model: str
    key: str = field(repr=False)
    protocol: str
    thinking: str | None

    def public(self):
        return {'endpoint_host':urlsplit(self.base).hostname,'requested_model':self.model,
                'protocol':self.protocol,'thinking':self.thinking or 'provider_default',
                'max_output_tokens':500,'automatic_retries':0}


def configuration():
    base=os.environ.get('SAAS_LLM_BASE_URL','').rstrip('/')
    parsed=urlsplit(base)
    model=os.environ.get('SAAS_LLM_MODEL','').strip()
    key=os.environ.get('SAAS_LLM_API_KEY','').strip()
    protocol=os.environ.get('SAAS_LLM_PROTOCOL','openai')
    thinking=os.environ.get('SAAS_LLM_THINKING')
    if parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or not model or not key:
        raise ValueError('Model configuration is incomplete')
    if protocol not in {'openai','anthropic'} or thinking not in {None,'enabled','disabled'}:
        raise ValueError('Unsupported model protocol or thinking mode')
    return ModelConfig(base,model,key,protocol,thinking)


def request_count():
    return _requests_started


def count(value):
    return value if type(value) is int and value>=0 else None


def normalize_usage(payload, config, prompt_hash):
    usage=payload.get('usage') or {}
    if not isinstance(usage,dict):usage={}
    actual_model=payload.get('model') if isinstance(payload.get('model'),str) else config.model
    cached,creation=None,None
    if config.protocol=='anthropic':
        miss=count(usage.get('input_tokens'))
        cached=count(usage.get('cache_read_input_tokens'))
        creation=count(usage.get('cache_creation_input_tokens'))
        total=miss+cached+creation if all(v is not None for v in [miss,cached,creation]) else None
        output=count(usage.get('output_tokens'))
    else:
        total=count(usage.get('prompt_tokens'))
        output=count(usage.get('completion_tokens'))
        details=usage.get('prompt_tokens_details') or {}
        if isinstance(details,dict):cached=count(details.get('cached_tokens'))
        if cached is None:cached=count(usage.get('prompt_cache_hit_tokens'))
    pricing={'prompt_tokens':total,'completion_tokens':output}
    if cached is not None:pricing['prompt_tokens_details']={'cached_tokens':cached}
    cost,version=estimate_cost(config.base,actual_model,pricing)
    # Anthropic cache creation may have a separate write price. Never assume the miss price.
    if creation not in {None,0}:cost=None
    return {'model':actual_model,'requested_model':config.model,'input_tokens':total,'output_tokens':output,
            'cache_read_tokens':cached,'cache_creation_tokens':creation,'input_uncached_tokens':miss if config.protocol=='anthropic' else None,'cost':cost,'price_version':version,
            'provider_calls':1,'protocol':config.protocol,'thinking':config.thinking or 'provider_default',
            'prompt_hash':prompt_hash,'max_output_tokens':500}


async def request_plan(system,question):
    global _requests_started
    try:config=configuration()
    except ValueError:
        raise ModelFailure('模型服务尚未正确配置。',{'model':None,'input_tokens':0,'output_tokens':0,'cost':0,'price_version':'local-config','provider_calls':0}) from None
    prompt=json.dumps(system,ensure_ascii=False)
    fingerprint=hashlib.sha256(prompt.encode()).hexdigest()
    measured={'model':config.model,'requested_model':config.model,'input_tokens':None,'output_tokens':None,
              'cost':None,'price_version':None,'provider_calls':0,**config.public(),'prompt_hash':fingerprint}
    cap=os.environ.get('SAAS_EVAL_REQUEST_CAP')
    if cap:
        try:allowed=0<int(cap)<=100 and _requests_started<int(cap)
        except ValueError:allowed=False
        if not allowed:
            measured.update(input_tokens=0,output_tokens=0,cost=0,price_version='local-limit')
            raise ModelFailure('本次评测已达到模型调用上限。',measured)
    payload={'model':config.model,'temperature':0,'max_tokens':500,'messages':[{'role':'user','content':question}]}
    if config.thinking:payload['thinking']={'type':config.thinking}
    if config.protocol=='anthropic':
        endpoint=config.base+('/messages' if config.base.endswith('/v1') else '/v1/messages')
        headers={'x-api-key':config.key,'anthropic-version':'2023-06-01'}
        payload['system']=prompt
    else:
        endpoint=config.base+'/chat/completions'
        headers={'Authorization':'Bearer '+config.key}
        payload['messages'].insert(0,{'role':'system','content':prompt})
    _requests_started+=1;measured['provider_calls']=1
    try:
        async with asyncio.timeout(25):
            async with httpx.AsyncClient(timeout=20,follow_redirects=False) as client:
                response=await client.post(endpoint,headers=headers,json=payload)
        if response.status_code>=400:
            measured['http_status']=response.status_code
            raise ModelFailure('模型服务请求失败，未执行查询。',measured)
        data=response.json()
        if not isinstance(data,dict):raise ValueError('Invalid response')
        measured=normalize_usage(data,config,fingerprint)
        stop=data.get('stop_reason') if config.protocol=='anthropic' else (data.get('choices') or [{}])[0].get('finish_reason')
        measured['finish_reason']=stop if stop in {None,'end_turn','stop','length','max_tokens','tool_use','tool_calls','refusal','content_filter'} else 'unrecognized'
        if config.protocol=='anthropic':
            if data.get('stop_reason') not in {None,'end_turn'}:raise ValueError('Incomplete response')
            blocks=data['content']
            if not isinstance(blocks,list):raise ValueError('Invalid content')
            # Never persist thinking content. Tools are not declared by this adapter.
            if any(b.get('type')=='tool_use' for b in blocks if isinstance(b,dict)):raise ValueError('Unexpected tool')
            text=''.join(b['text'] for b in blocks if isinstance(b,dict) and b.get('type')=='text')
        else:
            choice=data['choices'][0]
            if choice.get('finish_reason') not in {None,'stop'}:raise ValueError('Incomplete response')
            text=choice['message']['content']
        if not isinstance(text,str) or not text.strip():raise ValueError('Empty response')
        return text,measured
    except ModelFailure:raise
    except (httpx.TimeoutException,TimeoutError):
        measured['transport_error']='timeout'
        raise ModelFailure('模型服务超时，未自动重试。',measured) from None
    except Exception:
        raise ModelFailure('模型解析失败，未执行查询，请稍后重试。',measured) from None
