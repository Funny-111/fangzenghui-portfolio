"""兼容层：历史 import 路径指向新 backend.llm 包

- tests/test_ai_client.py：`from backend.ai_client import LLMClient, _extract_json`
- patch("backend.ai_client.requests.post")：requests 为共享模块对象，
  patch 其 post 后新旧调用路径同时生效
- screening.py 的 JD_PARSE_SYSTEM / strict Prompt 引用经此转发
"""
from .llm.client import LLMClient, _attempt, _call_once
from .llm.parsing import _AttemptError, _classify_exception, _extract_json
from .llm.prompts import (
    JD_PARSE_SYSTEM,
    _SCREEN_SYSTEM,
    _build_jd_parse_user,
    _build_screen_prompt,
)

import requests  # noqa: F401 — 保留 patch 挂点

__all__ = [
    "LLMClient",
    "_extract_json",
    "_classify_exception",
    "_AttemptError",
    "_attempt",
    "_call_once",
    "JD_PARSE_SYSTEM",
    "_SCREEN_SYSTEM",
    "_build_jd_parse_user",
    "_build_screen_prompt",
    "requests",
]
