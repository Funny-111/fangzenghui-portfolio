"""政策检索抽象 + 混合检索（ES 关键词 + Qdrant 向量 → RRF 融合）

为什么是「混合检索」而不是单路：
- 只有关键词（ES）：员工问「年假能休几天」，文档写「带薪年休假天数」——
  词面不一致就召回不了；
- 只有向量（Qdrant）：政策编号、专有名词等「必须字面命中」的查询，向量
  相似度反而不稳（数字与缩写对 embedding 是噪音）；
- 两路各取 top10，用 RRF（Reciprocal Rank Fusion，k=60）按「名次倒数」融合
  取 top5：只看名次不看原始分，ES 的 BM25 分和余弦相似度没有可比性，
  RRF 天然免调权重，是业界混合检索的默认做法。

依赖注入（es / qdrant / embed_fn / version_map_fn 全部可替换）：
- 生产用 es_client / qdrant_client 模块 + gateway.embed；
- 测试注入假实现，不打真实网络（与模块一 FakeLLM 同思路）。

降级行为（重要约定）：
- ES 失败（未配置/超时/挂了）→ 只用向量路；
- Qdrant 失败 → 只用 ES 路；
- 两路都失败 → 返回 []，上层 qa_graph 走「零召回拒答」——检索只读、
  失败不该炸接口，宁可少答也不答错；
- Embedding 未配置 → GatewayError 原样向上抛（本模块的核心能力之一，
  不做半残降级），API 层转结构化错误。
"""
from __future__ import annotations

import logging
from typing import Callable, Optional, Protocol

from ..config import get_config
from . import es_client, policy, qdrant_client
from .es_client import EsError
from .qdrant_client import QdrantError

logger = logging.getLogger(__name__)

# RRF 融合常数（论文默认值，两路名次倒数求和）
RRF_K = 60
# 每路召回条数（融合前）：top10+top10 → 融合后取 top5
_PER_ROUTE_TOP_K = 10


def default_top_k() -> int:
    """融合后返回条数，环境变量 QA_TOP_K 控制，默认 5"""
    raw = get_config("QA_TOP_K", "5").strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return 5


def rrf_fuse(list_a: list[dict], list_b: list[dict], k: int = RRF_K) -> list[dict]:
    """RRF 融合两路召回：score = Σ 1/(k + rank)，rank 从 1 开始

    同一 chunk（唯一键 doc_key#version_no#seq）出现在两路 → 分数相加、
    保留先出现的那条信息；融合结果按分数降序。
    """
    scores: dict[str, float] = {}
    order: dict[str, dict] = {}  # 唯一键 → chunk dict（保先出现）
    for hits in (list_a, list_b):
        for rank, h in enumerate(hits, start=1):
            key = f"{h['doc_key']}#{h['version_no']}#{h['seq']}"
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
            order.setdefault(key, h)
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    out: list[dict] = []
    for key, score in ranked:
        chunk = dict(order[key])
        chunk["score"] = round(score, 6)  # RRF 分数（评测可看，回答不用）
        out.append(chunk)
    return out


class Retriever(Protocol):
    """检索器抽象：qa_graph 只依赖这个协议（依赖倒置，测试可替换）"""

    def retrieve(self, question: str, session) -> list[dict]:
        """返回 [{text, doc_key, version_no, seq, ref, score}]，按相关度降序"""
        ...


class HybridRetriever:
    """ES keyword + Qdrant ANN 双路召回 → RRF 融合（生产检索器）"""

    def __init__(
        self,
        embed_fn: Optional[Callable] = None,
        version_map_fn: Optional[Callable] = None,
        es=None,
        qdrant=None,
        top_k: Optional[int] = None,
    ):
        # embed_fn(texts, session) -> [[float]]：向量化问题（GatewayError 向上抛）
        self._embed_fn = embed_fn
        # version_map_fn(session) -> {doc_key: version_no}：当前 active 版本口径
        self._version_map_fn = version_map_fn
        self._es = es if es is not None else es_client
        self._qdrant = qdrant if qdrant is not None else qdrant_client
        self.top_k = top_k if top_k is not None else default_top_k()

    # ---- 两路召回（各自吞掉本路故障，保住另一路） ----

    def _keyword_hits(self, question: str, refs: list[str]) -> Optional[list[dict]]:
        """ES 关键词路；ES 未配置返回 None（跳过），请求失败返回 None（降级）"""
        if not getattr(self._es, "es_enabled", lambda: True)():
            return None
        try:
            return self._es.keyword_search(question, refs, top_k=_PER_ROUTE_TOP_K)
        except EsError as exc:
            logger.warning("ES 关键词路不可用，降级只用向量路：%s", exc)
            return None

    def _vector_hits(self, question: str, refs: list[str], session) -> Optional[list[dict]]:
        """Qdrant 向量路；未配置返回 None（跳过），请求失败返回 None（降级）

        Embedding 未配置的 GatewayError 不在这里吞——那是「能力缺失」不是
        「服务抖动」，必须向上抛给 API 层报结构化错误。
        """
        if not getattr(self._qdrant, "qdrant_enabled", lambda: True)():
            return None
        if self._embed_fn is None:
            raise RuntimeError("HybridRetriever 缺少 embed_fn，无法生成查询向量")
        vector = self._embed_fn([question], session)[0]
        try:
            return self._qdrant.search(vector, refs, top_k=_PER_ROUTE_TOP_K)
        except QdrantError as exc:
            logger.warning("Qdrant 向量路不可用，降级只用 ES 路：%s", exc)
            return None

    def retrieve(self, question: str, session) -> list[dict]:
        """双路召回 + RRF 融合取 top_k；结果带 chunk 原文与 doc_key/version"""
        if self._version_map_fn is None:
            version_map = policy.version_map(session)
        else:
            version_map = self._version_map_fn(session)
        # 只在「当前 active 版本」里召回：旧版本/孤儿索引数据天然被排除
        refs = [f"{k}#{v}" for k, v in sorted(version_map.items())]
        if not refs:
            return []  # 库里没有任何可用政策 → 零召回，上层拒答

        kw_hits = self._keyword_hits(question, refs)
        vec_hits = self._vector_hits(question, refs, session)
        if kw_hits is None and vec_hits is None:
            return []  # 两路都不可用 → 零召回 → 上层拒答（宁可少答不答错）
        fused = rrf_fuse(kw_hits or [], vec_hits or [])
        return fused[: self.top_k]


class FakeRetriever:
    """测试替身：按脚本返回固定 chunk；可注入异常模拟检索故障

    chunks 每条至少含 text/doc_key/version_no/seq；retrieve 时浅拷贝返回
    （graph 节点会往里补 score 字段，不能污染脚本原数据）。
    """

    def __init__(self, chunks: Optional[list[dict]] = None, error: Optional[Exception] = None):
        self.chunks = [dict(c) for c in (chunks or [])]
        self.error = error
        self.calls = 0
        self.last_question = ""

    def retrieve(self, question: str, session) -> list[dict]:
        self.calls += 1
        self.last_question = question
        if self.error is not None:
            raise self.error
        return [dict(c) for c in self.chunks]
