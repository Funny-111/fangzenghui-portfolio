"""AI 客户端测试：mock 外部调用，验证容错与降级（测新主链路 attempt_*）"""
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backend.ai_client import LLMClient, _extract_json

JOB = {
    "name": "AI产品经理",
    "skills": [{"name": "RAG", "type": "must"}],
    "exp_years": 3,
    "edu_requirement": "本科",
    "threshold": 70,
    "constraints": "无",
}


def test_extract_json_valid():
    """正常 JSON"""
    obj = _extract_json('{"score":85,"confidence":"高","reason":"good"}')
    assert obj["score"] == 85
    assert obj["confidence"] == "高"


def test_extract_json_with_fence():
    """带 ```json 围栏"""
    text = '这是分析结果\n```json\n{"score":70,"confidence":"中","reason":"ok"}\n```\n以上是结果'
    obj = _extract_json(text)
    assert obj["score"] == 70


def test_extract_json_bad_input():
    """纯文本无 JSON"""
    assert _extract_json("这是一段普通文本，没有任何 JSON") is None
    assert _extract_json("") is None
    assert _extract_json(None) is None


def test_llm_client_unavailable():
    """未配置 key 时 available=False，attempt 直接失败不发请求"""
    c = LLMClient(base_url="", api_key="", model="")
    assert c.available is False
    attempt = c.attempt_screen(JOB, "张明 | AI产品经理")
    assert attempt["ok"] is False
    assert attempt["failure_reason"] == "other"


def test_llm_client_success():
    """mock 返回正常三态 JSON → attempt ok=True 且解析出 judgments"""
    c = LLMClient(base_url="http://fake", api_key="sk-test", model="test")
    mock_resp = MagicMock()
    mock_resp.json.return_value = {
        "choices": [{"message": {"content": json.dumps({
            "judgments": [
                {"item": "RAG", "type": "must", "verdict": "matched",
                 "evidence": "主导智能客服产品的RAG落地"}
            ],
            "confidence": 0.9,
            "suggested_result": "建议通过",
        })}}]
    }
    with patch("backend.ai_client.requests.post", return_value=mock_resp):
        attempt = c.attempt_screen(JOB, "张明 | AI产品经理\nRAG经验5年")
    assert attempt["ok"] is True
    assert attempt["data"]["judgments"][0]["item"] == "RAG"
    assert attempt["data"]["confidence"] == 0.9


def test_llm_client_connection_error():
    """网络失败 → attempt 失败并携带分类原因（触发上层降级）"""
    c = LLMClient(base_url="http://fake", api_key="sk-test", model="test")
    with patch("backend.ai_client.requests.post", side_effect=ConnectionError("网络不通")):
        attempt = c.attempt_screen(JOB, "张明")
    assert attempt["ok"] is False
    assert attempt["failure_reason"] in ("timeout", "other")
    assert attempt["output_raw"]  # 原始错误保留，供 llm_call_log 落库


def test_llm_client_bad_json():
    """模型返回拒答话术（无 JSON 结构）→ failure_reason=refusal"""
    c = LLMClient(base_url="http://fake", api_key="sk-test", model="test")
    mock_resp = MagicMock()
    mock_resp.json.return_value = {
        "choices": [{"message": {"content": "抱歉，我无法分析这份简历，因为信息不足。"}}]
    }
    with patch("backend.ai_client.requests.post", return_value=mock_resp):
        attempt = c.attempt_screen(JOB, "简历内容")
    assert attempt["ok"] is False
    assert attempt["failure_reason"] == "refusal"
