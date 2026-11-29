"""LLM 输出解析与失败分类（纯函数，无网络 IO）"""
from __future__ import annotations

import json
import re
from typing import Optional

import requests


def _extract_json(text: str) -> Optional[dict]:
    """从模型输出里尽力解析出一个 dict；失败返回 None"""
    if not text:
        return None
    s = text.strip()
    # 剥 ```json 或 ``` 围栏
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", s)
    if m:
        s = m.group(1).strip()
    # 定位首个 { 与对应结尾（逐级截断重试 json.loads）
    start = s.find("{")
    if start < 0:
        return None
    s = s[start:]
    for end in range(len(s), start, -1):
        chunk = s[:end]
        try:
            obj = json.loads(chunk)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            continue
    return None


def _classify_exception(exc: Exception) -> str:
    """把异常映射到 failure_reason 分类（Stage 1 日志口径）"""
    if isinstance(exc, requests.Timeout):
        return "timeout"
    if isinstance(exc, requests.ConnectionError):
        # PRD 异常表：超时/网络失败同类处理
        return "timeout"
    if isinstance(exc, requests.HTTPError):
        resp = getattr(exc, "response", None)
        code = getattr(resp, "status_code", 0)
        if code in (401, 403):
            return "auth_error"
        return "other"
    return "other"


class _AttemptError(Exception):
    """单次调用失败，携带分类原因"""

    def __init__(self, reason: str, raw: str = ""):
        super().__init__(reason)
        self.reason = reason
        self.raw = raw
