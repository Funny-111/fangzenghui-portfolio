"""模型网关：所有 LLM / Embedding 调用的唯一出口

为什么单独设计网关（面试可讲）：
- 统一出口：业务代码永远不直接发 HTTP，换模型厂商/换模型只改环境变量，业务层零改动；
- 限流收敛：令牌桶在出口统一计数放行，多个调用方并发也不会把供应商配额打爆；
- 审计对齐：chat / embed 都从同一个门进出，llm_call_log 的 kind/step/model
  字段口径一致，一张表就能看全链路的调用次数与花费；
- 失败分类统一：timeout / auth_error 等口径在这里判定一次，上层重试与降级直接复用。
"""
from __future__ import annotations

import os
import threading
import time
from typing import TYPE_CHECKING, Optional

import requests

from ..config import get_config
from .log import INPUT_SUMMARY_LIMIT, log_call
from .parsing import _AttemptError, _classify_exception

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from .client import LLMClient

# 单次请求超时（秒），与 client.py 保持一致
_TIMEOUT_SECONDS = 30

# 供应商配置的环境变量命名规约（<NAME> 统一不区分大小写）：
#   LLM_PROVIDER_<NAME>_BASE_URL / LLM_PROVIDER_<NAME>_API_KEY / LLM_PROVIDER_<NAME>_MODEL
#   LLM_PROVIDER_CHAT  → chat 调用用哪个供应商（值为 <NAME>）；未配置则回退 client.py 默认行为
#   LLM_PROVIDER_EMBED → embedding 调用用哪个供应商（值为 <NAME>）；未配置则报“未配置”错


class GatewayError(RuntimeError):
    """网关配置类错误（供应商未配置/配置不完整），调用方应当显式处理"""


def load_providers() -> dict[str, dict]:
    """扫描环境变量，收集所有 LLM_PROVIDER_<NAME>_* 三件套，汇总成供应商注册表

    返回形如 {"deepseek": {"base_url": ..., "api_key": ..., "model": ...}} 的 dict；
    供应商名统一转小写（LLM_PROVIDER_DeepSeek_* 与 LLM_PROVIDER_DEEPSEEK_* 等价）。
    """
    prefix = "LLM_PROVIDER_"
    suffix = "_BASE_URL"
    names: set[str] = set()
    for key in os.environ:
        # 只认以 _BASE_URL 结尾的键，天然排除 LLM_PROVIDER_CHAT/EMBED 这类选择器
        if key.startswith(prefix) and key.endswith(suffix):
            name = key[len(prefix):-len(suffix)].lower()
            if name:
                names.add(name)
    providers: dict[str, dict] = {}
    for name in sorted(names):
        upper = name.upper()
        providers[name] = {
            "base_url": get_config(f"LLM_PROVIDER_{upper}_BASE_URL").strip(),
            "api_key": get_config(f"LLM_PROVIDER_{upper}_API_KEY").strip(),
            "model": get_config(f"LLM_PROVIDER_{upper}_MODEL").strip(),
        }
    return providers


# import 时刻的注册表快照（仅作调试/自省用；运行时请用 load_providers() 实时读取，
# 这样改了环境变量不用重启进程也能切换供应商）
PROVIDERS: dict[str, dict] = load_providers()


class TokenBucket:
    """令牌桶限流器（线程安全）：rpm 个请求/分钟，桶容量 burst

    - rpm=0 表示不限流：acquire / try_acquire 立即通过
    - 桶初始装满 burst 个令牌，允许突发；之后按 rpm/60 每秒匀速补充
    - burst 不传时默认 1，即严格匀速放行（最保守，不会瞬间打爆配额）
    """

    def __init__(self, rpm: float, burst: float | None = None):
        rpm = max(0.0, float(rpm or 0))
        self.enabled = rpm > 0            # 限流开关：rpm=0 → 不限流
        self.rate = rpm / 60.0            # 每秒补充的令牌数
        # 容量至少 1：容量小于 1 会导致永远攒不出一个令牌（acquire 死等）
        self.capacity = max(1.0, float(burst)) if burst and burst > 0 else 1.0
        self.tokens = self.capacity       # 当前令牌数，初始满桶
        self._updated = time.monotonic()  # 上次补充令牌的时刻
        self._lock = threading.Lock()     # 保护 tokens/_updated 的并发读写

    def _refill(self, now: float) -> None:
        """按流逝时间补充令牌（必须在持有锁时调用）"""
        elapsed = max(0.0, now - self._updated)
        self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)
        self._updated = now

    def try_acquire(self) -> float:
        """非阻塞取 1 个令牌：拿到返回 0.0；没拿到返回“还需等待的秒数”"""
        if not self.enabled:
            return 0.0  # 不限流：直接放行
        with self._lock:
            now = time.monotonic()
            self._refill(now)
            if self.tokens >= 1.0:
                self.tokens -= 1.0
                return 0.0
            # 桶空：按补充速率算出攒够 1 个令牌还要多久
            return (1.0 - self.tokens) / self.rate

    def acquire(self, timeout: float | None = None) -> bool:
        """阻塞取 1 个令牌：拿到返回 True；最多等 timeout 秒（None=一直等到拿到）"""
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            wait = self.try_acquire()
            if wait <= 0.0:
                return True
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    return False  # 等不起：是否算失败由调用方决定
                wait = min(wait, remaining)
            time.sleep(wait)


def _bucket_from_config() -> TokenBucket:
    """按环境变量创建限流桶：LLM_RATE_LIMIT_RPM（次/分钟，默认 0=不限流）"""
    raw = get_config("LLM_RATE_LIMIT_RPM", "0").strip()
    try:
        rpm = float(raw) if raw else 0.0
    except ValueError:
        rpm = 0.0  # 配置写坏时不拦业务，等价于不限流
    return TokenBucket(rpm)


def _default_chat_client():
    """按旧式 OPENAI_* 配置构造默认 chat 客户端（三件套不齐返回 None）

    为什么需要：gateway 是所有 LLM 调用的唯一出口，但部分调用方（cs_graph /
    qa_graph 的图节点）不会传入 client——若只认 LLM_PROVIDER_CHAT 选择器，
    这类调用方在旧式配置的部署里会永远降级规则。出口处兜底一次，
    旧配置部署也能走真实 LLM。
    """
    from .client import LLMClient  # 惰性导入：client.py 模块级 import gateway，避免循环

    base_url = get_config("OPENAI_BASE_URL").strip()
    api_key = get_config("OPENAI_API_KEY").strip()
    model = get_config("OPENAI_MODEL").strip()
    if not (base_url and api_key and model):
        return None
    return LLMClient(base_url, api_key, model)


class Gateway:
    """模型网关实例：chat / embed 统一出口（选供应商 → 限流 → 发请求）

    bucket / providers 参数仅供测试注入；生产代码请用 get_gateway() 单例。
    """

    def __init__(
        self,
        bucket: TokenBucket | None = None,
        providers: dict[str, dict] | None = None,
    ):
        self.bucket = bucket if bucket is not None else _bucket_from_config()
        self._providers = providers  # None = 每次实时读环境变量

    def _providers_map(self) -> dict[str, dict]:
        """供应商注册表：显式注入优先，否则实时读环境变量（支持不改代码热切换）"""
        return self._providers if self._providers is not None else load_providers()

    def _resolve(self, kind: str) -> Optional[dict]:
        """按 kind（'chat'/'embed'）选出供应商配置；未配置返回 None

        - kind='chat'  读 LLM_PROVIDER_CHAT；未配置 → None（调用方回退默认 client）
        - kind='embed' 读 LLM_PROVIDER_EMBED；未配置 → None（embed 视为未配置报错）
        - 配置了名字但三件套不全 → GatewayError：配置写错要响亮地失败，不能悄悄回退
        """
        env_key = f"LLM_PROVIDER_{kind.upper()}"
        name = get_config(env_key).strip()
        if not name:
            return None
        cfg = dict(self._providers_map().get(name.lower()) or {})
        if not (cfg.get("base_url") and cfg.get("api_key") and cfg.get("model")):
            raise GatewayError(
                f"{env_key}={name} 指向的供应商配置不完整："
                f"请设置 LLM_PROVIDER_{name.upper()}_BASE_URL / _API_KEY / _MODEL 三项"
            )
        return cfg

    # ---------- chat：文本对话（client._call_once 经此转发） ----------

    def chat(
        self,
        step: str,
        system: str,
        user: str,
        client: Optional["LLMClient"] = None,
    ) -> tuple[str, dict]:
        """单次 chat/completions 调用，返回 (content, usage)

        - LLM_PROVIDER_CHAT 已配置 → 走该供应商；未配置 → 回退传入的 client
          （保持 client.py 原有默认行为：client 不可用直接失败不发请求）
        - step 为调用步骤名（如 resume_screening），用于限流定位与后续审计扩展
        - 传输层失败抛 _AttemptError（已分类），上层重试逻辑不变
        """
        cfg = self._resolve("chat")
        if cfg is None:
            # 回退路径：调用方传了 client 用调用方的；没传则按旧式 OPENAI_* 配置
            # 构造默认客户端（都没有才算不可用，保持"未配置明确失败"口径）
            if client is None:
                client = _default_chat_client()
            if client is None or not getattr(client, "available", False):
                raise _AttemptError("other", "")
            cfg = {
                "base_url": client.base_url,
                "api_key": client.api_key,
                "model": client.model,
                "timeout": client.timeout,
            }
        url = f"{cfg['base_url'].rstrip('/')}/chat/completions"
        payload = {
            "model": cfg["model"],
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
        }
        headers = {
            "Authorization": f"Bearer {cfg['api_key']}",
            "Content-Type": "application/json",
        }
        self.bucket.acquire()  # 限流：一次调用消耗一个令牌（不限流时立即通过）
        try:
            resp = requests.post(
                url,
                json=payload,
                headers=headers,
                timeout=cfg.get("timeout") or _TIMEOUT_SECONDS,
            )
            resp.raise_for_status()
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
            usage = data.get("usage") or {}
        except Exception as exc:  # noqa: BLE001 — 统一分类后重抛，与 client.py 口径一致
            reason = _classify_exception(exc)
            raise _AttemptError(reason, f"[{reason}] {exc}") from exc
        return content or "", usage

    # ---------- embed：文本向量化（OpenAI 兼容 /v1/embeddings 端点） ----------

    def embed(
        self,
        texts: list[str],
        *,
        step: str = "embed",
        conn: Optional["Session"] = None,
        trace_id: str = "",
        candidate_id: Optional[int] = None,
        job_id: Optional[int] = None,
    ) -> list[list[float]]:
        """批量文本向量化，返回与 texts 顺序一致的向量列表

        - LLM_PROVIDER_EMBED 未配置 → GatewayError（明确的“未配置”错误，不发请求）
        - 传入 conn 时写一行 llm_call_log（kind='embed'，step 由调用方传，
          token_usage 尽力记录——供应商不返回 usage 则留空）
        - 传输层失败抛 _AttemptError（已分类），同样会落一条 failure 日志
        """
        if not texts:
            return []  # 空输入直接返回，避免无意义的网络调用与日志
        started = time.monotonic()
        cfg = self._resolve("embed")
        if cfg is None:
            raise GatewayError(
                "Embedding 供应商未配置：请设置 LLM_PROVIDER_EMBED，"
                "以及对应的 LLM_PROVIDER_<NAME>_BASE_URL / _API_KEY / _MODEL"
            )
        # 审计摘要：每条文本截断拼接（向量本身不落库，只在 output_raw 记条数与维度）
        input_summary = "\n".join(
            f"[{i}] {t[:200]}" for i, t in enumerate(texts[:10])
        )[:INPUT_SUMMARY_LIMIT]
        url = f"{cfg['base_url'].rstrip('/')}/embeddings"
        payload = {"model": cfg["model"], "input": texts}
        headers = {
            "Authorization": f"Bearer {cfg['api_key']}",
            "Content-Type": "application/json",
        }
        self.bucket.acquire()  # 限流：一次调用消耗一个令牌
        try:
            resp = requests.post(
                url,
                json=payload,
                headers=headers,
                timeout=cfg.get("timeout") or _TIMEOUT_SECONDS,
            )
            resp.raise_for_status()
            data = resp.json()
            # 按 index 排序，保证返回向量与传入 texts 一一对应
            items = sorted(data.get("data") or [], key=lambda x: x.get("index", 0))
            vectors = [list(item["embedding"]) for item in items]
            usage = data.get("usage") or {}
        except Exception as exc:  # noqa: BLE001 — 统一分类后重抛
            reason = _classify_exception(exc)
            err = _AttemptError(reason, f"[{reason}] {exc}")
            self._log_embed(
                conn, step=step, model=cfg["model"], status="failure",
                failure_reason=reason, output_raw=err.raw,
                input_summary=input_summary, started=started, usage={},
                trace_id=trace_id, candidate_id=candidate_id, job_id=job_id,
            )
            raise err from exc
        self._log_embed(
            conn, step=step, model=cfg["model"], status="success",
            failure_reason="",
            output_raw=(
                f"[embed] {len(vectors)} 条向量，"
                f"维度 {len(vectors[0]) if vectors else 0}"
            ),
            input_summary=input_summary, started=started, usage=usage,
            trace_id=trace_id, candidate_id=candidate_id, job_id=job_id,
        )
        return vectors

    def _log_embed(
        self,
        conn: Optional["Session"],
        *,
        step: str,
        model: str,
        status: str,
        failure_reason: str,
        output_raw: str,
        input_summary: str,
        started: float,
        usage: dict,
        trace_id: str,
        candidate_id: Optional[int],
        job_id: Optional[int],
    ) -> None:
        """把一次 embedding 调用写进 llm_call_log（conn 未传则跳过落库，方便单测）"""
        if conn is None:
            return
        log_call(
            conn,
            step=step,
            model=model,
            kind="embed",
            input_summary=input_summary,
            output_raw=output_raw,
            duration_ms=int((time.monotonic() - started) * 1000),
            status=status,
            failure_reason=failure_reason,
            retry_count=1,
            candidate_id=candidate_id,
            job_id=job_id,
            token_usage=usage or "",
            trace_id=trace_id,
        )


# 进程级单例：令牌桶必须全进程共享才有限流效果
_gateway: Optional[Gateway] = None
_gateway_lock = threading.Lock()


def get_gateway() -> Gateway:
    """取进程级网关单例（首次调用时按环境变量创建限流桶）"""
    global _gateway
    with _gateway_lock:
        if _gateway is None:
            _gateway = Gateway()
        return _gateway
