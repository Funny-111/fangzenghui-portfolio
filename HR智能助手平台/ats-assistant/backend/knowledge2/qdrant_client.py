"""Qdrant 向量库 REST 直调客户端（requests 实现，不引入官方 SDK）

为什么用 requests 直调而不是 qdrant-client：
- 同 es_client：只用「建集合 / upsert / ANN 搜索」三个动作，REST 薄封装足够；
- 官方 SDK 依赖 grpcio 等重依赖，违背项目极简依赖原则。

环境变量（backend/config.get_config 统一读取）：
- QDRANT_URL       服务地址（如 http://localhost:6333）；留空 = Qdrant 未启用
- QDRANT_COLLECTION 集合名，默认 policy_chunks

降级约定（检索层对 Qdrant 故障的态度）：
- Qdrant 未配置或请求失败 → 上层 HybridRetriever 捕获 QdrantError 后跳过
  向量路，只用 ES 关键词路；两边都不可用 → 零召回 → 拒答。
"""
from __future__ import annotations

import hashlib

import requests

from ..config import get_config

# 单次请求超时（秒）：与 es_client 对齐，检索同步路径必须快速失败
_TIMEOUT_SECONDS = 5


class QdrantError(RuntimeError):
    """Qdrant 请求失败（连接/超时/HTTP 错误），调用方按「Qdrant 不可用」降级处理"""


def qdrant_url() -> str:
    """服务地址（去尾部斜杠）；未配置返回空串"""
    return get_config("QDRANT_URL").strip().rstrip("/")


def qdrant_collection() -> str:
    """集合名（默认 policy_chunks）"""
    return get_config("QDRANT_COLLECTION", "policy_chunks").strip() or "policy_chunks"


def qdrant_enabled() -> bool:
    """是否配置了 QDRANT_URL（未配置时上层直接跳过向量路，不发请求）"""
    return bool(qdrant_url())


def _request(method: str, path: str, payload=None, timeout: int = _TIMEOUT_SECONDS) -> dict:
    """发一次 Qdrant REST 请求并解析 JSON 响应；任何失败统一抛 QdrantError"""
    url = f"{qdrant_url()}{path}"
    try:
        resp = requests.request(method, url, json=payload, timeout=timeout)
        resp.raise_for_status()
        return resp.json()
    except requests.RequestException as exc:
        raise QdrantError(f"Qdrant 请求失败 [{method} {path}]：{exc}") from exc
    except (ValueError, KeyError) as exc:
        raise QdrantError(f"Qdrant 响应解析失败 [{method} {path}]：{exc}") from exc


def point_id(doc_key: str, version_no: int, seq: int) -> int:
    """chunk → Qdrant 点 id（无符号 63 位整数）

    Qdrant 的点 id 只接受无符号整数或 UUID；用 sha256 复合键前 15 位十六进制
    转整数，同 chunk 的 id 稳定不变 → 重复 ingest 幂等覆盖。
    """
    digest = hashlib.sha256(f"{doc_key}#{version_no}#{seq}".encode("utf-8")).hexdigest()
    return int(digest[:15], 16)


def ensure_collection(dim: int) -> None:
    """确保集合存在（幂等）：COSINE 距离 + 传入向量维度

    维度由第一次 ingest 的 embedding 结果决定（不同厂商 embedding 维度不同，
    不能写死）；集合已存在时不校验维度——换维度需要重建集合，属于运维决策，
    代码不擅自删数据。
    """
    name = qdrant_collection()
    try:
        _request("GET", f"/collections/{name}")
        return  # 已存在
    except QdrantError:
        pass  # 不存在 → 继续创建
    _request("PUT", f"/collections/{name}",
             {"vectors": {"size": int(dim), "distance": "Cosine"}})


def upsert_points(points: list[dict]) -> None:
    """批量写入向量点（wait=true：返回即落盘，失败立刻暴露给 ingest）

    points 每条：{"id", "vector", "payload"}，payload 含
    doc_id / seq / doc_key / version_no / ref / text。
    """
    if not points:
        return
    _request("PUT", f"/collections/{qdrant_collection()}/points?wait=true",
             {"points": points})


def search(vector: list[float], refs: list[str], top_k: int = 10) -> list[dict]:
    """ANN 检索：只在指定 ref（当前 active 版本）里召回，余弦相似度从高到低

    refs 过滤用 should（OR）：任意一个 ref 命中即算过滤通过。
    refs 为空（库里没有可用政策版本）→ 直接返回空，不发请求。
    """
    if not refs:
        return []
    body = {
        "vector": vector,
        "limit": int(top_k),
        "with_payload": True,
        "filter": {
            "should": [{"key": "ref", "match": {"value": r}} for r in refs]
        },
    }
    data = _request("POST", f"/collections/{qdrant_collection()}/points/search", body)
    hits = []
    for h in data.get("result") or []:
        payload = h.get("payload") or {}
        hits.append({
            "text": str(payload.get("text", "")),
            "doc_key": str(payload.get("doc_key", "")),
            "version_no": int(payload.get("version_no", 0)),
            "seq": int(payload.get("seq", 0)),
            "ref": str(payload.get("ref", "")),
        })
    return hits
