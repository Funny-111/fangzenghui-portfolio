# 深度研搜 · 团队研究工作台

结合公开资料与团队文档，形成可复核的研究初稿，复核后主动分享给团队。

## 功能

- 企业空间、成员邀请、管理员和普通成员两种角色。
- 管理员维护团队资料库，空间成员可读。
- 研究任务默认私有，支持进度查看、取消和失败说明。
- 结论关联证据片段，支持 Markdown/PDF 导出。
- 作者主动分享报告版本，团队成果库保留已分享内容。
- 企业共享研究积分，支持预占、结算、退回、幂等和人工对账。

## 启动

项目根目录生成独立的本地配置并运行：

```powershell
python -c "from pathlib import Path; import secrets; p=Path('saas-test-data/compose.env'); p.parent.mkdir(exist_ok=True); p.exists() or p.write_text(''.join(k+'='+secrets.token_hex(24)+'\n' for k in ('SAAS_DB_PASSWORD','SAAS_WEB_DB_PASSWORD','SAAS_WORKER_DB_PASSWORD')), encoding='utf-8')"
docker compose --env-file saas-test-data/compose.env -f docker/compose.saas.yaml up -d --build
```

打开 http://127.0.0.1:8080 ，注册账户创建空间。默认使用示例资料，不调用外部模型和搜索服务，研究积分不产生扣款。

SQLite 本地启动、真实服务配置、调额、对账、清理和停止服务见 [运行手册](docs/saas-runbook.md)。

## 文档

- [产品需求文档](../深度研搜系统-PRD.md)
- [面试讲述指南](../深度研搜-面试讲述指南-修订版.md)
- [方案与实施取舍](docs/saas-plan.md)
- [验证记录](docs/saas-validation.md)
- [历史记录](docs/history/README-原版本.md)

## 实现与状态

前端为 React，API 为 FastAPI，独立 worker 使用数据库队列执行，PostgreSQL 保存业务资源、步骤、事件和积分。当前文档为词项检索，未引入向量索引、自动补搜或支付。

SaaS 入口为 `app.saas.api:app`，不导入旧的未鉴权 `app.api.server:app`。原 Agent 工程和已有前端修改保留，原 README 与旧 PRD 已归档；原框架与工程来源在历史记录中保留。

当前为个人 SaaS MVP，已有本地功能、隔离和重启演练记录；真实模型质量、供应商集成及企业生产运行尚未验收，没有客户、访谈或上线收益证据。
