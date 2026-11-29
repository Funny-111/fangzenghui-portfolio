"""问答缓存测试：键构成（问题归一 + 政策版本组合）、get/put、TTL 过期、版本失效"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.knowledge2.qa_cache import QaCache, build_key, normalize_question  # noqa: E402


def test_normalize_question_merges_whitespace():
    """「年假 怎么休」与「年假怎么休」与多空白版本归一后同串（防拼写差异击穿缓存）"""
    assert normalize_question("  年假   怎么休？ ") == "年假 怎么休？"
    assert normalize_question("年假\t\n怎么休？") == "年假 怎么休？"


def test_build_key_stable_and_normalized():
    """同问题（空白差异）+ 同版本 → 同键；问题或版本任一变化 → 键变化"""
    v = {"annual_leave": 2}
    k1 = build_key("年假 怎么休？", v)
    assert build_key("  年假\t   怎么休？ ", v) == k1, "空白差异（合并后同串）必须同键"
    assert build_key("年假怎么休", v) != k1, "不同问题不得同键"
    assert build_key("年假 怎么休？", {"annual_leave": 3}) != k1, "版本号变化键必须变化"
    assert build_key("年假 怎么休？", {"annual_leave": 2, "payroll": 1}) != k1, \
        "新增政策文档也必须让键变化"


def test_cache_get_put_overwrite_and_clear():
    """未命中 None → put 命中 → put 覆盖 → clear 清空"""
    c = QaCache(ttl=0)
    assert c.get("k") is None
    c.put("k", {"answer": "a"})
    assert c.get("k") == {"answer": "a"}
    c.put("k", {"answer": "b"})
    assert c.get("k") == {"answer": "b"}
    c.clear()
    assert c.get("k") is None


def test_cache_ttl_expiry():
    """TTL 过期惰性删除：过期后读到 None（版本失效是主机制，TTL 只是兜底）"""
    c = QaCache(ttl=0.05)
    c.put("k", {"x": 1})
    assert c.get("k") == {"x": 1}
    # 休眠给足 3 倍余量：Windows 低精度定时器下 sleep(0.06) 可能只睡 ~47ms，
    # 小于 50ms TTL 会造成偶发不过期（实测 flaky），加大余量消除计时脆弱性
    time.sleep(0.15)
    assert c.get("k") is None
    assert c.get("k") is None  # 二次读仍 None（过期项已删）


def test_cache_ttl_zero_means_never_expire():
    """ttl=0 = 永不过期（版本失效机制兜底）"""
    c = QaCache(ttl=0)
    c.put("k", {"x": 1})
    time.sleep(0.05)
    assert c.get("k") == {"x": 1}


def test_cache_put_copies_value():
    """put 浅拷贝存入：外部后续修改 dict 不污染缓存"""
    c = QaCache(ttl=0)
    value = {"answer": "原答案"}
    c.put("k", value)
    value["answer"] = "被外部篡改"
    assert c.get("k") == {"answer": "原答案"}
