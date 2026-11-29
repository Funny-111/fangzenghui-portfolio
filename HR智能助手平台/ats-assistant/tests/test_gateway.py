"""模型网关测试：TokenBucket 限流、PROVIDERS 解析、embed 错误路径

全程 mock requests.post，不打真实网络；
kind 字段（log/budget/旧库迁移）的集成行为也一并覆盖。
"""
import json
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import db
from backend.domain import budget
from backend.llm.client import LLMClient, _call_once
from backend.llm.gateway import Gateway, GatewayError, TokenBucket, load_providers
from backend.llm.log import log_call
from backend.llm.parsing import _AttemptError
from tests.support import make_session


# ==================== 测试辅助 ====================

def _scrub_provider_env(monkeypatch):
    """清掉进程里所有 LLM_PROVIDER_* 与限流变量，保证用例互不串扰、不打真实网络"""
    import os
    for key in list(os.environ):
        if key.startswith("LLM_PROVIDER_") or key == "LLM_RATE_LIMIT_RPM":
            monkeypatch.delenv(key, raising=False)


def _chat_resp(content: str) -> MagicMock:
    """构造 OpenAI 兼容 chat/completions 响应 mock"""
    resp = MagicMock()
    resp.json.return_value = {
        "choices": [{"message": {"content": content}}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
    }
    return resp


def _embed_resp(data: list, usage: dict | None = None) -> MagicMock:
    """构造 OpenAI 兼容 /v1/embeddings 响应 mock（data 为原始 data 列表）"""
    resp = MagicMock()
    resp.json.return_value = {
        "data": data,
        "usage": usage if usage is not None else {},
    }
    return resp


# ==================== TokenBucket 速率行为 ====================

def test_token_bucket_rpm_zero_unlimited():
    """rpm=0 不限流：任意多次取令牌都立即成功"""
    bucket = TokenBucket(rpm=0)
    assert bucket.enabled is False
    for _ in range(100):
        assert bucket.try_acquire() == 0.0


def test_token_bucket_burst_then_wait():
    """burst 用完后需按速率等待：rpm=60（1个/秒）、burst=2 → 第 3 次约等 1 秒"""
    bucket = TokenBucket(rpm=60, burst=2)
    assert bucket.try_acquire() == 0.0  # 初始满桶：前两次立即放行
    assert bucket.try_acquire() == 0.0
    wait = bucket.try_acquire()         # 桶空：需攒约 1 个令牌 ≈ 1 秒
    assert 0.5 <= wait <= 1.5           # 留出调度误差


def test_token_bucket_refill_over_time():
    """等待足够时间后令牌会补回来：rpm=600（10个/秒）、burst=1"""
    bucket = TokenBucket(rpm=600, burst=1)
    assert bucket.try_acquire() == 0.0    # 初始满桶
    assert bucket.try_acquire() >= 0.09   # 桶空：需等约 0.1 秒
    time.sleep(0.15)                      # 等过补充周期
    assert bucket.try_acquire() == 0.0    # 令牌已补回


def test_token_bucket_acquire_blocks_then_succeeds():
    """acquire 阻塞等待到令牌补回：rpm=600、burst=1 → 第二次约 0.1 秒后成功"""
    bucket = TokenBucket(rpm=600, burst=1)
    assert bucket.acquire() is True
    start = time.monotonic()
    assert bucket.acquire(timeout=2) is True
    assert 0.05 <= time.monotonic() - start < 1.0


def test_token_bucket_thread_safe():
    """并发取令牌：burst=3 时 5 个线程恰好最多 3 个成功（rpm=6 → 1 秒内几乎无补充）"""
    bucket = TokenBucket(rpm=6, burst=3)
    barrier = threading.Barrier(5)
    results = []

    def worker():
        barrier.wait()  # 5 个线程同时起跑
        results.append(bucket.try_acquire())

    threads = [threading.Thread(target=worker) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    granted = [w for w in results if w == 0.0]
    denied = [w for w in results if w > 0.0]
    assert len(granted) == 3   # burst 个令牌恰好放行 3 次
    assert len(denied) == 2    # 其余拿到“还需等待秒数”


# ==================== PROVIDERS 注册表解析 ====================

def test_load_providers_parse(monkeypatch):
    """LLM_PROVIDER_<NAME>_* 三件套 → 注册表（名字转小写，值逐项读出）"""
    _scrub_provider_env(monkeypatch)
    monkeypatch.setenv("LLM_PROVIDER_PROVA_BASE_URL", "http://prov-a/v1")
    monkeypatch.setenv("LLM_PROVIDER_PROVA_API_KEY", "key-a")
    monkeypatch.setenv("LLM_PROVIDER_PROVA_MODEL", "model-a")
    monkeypatch.setenv("LLM_PROVIDER_PROVB_BASE_URL", "http://prov-b/v1")
    monkeypatch.setenv("LLM_PROVIDER_PROVB_API_KEY", "key-b")
    monkeypatch.setenv("LLM_PROVIDER_PROVB_MODEL", "model-b")
    providers = load_providers()
    assert set(providers) == {"prova", "provb"}
    assert providers["prova"] == {
        "base_url": "http://prov-a/v1",
        "api_key": "key-a",
        "model": "model-a",
    }


def test_load_providers_ignores_selectors(monkeypatch):
    """LLM_PROVIDER_CHAT/EMBED 只是选择器，不会当成供应商配置误入注册表"""
    _scrub_provider_env(monkeypatch)
    monkeypatch.setenv("LLM_PROVIDER_CHAT", "x")
    monkeypatch.setenv("LLM_PROVIDER_EMBED", "x")
    assert load_providers() == {}


# ==================== Gateway.chat：回退与多供应商切换 ====================

def test_gateway_chat_falls_back_to_client(monkeypatch):
    """未配置 LLM_PROVIDER_CHAT → 回退传入 client（URL/model/鉴权头与旧 _call_once 一致）"""
    _scrub_provider_env(monkeypatch)
    g = Gateway(bucket=TokenBucket(0))
    client = LLMClient("http://fake/v1", "sk-test", "test-model")
    with patch("backend.llm.gateway.requests.post", return_value=_chat_resp('{"ok":1}')) as mock_post:
        content, usage = g.chat("chat", "系统提示", "用户输入", client=client)
    assert content == '{"ok":1}'
    assert usage["total_tokens"] == 3
    assert mock_post.call_args.args[0] == "http://fake/v1/chat/completions"
    payload = mock_post.call_args.kwargs["json"]
    assert payload["model"] == "test-model"
    assert payload["messages"][0]["content"] == "系统提示"
    assert mock_post.call_args.kwargs["headers"]["Authorization"] == "Bearer sk-test"


def test_gateway_chat_uses_configured_provider(monkeypatch):
    """LLM_PROVIDER_CHAT=prova → 走 prova 的 base_url/model，不回退 client"""
    _scrub_provider_env(monkeypatch)
    monkeypatch.setenv("LLM_PROVIDER_CHAT", "prova")
    providers = {"prova": {"base_url": "http://a/v1", "api_key": "key-a", "model": "model-a"}}
    g = Gateway(bucket=TokenBucket(0), providers=providers)
    client = LLMClient("http://fake/v1", "sk-old", "old-model")
    with patch("backend.llm.gateway.requests.post", return_value=_chat_resp("hi")) as mock_post:
        content, _ = g.chat("chat", "s", "u", client=client)
    assert content == "hi"
    assert mock_post.call_args.args[0] == "http://a/v1/chat/completions"
    assert mock_post.call_args.kwargs["json"]["model"] == "model-a"
    assert mock_post.call_args.kwargs["headers"]["Authorization"] == "Bearer key-a"


def test_gateway_chat_unknown_provider_raises(monkeypatch):
    """LLM_PROVIDER_CHAT 指向不存在的供应商 → GatewayError（响亮失败，不悄悄回退）"""
    _scrub_provider_env(monkeypatch)
    monkeypatch.setenv("LLM_PROVIDER_CHAT", "ghost")
    g = Gateway(bucket=TokenBucket(0), providers={})
    with pytest.raises(GatewayError):
        g.chat("chat", "s", "u", client=LLMClient("http://fake", "k", "m"))


def test_call_once_forwards_through_gateway(monkeypatch):
    """client._call_once 经网关转发：未配置供应商时对外行为与旧版一致"""
    _scrub_provider_env(monkeypatch)
    client = LLMClient("http://fake/v1", "sk-test", "test-model")
    with patch("backend.llm.gateway.requests.post", return_value=_chat_resp('{"a":1}')) as mock_post:
        content, usage = _call_once(client, "系统", "用户")
    assert content == '{"a":1}'
    assert usage["total_tokens"] == 3
    assert mock_post.call_args.args[0] == "http://fake/v1/chat/completions"


def test_call_once_unavailable_client_raises_other(monkeypatch):
    """未配置 key 的 client → 网关回退路径直接失败（不发请求，reason=other）"""
    _scrub_provider_env(monkeypatch)
    client = LLMClient("", "", "")
    with patch("backend.llm.gateway.requests.post") as mock_post:
        with pytest.raises(_AttemptError) as ei:
            _call_once(client, "系统", "用户")
    assert ei.value.reason == "other"
    mock_post.assert_not_called()


# ==================== Gateway.embed：未配置错误路径与日志 ====================

def test_embed_not_configured_raises(monkeypatch):
    """未配置 LLM_PROVIDER_EMBED → 明确的“未配置”错误，且不发任何网络请求"""
    _scrub_provider_env(monkeypatch)
    g = Gateway(bucket=TokenBucket(0))
    with patch("backend.llm.gateway.requests.post") as mock_post:
        with pytest.raises(GatewayError) as ei:
            g.embed(["你好", "世界"])
    assert "未配置" in str(ei.value)
    assert "LLM_PROVIDER_EMBED" in str(ei.value)
    mock_post.assert_not_called()


def test_embed_success_and_log(monkeypatch):
    """embed 成功：按 index 排序返回向量，并写一行 kind='embed' 的调用日志"""
    _scrub_provider_env(monkeypatch)
    monkeypatch.setenv("LLM_PROVIDER_EMBED", "emba")
    providers = {"emba": {"base_url": "http://e/v1", "api_key": "k", "model": "emb-model"}}
    g = Gateway(bucket=TokenBucket(0), providers=providers)
    path = tempfile.mktemp(suffix=".db")
    session = make_session(path)     # 建库 + SQLAlchemy Session（DAO 用）
    try:
        # 故意把 index=0 的向量放在响应后位，验证网关按 index 还原顺序
        resp = _embed_resp(
            [{"index": 1, "embedding": [0.1, 0.2]}, {"index": 0, "embedding": [0.3, 0.4]}],
            usage={"total_tokens": 9},
        )
        with patch("backend.llm.gateway.requests.post", return_value=resp) as mock_post:
            vectors = g.embed(["第二段", "第一段"], step="resume_embed", conn=session, trace_id="t-embed")
    finally:
        session.close()
    assert vectors == [[0.3, 0.4], [0.1, 0.2]]  # 与传入 texts 顺序一致
    assert mock_post.call_args.args[0] == "http://e/v1/embeddings"
    assert mock_post.call_args.kwargs["json"] == {"model": "emb-model", "input": ["第二段", "第一段"]}
    # 日志：kind='embed'、step 由调用方传、token_usage 尽力记录
    conn = db.get_connection(path)
    try:
        row = conn.execute("SELECT * FROM llm_call_log ORDER BY id DESC LIMIT 1").fetchone()
        assert row["kind"] == "embed"
        assert row["step"] == "resume_embed"
        assert row["model"] == "emb-model"
        assert row["status"] == "success"
        assert row["failure_reason"] == ""
        assert row["trace_id"] == "t-embed"
        assert row["duration_ms"] >= 0
        assert json.loads(row["token_usage"])["total_tokens"] == 9
    finally:
        conn.close()


def test_embed_failure_classified_and_logged(monkeypatch):
    """embed 网络失败 → _AttemptError（已分类），且落一条 failure 日志"""
    _scrub_provider_env(monkeypatch)
    monkeypatch.setenv("LLM_PROVIDER_EMBED", "emba")
    providers = {"emba": {"base_url": "http://e/v1", "api_key": "k", "model": "emb-model"}}
    g = Gateway(bucket=TokenBucket(0), providers=providers)
    path = tempfile.mktemp(suffix=".db")
    session = make_session(path)
    conn = db.get_connection(path)   # sqlite3 直连：仅用于 SELECT 验证
    try:
        with patch("backend.llm.gateway.requests.post", side_effect=ConnectionError("断网")):
            with pytest.raises(_AttemptError) as ei:
                g.embed(["文本"], step="resume_embed", conn=session)
        assert ei.value.reason in ("timeout", "other")
        row = conn.execute("SELECT * FROM llm_call_log ORDER BY id DESC LIMIT 1").fetchone()
        assert row["kind"] == "embed"
        assert row["status"] == "failure"
        assert row["failure_reason"] == ei.value.reason
        assert row["token_usage"] == ""  # 失败无用量可记
        assert row["output_raw"]         # 错误原话保留
    finally:
        conn.close()
        session.close()


def test_embed_empty_texts_returns_empty(monkeypatch):
    """空输入直接返回空列表，不发网络请求"""
    _scrub_provider_env(monkeypatch)
    g = Gateway(bucket=TokenBucket(0))
    with patch("backend.llm.gateway.requests.post") as mock_post:
        assert g.embed([]) == []
    mock_post.assert_not_called()


# ==================== kind 字段：默认值 / 日预算 / 旧库迁移 ====================

def test_log_call_default_kind_is_chat():
    """log_call / log_attempt 不传 kind → 默认 'chat'（旧写入点行为不变）"""
    path = tempfile.mktemp(suffix=".db")
    session = make_session(path)     # 建库 + SQLAlchemy Session（DAO 用）
    conn = db.get_connection(path)   # sqlite3 直连：仅用于 SELECT 验证
    try:
        log_call(session, step="resume_screening", model="m", input_summary="s",
                 output_raw="o", duration_ms=1, status="success", trace_id="t")

        class _FakeLLM:
            model = "m"

        from backend.llm.log import log_attempt
        attempt = {"ok": True, "data": {}, "output_raw": "o", "duration_ms": 1,
                   "usage": "", "failure_reason": ""}
        log_attempt(session, _FakeLLM(), attempt, step="jd_parse", input_summary="s",
                    retry_count=1, trace_id="t", candidate_id=None, job_id=None)
        kinds = [r["kind"] for r in conn.execute("SELECT kind FROM llm_call_log ORDER BY id")]
        assert kinds == ["chat", "chat"]
    finally:
        conn.close()
        session.close()


def test_daily_budget_counts_chat_only(monkeypatch):
    """日预算只统计 kind='chat'：embed 的 token 不计入"""
    _scrub_provider_env(monkeypatch)
    monkeypatch.setenv("LLM_DAILY_TOKEN_BUDGET", "1000")
    session = make_session()
    try:
        log_call(session, step="resume_screening", model="m", kind="chat",
                 input_summary="s", output_raw="o", duration_ms=1,
                 status="success", trace_id="t", token_usage={"total_tokens": 800})
        log_call(session, step="resume_embed", model="m", kind="embed",
                 input_summary="s", output_raw="o", duration_ms=1,
                 status="success", trace_id="t", token_usage={"total_tokens": 9000})
        assert budget.daily_token_usage(session) == 800          # embed 的 9000 不计入
        assert budget.budget_exhausted(session) is False          # 800 < 1000
    finally:
        session.close()


def test_old_db_migration_adds_kind():
    """旧库（无 kind 列）跑 init_db → 安全补列，旧行默认 'chat'，可重复执行"""
    path = tempfile.mktemp(suffix=".db")
    conn = sqlite3.connect(path)
    # 手工建一个“旧版” llm_call_log（没有 kind 列）
    conn.execute("""CREATE TABLE llm_call_log (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        called_at      TEXT NOT NULL,
        step           TEXT NOT NULL,
        model          TEXT NOT NULL,
        input_summary  TEXT NOT NULL,
        output_raw     TEXT NOT NULL,
        duration_ms    INTEGER NOT NULL,
        status         TEXT NOT NULL,
        failure_reason TEXT NOT NULL DEFAULT '',
        retry_count    INTEGER NOT NULL DEFAULT 1,
        candidate_id   INTEGER,
        job_id         INTEGER,
        token_usage    TEXT NOT NULL DEFAULT '',
        trace_id       TEXT NOT NULL)""")
    conn.execute(
        "INSERT INTO llm_call_log (called_at, step, model, input_summary, "
        "output_raw, duration_ms, status, trace_id) "
        "VALUES ('2026-01-01 00:00:00', 'resume_screening', 'm', 'i', 'o', 1, 'success', 't')"
    )
    conn.commit()
    conn.close()
    db.init_db(path)  # 幂等迁移：ALTER TABLE 补 kind
    db.init_db(path)  # 再跑一次：duplicate column 异常被忽略，不报错
    session = make_session(path)     # SessionLocal() 绑定当前 Engine，DAO 用它写入
    conn = db.get_connection(path)   # sqlite3 直连：仅用于 SELECT 验证
    try:
        row = conn.execute("SELECT kind FROM llm_call_log").fetchone()
        assert row["kind"] == "chat"  # 旧行默认 chat，日预算口径不受影响
        # 补列后可正常写入 embed 行
        log_call(session, step="resume_embed", model="m", kind="embed",
                 input_summary="i", output_raw="o", duration_ms=1,
                 status="success", trace_id="t2")
        kinds = [r["kind"] for r in conn.execute("SELECT kind FROM llm_call_log ORDER BY id")]
        assert kinds == ["chat", "embed"]
    finally:
        conn.close()
        session.close()
