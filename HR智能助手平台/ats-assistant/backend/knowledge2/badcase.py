"""问答坏例落库（qa_badcase 表，只追加不改）

为什么要单独存「坏例」：
- 拒答 ≠ 系统坏了：零召回说明知识库缺这块内容，引用校验失败说明模型在
  编造——这两种数据是「补知识库 / 评 prompt」最值钱的原料；
- 与 audit_log 的区别：audit 记「人对系统做了什么」，badcase 记「系统没
  答好什么」，消费方是知识库运营与评测，不是审计。

reason 枚举：
- refuse         零召回 / 模型自认政策片段不足 → 规范拒答
- citation_fail  引用校验重试仍失败（编造来源或摘句）→ 拒答并留证
- user_report    用户手动举报坏答案（预留，前端后续接入）
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from .. import db
from ..orm import QaBadcase

REASONS = ("refuse", "citation_fail", "user_report")


def record_badcase(session: Session, question: str, reason: str, detail: str = "") -> int:
    """写一条坏例，返回其 id。reason 不在枚举里原样入库（宽容：评测侧自己过滤）"""
    obj = QaBadcase(
        question=question or "",
        reason=reason or "",
        detail=detail or "",
        created_at=db.now_str(),
    )
    session.add(obj)
    session.commit()
    return obj.id


def list_badcases(session: Session, limit: int = 100) -> list[dict]:
    """最近的坏例（新→旧），供后续评测页面/脚本使用"""
    from sqlalchemy import select

    objs = session.execute(
        select(QaBadcase).order_by(QaBadcase.id.desc()).limit(int(limit))
    ).scalars().all()
    return [{c.name: getattr(o, c.name) for c in QaBadcase.__table__.columns} for o in objs]
