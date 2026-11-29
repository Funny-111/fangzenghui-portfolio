"""三态判定 → 分数的规则加权合成（LLM 不输出总分）"""
from __future__ import annotations

from typing import Any

# 三态固定分值表（2026-10-24 Funny 拍板：规则加权合成）
# (满分, 中间分)；unmatched = 0
# 2026-11-22 方案B：必备条件不设中间分——简历没提到 = 一分不得，与"明确不符"同罚，
# 让缺项真实砸分、由档位裁决；加分/经验/学历保留中间分（没提 ≠ 不会）
VERDICT_POINTS = {
    "must": (15, 0),
    "bonus": (8, 3),
    "exp": (10, 3),
    "edu": (5, 3),
}


def score_from_judgments(job: dict[str, Any], verdicts: list[dict[str, Any]]) -> int:
    """规则加权合成分数：LLM 不输出总分，只输出逐条三态判定；
    按固定分值表逐项计分（matched=满分 / insufficientEvidence=中间分 / unmatched=0），
    总分 = Σ项分 ÷ Σ满分 × 100，逐项可验算、可复算。

    - 中间分（仅 bonus/exp/edu）：「简历只是没提」不等于「不会」，不给 0 分冤杀，
      由 need_human / 复核标记兜底人工把关。必备条件不设中间分（2026-11-22 方案B）：
      没提到 = 一分不得，缺项由分数和档位裁决。
    - 每类分子封顶该项满分合计：防止模型把一条岗位技能拆成多条灌分。
    - 不考核不计分：经验要求为 0 / 学历「不限」时，该项不进分子也不进分母。
    """
    skills = job.get("skills") or []
    n_must = sum(1 for s in skills if s.get("type") == "must")
    n_bonus = sum(1 for s in skills if s.get("type") == "bonus")

    def _points(vtype: str, verdict: str) -> int:
        full, mid = VERDICT_POINTS.get(vtype, (0, 0))
        if verdict == "matched":
            return full
        if verdict == "insufficientEvidence":
            return mid
        return 0

    earned = {"must": 0, "bonus": 0, "exp": 0, "edu": 0}
    for v in verdicts:
        t = v.get("type")
        if t in earned:
            earned[t] += _points(t, str(v.get("verdict") or ""))

    # 每类封顶：must/bonus 按岗位槽位封顶，exp/edu 单项按满分封顶
    must_cap, bonus_cap = n_must * 15, n_bonus * 8
    exp_req = int(job.get("exp_years") or 0)
    edu_req = job.get("edu_requirement") or "不限"
    earned_must = min(earned["must"], must_cap)
    earned_bonus = min(earned["bonus"], bonus_cap)

    raw = earned_must + earned_bonus
    max_possible = must_cap + bonus_cap
    if exp_req > 0:
        raw += min(earned["exp"], 10)
        max_possible += 10
    if edu_req not in ("", "不限"):
        raw += min(earned["edu"], 5)
        max_possible += 5
    if not max_possible:
        return 0
    return min(100, round(raw / max_possible * 100))
