"""数据结构定义 + 结论/置信度归一纯函数

rule 与 ai 两条分析链的输出都统一成：
    score, confidence, conclusion, skill_matches, reason,
    exp_found, edu_found, engine
前端只认这一套字段。
"""
from __future__ import annotations

import re
from typing import Any, Optional

CONCLUSIONS = ["通过", "待复核", "淘汰"]
CONFIDENCES = ["高", "中", "低"]
ENGINES = ["rule", "llm", "chain"]
QUEUES = ["batch", "priority"]
VERDICTS = ["matched", "unmatched", "insufficientEvidence"]
# 模型参考结果只允许「三态建议枚举」（PRD 七-5：裸终态词会被作废）
SUGGESTED_RESULTS = ["建议通过", "建议待复核", "建议淘汰"]

# 技能命中明细项字段
SKILL_MATCH_FIELDS = ["name", "type", "hit", "evidence"]


def conclusion_from_score(score: int) -> str:
    """固定结论档位（2026-11-22 方案B口径，threshold 退役）：
    ≥70 通过；50–69 待复核；<50 淘汰"""
    if score >= 70:
        return "通过"
    if score >= 50:
        return "待复核"
    return "淘汰"


def clamp_score(value: Any) -> int:
    """把任意值整理成 0-100 整数（容忍 '87分'、87.5、'88.9分' 等）"""
    if isinstance(value, bool):
        value = int(value)
    if not isinstance(value, (int, float)):
        s = str(value).strip()
        # 去掉百分号/分 后缀里第一个数字段
        m = __import__("re").search(r"\d+(?:\.\d+)?", s)
        value = float(m.group()) if m else 0.0
    score = int(round(float(value)))
    return max(0, min(100, score))


def clean_confidence(value: Any, default: str = "中") -> str:
    """归一置信度字段，非法值用默认"""
    s = str(value or "").strip()
    if s in CONFIDENCES:
        return s
    if "高" in s:
        return "高"
    if "低" in s:
        return "低"
    return default


def clean_skill_matches(value: Any) -> list[dict]:
    """清洗技能命中列表：剔除损坏项，只保留关键字段"""
    if not isinstance(value, list):
        return []
    out = []
    for item in value:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        out.append({
            "name": str(item.get("name", "")),
            "type": item.get("type") if item.get("type") in ("must", "bonus") else "must",
            "hit": bool(item.get("hit", False)),
            "evidence": str(item.get("evidence", "") or ""),
        })
    return out


def build_result(
    *,
    score: int,
    confidence: str,
    conclusion: Optional[str],
    skill_matches: list[dict],
    reason: str,
    engine: str,
    threshold: int,
    exp_found: Optional[int] = None,
    edu_found: Optional[str] = None,
) -> dict:
    """统一构造 result 结构：conclusion 若缺失/非法则按阈值重算，
    空简历兜底强制待复核，保证入库的结论一定符合当前阈值规则。"""
    confidence = clean_confidence(confidence)
    if conclusion not in CONCLUSIONS:
        conclusion = conclusion_from_score(score)
    # 安全网：置信度低时，如果结论是淘汰，强制改为待复核
    # （空简历/信息不足不该直接淘汰，应转人工确认）
    if confidence == "低" and conclusion == "淘汰":
        conclusion = "待复核"
        reason = f"（系统兜底）{reason}\n置信度低且信息不足以明确判断，强制转人工复核。"
    return {
        "score": clamp_score(score),
        "confidence": confidence,
        "conclusion": conclusion,
        "skill_matches": clean_skill_matches(skill_matches),
        "reason": str(reason or ""),
        "engine": engine if engine in ENGINES else "rule",
        "exp_found": exp_found,
        "edu_found": edu_found,
    }


def clean_verdicts(value: Any) -> list[dict]:
    """清洗三态判定列表：剔除损坏项；verdict 不在枚举内（含模型越权输出的
    终态词「已通过/淘汰」）一律降级为 insufficientEvidence——即「该条作废」。
    是否发生过降级由 screening 层比对原始输出判定，用于强制优先队列。"""
    if not isinstance(value, list):
        return []
    out = []
    for item in value:
        if not isinstance(item, dict) or not item.get("item"):
            continue
        verdict = item.get("verdict")
        if verdict not in VERDICTS:
            verdict = "insufficientEvidence"
        vtype = item.get("type")
        if vtype not in ("must", "bonus", "exp", "edu"):
            vtype = "must"
        entry = {
            "item": str(item.get("item", "")),
            "type": vtype,
            "verdict": verdict,
            "evidence": str(item.get("evidence", "") or ""),
        }
        years = item.get("years_in_resume")
        if vtype == "exp" and isinstance(years, (int, float)) and not isinstance(years, bool):
            entry["years_in_resume"] = int(years)
        out.append(entry)
    return out


def verdicts_to_skill_matches(verdicts: list[dict]) -> list[dict]:
    """三态判定 → 前端 skill_matches 结构（exp/edu 不是技能，不进此列表）。
    hit = matched；insufficientEvidence 的 evidence 为空时给展示用占位句。"""
    out = []
    for v in verdicts:
        if v.get("type") not in ("must", "bonus"):
            continue
        evidence = v.get("evidence") or ""
        if not evidence:
            evidence = (
                "简历中未提及，证据不足"
                if v.get("verdict") == "insufficientEvidence"
                else "简历中未检索到相关依据"
            )
        out.append({
            "name": str(v.get("item", "")),
            "type": v.get("type"),
            "hit": v.get("verdict") == "matched",
            "evidence": evidence,
        })
    return out


def clean_confidence_value(value: Any, default: float = 0.5) -> float:
    """LLM 输出的置信度归一到 0-1：接受 0-1 小数 / 72 或 "72%" / high|low / 高|低"""
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        v = float(value)
        if v > 1:
            v = v / 100.0
        return max(0.0, min(1.0, v))
    s = str(value or "").strip().lower()
    if s in ("high", "高"):
        return 0.9
    if s in ("low", "低"):
        return 0.4
    m = re.search(r"\d+(?:\.\d+)?", s)
    if m:
        v = float(m.group())
        if v > 1:
            v = v / 100.0
        return max(0.0, min(1.0, v))
    return default
