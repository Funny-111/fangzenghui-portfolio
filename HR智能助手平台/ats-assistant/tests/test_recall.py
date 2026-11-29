"""技能同义词召回测试：归一化、桶构建、同义词命中、词边界防误伤、编辑距离容错"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backend.domain.recall import (  # noqa: E402
    build_buckets,
    normalize,
    skill_hit,
    synonym_hints,
)

PAIRS = [
    ("Kubernetes", "k8s"),
    ("Golang", "go"),
    ("RAG", "检索增强生成"),
    ("Python", "py"),
]


def _buckets():
    return build_buckets(PAIRS)


def test_normalize():
    """归一化：小写 + 去空白/连字符/下划线"""
    assert normalize("Retrieval-Augmented ") == "retrievalaugmented"
    assert normalize("K 8_S") == "k8s"
    assert normalize("") == ""


def test_build_buckets_bidirectional():
    """桶是双向的：技能名与同义词互为键"""
    b = _buckets()
    assert "kubernetes" in b and "k8s" in b
    assert b["kubernetes"] == b["k8s"]
    assert "检索增强生成" in b["rag"]


def test_synonym_hit_k8s_for_kubernetes():
    """岗位写 Kubernetes、简历写 k8s → 召回命中"""
    b = _buckets()
    resume = "熟悉 k8s 集群运维与容器编排".lower()
    assert skill_hit("Kubernetes", resume, b) is True


def test_no_buckets_synonym_misses():
    """无知识库时保持原语义：只有子串命中，同义词不算"""
    resume = "熟悉 k8s 集群运维与容器编排".lower()
    assert skill_hit("Kubernetes", resume, None) is False


def test_base_substring_still_works():
    """原关键词子串逻辑不受知识库影响"""
    assert skill_hit("RAG", "有 rag 项目经验", None) is True
    assert skill_hit("RAG", "没有任何相关词", None) is False


def test_short_ascii_word_boundary():
    """短 ASCII 词按词边界命中：go 不得在 algorithm 中误命中"""
    b = _buckets()
    assert skill_hit("Golang", "熟悉 algorithm 设计", b) is False
    assert skill_hit("Golang", "用 go 语言重写服务", b) is True
    assert skill_hit("Golang", "go语言", b) is True


def test_fuzzy_typo_tolerance():
    """编辑距离容错：Kubernets（少写 e）→ Kubernetes 命中（有知识库时）"""
    b = _buckets()
    resume = "熟悉 kubernets 容器编排平台".lower()
    assert skill_hit("Kubernetes", resume, b) is True


def test_fuzzy_disabled_without_buckets():
    """无知识库不启用模糊匹配（保持旧版行为）"""
    resume = "熟悉 kubernets 容器编排平台".lower()
    assert skill_hit("Kubernetes", resume, None) is False


def test_synonym_hints_for_prompt():
    """Prompt 同义词参考：只列岗位相关技能的等价词，排除词本身"""
    job = {"skills": [
        {"name": "理解RAG、Prompt Engineering、Agent", "type": "must"},
        {"name": "PRD撰写", "type": "must"},  # 桶里没有 → 不出现
    ]}
    hints = synonym_hints(job, _buckets())
    assert "理解RAG、Prompt Engineering、Agent" in hints
    terms = hints["理解RAG、Prompt Engineering、Agent"]
    assert "检索增强生成" in terms
    assert "RAG" not in terms, "词本身不应重复列出"
    assert "PRD撰写" not in hints


def test_synonym_hints_empty_buckets():
    hints = synonym_hints({"skills": [{"name": "RAG", "type": "must"}]}, {})
    assert hints == {}
