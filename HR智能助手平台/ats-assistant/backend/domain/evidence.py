"""evidence 原文校验：matched/unmatched 的引用必须真实存在于简历原文"""
from __future__ import annotations

import re


def _normalize(s: str) -> str:
    """去全部空白，容忍模型摘录时重排换行/缩进"""
    return re.sub(r"\s+", "", s or "")


def evidence_failures(verdicts: list[dict], resume_text: str) -> list[str]:
    """校验 matched/unmatched 的 evidence 是否真实存在于简历原文。
    返回校验不通过的 item 名列表（空列表 = 全部通过）。"""
    norm_resume = _normalize(resume_text)
    bad: list[str] = []
    for v in verdicts:
        if v.get("verdict") not in ("matched", "unmatched"):
            continue
        ev = (v.get("evidence") or "").strip()
        if not ev or (ev not in (resume_text or "") and _normalize(ev) not in norm_resume):
            bad.append(str(v.get("item", "")))
    return bad
