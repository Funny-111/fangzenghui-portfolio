# 设计决策记录（docs/design-decisions.md）

> 面向代码新手的「为什么这么设计」清单：每个组件先用 3-6 句讲清动机与取舍，
> 再给一句可以直接在面试里说的总结。所有组件均可独立测试（依赖注入），162 条
> 测试全程不打真实网络。按调用链顺序排列。

## 1. 模型网关（backend/llm/gateway.py）

所有 LLM / Embedding 调用只有一个出口：业务代码永远不直接发 HTTP，全部经
`Gateway.chat()` / `Gateway.embed()` 进出。换模型厂商只改环境变量——
`LLM_PROVIDER_<NAME>_BASE_URL/_API_KEY/_MODEL` 三件套定义供应商，
`LLM_PROVIDER_CHAT` / `LLM_PROVIDER_EMBED` 选择器指名用谁，运行时实时读环境变量，
不改代码不重启即可热切换。限流在出口统一计数放行（多个调用方并发也不会把供应商
配额打爆），审计在出口统一落 `llm_call_log`（chat 与 embed 用同一个 kind/step/model
口径，一张表看全链路调用次数与花费），失败分类在出口判定一次（timeout / auth_error
等），上层重试与降级逻辑直接复用。配置指向了不完整的三件套时抛 `GatewayError`
响亮失败——配置写错绝不能悄悄回退到别的供应商。

**面试一句话：** 所有模型调用收敛到一个网关类，限流、审计、失败分类、多供应商
切换都只在这一处改，业务层零改动换模型。

## 2. 令牌桶限流（gateway.TokenBucket）

限流算法选令牌桶：桶里放令牌，一次调用消耗一个，按 `rpm/60` 每秒匀速补充，
桶满时允许突发、桶空时排队等待——比"固定窗口计数"更平滑，不会在窗口边界瞬间
打出双倍流量。`rpm=0` 视为不限流直接放行；桶容量强制至少为 1（容量小于 1 会
永远攒不出一个令牌，`acquire` 死等）；`acquire(timeout)` 支持最多等多少秒，
等不起时由调用方决定算不算失败。实现用 `threading.Lock` 保护令牌数、用
`time.monotonic()` 计算补充量（monotonic 不受系统改时间影响），网关进程级单例
保证全进程共享同一只桶——桶不共享就没有限流效果。

**面试一句话：** 令牌桶按每分钟请求数匀速放行、允许突发、线程安全，网关单例让
全进程共享同一只桶，把供应商配额保护在出口处。

## 3. SQLAlchemy 数据层（backend/database.py + backend/orm.py）

九张表只在 `orm.py` 写一遍 Python 模型，建表统一走 `Base.metadata.create_all`
（幂等，已存在的表自动跳过），测试跑 SQLite、生产跑 PostgreSQL，切库只改
`DATABASE_URL` 一个环境变量，业务代码零改动。分工上：Engine 是"连接工厂+池"，
创建要解析 URL、初始化驱动，成本高且线程安全，所以全局单例进程内一份；
Session 是一次业务操作的"记事本"（工作单元，攒一批修改一次提交），跨请求复用
会把上一个请求的缓存和未提交数据带给下一个请求，所以 Session 一请求一个，
挂在 Flask `g` 上、请求结束由 teardown 自动关闭。测试选 SQLite 临时文件库
而不是内存库：内存库跨线程要 StaticPool 退化成单连接，并发写反而更慢；文件库
天然多连接，再配 `check_same_thread=False`（连接可能被其他线程复用）、
`busy_timeout=5000`（并发写等锁而不是立即报 database is locked）、WAL
（读写不互斥，后台线程写库时请求线程照样可读）。

**面试一句话：** Engine 全局单例管连接、Session 一请求一个管工作单元，九张表
一份 ORM 模型同时跑 SQLite（测试）与 PostgreSQL（生产），换库只是换 URL。

## 4. SSE 后台线程 Session 隔离（backend/services/batch_runner.py）

SSE 批量分析在 daemon 线程里跑，它绝不能复用发起请求的那个 Session：
第一，请求会话挂在 Flask `g` 上，请求结束的 teardown（`close_conn`）会把它关掉，
后台线程还在用时就会操作已关闭的会话；第二，SQLAlchemy Session 不是线程安全的，
跨线程共享可能一边在 flush 一边在 commit，数据错乱。所以后台线程自己
`with SessionLocal() as session` 开、with 块结束自动关——"谁用谁开、用完就关"。
线程里还先 `database.get_engine(db_path)` 确保 Engine 指向本任务的库
（测试轮换临时库时同步重建），并 `push app context`（routes 里依赖 current_app）。

**面试一句话：** 请求级 Session 随请求结束被 teardown 关闭且跨线程共享不安全，
SSE 后台线程必须自开 SessionLocal 会话、自管生命周期。

## 5. Docker Compose 五服务编排（docker-compose.yml）

五个服务：`db`（PostgreSQL 16 主数据）、`es`（Elasticsearch 8.14.3 + IK，自建
Dockerfile.es）、`qdrant`（向量库）、`tei`（自托管中文向量模型）、`app`
（Flask + gunicorn 单 worker 多线程）。每个服务都带 healthcheck——
`pg_isready` 探库、`curl _cluster/health` 探 ES、bash 内建 `/dev/tcp` 探
Qdrant 端口（镜像里没有 curl）、`/health` 探 TEI、python 标准库 urllib 探
`/api/health`（slim 镜像也没有 curl）；`app` 用 `depends_on` 的
`condition: service_healthy` 等四个基础服务健康了才启动，避免"应用先起、
数据库还没就绪"的启动竞态。宿主机端口统一用 1xxxx 段（15000/15432/19200/
16333/18100）避开本机已有 Docker 栈占用的常用端口，容器间仍走服务名+标准端口。
数据全部落 named volume（down 不丢库），ES 默认禁用 mmap 免改宿主机内核参数，
没有 `.env.docker` 时靠 `${VAR:-默认值}` 也能一键启动。

**面试一句话：** 五个服务各带 healthcheck，app 用 depends_on 的 service_healthy
把启动顺序变成依赖链，一条 `docker compose up -d` 起全家且顺序可依赖。

## 6. PostgreSQL 选型（为什么不一直用 SQLite）

SQLite 是单写者：并发一上来写就互相等锁，也没有真正的多用户并发、事务隔离与
在线备份能力；PostgreSQL 有 MVCC 并发写、完善的事务隔离、`pg_dump` 在线备份，
是生产主库的合理选择。简单关键词场景 PostgreSQL 自带 tsvector 全文索引确实够用，
但中文分词效果弱（默认按字切），而政策问答恰恰依赖中文分词质量，所以检索职责
从主库剥离给 Elasticsearch（见下一条），主库只做可靠存储——存储与检索职责分离，
各自用最合适的工具。两套库之间由 SQLAlchemy 方言层屏蔽：`orm.py` 一份模型，
`create_engine(DATABASE_URL)` 一行决定连谁，测试 SQLite（秒级建库、跑完即删），
生产 PostgreSQL，互不迁就。

**面试一句话：** 测试用 SQLite 图快、生产用 PostgreSQL 图并发与备份，
中文全文检索单独交给 ES——主库管存储、检索层管召回，SQLAlchemy 让切库只是换 URL。

## 7. Elasticsearch + IK 中文分词（backend/knowledge2/es_client.py）

关键词检索路选 ES：中文必须分词，ES 默认 standard 分析器按单字切，
"带薪年休假天数"切不成词；IK 的 `ik_max_word` 在索引时切细粒度、`ik_smart`
在查询时切粗粒度，是中文检索的标配组合。IK 是插件，用自建 `Dockerfile.es`
在构建期给官方镜像装同版本插件（8.14.3 必须对 analysis-ik-8.14.3，版本错一个
都装不上）。集群没装 IK 时 `ensure_index` 自动回退 standard——分词质量下降
但功能还在，运维疏忽不该让整个政策模块起不来。索引 `_id` 固定为
`doc_key#版本#seq`，重复入库是幂等覆盖不产生重复文档；检索时用 keyword 字段
`ref` 过滤"当前 active 版本"，索引里的旧版本数据天然召回不了。客户端用
requests 直调 REST API 而不引入官方 SDK：只用建索引/bulk/search/delete 四个
动作，不值得拖一整套 SDK 依赖。

**面试一句话：** ES 负责关键词路，IK 分词解决中文词面不一致——索引用
ik_max_word、查询用 ik_smart，没装 IK 自动回退 standard 保功能不保精度。

## 8. Qdrant 向量库（backend/knowledge2/qdrant_client.py）

向量检索路选 Qdrant：政策分块向量化后存进去，用余弦相似度做 ANN 召回，
负责"年假能休几天 ↔ 带薪年休假天数"这种词面不同语义相近的匹配。集合维度由
第一次入库时的 embedding 结果决定、不写死（不同厂商 embedding 维度不同）；
每个点的 id 用 `sha256(doc_key#版本#seq)` 前 15 位转整数——同一分块的 id
稳定不变，重复入库幂等覆盖。payload 里带原文与版本信息，检索时按 active 版本
`ref` 过滤，旧版本向量天然失活。同样用 requests 直调 REST，不引官方 SDK
（qdrant-client 拖 grpcio 重依赖，违背项目依赖极简原则）。

**面试一句话：** Qdrant 存政策分块向量做语义召回，点 id 用复合键 hash 保证
幂等，检索按 active 版本过滤让旧向量自动失效。

## 9. TEI 自托管 Embedding（compose tei 服务）

Embedding 模型选自托管 TEI（Text Embeddings Inference）跑 `BAAI/bge-large-zh-v1.5`，
而不是调云厂商向量接口，理由有三：政策与简历是敏感数据，自托管保证数据不出内网；
按 token 计费的 embedding 在批量入库场景费用可观，自托管零调用费；断网环境
（内网部署常态）也能跑。TEI 暴露 OpenAI 兼容的 `/v1/embeddings` 端点，所以模型
网关不需要为它单独写协议——按供应商规约填三件套即可接入（TEI 不校验鉴权，
API_KEY 填占位非空串）。镜像挂卷缓存模型（首次下载约 1.3GB，之后秒级启动），
`HF_ENDPOINT` 默认指境内镜像站保证首次下载可达。

**面试一句话：** 向量模型用 TEI 自托管在内网——敏感数据不出门、没有按 token
计费、断网也能跑，OpenAI 兼容端点让网关零改动接入。

## 10. 混合检索 + RRF 融合（backend/knowledge2/retriever.py）

单路检索各有盲区：只有 ES 关键词，员工问"年假能休几天"、文档写"带薪年休假
天数"，词面不一致就召回不了；只有 Qdrant 向量，政策编号、专有名词这类必须
字面命中的查询反而不稳（数字与缩写对 embedding 是噪音）。所以两路各取 top10，
用 RRF（Reciprocal Rank Fusion，k=60）融合：每条按"名次倒数"求和
`score = Σ 1/(k + rank)`，取 top5（QA_TOP_K 可调）。RRF 只看名次不看原始分——
ES 的 BM25 分和余弦相似度根本不可比，RRF 天然免调融合权重，是业界混合检索的
默认做法。降级约定：ES 挂了只用向量路、Qdrant 挂了只用关键词路、两路都挂返回
空走"零召回拒答"——检索是只读操作，失败不该炸接口，宁可少答不答错；
但 Embedding 未配置是能力缺失，GatewayError 直接向上抛报结构化错误，不做半残降级。

**面试一句话：** 关键词与向量两路召回、RRF 按名次倒数融合——不看原始分数
免调权重，任一路故障自动降级到另一路，两路都挂就规范拒答。

## 11. 意图闸门（qa_graph.intent_gate）

问答链路第一步（缓存未命中后）先分意图：整句只有问候/寒暄词（你好/谢谢/再见等）
才算闲聊，直接返回固定话术——不检索、不调 LLM、不写缓存、不记 badcase，
闲聊不值得花一次 LLM 调用。用规则白名单（正则）而不是 LLM 判意图：规则可预期、
可测试、零成本，LLM 判意图反而引入不确定性。白名单之外一律进政策链路——
"下个月几号发工资"没有命中任何关键词，但它就是政策问题，宁可多检索一次
也不能当闲聊硬答。零召回时直接规范拒答：RAG 的可信度来自"政策原文在手"，
库里没有相关片段还硬答就是编造。

**面试一句话：** 意图闸门用规则白名单而非 LLM 分流——闲聊固定话术零成本，
政策问题宁可多检索也不闲聊硬答，零召回就规范拒答不编造。

## 12. 引用校验 citation_check（qa_graph.citation_problems）

模型输出必须过四条校验才能返给用户：回答里必须有 `[来源:doc_key#seq]` 标注；
每个标注必须真的在召回片段里（防编造来源编号）；quotes 摘句必须逐字摘自对应
片段原文——去空白归一化后做子串 in 校验，与模块一 evidence 校验完全同口径，
容忍换行/空格差异但不容忍改写；每个标注在 quotes 里必须有摘句佐证（防"标了
来源却拿不出原文"）。校验失败时把问题清单反馈给模型重试 ≤2 次（给模型一次
"看着错误反馈改答案"的机会），仍失败转规范拒答并记 badcase(citation_fail)——
绝不带病上线。每次 LLM 调用（含每次重试）都落一行 `llm_call_log`，与模块一
口径一致，审计能看全链路调用次数、耗时与 token。

**面试一句话：** 每条论断必须标来源、摘句必须逐字是召回原文的子串——校验不过
带着错误清单重试，仍不过就拒答留证，LLM 编造不了能出门的答案。

## 13. 问答缓存按政策版本失效（backend/knowledge2/qa_cache.py）

缓存键不是问题本身，而是 `sha256(规范化问题 + 全部 active 政策的 doc_key:version
组合)`：只用问题做键，HR 更新政策后旧答案还在缓存里，员工就拿到过期口径；
把版本组合一起 hash 进键，任何一个文档上传新版本，旧键的 hash 自然对不上新键
——旧缓存永远不会再被命中，这是"版本失效"，不需要遍历清理。版本失效是主机制，
TTL 只是兜底（防长期没人传新政策、答案话术迭代了旧缓存还在）；进程级内存缓存
即可（与 SSE 注册表同口径的单 worker 部署），重启即清，不引入额外存储。
ingest 成功后顺带 `clear()` 主动释放旧键内存。

**面试一句话：** 缓存键把"全部政策当前版本号"一起 hash——任何政策更新旧键
自然失配，不清理任何东西就实现了版本失效。

## 14. badcase 记录（backend/knowledge2/badcase.py）

拒答不等于系统坏了：零召回说明知识库缺这块内容，引用校验失败说明模型在编造
——这两种数据是"补知识库 / 评 prompt"最值钱的原料，单独落 `qa_badcase` 表
（只追加不改），reason 枚举 refuse / citation_fail / user_report（举报留作
前端后续接入）。与 audit_log 的分工：audit 记"人对系统做了什么"，消费方是
审计；badcase 记"系统没答好什么"，消费方是知识库运营与评测。有一个刻意的
排除：AI 服务故障（超时/网络）导致的拒答不记 badcase——服务挂了不是知识库
的锅，落进去会污染补库数据。

**面试一句话：** 把每一次拒答和引用失败落成可运营的坏例表——badcase 是知识库
补缺和评测的原料，不是事故，而服务故障被刻意排除以免污染数据。

## 15. 日预算按 kind 分离统计（backend/domain/budget.py + llm_call_log.kind）

`llm_call_log` 加了 `kind` 字段区分 chat / embed 两类调用，当日 token 预算
（`LLM_DAILY_TOKEN_BUDGET`，默认 50 万，0=不限）只统计 `kind='chat'` 的行：
预算护栏管的是按量计费的对话调用费用，embedding 向量化不占预算（自托管 TEI
本来零费用，把向量调用算进预算只会逼着业务提前降级）。统计按 `called_at`
当日日期前缀过滤后对 `token_usage` 里的 total_tokens 求和，单行 JSON 解析失败
跳过不拖垮整体判断；超限后当天所有 AI 调用走规则降级路径
（`error_category=ai_budget_exhausted`），业务不中断。重试预算也按失败分类
分账：timeout/refusal 各 1 次、invalid_json 2 次（第二次加严格格式约束），
auth/other 不重试。

**面试一句话：** 日志表用 kind 区分对话与向量化两类调用，日预算只数 chat 的
token——费用护栏管住按量计费的部分，自托管向量不占预算。
