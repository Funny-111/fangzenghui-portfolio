"""模块二「员工政策智能问答」知识层（RAG）

包内职责分工（与模块一 backend/knowledge/ 的技能同义词库并列，命名 knowledge2
避免混用两种完全不相关的知识）：
- policy.py        政策文档版本化 DAO（policy_doc / policy_chunk 表）
- es_client.py     Elasticsearch REST 直调客户端（requests，不用官方 SDK）
- qdrant_client.py Qdrant REST 直调客户端（requests，不用官方 SDK）
- ingest.py        markdown → 分块 → 向量 → 写 ES/Qdrant → 本地入库
- retriever.py     检索抽象 + 混合检索（ES keyword + Qdrant ANN → RRF 融合）
- qa_cache.py      问答结果缓存（键含政策版本号 → 版本更新旧键自然失效）
- badcase.py       问答坏例落库（qa_badcase 表）
"""
