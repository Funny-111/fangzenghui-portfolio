"""六张表的 SQLAlchemy Declarative 模型（唯一建表依据，字段对照旧 SCHEMA）

为什么把表写在这里：
- 一份 Python 模型同时描述 SQLite 和 PostgreSQL 的表结构，建表用
  Base.metadata.create_all（幂等，已存在的表自动跳过），不用再维护两份 DDL；
- 主键写法：`id: Mapped[int] = mapped_column(Integer, primary_key=True)`。
  在 SQLite 上生成 `INTEGER PRIMARY KEY`（天然自动递增）；
  在 PostgreSQL 上 SQLAlchemy 按 autoincrement 生成 Identity/SERIAL，
  两种方言兼容，等价旧 SCHEMA 的 `INTEGER PRIMARY KEY AUTOINCREMENT`；
- 字符串默认值用 server_default（进 DDL），与旧库 ALTER 补列的 DEFAULT 保持一致，
  旧库迁移出来的行和新库新插入的行取值口径相同；
- audit_log 的变更前后详情仍存 TEXT 一列（detail_json，JSON 字符串）——
  审计记录只追加不修改，无查询内结构化需求，TEXT+JSON 最简单也最稳。

给代码新手的对应关系：
- Mapped[str] / Mapped[int] 是 Python 类型注解，帮 IDE 提示；真正建表的是
  mapped_column 里的 Text / Integer / Float 这些 SQLAlchemy 类型。
"""
from __future__ import annotations

from sqlalchemy import Float, ForeignKey, Index, Integer, Text, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """所有模型的公共基类：create_all 时收集全部表"""
    pass


class Job(Base):
    """岗位要求（覆盖式保存：读取时按 id 倒序取最新一条）"""
    __tablename__ = "job"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    exp_years: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    edu_requirement: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'不限'"))
    threshold: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("70"))
    skills_json: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'[]'"))
    constraints: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    jd_raw: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    parse_json: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'已确认'"))
    trace_id: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    conf_threshold: Mapped[float] = mapped_column(Float, nullable=False, server_default=text("0.6"))


class Candidate(Base):
    """候选人（resume_hash 唯一：同一份简历内容只能导入一次）"""
    __tablename__ = "candidate"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    resume_text: Mapped[str] = mapped_column(Text, nullable=False)
    resume_hash: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    # AI 客服进度查询凭证：投递/导入成功后由系统生成，随候选人 1:1
    # （求职者凭码查自己的进度，不需要账号体系；旧库经 init_db 补列回填）
    query_code: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    created_at: Mapped[str] = mapped_column(Text, nullable=False)


class Result(Base):
    """筛选结果（candidate 1:1，candidate_id 唯一；重筛即覆盖）"""
    __tablename__ = "result"
    __table_args__ = (
        Index("idx_result_candidate", "candidate_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # ON DELETE CASCADE：删候选人时 DB 自动删结果（依赖连接的 foreign_keys=ON）
    candidate_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("candidate.id", ondelete="CASCADE"),
        nullable=False, unique=True,
    )
    # ON DELETE SET NULL：岗位被删时结果保留，归属置空（未知 ≠ 谎报）
    job_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("job.id", ondelete="SET NULL"),
        nullable=True,
    )
    score: Mapped[int] = mapped_column(Integer, nullable=False)
    confidence: Mapped[str] = mapped_column(Text, nullable=False)
    conclusion: Mapped[str] = mapped_column(Text, nullable=False)
    skill_matches_json: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'[]'"))
    reason: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    engine: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'rule'"))
    exp_found: Mapped[int | None] = mapped_column(Integer, nullable=True)
    edu_found: Mapped[str | None] = mapped_column(Text, nullable=True)
    human_decision: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    queue: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'batch'"))
    need_human: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    verdicts_json: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'[]'"))
    degraded: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    error_category: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    ai_adopted: Mapped[int | None] = mapped_column(Integer, nullable=True)


class LlmCallLog(Base):
    """LLM 调用日志：每次调用（每次重试）一行；kind 区分 chat / embed 用量口径"""
    __tablename__ = "llm_call_log"
    __table_args__ = (
        Index("idx_llm_log_trace", "trace_id"),
        Index("idx_llm_log_candidate", "candidate_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    called_at: Mapped[str] = mapped_column(Text, nullable=False)
    step: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'chat'"))
    model: Mapped[str] = mapped_column(Text, nullable=False)
    input_summary: Mapped[str] = mapped_column(Text, nullable=False)
    output_raw: Mapped[str] = mapped_column(Text, nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    failure_reason: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    candidate_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    job_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    token_usage: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    trace_id: Mapped[str] = mapped_column(Text, nullable=False)


class SkillSynonym(Base):
    """技能同义词知识库（表为空时由 seed 播种）"""
    __tablename__ = "skill_synonym"
    __table_args__ = (
        Index("idx_syn_skill", "skill"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    skill: Mapped[str] = mapped_column(Text, nullable=False)
    synonym: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    source: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))


class PolicyDoc(Base):
    """政策文档（版本化）：同一 doc_key 多版本共存，至多一个 active 版本

    「doc_key 唯一」的含义：联合唯一索引 (doc_key, version_no) 保证同一文档
    不会出现两个相同版本号；同一 doc_key 的 active 版本由应用层保证至多一个
    （上传新版本时旧行统一置 archived，见 knowledge2/policy.py）。
    历史版本保留不删：审计可回溯「员工当时看到的政策原文是哪一版」。
    """
    __tablename__ = "policy_doc"
    __table_args__ = (
        Index("uq_policy_doc_key_ver", "doc_key", "version_no", unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    doc_key: Mapped[str] = mapped_column(Text, nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'active'"))
    content_md: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    created_at: Mapped[str] = mapped_column(Text, nullable=False)


class PolicyChunk(Base):
    """政策文档分块（ingest 产物）：doc 1:N chunk，删文档时 DB 级联删块"""
    __tablename__ = "policy_chunk"
    __table_args__ = (
        Index("idx_policy_chunk_doc", "doc_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # ON DELETE CASCADE：删 policy_doc 行时 DB 自动删其分块（依赖连接 foreign_keys=ON）
    doc_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("policy_doc.id", ondelete="CASCADE"),
        nullable=False,
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)


class QaBadcase(Base):
    """问答坏例（只追加不改）：拒答/引用校验失败/用户举报，供补齐知识库与评测"""
    __tablename__ = "qa_badcase"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    created_at: Mapped[str] = mapped_column(Text, nullable=False)


class CsMessage(Base):
    """AI 客服会话消息（只追加不改）：求职者与 AI 客服的一问一答逐条落库

    为什么单独一张表而不是复用 audit_log：
    - 粒度不同：audit_log 记「关键业务操作」，一条一条消息是会话流水，
      答准率/转人工率等客服指标要按意图、按轮次统计，独立表口径干净；
    - 保留 trace_id：一条用户消息触发的意图识别 LLM 调用在 llm_call_log
      里也有同一 trace_id，两张表用 trace_id 对上就是全链路审计。
    session_key 由前端生成（UUID），同一求职者的多轮消息用相同 key 串联。
    """
    __tablename__ = "cs_message"
    __table_args__ = (
        Index("idx_cs_session", "session_key"),
        Index("idx_cs_created", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    session_key: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    role: Mapped[str] = mapped_column(Text, nullable=False)          # user / assistant
    content: Mapped[str] = mapped_column(Text, nullable=False)
    intent: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))  # jd/progress/chat/out（assistant 行记录意图）
    intent_source: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))  # llm / rule（意图识别来源）
    refused: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    trace_id: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))


class AuditLog(Base):
    """关键业务操作日志（只追加不改：谁、何时、对什么、前后值、成功与否）"""
    __tablename__ = "audit_log"
    __table_args__ = (
        Index("idx_audit_created", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    username: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    role: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    action: Mapped[str] = mapped_column(Text, nullable=False)
    object_type: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    object_id: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    detail_json: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'{}'"))
    ok: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    reason: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
