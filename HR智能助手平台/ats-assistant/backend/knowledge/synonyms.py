"""技能同义词知识库 DAO（skill_synonym 表）"""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..domain.recall import build_buckets
from ..orm import SkillSynonym
from ..seed import SKILL_SYNONYMS


def ensure_seeded(session: Session) -> int:
    """表为空时写入种子同义词，返回插入条数（幂等）"""
    n = session.execute(select(func.count()).select_from(SkillSynonym)).scalar()
    if n:
        return 0
    session.add_all([
        SkillSynonym(skill=row[0], synonym=row[1], category=row[2], source=row[3])
        for row in SKILL_SYNONYMS
    ])
    session.commit()
    return len(SKILL_SYNONYMS)


def load_pairs(session: Session) -> list[tuple[str, str]]:
    """全部 (技能, 同义词) 对"""
    rows = session.execute(
        select(SkillSynonym.skill, SkillSynonym.synonym).order_by(SkillSynonym.id)
    ).all()
    return [(r.skill, r.synonym) for r in rows]


def load_buckets(session: Session) -> dict[str, set[str]]:
    """召回桶（normalize 词 → 等价词集合）"""
    return build_buckets(load_pairs(session))


def list_all(session: Session) -> list[dict]:
    """全部条目（API 展示用）"""
    objs = session.execute(
        select(SkillSynonym).order_by(SkillSynonym.id)
    ).scalars().all()
    return [{c.name: getattr(o, c.name) for c in SkillSynonym.__table__.columns} for o in objs]
