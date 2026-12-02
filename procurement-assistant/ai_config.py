"""Model settings; authorized sibling credentials stay in their source file."""
import json
import os
from pathlib import Path
from urllib.parse import urlsplit
from dotenv import dotenv_values

DEFAULT_MODEL = 'gpt-4.1-mini'
PROJECT_ROOT = Path(__file__).resolve().parent


def deepsearch_config():
    source = os.environ.get('PROCUREMENT_AI_SOURCE')
    if source is None:
        path = PROJECT_ROOT / 'model-source.json'
        try:
            source = json.loads(path.read_text(encoding='utf-8')).get('source') if path.is_file() else 'none'
        except (OSError, ValueError, AttributeError):
            raise ValueError('模型来源配置无法读取') from None
    if source == 'none':
        return None
    if source != 'deepsearch':
        raise ValueError('未知的模型配置来源')
    # Only this explicitly authorized sibling is supported, never arbitrary paths.
    path = PROJECT_ROOT.parent / 'deepsearch-agents' / '.env'
    try:
        values = dotenv_values(path, interpolate=False) if path.is_file() else {}
    except OSError:
        raise ValueError('无法读取已授权的模型来源') from None
    key = values.get('DEEPSEEK_API_KEY') or values.get('OPENAI_API_KEY') or ''
    base = values.get('DEEPSEEK_BASE_URL') or values.get('OPENAI_BASE_URL') or ''
    model = values.get('DEEPSEEK_MODEL') or values.get('OPENAI_MODEL') or values.get('LLM_QWEN_MAX') or ''
    if not key or not model or urlsplit(base).hostname != 'api.deepseek.com':
        raise ValueError('已授权的 DeepSeek 来源缺少有效配置')
    return {'key':key,'base':base,'model':model}

OUTPUT_SCHEMA = {
    'type': 'object', 'additionalProperties': False,
    'properties': {
        'text': {'type': 'string'},
        'citations': {'type': 'array', 'items': {'type': 'string'}},
        'suggestions': {'type': 'array', 'items': {
            'type': 'object', 'additionalProperties': False,
            'properties': {
                'field': {'type': 'string', 'enum': ['purpose','reason','quantity','budget_cents','delivery_date']},
                'value': {'type': ['string', 'integer']},
                'source': {'type': 'string'},
            }, 'required': ['field', 'value', 'source'],
        }},
        'questions': {'type': 'array', 'items': {'type': 'string'}},
    }, 'required': ['text', 'citations', 'suggestions', 'questions'],
}


def settings():
    explicit_key = os.environ.get('PROCUREMENT_AI_KEY') or os.environ.get('OPENAI_API_KEY')
    inherited = None if explicit_key else deepsearch_config()
    key = (explicit_key or (inherited or {}).get('key') or '').strip()
    base = (os.environ.get('PROCUREMENT_AI_URL') or os.environ.get('OPENAI_BASE_URL') or (inherited or {}).get('base') or 'https://api.openai.com/v1').strip().rstrip('/')
    parsed = urlsplit(base)
    if inherited and parsed.hostname != 'api.deepseek.com':
        raise ValueError('来源密钥只能发送到已授权的 DeepSeek 官方接口')
    if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('模型接口基础地址格式无效')
    if parsed.scheme != 'https' and not (parsed.scheme == 'http' and parsed.hostname in ('127.0.0.1','localhost')):
        raise ValueError('远程模型接口必须使用 HTTPS')
    if base.endswith('/chat/completions'):
        base = base[:-len('/chat/completions')]
    model = (os.environ.get('PROCUREMENT_AI_MODEL') or os.environ.get('OPENAI_MODEL') or (inherited or {}).get('model') or DEFAULT_MODEL).strip()
    if not model:
        raise ValueError('请填写模型名称')
    output_format = os.environ.get('PROCUREMENT_AI_FORMAT') or ('json_schema' if parsed.hostname == 'api.openai.com' else 'json_object')
    if output_format not in ('json_schema', 'json_object'):
        raise ValueError('不支持的模型输出格式')
    return {'key': key, 'base': base, 'model': model, 'format': output_format}


def configured():
    try:
        return bool(settings()['key'])
    except ValueError:
        return False


def request_body(config, system, content):
    body = {'model': config['model'],
            'messages': [{'role':'system','content':system}, {'role':'user','content':content}]}
    if urlsplit(config['base']).hostname == 'api.openai.com':
        body['store'] = False
    if config['format'] == 'json_schema':
        body['response_format'] = {'type':'json_schema','json_schema':{
            'name':'procurement_assistance','strict':True,'schema':OUTPUT_SCHEMA}}
    else:
        body['response_format'] = {'type':'json_object'}
    # Reasoning families may reject temperature. Omitting it preserves compatibility.
    if not config['model'].startswith(('gpt-5','gpt-6','o1','o3','o4')):
        body['temperature'] = 0
    if urlsplit(config['base']).hostname == 'api.deepseek.com':
        body['thinking'] = {'type':'disabled'}
        body['max_tokens'] = 2048
    return body


def error_message(category):
    return {
        'not_configured':'AI 尚未配置，请直接填写表单或查看原始申请。',
        'auth_error':'模型密钥无效或已失效，请在本机重新配置；可以继续手动办理。',
        'quota_or_rate_limit':'模型额度不足或请求受限，请检查服务商账户；可以继续手动办理。',
        'timeout':'AI 响应超时，请稍后重试或继续手动办理。',
        'invalid_output':'AI 返回的格式或原文依据未通过检查，请继续手动办理。',
        'model_configuration':'模型名称或接口配置不受支持，请检查配置；可以继续手动办理。',
        'refusal':'AI 未能处理这段材料，请查看原文并继续手动办理。',
        'provider_error':'暂时无法连接模型服务，请检查网络后重试或继续手动办理。',
    }.get(category,'AI 暂时不可用，请继续手动办理。')
