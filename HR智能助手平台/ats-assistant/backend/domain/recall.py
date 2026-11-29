"""技能同义词召回（方案 C：关键词 + 同义词库 + 编辑距离，无向量）

召回三步：
1. 原逻辑：技能按分隔符拆关键词，子串命中（无知识库时仅此一步，行为与旧版完全一致）
2. 同义词召回：关键词查知识库桶（双向：技能名↔别名），等价词在简历中出现即命中；
   纯 ASCII 短词（≤4）按词边界匹配，防止 go ⊆ algorithm 类误命中
3. 编辑距离容错（仅在有知识库时启用）：关键词与简历词元 SequenceMatcher ≥0.85 视为命中
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Iterable, Optional

# 技能关键词分隔符：、 / ， , ； ;
_SKILL_SPLIT_RE = re.compile(r"[、/，,;；]")
_FUZZY_THRESHOLD = 0.85
# 纯 ASCII 且归一化后 ≤4 字符：必须词边界命中（防子串误伤）
_SHORT_ASCII_MAX = 4
# 简历模糊匹配词元：拉丁词 ≥3 字符 / 连续汉字 ≥3 字
_TOKEN_RE = re.compile(r"[a-z0-9+#.]{3,}|[一-鿿]{3,}")


def normalize(s: str) -> str:
    """归一化：小写、去空白/连字符/下划线"""
    return re.sub(r"[\s\-_]+", "", (s or "").lower())


def build_buckets(pairs: Iterable[tuple[str, str]]) -> dict[str, set[str]]:
    """(技能, 同义词) 对 → 双向桶：normalize(词) → 该组全部等价词"""
    buckets: dict[str, set[str]] = {}
    for skill, synonym in pairs:
        s, y = (skill or "").strip(), (synonym or "").strip()
        if not s or not y:
            continue
        ns, ny = normalize(s), normalize(y)
        if not ns or not ny:
            continue
        for key in (ns, ny):
            buckets.setdefault(key, set()).update({s, y})
    return buckets


def _ascii_boundary_hit(term: str, text_lower: str) -> bool:
    """纯 ASCII 词在文本中按词边界命中（CJK 相邻视为边界）"""
    if not term.isascii():
        return False
    start = 0
    while True:
        idx = text_lower.find(term, start)
        if idx < 0:
            return False
        before = text_lower[idx - 1] if idx > 0 else ""
        after_i = idx + len(term)
        after = text_lower[after_i] if after_i < len(text_lower) else ""
        before_bad = bool(before) and before.isascii() and before.isalnum()
        after_bad = bool(after) and after.isascii() and after.isalnum()
        if not before_bad and not after_bad:
            return True
        start = idx + 1


def _term_in_resume(term: str, resume_lower: str, norm_resume: str) -> bool:
    """等价词是否出现在简历：短 ASCII 词边界匹配，其余归一化子串"""
    nt = normalize(term)
    if not nt:
        return False
    if nt.isascii() and len(nt) <= _SHORT_ASCII_MAX:
        return _ascii_boundary_hit(nt, resume_lower)
    return nt in norm_resume


def _tokenize(text_lower: str) -> list[str]:
    """抽取模糊匹配词元：拉丁词与连续汉字片段（≥3 字符）"""
    return _TOKEN_RE.findall(text_lower)


def _lookup_terms(nkw: str, buckets: dict[str, set[str]]) -> set[str]:
    """按归一化关键词查桶：先精确命中；未命中再做键子串扩展
    （岗位技能常为复合段如「理解RAG」，桶键是原子词「RAG」）"""
    if not nkw:
        return set()
    terms = set(buckets.get(nkw, ()))
    if terms:
        return terms
    for key, vals in buckets.items():
        if len(key) >= 3 and (key in nkw or nkw in key):
            terms |= vals
    return terms


def skill_hit(
    skill_name: str,
    resume_lower: str,
    buckets: Optional[dict[str, set[str]]] = None,
) -> bool:
    """技能命中主入口。buckets 为空时与旧版 _skill_hit 行为逐字一致"""
    keywords = [
        k.strip().lower()
        for k in _SKILL_SPLIT_RE.split(skill_name or "")
        if k.strip()
    ]
    # 1) 原逻辑：关键词子串
    if any(kw in resume_lower for kw in keywords):
        return True
    if not buckets:
        return False

    norm_resume = normalize(resume_lower)
    # 2) 同义词召回
    for kw in keywords:
        for term in _lookup_terms(normalize(kw), buckets):
            if _term_in_resume(term, resume_lower, norm_resume):
                return True

    # 3) 编辑距离容错（有知识库才启用，控制误伤面）
    tokens = _tokenize(resume_lower)
    for kw in keywords:
        nkw = normalize(kw)
        if len(nkw) < 3:
            continue
        for tok in tokens:
            if len(tok) < 3:
                continue
            if SequenceMatcher(None, nkw, tok).ratio() >= _FUZZY_THRESHOLD:
                return True
    return False


def synonym_hints(job: dict, buckets: dict[str, set[str]]) -> dict[str, list[str]]:
    """岗位技能 → Prompt 用同义词清单（排除词本身；无命中的技能不出现在结果里）"""
    hints: dict[str, list[str]] = {}
    if not buckets:
        return hints
    for s in job.get("skills") or []:
        name = str(s.get("name") or "")
        keywords = [k.strip() for k in _SKILL_SPLIT_RE.split(name) if k.strip()]
        terms: set[str] = set()
        for kw in keywords:
            nkw = normalize(kw)
            for t in _lookup_terms(nkw, buckets):
                nt = normalize(t)
                # 排除词本身及词本身是关键词子串的冗余项（如「理解RAG」段下列「RAG」）
                if nt != nkw and nt not in nkw:
                    terms.add(t)
        if terms:
            hints[name] = sorted(terms)
    return hints
