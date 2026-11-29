"""技能同义词知识库查询"""
from __future__ import annotations

from flask import jsonify

from . import bp
from .deps import get_conn
from ..knowledge import synonyms


@bp.get("/api/skills/synonyms")
def api_list_synonyms():
    """全部同义词条目（page1 展示 + 报告截图用）"""
    rows = synonyms.list_all(get_conn())
    return jsonify({"synonyms": rows, "count": len(rows)})
