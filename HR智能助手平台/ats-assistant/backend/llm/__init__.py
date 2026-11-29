"""LLM 接入层：单次调用基元、Prompt、输出解析、调用审计"""
from .client import LLMClient
from .log import FAILURE_REASONS, log_call, trace_exists

__all__ = ["LLMClient", "log_call", "trace_exists", "FAILURE_REASONS"]
