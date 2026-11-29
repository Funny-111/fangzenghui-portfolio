"""Elasticsearch REST 直调客户端（requests 实现，不引入官方 SDK）

为什么用 requests 直调而不是 elasticsearch-py：
- 项目依赖极简主义（requirements.txt 一共 6 个包），为一个索引操作引入
  一整套官方 SDK（还拖 elastic-transport）性价比太低；
- 这里只用「建索引 / bulk 写入 / match 搜索 / delete_by_query」四个动作，
  REST API 一层薄封装足够，出错信息反而更直白。

环境变量（backend/config.get_config 统一读取）：
- ES_URL           集群地址（如 http://localhost:9200）；留空 = ES 未启用
- ES_POLICY_INDEX  政策索引名，默认 policy_docs

降级约定（检索层对 ES 故障的态度）：
- ES 未配置或请求失败 → 上层 HybridRetriever 捕获 EsError 后跳过关键词路，
  只用向量路；两边都不可用 → 零召回 → 拒答。ES 是「锦上添花」不是「必需品」。
"""
from __future__ import annotations

import json

import requests

from ..config import get_config

# 单次请求超时（秒）：检索在问答链路的同步路径上，必须快速失败
_TIMEOUT_SECONDS = 5


class EsError(RuntimeError):
    """ES 请求失败（连接/超时/HTTP 错误），调用方按「ES 不可用」降级处理"""


def es_url() -> str:
    """集群地址（去尾部斜杠）；未配置返回空串"""
    return get_config("ES_URL").strip().rstrip("/")


def es_index() -> str:
    """政策索引名（默认 policy_docs）"""
    return get_config("ES_POLICY_INDEX", "policy_docs").strip() or "policy_docs"


def es_enabled() -> bool:
    """是否配置了 ES_URL（未配置时上层直接跳过关键词路，不发请求）"""
    return bool(es_url())


def _request(method: str, path: str, payload=None, raw_body: str | None = None,
             content_type: str = "application/json", timeout: int = _TIMEOUT_SECONDS) -> dict:
    """发一次 ES REST 请求并解析 JSON 响应；任何失败统一抛 EsError"""
    url = f"{es_url()}{path}"
    try:
        if raw_body is not None:
            resp = requests.request(method, url, data=raw_body.encode("utf-8"),
                                    headers={"Content-Type": content_type}, timeout=timeout)
        else:
            resp = requests.request(method, url, json=payload, timeout=timeout)
        resp.raise_for_status()
        return resp.json()
    except requests.RequestException as exc:
        raise EsError(f"ES 请求失败 [{method} {path}]：{exc}") from exc
    except (ValueError, KeyError) as exc:
        raise EsError(f"ES 响应解析失败 [{method} {path}]：{exc}") from exc


def _mapping(analyzer: str, search_analyzer: str | None = None) -> dict:
    """索引 mapping：text 字段分词，doc_key/version/seq/ref 用 keyword 精确过滤"""
    text_field: dict = {"type": "text", "analyzer": analyzer}
    if search_analyzer:
        text_field["search_analyzer"] = search_analyzer
    return {
        "mappings": {
            "properties": {
                "text": text_field,
                "doc_key": {"type": "keyword"},
                "version_no": {"type": "integer"},
                "seq": {"type": "integer"},
                # 复合键 doc_key#version_no：检索时按「当前 active 版本」过滤，
                # 索引里的旧版本/孤儿数据永远不会被召回
                "ref": {"type": "keyword"},
            }
        }
    }


def ensure_index() -> None:
    """确保政策索引存在（幂等）。优先 IK 中文分词；集群没装 IK 插件时回退 standard

    回退动机：IK 是插件，运维忘了装不应该让整个政策模块起不来——分词质量
    下降（standard 按字切）但关键词检索功能仍在。
    """
    try:
        _request("GET", f"/{es_index()}")
        return  # 索引已存在，什么都不做
    except EsError:
        pass  # 404 → 继续创建
    try:
        _request("PUT", f"/{es_index()}", _mapping("ik_max_word", "ik_smart"))
    except EsError:
        # 典型原因：集群未安装 IK 插件（ES 报 unknown tokenizer），回退 standard
        _request("PUT", f"/{es_index()}", _mapping("standard"))


def index_chunks(rows: list[dict]) -> None:
    """批量写入分块（bulk NDJSON，一次请求全量提交）

    rows 每条：{"doc_key", "version_no", "seq", "text"}；
    _id 固定为 doc_key#version#seq → 重复 ingest 同版本是幂等覆盖，不产生重复文档。
    """
    if not rows:
        return
    lines: list[str] = []
    idx = es_index()
    for r in rows:
        _id = f"{r['doc_key']}#{r['version_no']}#{r['seq']}"
        lines.append(json.dumps({"index": {"_index": idx, "_id": _id}}, ensure_ascii=False))
        lines.append(json.dumps(r, ensure_ascii=False))
    _request("POST", "/_bulk", raw_body="\n".join(lines) + "\n",
             content_type="application/x-ndjson")


def delete_doc_key(doc_key: str, exclude_ref: str | None = None) -> None:
    """按 doc_key 删除索引数据；exclude_ref 传当前要启用的版本 ref 时只清旧版本

    ingest 在写新版本数据「之前」调用（此时新版本还没进索引，全删最干净）；
    exclude_ref 参数用于万一需要「保留当前版本只清历史」的运维场景。
    """
    query: dict = {"bool": {"must": [{"term": {"doc_key": doc_key}}]}}
    if exclude_ref:
        query["bool"]["must_not"] = [{"term": {"ref": exclude_ref}}]
    _request("POST", f"/{es_index()}/_delete_by_query?conflicts=proceed",
             {"query": query})


def keyword_search(question: str, refs: list[str], top_k: int = 10) -> list[dict]:
    """关键词检索：match 打分 + 仅在指定 ref（当前 active 版本）里召回

    返回统一结构（与 Qdrant 路一致），供 RRF 融合：
    [{"text", "doc_key", "version_no", "seq", "ref"}]，按相关性从高到低。
    refs 为空（库里没有可用政策版本）→ 直接返回空，不发请求。
    """
    if not refs:
        return []
    body = {
        "size": int(top_k),
        "query": {
            "bool": {
                "must": [{"match": {"text": {"query": question}}}],
                "filter": [{"terms": {"ref": refs}}],
            }
        },
        "_source": ["text", "doc_key", "version_no", "seq", "ref"],
    }
    data = _request("POST", f"/{es_index()}/_search", body)
    hits = []
    for h in data.get("hits", {}).get("hits", []):
        src = h.get("_source") or {}
        hits.append({
            "text": str(src.get("text", "")),
            "doc_key": str(src.get("doc_key", "")),
            "version_no": int(src.get("version_no", 0)),
            "seq": int(src.get("seq", 0)),
            "ref": str(src.get("ref", "")),
        })
    return hits
