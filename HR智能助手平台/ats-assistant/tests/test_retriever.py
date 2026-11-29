"""检索层测试：RRF 融合顺序、top_k 截断、FakeRetriever、混合检索降级（不打真实 ES/Qdrant）"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.knowledge2.retriever import (  # noqa: E402
    FakeRetriever,
    HybridRetriever,
    rrf_fuse,
)
from backend.knowledge2.es_client import EsError  # noqa: E402
from backend.knowledge2.qdrant_client import QdrantError  # noqa: E402
from backend.llm.gateway import GatewayError  # noqa: E402

# 三个固定 chunk（同文档同版本不同片段），供融合/降级测试共用
C1 = {"text": "年假5天", "doc_key": "leave", "version_no": 2, "seq": 1, "ref": "leave#2"}
C2 = {"text": "年假10天", "doc_key": "leave", "version_no": 2, "seq": 2, "ref": "leave#2"}
C3 = {"text": "年假15天", "doc_key": "leave", "version_no": 2, "seq": 3, "ref": "leave#2"}


def _copies(*chunks):
    """每处独立拷贝，避免 rrf_fuse 里的 dict 修改串场"""
    return [dict(c) for c in chunks]


def test_rrf_fuse_manual_ranking():
    """手工算例：A=[1,2] B=[2,3] → seq2 双路相加最高，顺序 [2,1,3]

    分数：seq2 = 1/61+1/62，seq1 = 1/61，seq3 = 1/62（rank 从 1 起，k=60）
    """
    fused = rrf_fuse(_copies(C1, C2), _copies(C2, C3))
    assert [c["seq"] for c in fused] == [2, 1, 3]
    # 实现里 score 做了 round(…, 6)（评测可读），断言容差对齐该精度
    assert abs(fused[0]["score"] - (1 / 61 + 1 / 62)) < 1e-6
    assert abs(fused[1]["score"] - 1 / 61) < 1e-6
    assert abs(fused[2]["score"] - 1 / 62) < 1e-6


def test_rrf_fuse_single_side_keeps_order():
    """单路输入按原顺序输出（RRF 对单路就是名次倒数，不改变相对次序）"""
    fused = rrf_fuse(_copies(C2, C1), [])
    assert [c["seq"] for c in fused] == [2, 1]
    fused = rrf_fuse([], _copies(C3, C1))
    assert [c["seq"] for c in fused] == [3, 1]


def test_fake_retriever_returns_script_and_counts():
    """FakeRetriever：按脚本返回（拷贝）、计数、可注入异常"""
    fake = FakeRetriever(chunks=[C1, C2])
    session = object()
    out = fake.retrieve("年假怎么休", session)
    assert fake.calls == 1
    assert out == [C1, C2]
    out[0]["text"] = "被调用方修改"
    assert fake.chunks[0]["text"] == "年假5天", "返回的是拷贝，不能污染脚本"
    broken = FakeRetriever(error=EsError("ES 挂了"))
    try:
        broken.retrieve("q", session)
        raise AssertionError("应当原样抛出注入的异常")
    except EsError:
        pass


class OkEs:
    """测试假 ES：按脚本返回，记录调用"""

    calls = 0

    @staticmethod
    def es_enabled():
        return True

    @staticmethod
    def keyword_search(question, refs, top_k=10):
        OkEs.calls += 1
        assert refs == ["leave#2"], "必须按当前 active 版本 ref 过滤"
        return _copies(C1, C2)


class OkQdrant:
    calls = 0

    @staticmethod
    def qdrant_enabled():
        return True

    @staticmethod
    def search(vector, refs, top_k=10):
        OkQdrant.calls += 1
        assert refs == ["leave#2"]
        return _copies(C2, C3)


class DisabledEs:
    @staticmethod
    def es_enabled():
        return False


class DisabledQdrant:
    @staticmethod
    def qdrant_enabled():
        return False


class BrokenEs:
    @staticmethod
    def es_enabled():
        return True

    @staticmethod
    def keyword_search(question, refs, top_k=10):
        raise EsError("ES 超时")


class BrokenQdrant:
    @staticmethod
    def qdrant_enabled():
        return True

    @staticmethod
    def search(vector, refs, top_k=10):
        raise QdrantError("Qdrant 超时")


_VMAP = lambda session: {"leave": 2}  # noqa: E731  测试注入的版本口径（忽略 session）
_EMBED = lambda texts, session: [[0.1, 0.2, 0.3] for _ in texts]  # noqa: E731


def test_hybrid_fuses_both_routes():
    """双路正常 → RRF 融合（C2 双路命中排第一）"""
    r = HybridRetriever(embed_fn=_EMBED, version_map_fn=_VMAP,
                        es=OkEs, qdrant=OkQdrant, top_k=5)
    out = r.retrieve("年假怎么休", None)
    assert [c["seq"] for c in out] == [2, 1, 3]


def test_hybrid_degrades_when_es_down():
    """ES 挂 → 只用向量路，结果不丢（降级说明：另一路保底）"""
    r = HybridRetriever(embed_fn=_EMBED, version_map_fn=_VMAP,
                        es=BrokenEs, qdrant=OkQdrant, top_k=5)
    out = r.retrieve("年假怎么休", None)
    assert [c["seq"] for c in out] == [2, 3]


def test_hybrid_degrades_when_qdrant_down():
    """Qdrant 挂 → 只用 ES 路"""
    r = HybridRetriever(embed_fn=_EMBED, version_map_fn=_VMAP,
                        es=OkEs, qdrant=BrokenQdrant, top_k=5)
    out = r.retrieve("年假怎么休", None)
    assert [c["seq"] for c in out] == [1, 2]


def test_hybrid_zero_recall_when_both_down():
    """两路全挂 → 返回 []（上层走零召回拒答，检索只读不炸接口）"""
    r = HybridRetriever(embed_fn=_EMBED, version_map_fn=_VMAP,
                        es=BrokenEs, qdrant=BrokenQdrant, top_k=5)
    assert r.retrieve("年假怎么休", None) == []


def test_hybrid_skips_disabled_backends_without_requests():
    """ES/Qdrant 未配置（enabled=False）→ 直接跳过，不发请求不触网"""
    r = HybridRetriever(embed_fn=_EMBED, version_map_fn=_VMAP,
                        es=DisabledEs, qdrant=DisabledQdrant, top_k=5)
    assert r.retrieve("年假怎么休", None) == []


def test_hybrid_no_active_policy_means_zero_recall():
    """库里没有任何 active 政策 → 零召回（连 embed 都不调用）"""
    called = {"n": 0}

    def embed(texts, session):
        called["n"] += 1
        return [[0.1, 0.2, 0.3] for _ in texts]

    r = HybridRetriever(embed_fn=embed,
                        version_map_fn=lambda session: {},
                        es=OkEs, qdrant=OkQdrant, top_k=5)
    assert r.retrieve("年假怎么休", None) == []
    assert called["n"] == 0, "没有可用政策时不得浪费一次向量化"


def test_hybrid_top_k_truncates_fused_result():
    """QA_TOP_K（构造参数 top_k）控制融合后条数"""
    r = HybridRetriever(embed_fn=_EMBED, version_map_fn=_VMAP,
                        es=OkEs, qdrant=OkQdrant, top_k=1)
    out = r.retrieve("年假怎么休", None)
    assert len(out) == 1
    assert out[0]["seq"] == 2  # 融合第一名


def test_hybrid_embedding_not_configured_bubbles_up():
    """Embedding 未配置 → GatewayError 原样冒泡（不做半残降级，API 层转结构化错误）"""

    def embed(texts, session):
        raise GatewayError("Embedding 供应商未配置：请设置 LLM_PROVIDER_EMBED")

    r = HybridRetriever(embed_fn=embed, version_map_fn=_VMAP,
                        es=OkEs, qdrant=OkQdrant, top_k=5)
    try:
        r.retrieve("年假怎么休", None)
        raise AssertionError("GatewayError 应当冒泡")
    except GatewayError:
        pass
