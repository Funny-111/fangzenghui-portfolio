"""规则兜底打分器：复刻 F1 前端的匹配算法（纯函数，无 IO）

技能 must 每项 15 分、bonus 每项 8 分，经验满分 10、学历满分 5，
raw 归一化到 0-100。输出与 AI 分析归一化后同构，前端渲染统一。
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Optional

from . import schemas
from .domain import recall

# 经验正则：N年、N年经验/从业经历
_EXP_RE = re.compile(r"(\d+)\s*年(?:工作|从业|相关)?(?:经验|经历)")
# 年份区间：YYYY/YYYY.MM 开头，到 至今/现在
_EXP_RANGE_RE = re.compile(
    r"(\d{4})[.\-/]?\d{0,2}\s*[-–—至]\s*(?:至今|现在|present)", re.IGNORECASE
)


def _parse_exp_years(resume_text: str) -> int:
    """从简历文本中尽可能提取工作经验年数，取最大值"""
    text = resume_text or ""
    found = 0
    for m in _EXP_RE.finditer(text):
        found = max(found, int(m.group(1)))
    for m in _EXP_RANGE_RE.finditer(text):
        start = int(m.group(1))
        years = datetime.now().year - start
        found = max(found, years)
    return found


def _parse_education(resume_text: str) -> str:
    """从简历文本识别最高学历：博士 > 硕士 > 本科 > 大专 > 不限"""
    text = (resume_text or "").lower()
    if "博士" in text:
        return "博士"
    if "硕士" in text or "研究生" in text:
        return "硕士"
    if "本科" in text or "学士" in text:
        return "本科"
    if "大专" in text or "专科" in text:
        return "大专"
    return "不限"


_EDU_ORDER = ["不限", "大专", "本科", "硕士", "博士"]


def _edu_met(found: str, required: str) -> bool:
    """学历是否达标（found 等级 >= required 等级）"""
    if required in ("", "不限"):
        return True
    return _EDU_ORDER.index(found) >= _EDU_ORDER.index(required)


def _skill_hit(skill_name: str, resume_lower: str, buckets: dict | None = None) -> bool:
    """技能命中判断：按分隔符拆成关键词，任一关键词出现在简历中即命中；
    传入同义词知识库桶时启用召回（同义词 + 编辑距离容错），逻辑见 domain/recall"""
    return recall.skill_hit(skill_name, resume_lower, buckets)


def _conclude(score: int) -> str:
    """结论档位统一走 schemas，避免规则链与任务链两处口径漂移"""
    return schemas.conclusion_from_score(score)


def _reason(
    conclusion: str,
    name: str,
    must_hits: list[dict],
    must_misses: list[dict],
    bonus_hits: list[dict],
    exp_found: int,
    exp_met: bool,
    exp_req: int,
    edu_found: str,
    edu_met: bool,
    edu_req: str,
    confidence: str,
) -> str:
    """生成一段中文分析理由（对齐 F1 文案结构）"""
    lines: list[str] = []
    if conclusion == "通过":
        lines.append("结论：推荐进入面试。")
        if must_hits:
            names = "、".join(s["name"] for s in must_hits)
            lines.append(f"必须技能命中：{names}，核心匹配度达标。")
        if bonus_hits:
            names = "、".join(s["name"] for s in bonus_hits)
            lines.append(f"加分项命中：{names}，综合能力超出基本要求。")
        if exp_met:
            lines.append(f"工作经验 {exp_found} 年（要求 ≥{exp_req} 年），达标。")
        if edu_met:
            lines.append(f"学历 {edu_found}（要求 {edu_req} 及以上），符合要求。")
        lines.append(f"简历信息完整，判断置信度：{confidence}。")
    elif conclusion == "待复核":
        lines.append("结论：建议人工复核。")
        if must_hits:
            names = "、".join(s["name"] for s in must_hits)
            lines.append(f"已命中必须技能：{names}。")
        if must_misses:
            names = "、".join(s["name"] for s in must_misses)
            lines.append(f"以下必须技能未能从简历中确认：{names}。")
        lines.append(
            f"工作经验 {exp_found} 年（要求 ≥{exp_req} 年），"
            + ("满足要求。" if exp_met else "未达到要求。")
        )
        lines.append(f"简历信息可能不完整，判断置信度：{confidence}，建议人工确认。")
    else:
        lines.append("结论：不推荐进入面试。")
        if must_misses:
            names = "、".join(s["name"] for s in must_misses)
            lines.append(f"核心技能缺失：{names}。")
        if not exp_met:
            lines.append(f"工作经验 {exp_found} 年，低于要求 {exp_req} 年。")
        if not edu_met:
            lines.append(f"学历 {edu_found}，低于要求 {edu_req}。")
        lines.append(f"综合匹配度较低，判断置信度：{confidence}。")
    return " ".join(lines)


def rule_match(
    job: dict[str, Any],
    resume_text: str,
    synonym_buckets: dict | None = None,
) -> dict[str, Any]:
    """规则打分主入口。job 需含 skills/exp_years/edu_requirement/threshold。
    synonym_buckets：技能同义词知识库桶（domain.recall.build_buckets），None 则纯关键词匹配。

    返回与 AI 分析同构的字段：score/confidence/conclusion/skill_matches/
    reason/exp_found/exp_met/edu_found/edu_met/engine='rule'
    """
    resume_lower = (resume_text or "").lower()
    first_line = next(
        (l.strip() for l in (resume_text or "").splitlines() if l.strip()), ""
    )
    name = first_line.split("|")[0].strip() or "候选人"

    # 异常兜底：空简历或内容过短（<30字），不假装能分析，直接标待复核
    content_len = len(resume_text.strip()) if resume_text else 0
    if content_len < 30:
        empty_skills = [{"name": s.get("name", ""), "type": s.get("type", "must"), "hit": False,
                         "evidence": "简历内容过短，无法判断"} for s in (job.get("skills") or [])]
        return {
            "score": 0,
            "confidence": "低",
            "conclusion": "待复核",
            "skill_matches": empty_skills,
            "reason": f"简历内容为空或过短（仅{content_len}字），无法进行有效分析，建议转人工确认候选人信息。",
            "exp_found": 0,
            "exp_met": False,
            "edu_found": "不限",
            "edu_met": False,
            "engine": "rule",
        }

    skills = job.get("skills") or []
    # 技能命中明细
    skill_matches: list[dict] = []
    for s in skills:
        hit = _skill_hit(s.get("name", ""), resume_lower, synonym_buckets)
        skill_matches.append({
            "name": s.get("name", ""),
            "type": s.get("type", "must"),
            "hit": hit,
            "evidence": "简历中匹配到相关关键词" if hit else "简历中未检索到相关关键词",
        })

    must = [s for s in skill_matches if s["type"] == "must"]
    bonus = [s for s in skill_matches if s["type"] == "bonus"]
    must_hits = [s for s in must if s["hit"]]
    bonus_hits = [s for s in bonus if s["hit"]]
    must_misses = [s for s in must if not s["hit"]]

    exp_req = int(job.get("exp_years") or 0)
    edu_req = job.get("edu_requirement") or "不限"
    exp_found = _parse_exp_years(resume_text)
    edu_found = _parse_education(resume_text)
    exp_met = exp_req == 0 or exp_found >= exp_req
    edu_met = _edu_met(edu_found, edu_req)

    # 分数
    must_weight, bonus_weight = 15, 8
    must_score = len(must_hits) * must_weight
    bonus_score = len(bonus_hits) * bonus_weight
    if exp_req > 0:
        exp_score = 10 if exp_met else min(10, (exp_found // exp_req) * 10)
    else:
        exp_score = 5
    edu_score = 5 if edu_met else 0
    max_possible = len(must) * must_weight + len(bonus) * bonus_weight + 10 + 5
    raw = must_score + bonus_score + exp_score + edu_score
    score = min(100, round(raw / max_possible * 100)) if max_possible else 0

    # 置信度：命中字段覆盖率 >=0.8 高，>=0.5 中
    total_fields = len(skills) + (1 if exp_req > 0 else 0) + (1 if edu_req != "不限" else 0)
    hit_fields = len(must_hits) + len(bonus_hits) + (1 if exp_met else 0) + (1 if edu_met else 0)
    coverage = hit_fields / total_fields if total_fields else 0
    if coverage >= 0.8:
        confidence = "高"
    elif coverage >= 0.5:
        confidence = "中"
    else:
        confidence = "低"

    conclusion = _conclude(score)
    reason = _reason(
        conclusion, name, must_hits, must_misses, bonus_hits,
        exp_found, exp_met, exp_req, edu_found, edu_met, edu_req, confidence,
    )

    return {
        "score": score,
        "confidence": confidence,
        "conclusion": conclusion,
        "skill_matches": skill_matches,
        "reason": reason,
        "exp_found": exp_found,
        "exp_met": exp_met,
        "edu_found": edu_found,
        "edu_met": edu_met,
        "engine": "rule",
    }


# 三态加权合成分数已下沉 domain/scoring；经本模块再导出——
# tests/test_f3_chain 以 matcher.score_from_judgments 访问
from .domain.scoring import VERDICT_POINTS as _VERDICT_POINTS  # noqa: E402
from .domain.scoring import score_from_judgments  # noqa: E402,F401
