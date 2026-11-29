# 企业招聘智能筛选任务链（F4 可交付版）

基于 Flask 的招聘智能筛选 + 员工政策问答系统。模块一任务链为 **JD 拆解 → 人工闸门确认 → 三态智能筛选 → 置信度分流 → 人工判定**：LLM 负责语义理解（拆解 JD、逐条三态判定、evidence 原文引用），规则层负责确定性计算（分数合成、引用校验、异常降级），所有 LLM 调用落 `llm_call_log` 审计表。模块二为**员工政策智能问答（RAG）**：政策 markdown 入库 → ES+Qdrant 混合检索 → LLM 回答带来源标注 → 引用校验。

F4 在 F3 基础上完成**最小生产级加固**：登录与两角色权限、关键业务操作日志、AI 建议采纳对照字段、异常兜底显式化；其后完成企业级自查修复（安全/数据归属/工程基线，见「问题与改进记录」）与方案B 打分口径落地。随后完成五阶段工程升级（P1 模型网关 / P2 SQLAlchemy 数据层 / P3 Docker Compose 五服务 / P4 模块二 RAG / P5 文档·日志·验收），全量 **162 条测试**。设计决策详见 [docs/design-decisions.md](docs/design-decisions.md)。

## 快速验收（五步，全新环境）

环境要求：**Python ≥ 3.10**（开发与验收环境为 3.12），联网。

```bash
# 1. 创建虚拟环境
python -m venv venv

# 2. 安装依赖（Windows 激活命令为 venv\Scripts\activate）
source venv/bin/activate
pip install -r requirements.txt

# 3. 启动服务（首次启动自动建库并写入种子数据）
python run.py
# 另开一个终端验证健康检查：
#   curl http://127.0.0.1:5000/api/health   → {"ok":true,"engine":"rule"}

# 4. 浏览器打开 http://127.0.0.1:5000
#    自动跳转登录页 → 用演示账号登录（见下节）→ 进入岗位配置页

# 5. 运行测试（162 条，测试与真实 LLM/ES/Qdrant 隔离，不联网、不耗 token）
python -m pytest tests/ -q
```

- 不配置 `.env` 也能完整跑通五步：系统走**规则降级路径**（`engine=rule`），页面1 顶部会显示黄色横幅提示"AI 能力未接入"。
- 需要真实 LLM 时：复制模板并填写三件套（**模板可提交，`.env` 不提交**）：

```bash
cp .env.example .env
# 编辑 .env：OPENAI_BASE_URL / OPENAI_API_KEY / OPENAI_MODEL（任意 OpenAI 兼容端点）
# 可选 LLM_VERBOSE：0=关 1=精简(默认) 2=全文，控制终端实时打印每次调用的输入输出
```

## 新架构与两种启动方式（P2/P3 升级后）

**架构一览（五个服务，`docker-compose.yml`）**：

| 服务 | 镜像 | 职责 | 容器端口 | 宿主端口 |
|---|---|---|---|---|
| `app` | hr-screening-app（python:3.12-slim + gunicorn） | Flask 应用（模块一筛选 + 模块二问答） | 5000 | **15000** |
| `db` | postgres:16-alpine | 主数据存储（九张表） | 5432 | **15432** |
| `es` | hr-screening-es-ik（ES 8.14.3 + IK，Dockerfile.es 自建） | 关键词检索路（IK 中文分词） | 9200 | **19200** |
| `qdrant` | qdrant/qdrant | 向量检索路（政策分块向量 ANN） | 6333/6334 | **16333/16334** |
| `tei` | ghcr.io/huggingface/text-embeddings-inference:cpu-1.7 | 自托管中文向量模型（BAAI/bge-large-zh-v1.5） | 8100 | **18100** |

> 宿主端口统一用 1xxxx 段避开本机常用端口占用；容器间走服务名+标准端口不受影响。
> `app` 通过 `depends_on` 的 `service_healthy` 等四个基础服务健康检查通过才启动；
> 数据全部落 named volume，`docker compose down` 不丢数据（加 `-v` 连卷删除）。

**方式一：本地运行（SQLite + 规则降级，最快上手）**

```bash
python backend/app.py        # 或 python run.py，等价；监听 127.0.0.1:5000
```

**方式二：Docker Compose 全家桶（PostgreSQL + ES + Qdrant + TEI）**

```bash
cp .env.docker.example .env.docker            # 首次（Windows: copy）
docker compose --env-file .env.docker up -d   # 五服务全起
docker compose --env-file .env.docker logs -f app
docker compose --env-file .env.docker down    # 数据卷保留；加 -v 连卷一起删
```

启动后访问 `http://localhost:15000`（容器内 `DATABASE_URL` 自动指向 `db` 服务的
PostgreSQL，ES/Qdrant/TEI 地址由 compose 注入，无需手工配置）。
未创建 `.env.docker` 也能一键启动（compose 内置默认值）。

## 模块二：员工政策智能问答（P4，页面3）

登录后访问 **`/qa`**（`frontend/page3.html`，hr 与 viewer 都可用——问答本身是只读操作）：

- **上传政策（hr）**：粘贴 markdown（如《考勤管理制度》），系统自动分块（约 600 字/块，
  标题跟随正文提供上下文）→ 向量化 → 写 ES 与 Qdrant → 新版本 `active`、旧版本归档
  （历史版本保留可回溯），问答缓存随之失效。任一路索引写入失败则本地不提交，旧版本继续服务。
- **提问（登录即可）**：先查缓存（键含全部政策版本号，政策一更新旧键自然失效）→
  意图闸门（闲聊固定话术零成本）→ 混合检索（ES 关键词 + Qdrant 向量，RRF 按名次融合）→
  LLM 只依据召回原文作答并标注 `[来源:doc_key#seq]` → 引用校验（摘句必须逐字是召回原文
  子串，不过带错误清单重试 ≤2 次，仍不过就规范拒答并记 badcase）。
- **坏例运营（hr）**：`GET /api/qa/badcases` 查看所有拒答/引用失败的提问，是补齐知识库
  与评测 prompt 的原料。
- 15 个组件的"为什么这么设计"逐条见 **[docs/design-decisions.md](docs/design-decisions.md)**。

## 登录与角色权限（F4 最小权限组）

**两个演示账号**（密码在 `.env`，模板见 `.env.example`；生产务必修改）：

| 账号 | 默认密码 | 角色 | 权限 |
|---|---|---|---|
| `admin` | `admin123` | hr | 全部操作：判定/撤销/删除/导入/分析/配置岗位 |
| `guest` | `guest123` | viewer | **只读**：可查看列表与详情，所有写操作返回 403 |

- 未登录访问页面 → 跳转 `/login`；未登录调用 API → `401 {"code":"UNAUTHORIZED"}`
- viewer 点击置灰按钮 → 前端提示"只读角色无权执行此操作"；绕过前端直调接口 → `403 {"code":"FORBIDDEN"}`
- 账号配置项：`HR_USER` / `HR_PASSWORD` / `VIEWER_USER` / `VIEWER_PASSWORD`，会话密钥 `SECRET_KEY`（均在 `.env`）

## 操作日志与可观测（F4）

- **`audit_log` 表**：谁、什么时候、对哪个对象、做了什么、变更前后、成功与否、失败原因。覆盖：判定、撤销、导入、删除、清空、发起分析、保存岗位、JD 确认、登录、越权尝试（401/403 也留痕）
- 查询：`GET /api/audit?limit=100`（登录后可读，新→旧），判定等写接口响应带 `audit_id` 可回查
- **`llm_call_log` 表**（F3 已有）：每次 AI 调用的输入摘要/原始输出/耗时/token/失败分类/trace_id
- **AI 结果采纳对照**（F5 评测字段，落 `result` 表）：
  - `degraded`：是否非 AI 结果（1=规则降级/兜底）
  - `error_category`：`no_llm` / `ai_timeout` / `ai_refusal` / `ai_invalid_json` / `short_resume`
  - `ai_adopted`：人工终判是否采纳 AI 建议（1/0，无建议或撤销后为 NULL）

## 异常兜底（F4 显式化）

| 异常场景 | 系统行为 | 用户可见提示 |
|---|---|---|
| LLM 未配置 | 全部走规则打分，结果 `degraded=1, error_category=no_llm` | 页面1 黄色横幅 + 页面2 卡片「⚠ 规则降级·非AI」标签 + 详情横幅 |
| AI 调用超时/拒答/格式非法 | 按类型消耗重试预算，耗尽后降级规则打分并强制优先队列 | 详情横幅显示人话原因，HR 可继续手工判定 |
| 简历 <30 字 | 不调 LLM，规则兜底 + 优先队列 | `error_category=short_resume`，详情横幅提示 |
| 后端未启动 | 前端所有请求报错统一提示 | 页面1 红色横幅 + toast"后端未启动" |
| 批量分析部分失败 | 失败者转优先队列，不中断整批 | toast 列出失败人数与原因示例 |

**兜底原则：AI 挂了业务不断**——降级结果照常入库、照常可人工判定，AI 恢复后可单人「重新分析」重跑。

## 打包交付

```bash
python package.py
```

生成 `../方曾辉-F4-项目交付-YYYYMMDD.zip`，自动排除：虚拟环境、`.env`、`__pycache__`/`.pytest_cache`/IDE 配置、运行时数据库。脚本内置自检：若包内混入 `.env` 或虚拟环境会报错拒绝产出。

## 功能特性

- **登录与最小权限（F4）**：session 会话登录页，hr/viewer 两角色，写接口统一 `require_hr` 守卫
- **关键业务操作日志（F4）**：`audit_log` 记录谁做了什么、结果如何，越权尝试也留痕
- **JD 拆解（闸门 1 前半）**：粘贴 JD 原文 → LLM 拆解为结构化岗位要求（must/bonus 技能带 JD 原文出处 source、含糊点 unclear 清单）→ 预填表单 → HR 核对修改后确认入库才生效；未确认岗位发起筛选会被接口拒绝（强闸门）
- **三态智能筛选**：对每条岗位要求输出 matched / unmatched / insufficientEvidence 三态判定，evidence 为简历原文逐字引用（10–80 字），系统做原文子串校验，失败回环重试 ≤2 次
- **分数与参考结论**：分数由规则层按固定分值表从三态判定加权合成（LLM 不输出分数；方案B：**必备条件不设中间分**，简历没提到 = 一分不得，加分/经验/学历保留中间分）；结论固定档位 ≥70 通过 / 50–69 待复核 / <50 淘汰；模型另给「建议通过/建议待复核/建议淘汰」三态建议，与分数档位**双视角并列展示，不一致时高亮**
- **AI 建议采纳对照（F4）**：人工判定时自动记录是否采纳 AI 建议（`ai_adopted`），详情页展示"已采纳/未采纳"
- **置信度分流**：AI 置信度 < 岗位置信度阈值（page1 可调，默认 0.6）→ 优先处理队列，否则可批量；异常场景（证据捏造、约束违规、超短简历等）强制优先
- **人工复核（闸门 2）**：通过/淘汰/待复核三值判定、撤销、批量操作、待复核二次判定；AI 只出建议，终判权在 HR
- **可观测与审计**：LLM 调用落 `llm_call_log`（12 字段）、业务操作落 `audit_log`，trace_id 串联拆解→筛选整条链路
- **异常降级**：LLM 超时/非法 JSON/拒答按类型消耗重试预算，耗尽后降级规则打分并转人工；简历 <30 字不调 LLM 直转优先队列；模型输出裸终态词被黑名单作废并强制转人工

## 项目结构

```
项目/
├── run.py                ← 一键启动入口（等价 python backend/app.py）
├── requirements.txt      ← 依赖列表（UTF-8）
├── .env.example          ← 环境变量模板（应用/数据库/检索/模型四段；.env 不提交）
├── .env.docker.example   ← Docker Compose 环境变量模板（数据库/检索/模型三段）
├── docker-compose.yml    ← P3 五服务编排（db/es/qdrant/tei/app，含健康检查依赖链）
├── Dockerfile            ← app 镜像（slim + gunicorn 单 worker 多线程）
├── Dockerfile.es         ← ES 8.14.3 + IK 分词自建镜像
├── package.py            ← 规范打包脚本（排除密钥/虚拟环境/缓存）
├── docs/
│   └── design-decisions.md ← 15 个组件的设计决策（面向新手 + 面试一句话）
├── backend/
│   ├── __init__.py       ← Flask 应用工厂（登录守卫 + 最小结构化 logging）
│   ├── app.py            ← 开发服务器入口
│   ├── config.py         ← 配置读取（load_dotenv）
│   ├── auth.py           ← F4 登录会话 + hr/viewer 角色守卫
│   ├── audit.py          ← F4 操作日志写入/查询（audit_log）
│   ├── database.py       ← P2 SQLAlchemy 数据层：Engine 单例 + Session 请求级
│   ├── orm.py            ← P2 九张表 Declarative 模型（唯一建表依据）
│   ├── db.py             ← SQLite 兼容壳（init_db：ORM create_all + 旧库 ALTER 迁移）
│   ├── models.py         ← 数据 CRUD（含 ai_adopted 计算）
│   ├── schemas.py        ← 字段归一、三态/建议枚举、固定档位
│   ├── matcher.py        ← 规则打分 + 三态分数合成
│   ├── ai_client.py      ← OpenAI 兼容客户端（拆解/筛选 Prompt、失败分类、VERBOSE 打印）
│   ├── screening.py      ← 筛选 Workflow 编排 facade
│   ├── graphs/
│   │   ├── screen_graph.py   ← 模块一任务链状态机（含 degrade/short_resume 兜底打标）
│   │   └── qa_graph.py       ← P4 模块二问答任务链（缓存→意图→检索→回答→引用校验→拒答/收尾）
│   ├── llm/              ← LLM 封装：client / gateway.py（P1 模型网关：限流+审计+多供应商）
│   │                        prompts / parsing / log（llm_call_log 写入）
│   ├── knowledge2/       ← P4 政策知识层：policy（版本化 DAO）/ ingest（分块入库事务编排）
│   │                        retriever（ES+Qdrant 混合检索+RRF）/ es_client / qdrant_client
│   │                        qa_cache（按版本失效缓存）/ badcase（坏例落库）
│   ├── domain/           ← 纯函数域层：scoring / recall / evidence / guardrail / budget（日预算按 kind 分离）
│   ├── services/
│   │   └── batch_runner.py ← SSE 批量分析后台线程（SessionLocal 会话隔离）
│   ├── routes.py         ← 业务编排（_llm_client / _analyze_candidate）
│   ├── api/              ← HTTP 端点：auth / audit / results / candidates / analyze /
│   │                        jobs / qa（模块二问答+政策上传+坏例）/ skills / pages …
│   └── seed.py           ← 种子数据
├── frontend/             ← login.html / page1 / page2 / page3.html（P4 问答页）/ app.js / style.css
├── tests/                ← 162 条测试（conftest.py 隔离真实 LLM/ES/Qdrant；support.py 登录客户端）
└── data/                 ← 运行时数据库（自动生成，不打包）
```

> 演示素材（`AI产品经理JD-模拟输入.md`、5 份 `简历-*.txt`）位于项目上级 F3 文件夹，与交付报告一并提供，不随本包提交。

## 数据库说明

默认 SQLite，`data/app.db` 首次启动自动创建并导入种子数据，删除后重启自动重建（旧库自动补表补列）；
Docker 部署切换为 PostgreSQL（`DATABASE_URL=postgresql+psycopg://...@db:5432/appdb`），
建表统一走 `backend/orm.py` 的 SQLAlchemy 模型（`create_all` 幂等，双方言通用）。

**九张表**：`job`（岗位配置，含 JD 原文/确认状态/trace_id/置信度阈值）、`candidate`（简历，内容指纹防重）、`result`（筛选结果，含三态明细/队列/模型建议/`degraded`/`error_category`/`ai_adopted`）、`llm_call_log`（LLM 调用审计，14 字段，`kind` 区分 chat/embed）、`audit_log`（业务操作日志）、`skill_synonym`（技能同义词库）、`policy_doc`（政策文档版本化，同 doc_key 多版本共存、至多一个 active）、`policy_chunk`（政策分块，引用标注 seq 的来源）、`qa_badcase`（问答坏例：拒答/引用失败/举报，只追加不改），以及 `sqlite_sequence`（系统内部）。

## API 接口

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| POST | `/api/login` | 公开 | 登录（写会话）；失败统一"账号或密码错误" |
| POST | `/api/logout` | 登录 | 退出登录 |
| GET | `/api/me` | 登录 | 当前用户/角色 |
| GET | `/api/health` | 公开 | 健康检查（engine 标注当前 AI 是否配置） |
| GET | `/api/audit` | 登录 | 操作日志查询（`?limit=`） |
| GET/POST | `/api/job` | 登录 / hr | 读/存岗位配置 |
| POST | `/api/jd/parse` | hr | AI 拆解 JD（不落库，返回预填结构+trace_id） |
| POST | `/api/jd/parse-confirm` | hr | HR 确认拆解结果入库（status=已确认） |
| GET | `/api/candidates?include_result=1` | 登录 | 候选人列表（含结果；**默认不带简历全文**，`include_resume=1` 显式带，`page`/`page_size` 分页） |
| GET | `/api/candidates/<id>` | 登录 | 单个候选人详情（含简历全文；前端看详情/完整简历时按需拉取） |
| POST | `/api/candidates`、`/api/candidates/batch` | hr | 单个/批量导入简历（指纹去重） |
| POST | `/api/candidates/<id>/analyze` | hr | 单人分析 |
| POST | `/api/analyze-all`、`GET /api/analyze-all/stream` | hr | 批量分析（同步 / SSE 流式） |
| POST | `/api/results/<id>/decision` | hr | 人工判定（通过/淘汰/待复核），记 audit + ai_adopted |
| POST | `/api/results/<id>/clear` | hr | 撤销判定 |
| DELETE | `/api/candidates/<id>` / `/api/candidates` | hr | 删除/清空候选人 |
| POST | `/api/qa` | 登录 | 政策问答：`{"question"}` → `{answer, citations, from_cache, refused, badcase_recorded}` |
| POST | `/api/qa/policy` | hr | 上传/更新政策 markdown（分块→向量化→写 ES/Qdrant→新版本生效） |
| GET | `/api/qa/policy` | 登录 | 当前生效的政策版本列表 |
| GET | `/api/qa/badcases?limit=` | hr | 问答坏例列表（拒答/引用失败，供知识库运营） |

> 未登录 → 401 `UNAUTHORIZED`；viewer 调用 hr 接口 → 403 `FORBIDDEN`；错误体统一 `{ok:false, code, message}`。

## 故障排查（F4）

| 现象 | 原因 | 处理 |
|---|---|---|
| 打开页面跳到登录页但账号登不上 | `.env` 改过账号或没生效 | 核对 `HR_USER/HR_PASSWORD`，重启服务 |
| 提示"AI 能力未接入" | 未配置 LLM 三件套 | `cp .env.example .env` 填三件套后重启 |
| 提示"后端未启动" | `python run.py` 没跑或端口被占 | 启动服务；换端口改 `run.py` |
| AI 分析全走"规则降级" | LLM 配置错误/网络不通 | 看终端 `LLM_VERBOSE=2` 日志；检查 base_url/api_key/model |
| 测试失败 | 环境残留 LLM 配置 | 测试自带隔离（conftest 清空 LLM 环境变量），直接 `pytest tests/ -q` |
| 忘记演示密码 | — | 查 `.env.example` 默认值，或改 `.env` 后重启 |

## 问题与改进记录（F4→加固，只记真实存在项）

| # | 问题 | 影响 | 当前处置 | 改进方向 |
|---|---|---|---|---|
| 1 | 会话签名密钥有代码内默认值 `f4-dev-secret-change-me`，`.env` 不配置等于所有环境共用公开密钥 | 攻击者可伪造会话 cookie 冒充 admin | 默认值仅限本地演示；`.env.example` 标注生产必改 | 部署检查清单列为强制项；启动时检测到默认密钥打印警告 |
| 2 | 登录接口无失败次数限制 | 可被暴力枚举猜密码（演示账号弱口令风险放大） | 密码不区分提示、恒时比对（编码为 bytes，兼容非 ASCII），降低账号枚举信息泄露 | 加失败计数锁定（如 5 次失败锁 10 分钟）或图形验证码；同时强制强密码策略 |
| 3 | 简历与 LLM 日志明文存储于 SQLite，无加密、无保留期、无删除链路设计 | 招聘简历属个人信息，合规场景（个保法）要求最小化存储与可删除 | 删除候选人时同步清 `llm_call_log`（不留孤儿）；数据库文件在 `data/` 被 git 忽略 | 上量前：磁盘加密/字段加密、保留期定时清理、导出脱敏 |
| 4 | `audit_log` 与业务数据同库同权限，能改库的人能改审计 | 审计链在 DBA 面前不防篡改 | 日志尽力而为写入，失败不阻断业务 | 独立存储/append-only/WORM 归档 |
| 5 | SSE 批量分析依赖单进程内存注册表 | 多 worker（gunicorn -w N）部署时流式批量分析跨 worker 失效 | 启动检测到多进程信号打印警告；同步 POST `/api/analyze-all` 可用作替代 | 任务队列（Redis/RQ）外置 run 状态 |
| 6 | Flask 自带服务器非生产级 | 无进程管理、无优雅重启 | README 部署章节给 gunicorn 单 worker 约束 | 反向代理 + gunicorn + systemd |

> 记录原则：只记真实存在、且当前版本**有意取舍**或**留有改进空间**的项；不为凑数编造问题。
> 历史修复（已解决，留档）：存储型 XSS（姓名/技能/理由 innerHTML 未转义）、`hmac.compare_digest` 对非 ASCII 密码抛 TypeError、debug 默认开启、每请求重建表、候选人列表全量返回简历全文、`result` 表缺 `job_id` 导致换岗位后结果归属错误、SQLite 无 `busy_timeout`、依赖未钉版本、无 CI。

## 生产部署

```bash
# 安装（建议锁定解释器版本 3.12）
pip install -r requirements.txt

# 生产启动：gunicorn 单 worker（SSE 批量分析的进程内注册表约束，见问题记录#5）
pip install gunicorn
gunicorn -w 1 --threads 4 -b 127.0.0.1:5000 "backend:create_app()"

# 容器化替代：Docker Compose 五服务全家桶（内置同样为 gunicorn 单 worker 配置）
# docker compose --env-file .env.docker up -d   ← 见「新架构与两种启动方式」章节
```

**上线前检查清单（强制）**：

| 项 | 要求 |
|---|---|
| `SECRET_KEY` | `.env` 覆盖为随机长字符串（默认值可伪造会话） |
| `HR_PASSWORD` / `VIEWER_PASSWORD` | 改掉 `admin123`/`guest123` 弱口令 |
| `DEBUG` | 留空或 0（Werkzeug 调试器可被利用执行代码） |
| HTTPS | 反向代理（nginx/caddy）终止 TLS，勿直暴露 5000 端口 |
| workers | 固定 `-w 1`（多 worker 下 SSE 批量分析失效，启动时会告警） |
| LLM 预算 | 按需设置 `LLM_DAILY_TOKEN_BUDGET`（默认 50 万 token/日，0=不限） |
| 数据备份 | 定期备份 `data/app.db`（SQLite 单文件，直接拷贝前先停写或用 `.backup`） |

## 测试

```bash
python -m pytest tests/ -q   # 162 条全绿；与真实 LLM/ES/Qdrant 隔离，不联网、不耗 token
```

- `tests/conftest.py` 在导入应用前清空 LLM 环境变量与网关供应商选择器，并把 `DATABASE_URL` 置为哨兵值 `off`（压制 `.env`）——测试全程打 SQLite 临时库，无需 `.env`、不联网、不产生 token 消耗
- 模块一基线：`test_ai_client.py`（7）、`test_matcher.py`（9）、`test_graph.py`（9）、`test_recall.py`（10）、`test_sse.py`（5）、`test_routes.py`（11）、`test_f3_chain.py`（19）
- F4 专项：`test_auth.py`（10，登录/401/403/页面守卫/非 ASCII 密码）、`test_audit.py`（5，操作日志）、`test_eval_fields.py`（5，degraded/error_category/ai_adopted）
- 加固与方案B回归：`test_p1_fixes.py`（6，job_id 归属/换岗重筛/日志级联/busy_timeout/旧库迁移）、`test_p2_fixes.py`（6，入参校验/LLM 日预算/失败原因）
- **P1 模型网关**：`test_gateway.py`（19，供应商注册表解析/令牌桶节奏/chat 回退/embed 落库审计）
- **P2 数据层**：`test_db.py`（7，Engine 单例/请求级 Session/DATABASE_URL 哨兵/双方言建表）
- **P4 模块二**：`test_retriever.py`（11，RRF 融合与单路降级）、`test_qa_cache.py`（6，版本失效键/TTL）、`test_qa_graph.py`（17，意图闸门/引用校验/拒答/badcase 全链路）
- `tests/support.py` 提供 `hr_client()` / `viewer_client()` / `anon_client()` 三种登录态客户端
