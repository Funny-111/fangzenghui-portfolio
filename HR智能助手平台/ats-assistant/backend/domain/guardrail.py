"""越权黑名单与风险项清洗（PRD 七-5 高风险阻断）"""
from __future__ import annotations

from typing import Any

_VERDICT_STATES = ("matched", "unmatched", "insufficientEvidence")


def terminal_violations(raw_data: dict) -> list[str]:
    """越权检测：verdict 枚举外的终态词 / 顶层结论性字段。
    只看结构字段，不看 evidence 原文引用（引用里出现「淘汰」是正常原文）。"""
    bad: list[str] = []
    for key in ("conclusion", "decision", "score", "result"):
        if key in raw_data:
            bad.append(f"顶层越权字段:{key}")
    raw_verdicts = raw_data.get("judgments")
    if isinstance(raw_verdicts, list):
        for item in raw_verdicts:
            if isinstance(item, dict) and item.get("verdict") not in _VERDICT_STATES:
                bad.append(str(item.get("item") or "?"))
    return bad


def clean_risks(value: Any) -> list[dict]:
    """清洗风险项列表：只保留 违规/存疑 两态，其余降级为 存疑"""
    if not isinstance(value, list):
        return []
    out = []
    for r in value:
        if not isinstance(r, dict) or not r.get("item"):
            continue
        out.append({
            "item": str(r.get("item", "")),
            "verdict": str(r.get("verdict", "存疑")) if r.get("verdict") in ("违规", "存疑") else "存疑",
            "evidence": str(r.get("evidence", "") or ""),
        })
    return out
