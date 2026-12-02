import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from ai_config import settings, configured, request_body


@pytest.fixture(autouse=True)
def clear_config(monkeypatch):
    monkeypatch.setenv('PROCUREMENT_AI_SOURCE','none')
    for name in ('PROCUREMENT_AI_KEY','PROCUREMENT_AI_URL','PROCUREMENT_AI_MODEL','PROCUREMENT_AI_FORMAT','OPENAI_API_KEY','OPENAI_BASE_URL','OPENAI_MODEL'):
        monkeypatch.delenv(name,raising=False)


def test_no_key_is_not_a_connected_model():
    assert not configured()


def test_official_gpt_uses_schema_and_server_key(monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY','test-only-key')
    config=settings();body=request_body(config,'system','fictional demand')
    assert configured() and config['model']=='gpt-4.1-mini'
    assert body['response_format']['type']=='json_schema'
    assert body['response_format']['json_schema']['strict'] is True
    assert body['store'] is False
    assert 'test-only-key' not in json.dumps(body)


def test_compatible_provider_defaults_to_json_mode(monkeypatch):
    monkeypatch.setenv('PROCUREMENT_AI_KEY','test-only-key')
    monkeypatch.setenv('PROCUREMENT_AI_URL','https://provider.example/v1/chat/completions')
    monkeypatch.setenv('PROCUREMENT_AI_MODEL','provider-gpt-name')
    config=settings();body=request_body(config,'system','JSON request')
    assert config['base']=='https://provider.example/v1'
    assert body['model']=='provider-gpt-name'
    assert body['response_format']=={'type':'json_object'}
    assert 'store' not in body


@pytest.mark.parametrize('url',['http://provider.example/v1','https://name:secret@provider.example/v1','https://provider.example/v1?key=secret'])
def test_invalid_or_credential_bearing_urls_rejected(monkeypatch,url):
    monkeypatch.setenv('PROCUREMENT_AI_URL',url)
    with pytest.raises(ValueError):settings()
    assert not configured()


def test_reasoning_model_omits_unsupported_temperature(monkeypatch):
    monkeypatch.setenv('PROCUREMENT_AI_MODEL','gpt-5-test')
    assert 'temperature' not in request_body(settings(),'system','JSON request')


def test_smoke_check_without_key_does_not_call_provider(monkeypatch,capsys):
    import check_gpt
    def unexpected(*args,**kwargs):raise AssertionError('No API key: no external request allowed')
    monkeypatch.setattr(check_gpt.httpx,'Client',unexpected)
    assert check_gpt.main()==1
    assert 'No API key' in capsys.readouterr().out


def test_authorized_deepsearch_source_is_not_copied_or_serialized(monkeypatch,tmp_path):
    import ai_config
    project=tmp_path/'procurement-assistant';project.mkdir()
    source=tmp_path/'deepsearch-agents';source.mkdir()
    (source/'.env').write_text('OPENAI_API_KEY=test-sibling-key\nOPENAI_BASE_URL=https://api.deepseek.com\nLLM_QWEN_MAX=deepseek-flash\n',encoding='utf-8')
    monkeypatch.setattr(ai_config,'PROJECT_ROOT',project)
    monkeypatch.setenv('PROCUREMENT_AI_SOURCE','deepsearch')
    config=settings();body=request_body(config,'system','JSON request')
    assert config['model']=='deepseek-flash' and config['key']=='test-sibling-key'
    assert body['thinking']=={'type':'disabled'} and body['response_format']=={'type':'json_object'}
    assert 'test-sibling-key' not in json.dumps(body)
    assert not (project/'.env').exists()


def test_changed_sibling_destination_does_not_receive_deepseek_key(monkeypatch,tmp_path):
    import ai_config
    project=tmp_path/'procurement-assistant';project.mkdir()
    source=tmp_path/'deepsearch-agents';source.mkdir()
    (source/'.env').write_text('OPENAI_API_KEY=test-sibling-key\nOPENAI_BASE_URL=https://other.example\nLLM_QWEN_MAX=deepseek-flash\n',encoding='utf-8')
    monkeypatch.setattr(ai_config,'PROJECT_ROOT',project)
    monkeypatch.setenv('PROCUREMENT_AI_SOURCE','deepsearch')
    with pytest.raises(ValueError):settings()
