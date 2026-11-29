"""问答缓存：命中直接返回，省一次 LLM 调用（费用与延迟双赢）

缓存键设计（为什么必须混入政策版本号）：
    key = sha256( 规范化问题 + "|" + "doc_key1:v1&doc_key2:v2..." )

- 只用问题做键不行：HR 更新政策后，旧答案还在缓存里 → 员工拿到过期口径；
- 把「全部 active 文档的 doc_key→version_no 组合」一起 hash 进键 →
  任何一个文档上传新版本，旧键的 hash 自然对不上新键 → 旧缓存永远不会再
  被命中（「版本失效」），无需遍历清理；
- 进程级内存缓存即可（单 worker 部署，与本项目 SSE 注册表同口径），
  重启即清空，不引入额外存储。

TTL：QA_CACHE_TTL 秒（默认 1800，0=不过期）——版本失效是主机制，
TTL 只是兜底防「长期没人传新政策、答案话术迭代了旧缓存还在」。
"""
from __future__ import annotations

import hashlib
import re
import threading
import time

from ..config import get_config

# 问题规范化：合并全部空白为单个空格——「年假 怎么休」与「年假怎么休」同键
_WS_RE = re.compile(r"\s+")


def normalize_question(question: str) -> str:
    """问题归一化：去首尾 + 空白合并（中文问题不受大小写影响，无需 lower）"""
    return _WS_RE.sub(" ", (question or "").strip())


def build_key(question: str, version_map: dict[str, int]) -> str:
    """缓存键 = sha256(规范化问题 + 政策版本组合)"""
    parts = "&".join(f"{k}:{v}" for k, v in sorted(version_map.items()))
    payload = f"{normalize_question(question)}|{parts}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _default_ttl() -> float:
    """QA_CACHE_TTL 秒，默认 1800；0 或负数 = 永不过期"""
    raw = get_config("QA_CACHE_TTL", "1800").strip()
    try:
        return float(raw)
    except ValueError:
        return 1800.0


class QaCache:
    """进程级内存缓存（线程安全）：get / put / clear

    ttl 参数仅供测试注入短过期；生产走 _default_ttl() 环境变量口径。
    """

    def __init__(self, ttl: float | None = None):
        self.ttl = float(ttl) if ttl is not None else _default_ttl()
        self._store: dict[str, tuple[float, dict]] = {}  # key -> (写入时刻, 值)
        self._lock = threading.Lock()

    def get(self, key: str) -> dict | None:
        """命中返回缓存值（不改动内部对象，调用方可安全修改副本外的字段）；
        过期/不存在返回 None"""
        with self._lock:
            item = self._store.get(key)
            if item is None:
                return None
            saved_at, value = item
            if self.ttl > 0 and (time.monotonic() - saved_at) > self.ttl:
                del self._store[key]  # 惰性过期：读到才删，省一个定时器线程
                return None
            return value

    def put(self, key: str, value: dict) -> None:
        """写入/覆盖一个缓存值（浅拷贝存入，避免外部后续修改污染缓存）"""
        with self._lock:
            self._store[key] = (time.monotonic(), dict(value))

    def clear(self) -> None:
        """清空全部缓存（ingest 新版本后调用：版本号变了旧键本就不会命中，
        这里是主动释放内存，不让旧键占着）"""
        with self._lock:
            self._store.clear()


# 进程级单例：与 gateway 同款「首用创建 + 锁保护」模式
_cache: QaCache | None = None
_cache_lock = threading.Lock()


def get_cache() -> QaCache:
    """取进程级缓存单例"""
    global _cache
    with _cache_lock:
        if _cache is None:
            _cache = QaCache()
        return _cache
