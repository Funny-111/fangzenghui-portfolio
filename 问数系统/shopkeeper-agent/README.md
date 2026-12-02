# 经营问数 · SaaS 教学验证版

个人 AI 产品经理实战项目。新增企业开通、指标版本、成员地区范围、双 MySQL 教学租户、只读查询和额度管理。企业及数据均为虚构，未经历真实客户上线。

首次运行（Windows PowerShell，先启动 Docker Desktop）：

```powershell
./scripts/start-saas.ps1
```

在 `http://127.0.0.1:8012` 注册自己的账号，按开通流程创建教学企业。启动脚本首次运行会安装依赖并构建前端。数据库仅绑定本机 13316 端口，与原有数据库分开。

默认使用可验证的标准句式解析；可选模型计划解析尚需具体模型评测。默认入口 `main:app` / `saas_main:app` 仅暴露带身份的 SaaS 接口，旧 `app/` 模块保留，不再挂载匿名问数接口。

完整说明、支持句式、权限设计及真实接入边界见 [SAAS-README.md](SAAS-README.md)，本次验证见 [SAAS-VALIDATION.md](SAAS-VALIDATION.md)。
