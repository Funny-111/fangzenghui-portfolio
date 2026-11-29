"""OpenAI 兼容 LLM 客户端（单次调用基元）

- attempt_parse_jd / attempt_screen：单次调用，返回结构化 attempt 结果
  {ok, data, output_raw, duration_ms, usage, failure_reason}，
  失败分类 timeout / auth_error / invalid_json / refusal / other
- 重试与降级编排在 screening/graph 层，本模块只负责一次调用
- 所有请求经模型网关 gateway 转发（限流/多供应商切换的唯一出口）
- LLM_VERBOSE 控制日志实时打印（0关/1精简/2全文），原始输出无论如何都落 llm_call_log
"""
from __future__ import annotations

import json
import logging
import os
import time
from typing import Optional

from .gateway import get_gateway

from .prompts import (
    JD_PARSE_SYSTEM,
    _build_jd_parse_user,
    _build_screen_prompt,
)
from .parsing import _AttemptError, _classify_exception, _extract_json

logger = logging.getLogger("backend.llm")

_TIMEOUT_SECONDS = 30


def _verbose_level() -> int:
    """日志实时打印 LLM 输入输出的档位（.env 的 LLM_VERBOSE）：
    0=关；1=精简（默认）：system 截断、user 全文、response 只给 parsed/失败时截断原话；
    2=全文：输入输出一字不漏（原始返回无论如何都会完整落 llm_call_log）。
    """
    raw = os.getenv("LLM_VERBOSE", "1").strip().lower()
    if raw in ("0", "false", "no", ""):
        return 0
    if raw in ("2", "full"):
        return 2
    return 1


_SNIPPET_CHARS = 150
_RAW_FAIL_CHARS = 500


def _verbose_dump(payload: dict) -> None:
    if _verbose_level() == 0:
        return
    logger.info(
        "LLM %s\n%s",
        payload.get("event", ""),
        json.dumps(payload, ensure_ascii=False, indent=2),
    )


class LLMClient:
    """OpenAI 兼容 chat/completions 客户端"""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout: int = _TIMEOUT_SECONDS,
    ):
        self.base_url = (base_url or "").rstrip("/")
        self.api_key = api_key or ""
        self.model = model or ""
        self.timeout = timeout
        self._available: Optional[bool] = None  # 惰性判定

    @property
    def available(self) -> bool:
        """是否具备调用条件（url/key/model 齐备）"""
        if self._available is None:
            self._available = bool(self.base_url and self.api_key and self.model)
        return self._available

    def attempt_parse_jd(self, jd_raw: str, strict: bool = False) -> dict:
        """JD 拆解单次调用。strict=True 供非法 JSON 重试时的强格式约束。"""
        return _attempt(
            self, "jd_parse", lambda: _build_jd_parse_user(jd_raw, strict), JD_PARSE_SYSTEM
        )

    def attempt_screen(
        self,
        job: dict,
        resume_text: str,
        strict_json: bool = False,
        strict_evidence: bool = False,
    ) -> dict:
        """智能筛选三态判定单次调用。"""
        system = _build_screen_prompt(job, strict_json, strict_evidence)
        return _attempt(
            self, "resume_screening", lambda: f"【候选人简历】\n{resume_text}", system
        )


_REFUSAL_MARKERS = ("无法", "抱歉", "对不起", "不能提供")


def _call_once(client: "LLMClient", system: str, user: str) -> tuple[str, dict]:
    """发一次 chat/completions 请求（经模型网关转发）。成功返回 (content, usage)；
    传输层失败抛 _AttemptError（已分类）。

    网关负责限流与多供应商选择：未配置 LLM_PROVIDER_CHAT 时，
    行为与旧版直接用 client 请求完全一致。
    """
    return get_gateway().chat("chat", system, user, client=client)


def _attempt(client: "LLMClient", step: str, build_user, system: str) -> dict:
    """单次调用 + 分类 + JSON 解析的统一骨架，返回 attempt 结果 dict。"""
    started = time.monotonic()
    user = build_user()
    lvl = _verbose_level()
    if lvl:
        _verbose_dump({
            "event": "request",
            "step": step,
            "model": client.model,
            "system": system if lvl >= 2 else (
                system[:_SNIPPET_CHARS] + f" …(精简显示，共{len(system)}字，LLM_VERBOSE=2 看全文)"
            ),
            "user": user,
        })

    def _result(ok: bool, data, raw: str, usage: dict, reason: str) -> dict:
        payload = {
            "ok": ok,
            "data": data,
            "output_raw": raw,
            "duration_ms": int((time.monotonic() - started) * 1000),
            "usage": usage,
            "failure_reason": reason,
        }
        if lvl:
            resp = {
                "event": "response",
                "step": step,
                "ok": ok,
                "duration_ms": payload["duration_ms"],
                "failure_reason": reason,
                "total_tokens": (usage or {}).get("total_tokens"),
            }
            if lvl >= 2:
                resp["usage"] = usage
                resp["output_raw"] = raw
                resp["parsed"] = data
            elif ok:
                resp["parsed"] = data
            else:
                # 失败时原话才有调试价值：截断展示（全文已落 llm_call_log）
                resp["output_raw"] = (
                    raw[:_RAW_FAIL_CHARS] + f" …(共{len(raw)}字，全文见 llm_call_log)"
                    if raw else ""
                )
            _verbose_dump(resp)
        return payload

    try:
        content, usage = _call_once(client, system, user)
    except _AttemptError as e:
        return _result(False, None, e.raw, {}, e.reason)

    stripped = content.strip()
    if not stripped:
        return _result(False, None, content, usage, "refusal")
    if "{" not in stripped and any(m in stripped for m in _REFUSAL_MARKERS):
        # 无 JSON 结构且含拒答措辞 → 拒答（区别于有结构但解析失败的 invalid_json）
        return _result(False, None, content, usage, "refusal")
    obj = _extract_json(content)
    if obj is None:
        return _result(False, None, content, usage, "invalid_json")
    return _result(True, obj, content, usage, "")
