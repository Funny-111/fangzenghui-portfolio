"""示例数据：首次启动为空库时的种子候选人 + 默认岗位 + 技能同义词库

种子只有在 job 表为空时写入（不覆盖用户数据）。
分数经 matcher 规则链 + 同义词召回实测（2026-11-14，SKILL_SYNONYMS 召回后）：
张明89/陈思远100 通过，李雪59/赵小琳50 待复核，王浩20 淘汰——demo 打开即有三档分布。
（召回前口径：陈思远89、赵小琳39；赵小琳因「从0到1」同义召回 +8 分升档。）
"""
from __future__ import annotations

DEFAULT_JOB = {
    "name": "AI产品经理",
    "exp_years": 3,
    "edu_requirement": "本科",
    "threshold": 70,
    "skills": [
        {"name": "理解RAG、Prompt Engineering、Agent", "type": "must"},
        {"name": "PRD撰写", "type": "must"},
        {"name": "业务需求拆解为算法任务", "type": "must"},
        {"name": "从0到1 AI产品上线经验", "type": "bonus"},
        {"name": "理解垂直行业业务逻辑", "type": "bonus"},
    ],
    "constraints": (
        "简历信息不完整时标记为待复核\n"
        "工作经历有明显矛盾时标记异常\n"
        "核心技能无法从简历判断时转人工"
    ),
}

SEED_RESUMES = [
    (
        "张明",
        """张明 | AI产品经理
电话：138-xxxx-8888 | 邮箱：zhangming@email.com

【工作经历】
2021.06 - 至今  某AI科技公司  AI产品经理
- 主导智能客服产品的RAG落地，理解RAG、Prompt Engineering、Agent等核心概念
- 负责PRD撰写，输出包含用户故事、流程图、验收指标、异常回退机制的完整文档
- 牵头将业务需求拆解为算法任务，与算法团队对齐分类、抽取、匹配等子任务
- 曾负责B端产品与金融行业风控AI项目，理解垂直行业业务逻辑
- 有完整产品从立项到上线的经历，管理多版本迭代节奏

【教育背景】
2015 - 2019  XX大学  计算机科学与技术  本科

【技能】RAG、Prompt Engineering、Agent、PRD撰写、需求分析、金融AI""",
    ),
    (
        "陈思远",
        """陈思远 | AI产品经理
电话：136-xxxx-2222 | 邮箱：chensiyuan@email.com

【工作经历】
2020.03 - 至今  某AI初创公司  AI产品负责人
- 熟悉RAG、Prompt Engineering、Agent，主导企业知识库问答产品的技术选型与方案设计
- 负责PRD撰写，建立从需求到验收的产品文档规范
- 将业务需求拆解为算法任务，设计Prompt评估与迭代流程
- 独立负责过AI产品从0到1的完整上线，具备该经验
- 面向金融行业客户交付，理解垂直行业业务逻辑

【教育背景】
2014 - 2018  XX大学  软件工程  硕士

【技能】RAG、Agent、Prompt Engineering、PRD撰写、NLP产品设计""",
    ),
    (
        "李雪",
        """李雪 | 产品经理
电话：139-xxxx-6666 | 邮箱：lixue@email.com

【工作经历】
2020.03 - 至今  某电商公司  高级产品经理
- 负责商品推荐、用户增长等业务产品的需求分析与设计，负责PRD撰写
- 与算法团队协作，将业务需求拆解为算法任务，跟进推荐策略迭代
- 主导用户增长策略，DAU提升30%；有数据分析能力，熟悉SQL与基础Python

2018.07 - 2020.02  某创业公司  产品经理
- 负责移动端产品设计、项目管理与多版本迭代

【教育背景】
2014 - 2018  XX大学  工商管理  本科

【技能】产品设计、PRD撰写、数据分析、SQL、用户增长""",
    ),
    (
        "赵小琳",
        """赵小琳 | 高级产品经理
电话：135-xxxx-9999 | 邮箱：zhaoxiaolin@email.com

【工作经历】
2019.04 - 至今  某消费互联网公司  产品总监
- 负责核心业务线整体规划，管理5人产品团队
- 负责PRD撰写与评审，把控需求质量与排期
- 曾主导一个AI辅助决策工具的从0到1上线

【教育背景】
2015 - 2019  XX大学  市场营销  本科

【技能】产品规划、团队管理、PRD撰写、数据分析""",
    ),
    (
        "王浩",
        """王浩 | UI/UX设计师
电话：137-xxxx-5555 | 邮箱：wanghao@email.com

【工作经历】
2022.01 - 至今  某设计公司  UI设计师
- 负责移动端App界面设计、组件库维护与品牌视觉规范
- 熟练使用Figma、Sketch、Photoshop等设计工具

2020.06 - 2021.12  某广告公司  平面设计师
- 负责品牌宣传物料与线上活动视觉设计

【教育背景】
2016 - 2020  XX艺术学院  视觉传达设计  本科

【技能】Figma、Sketch、Photoshop、Illustrator、UI设计""",
    ),
]


# 技能同义词种子（方案 C 知识库）：canonical 技能名 ↔ 别名/缩写/中英等价
# source=通用同义：行业通行叫法；source=场景同义：与 DEFAULT_JOB 技能相关的表现形式
SKILL_SYNONYMS: list[tuple[str, str, str, str]] = [
    # --- AI / 大模型 ---
    ("RAG", "检索增强生成", "ai", "通用同义"),
    ("RAG", "Retrieval-Augmented Generation", "ai", "通用同义"),
    ("RAG", "知识库检索", "ai", "场景同义"),
    ("RAG", "向量检索", "ai", "场景同义"),
    ("Prompt Engineering", "提示词工程", "ai", "通用同义"),
    ("Prompt Engineering", "提示工程", "ai", "通用同义"),
    ("Agent", "智能体", "ai", "通用同义"),
    ("Agent", "AI Agent", "ai", "通用同义"),
    ("LLM", "大语言模型", "ai", "通用同义"),
    ("LLM", "大模型", "ai", "通用同义"),
    ("LLM", "large language model", "ai", "通用同义"),
    ("机器学习", "ML", "ai", "通用同义"),
    ("深度学习", "Deep Learning", "ai", "通用同义"),
    ("自然语言处理", "NLP", "ai", "通用同义"),
    ("计算机视觉", "CV", "ai", "通用同义"),
    ("多模态", "Multimodal", "ai", "通用同义"),
    ("微调", "Fine-tuning", "ai", "通用同义"),
    ("微调", "finetune", "ai", "通用同义"),
    ("强化学习", "RL", "ai", "通用同义"),
    ("推荐系统", "推荐算法", "ai", "场景同义"),
    ("对话机器人", "chatbot", "ai", "通用同义"),
    ("智能客服", "对话机器人", "ai", "场景同义"),
    ("幻觉", "hallucination", "ai", "通用同义"),
    ("思维链", "Chain-of-Thought", "ai", "通用同义"),
    ("思维链", "CoT", "ai", "通用同义"),
    # --- 编程语言 ---
    ("Python", "py", "lang", "通用同义"),
    ("JavaScript", "js", "lang", "通用同义"),
    ("TypeScript", "ts", "lang", "通用同义"),
    ("Golang", "go", "lang", "通用同义"),
    ("Golang", "Go语言", "lang", "通用同义"),
    ("Java", "JavaSE", "lang", "通用同义"),
    ("C++", "cpp", "lang", "通用同义"),
    ("Kotlin", "kotlin开发", "lang", "通用同义"),
    ("Swift", "iOS开发语言", "lang", "场景同义"),
    ("SQL", "结构化查询语言", "lang", "通用同义"),
    ("R语言", "R统计语言", "lang", "通用同义"),
    # --- 框架 / 中间件 ---
    ("Kubernetes", "k8s", "framework", "通用同义"),
    ("Kubernetes", "K8s集群", "framework", "通用同义"),
    ("Docker", "容器化", "framework", "场景同义"),
    ("Docker", "docker容器", "framework", "通用同义"),
    ("Spring", "Spring Boot", "framework", "通用同义"),
    ("React", "reactjs", "framework", "通用同义"),
    ("React", "React.js", "framework", "通用同义"),
    ("Vue", "vuejs", "framework", "通用同义"),
    ("Vue", "Vue.js", "framework", "通用同义"),
    ("Node.js", "nodejs", "framework", "通用同义"),
    ("LangChain", "langchain框架", "framework", "通用同义"),
    ("TensorFlow", "tf", "framework", "通用同义"),
    ("PyTorch", "torch", "framework", "通用同义"),
    ("Elasticsearch", "ES搜索引擎", "framework", "通用同义"),
    ("Kafka", "消息队列", "framework", "场景同义"),
    ("RabbitMQ", "消息队列", "framework", "场景同义"),
    ("Redis", "缓存数据库", "framework", "场景同义"),
    # --- 数据 ---
    ("数据分析", "数分", "data", "通用同义"),
    ("数据分析", "data analysis", "data", "通用同义"),
    ("数据仓库", "数仓", "data", "通用同义"),
    ("数据仓库", "data warehouse", "data", "通用同义"),
    ("ETL", "数据抽取转换加载", "data", "通用同义"),
    ("A/B测试", "AB实验", "data", "通用同义"),
    ("A/B测试", "ab测试", "data", "通用同义"),
    ("指标体系", "metric体系", "data", "场景同义"),
    ("用户画像", "用户标签体系", "data", "场景同义"),
    ("埋点", "事件跟踪", "data", "场景同义"),
    ("数据看板", "BI报表", "data", "场景同义"),
    ("商业智能", "BI", "data", "通用同义"),
    ("主键", "primary key", "data", "通用同义"),
    ("外键", "foreign key", "data", "通用同义"),
    ("索引", "index", "data", "通用同义"),
    ("报表", "report", "data", "通用同义"),
    # --- 产品 ---
    ("PRD", "产品需求文档", "product", "通用同义"),
    ("PRD撰写", "产品需求文档撰写", "product", "场景同义"),
    ("MVP", "最小可行性产品", "product", "通用同义"),
    ("MVP", "最小价值产品", "product", "通用同义"),
    ("OKR", "目标与关键结果", "product", "通用同义"),
    ("KPI", "关键绩效指标", "product", "通用同义"),
    ("用户故事", "user story", "product", "通用同义"),
    ("竞品分析", "竞争分析", "product", "通用同义"),
    ("需求评审", "需求评审会", "product", "场景同义"),
    ("用户增长", "增长运营", "product", "场景同义"),
    ("用户增长", "growth", "product", "通用同义"),
    ("日活", "DAU", "product", "通用同义"),
    ("月活", "MAU", "product", "通用同义"),
    ("转化率", "conversion rate", "product", "通用同义"),
    ("留存", "retention", "product", "通用同义"),
    ("从0到1", "从零到一", "product", "通用同义"),
    ("从0到1", "0到1", "product", "通用同义"),
    ("业务需求拆解", "需求拆解", "product", "场景同义"),
    ("业务需求拆解", "需求分析", "product", "场景同义"),
    ("垂直行业", "细分行业", "product", "场景同义"),
    # --- 运维 / 工程 ---
    ("CI/CD", "持续集成", "ops", "通用同义"),
    ("CI/CD", "持续交付", "ops", "通用同义"),
    ("微服务", "microservices", "ops", "通用同义"),
    ("负载均衡", "load balancing", "ops", "通用同义"),
    ("高并发", "高性能并发", "ops", "场景同义"),
    ("容灾", "灾备", "ops", "通用同义"),
    ("监控告警", "可观测性", "ops", "场景同义"),
    ("Git", "版本控制", "ops", "场景同义"),
    ("Linux", "linux系统", "ops", "通用同义"),
    ("Nginx", "反向代理", "ops", "场景同义"),
    # --- 设计 / 其他 ---
    ("Figma", "figma设计", "design", "通用同义"),
    ("Sketch", "sketch设计", "design", "通用同义"),
    ("Photoshop", "ps", "design", "通用同义"),
    ("UI设计", "界面设计", "design", "通用同义"),
    ("UX设计", "用户体验设计", "design", "通用同义"),
    ("原型设计", "axure", "design", "场景同义"),
    ("产品经理", "PM", "general", "通用同义"),
    ("产品经理", "product manager", "general", "通用同义"),
    ("敏捷开发", "agile", "general", "通用同义"),
    ("Scrum", "scrum框架", "general", "通用同义"),
    ("项目管理", "project management", "general", "通用同义"),
]
