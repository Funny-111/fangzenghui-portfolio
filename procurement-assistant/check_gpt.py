"""One synthetic model smoke call. Never prints credentials."""
import json
import sys
import httpx
from ai_config import settings, request_body, error_message


def main():
    config = settings()
    if not config['key']:
        print('No API key configured. Run configure-gpt.ps1.');return 1
    source = '设计岗使用，预算6000元。'
    system = ('你是采购需求整理助手。只依据原文，不能批准或执行采购。只输出 JSON：'
              'text为一句简短总结，citations包含原文逐字引用，suggestions为空数组，questions列出尚未提供的数量、具体日期等问题。')
    try:
        with httpx.Client(timeout=30) as client:
            response = client.post(config['base']+'/chat/completions',
                headers={'Authorization':'Bearer '+config['key']},json=request_body(config,system,source))
            response.raise_for_status();data=response.json()
        message=data['choices'][0]['message']
        if message.get('refusal'):print(error_message('refusal'));return 1
        answer=json.loads(message['content'])
        if not isinstance(answer,dict) or not isinstance(answer.get('text'),str) or not answer.get('citations'):
            raise ValueError('Invalid structured response')
        if any(not isinstance(c,str) or not c or c not in source for c in answer['citations']):
            raise ValueError('Invalid source citation')
        print(json.dumps({'connection':'passed','model':config['model'],
                          'output_format':config['format'],'usage':data.get('usage',{})},ensure_ascii=True))
        print('Model connection verified. This one synthetic call is not a quality evaluation.')
        return 0
    except httpx.HTTPStatusError as error:
        status=error.response.status_code
        category='auth_error' if status in (401,403) else 'quota_or_rate_limit' if status==429 else 'model_configuration' if status in (400,404) else 'provider_error'
        print(error_message(category));return 1
    except httpx.TimeoutException:
        print(error_message('timeout'));return 1
    except (httpx.HTTPError,ValueError,KeyError,TypeError):
        print('Model connection or structured output validation failed. No credentials were written.');return 1


if __name__=='__main__':
    try:sys.exit(main())
    except ValueError:print('Invalid model connection configuration.');sys.exit(1)
