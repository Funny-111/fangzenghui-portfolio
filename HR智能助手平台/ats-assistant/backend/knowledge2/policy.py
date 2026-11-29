"""政策文档版本化 DAO（policy_doc / policy_chunk 表）

版本化模型（为什么多版本共存而不是覆盖）：
- 员工问的是「当时有效的政策」：历史版本保留，审计可以回溯任何一个回答
  引用的是哪一版原文，而不是「被覆盖后谁也说不清的原貌」；
- 每次上传新版本：version_no = 该 doc_key 历史最大版本 + 1，新行 status=active，
  旧 active 行统一置 archived —— 「同一 doc_key 至多一个 active 版本」由应用层
  保证，配合 (doc_key, version_no) 联合唯一索引防同版本重复入库；
- 检索与缓存都只认 active 版本（version_map），旧版本索引数据自然失活。
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import db
from ..orm import PolicyChunk, PolicyDoc


def _doc_to_dict(obj: PolicyDoc) -> dict:
    return {c.name: getattr(obj, c.name) for c in PolicyDoc.__table__.columns}


def _chunk_to_dict(obj: PolicyChunk) -> dict:
    return {c.name: getattr(obj, c.name) for c in PolicyChunk.__table__.columns}


def save_policy_version(
    session: Session,
    doc_key: str,
    title: str,
    content_md: str,
    chunk_texts: Optional[list[str]] = None,
) -> dict:
    """上传/启用一个新版本（一次性提交），返回新版本 dict

    供无需外部索引写入的场景使用；走 ES/Qdrant 的完整入库请用
    ingest.ingest_policy（内部调用本模块的 prepare_policy_version）。
    chunk_texts 为分块结果（原文切片），按顺序写 policy_chunk，seq 从 1 开始
    ——引用标注 [来源:doc_key#seq] 里的 seq 即这里的序号。
    """
    doc = prepare_policy_version(session, doc_key, title, content_md, chunk_texts)
    session.commit()
    return doc


def prepare_policy_version(
    session: Session,
    doc_key: str,
    title: str,
    content_md: str,
    chunk_texts: Optional[list[str]] = None,
) -> dict:
    """新版本「预备」：add + flush（不提交），返回含 chunks 的版本 dict

    拆出这一步的原因：ES/Qdrant 的每条数据都要带真实 doc_id 与 version_no，
    而这两个字段只有 flush 之后才有；先写索引再提交本地，索引失败时
    rollback 即可让本地一行不落（见 ingest.ingest_policy 的事务顺序注释）。
    调用方负责最终 commit / rollback。
    """
    doc_key = (doc_key or "").strip()
    if not doc_key:
        raise ValueError("doc_key 不能为空")
    rows = session.execute(
        select(PolicyDoc).where(PolicyDoc.doc_key == doc_key)
    ).scalars().all()
    next_ver = max((r.version_no for r in rows), default=0) + 1
    # 旧版本统一归档：active 状态只有一个（检索/缓存的版本口径才唯一）
    for r in rows:
        if r.status == "active":
            r.status = "archived"
    doc = PolicyDoc(
        title=(title or "").strip() or doc_key,
        doc_key=doc_key,
        version_no=next_ver,
        status="active",
        content_md=content_md or "",
        created_at=db.now_str(),
    )
    session.add(doc)
    session.flush()  # 不提交先拿自增 id：ES/Qdrant payload 与 chunk 外键都需要它
    chunk_rows = [
        PolicyChunk(doc_id=doc.id, seq=seq, text=text, created_at=db.now_str())
        for seq, text in enumerate(chunk_texts or [], start=1)
    ]
    for row in chunk_rows:
        session.add(row)
    out = _doc_to_dict(doc)
    out["chunks"] = [{"seq": c.seq, "text": c.text} for c in chunk_rows]
    return out


def get_active_doc(session: Session, doc_key: str) -> Optional[dict]:
    """某文档当前 active 版本；无则 None"""
    obj = session.execute(
        select(PolicyDoc)
        .where(PolicyDoc.doc_key == doc_key, PolicyDoc.status == "active")
        .order_by(PolicyDoc.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    return _doc_to_dict(obj) if obj else None


def list_active_docs(session: Session) -> list[dict]:
    """全部 active 版本文档（问答链路的「当前有效政策」全集）"""
    objs = session.execute(
        select(PolicyDoc).where(PolicyDoc.status == "active").order_by(PolicyDoc.doc_key)
    ).scalars().all()
    return [_doc_to_dict(o) for o in objs]


def version_map(session: Session) -> dict[str, int]:
    """{doc_key: 当前 active version_no}——检索过滤与缓存键共用的版本口径"""
    return {d["doc_key"]: d["version_no"] for d in list_active_docs(session)}


def list_chunks(session: Session, doc_id: int) -> list[dict]:
    """某版本的全部分块（seq 升序），详情展示/校验原文用"""
    objs = session.execute(
        select(PolicyChunk).where(PolicyChunk.doc_id == doc_id).order_by(PolicyChunk.seq)
    ).scalars().all()
    return [_chunk_to_dict(o) for o in objs]
