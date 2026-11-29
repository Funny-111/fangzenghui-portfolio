"""政策入库编排：markdown → 分块 → 向量化 → 写 ES/Qdrant → 本地提交

事务顺序为什么是「本地 flush → 写外部索引 → 再 commit」（新手重点看）：
1. 分块 + embed（Embedding 未配置 → GatewayError 冒泡，一切未发生）；
2. 本地「预备」：新版本行 + 分块 add + flush（不提交）——flush 后才能拿到
   自增 doc_id 与真实 version_no，而 ES/Qdrant 的每条数据必须带这两个字段；
3. 写 ES（先清旧版本数据再 bulk 新数据）→ 失败 EsError 冒泡 → session
   rollback，本地一行未提交，旧版本政策照常服务，重传即可；
4. 写 Qdrant（点 id 幂等覆盖）→ 失败 QdrantError 冒泡，同上 rollback；
5. session commit —— 只有索引两路都写成功，新版本才真正生效；
6. 清空问答缓存（版本号已变化，旧缓存键自然失效，这里顺带释放内存）。

极端情况兜底：索引写成功但本地 commit 失败 → 索引里多出「孤儿版本」数据，
但检索永远按「本地 active 版本 ref」过滤，孤儿数据不会被召回，安全。
"""
from __future__ import annotations

import re
from typing import Optional

from sqlalchemy.orm import Session

from ..llm.gateway import Gateway, get_gateway
from . import es_client, policy, qdrant_client
from .qa_cache import get_cache

# 每块目标字数（约 600 字）：太小→检索到的片段缺上下文；太大→引用粒度粗、
# embedding 语义被稀释。允许少量超出（单句超长时），不为凑数硬切句子。
CHUNK_TARGET = 600

# markdown 标题行（# ## ### ...）：不独立成块，跟随其后正文提供上下文
_HEADING_RE = re.compile(r"^#{1,6}\s")
# 句子边界（正向 lookahead 保留标点）：中文句号/问号/感叹号/分号 + 半角等价
_SENT_SPLIT_RE = re.compile(r"(?<=[。！？；!?;])")


class IngestError(RuntimeError):
    """入库内容类错误（内容为空、数量不一致等），API 层转 400 结构化错误"""


def _split_long_paragraph(para: str, target: int) -> list[str]:
    """超长段落按句子切成若干子段，每段尽量接近 target 字数"""
    sentences = [s for s in _SENT_SPLIT_RE.split(para) if s.strip()]
    parts: list[str] = []
    cur = ""
    for s in sentences:
        if cur and len(cur) + len(s) > target:
            parts.append(cur)
            cur = s
        else:
            cur += s
    if cur:
        parts.append(cur)
    return parts or [para]  # 极端：无句读的超长串整段保留


def chunk_markdown(md: str, target: int = CHUNK_TARGET) -> list[str]:
    """markdown 按段落边界分块（约 target 字一块）

    规则（新手可读版）：
    1. 空行分段落（markdown 的天然语义单元）；
    2. 标题行不独立成块，拼到紧随其后的第一个片段开头（给检索片段留上下文）；
    3. 单段超 target → 按句子切成子段再参与拼块；
    4. 相邻小片段尽量并入同一块，超 target 就封块。
    """
    text = (md or "").replace("\r\n", "\n").strip()
    if not text:
        return []
    heading = ""
    pieces: list[str] = []
    for para in re.split(r"\n\s*\n+", text):
        para = para.strip()
        if not para:
            continue
        if _HEADING_RE.match(para):
            heading = para  # 记住标题，挂在下一个正文片段上
            continue
        if len(para) > target:
            # 超长段切出的第一个子段才是「紧随标题」的正文，标题拼它头上
            sub = _split_long_paragraph(para, target)
            if heading:
                sub[0] = f"{heading}\n{sub[0]}"
            pieces.extend(sub)
        else:
            pieces.append(para)
            if heading:
                pieces[-1] = f"{heading}\n{pieces[-1]}"
        heading = ""
    # 小片段拼接成块
    chunks: list[str] = []
    cur = ""
    for piece in pieces:
        candidate = f"{cur}\n{piece}" if cur else piece
        if cur and len(candidate) > target:
            chunks.append(cur)
            cur = piece
        else:
            cur = candidate
    if cur:
        chunks.append(cur)
    return chunks


def ingest_policy(
    session: Session,
    doc_key: str,
    title: str,
    content_md: str,
    gateway: Optional[Gateway] = None,
    es=None,
    qdrant=None,
) -> dict:
    """上传政策 markdown 并启用为新版本，返回入库后的 policy_doc dict

    es / qdrant 参数为后端实现注入点（默认模块级函数实现；测试注入假实现），
    需提供：es.ensure_index / es.delete_doc_key / es.index_chunks，
    qdrant.ensure_collection / qdrant.upsert_points。
    """
    es = es if es is not None else es_client
    qdrant = qdrant if qdrant is not None else qdrant_client
    gw = gateway if gateway is not None else get_gateway()

    doc_key = (doc_key or "").strip()
    if not doc_key:
        raise IngestError("doc_key 不能为空")
    chunks = chunk_markdown(content_md)
    if not chunks:
        raise IngestError("政策内容为空或无法分块，请检查 markdown 是否有正文")

    # 1. 向量化（未配置 Embedding → GatewayError 冒泡：API 层转结构化错误）
    vectors = gw.embed(chunks, step="policy_ingest", conn=session)
    if len(vectors) != len(chunks):
        raise IngestError(
            f"Embedding 返回数量与分块数不一致（{len(vectors)} vs {len(chunks)}）"
        )

    # 2. 本地预备（flush 不提交）：拿真实 doc_id 与 version_no，旧版本先归档
    doc = policy.prepare_policy_version(session, doc_key, title, content_md, chunks)
    ref = f"{doc_key}#{doc['version_no']}"

    # 3~4. 写两路索引；任一失败 → 本地 rollback（旧版本照常服务）后原样抛错
    try:
        # ES：先清该文档旧版本索引数据（新版本还没写进去，全删最干净），再 bulk 写入
        es.ensure_index()
        es.delete_doc_key(doc_key)
        es.index_chunks([{
            "doc_key": doc_key,
            "version_no": doc["version_no"],
            "seq": c["seq"],
            "ref": ref,
            "text": c["text"],
        } for c in doc["chunks"]])

        # Qdrant：集合不存在则按本次向量维度创建（COSINE），点 id 幂等覆盖
        qdrant.ensure_collection(dim=len(vectors[0]))
        qdrant.upsert_points([{
            "id": qdrant_client.point_id(doc_key, doc["version_no"], c["seq"]),
            "vector": vectors[c["seq"] - 1],
            "payload": {
                "doc_id": doc["id"],
                "seq": c["seq"],
                "doc_key": doc_key,
                "version_no": doc["version_no"],
                "ref": ref,
                "text": c["text"],
            },
        } for c in doc["chunks"]])
    except Exception:
        session.rollback()  # 本地预备的行全部撤销，旧版本保持 active
        raise

    # 5. 两路索引都写成功 → 新版本正式生效
    session.commit()

    # 6. 缓存失效：版本号变了旧键自然不命中，clear 释放内存
    get_cache().clear()
    return doc
