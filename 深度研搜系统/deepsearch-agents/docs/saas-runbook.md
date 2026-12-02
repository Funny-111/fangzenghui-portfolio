# 多源研究工作台 SaaS MVP · 运行与演练

2026-12-02。范围见 [已确认方案](saas-plan.md)，证据见 [验证记录](saas-validation.md)。个人实战 MVP，没有真实企业生产运行证据。

## 入口与模式

- 前端：`frontend/src/saas/TeamApp.tsx`；`main.tsx` 接入团队工作台，原 `App.tsx` 与已有个人修改保留。
- API：`app.saas.api:app`。不要对外启动未补齐企业鉴权的旧 `app.api.server:app`。
- worker：`python -m app.saas.worker`，与 API 分进程。
- `SAAS_MODE=demo`：合成网页资料和报告明确标注，真实模型/搜索调用为零。团队上传文本仍是真实本地内容。
- `SAAS_MODE=live`：显式配置模型、Tavily、ClamAV。不读取原项目 `.env`；不为演示复用或输出真实密钥。

## 本地启动（SQLite）

项目根目录安装独立依赖：

```powershell
python -m venv .saas-venv
.\.saas-venv\Scripts\python.exe -m pip install -r requirements-saas.txt
.\.saas-venv\Scripts\python.exe -m app.saas.manage init
```

分别在三个终端启动：

```powershell
.\.saas-venv\Scripts\python.exe -m uvicorn app.saas.api:app --host 127.0.0.1 --port 8000
```

```powershell
.\.saas-venv\Scripts\python.exe -m app.saas.worker
```

```powershell
cd frontend
pnpm install --frozen-lockfile
pnpm exec vite --host 127.0.0.1 --configLoader runner
```

打开 `http://localhost:5173`，注册测试账号创建空间。数据默认保存在被 Git 忽略的 `saas-data`。Vite 代理 `/api`，新前端不使用旧 `.env.local` 的 API 地址。

SQLite 用于低并发本地演练，写事务采用 `BEGIN IMMEDIATE`，不支持 PostgreSQL RLS。数据库隔离演练使用容器方案。

## Docker Compose（PostgreSQL）

生成独立演示配置，只使用新生成的随机数据库密码：

```powershell
python -c "from pathlib import Path; import secrets; p=Path('saas-test-data/compose.env'); p.parent.mkdir(exist_ok=True); p.exists() or p.write_text(''.join(k+'='+secrets.token_hex(24)+'\n' for k in ('SAAS_DB_PASSWORD','SAAS_WEB_DB_PASSWORD','SAAS_WORKER_DB_PASSWORD')), encoding='utf-8')"
docker compose --env-file saas-test-data/compose.env -f docker/compose.saas.yaml up -d --build
```

打开 `http://127.0.0.1:8080`。仅绑定本机，未公开到互联网。注册自己的测试账号即可，无通用内置密码。

Compose 包含 db、一次性 migrate、api、worker、web。初始化后启用 RLS。web 数据库角色不能绕过 RLS；worker/迁移凭据属于受信任运营基础设施，不得给浏览器或替换 web 凭据。数据库无宿主机端口映射。

查看状态或停止并保留数据：

```powershell
docker compose --env-file saas-test-data/compose.env -f docker/compose.saas.yaml ps
docker compose --env-file saas-test-data/compose.env -f docker/compose.saas.yaml logs --tail 40 api worker
docker compose --env-file saas-test-data/compose.env -f docker/compose.saas.yaml stop
```

再次启动用 `up -d`。无删除授权不要运行 `down -v`。避免输出展开后的全部环境变量。角色密码只在数据库卷初次初始化时创建；修改 env 不会旋转已有密码。

## 真实服务配置

在独立、被 Git 忽略且受限的文件中设置：

- `SAAS_MODE=live`
- `SAAS_MODEL_BASE_URL`：兼容聊天接口的基础地址，包含服务要求的 `/v1` 等路径。
- `SAAS_MODEL`、`SAAS_MODEL_API_KEY`、`SAAS_TAVILY_API_KEY`
- `SAAS_CLAMD_HOST=scanner`，Compose 启用 `--profile live`。
- `SAAS_ORIGINS` 匹配实际页面来源；HTTPS 使用 `SAAS_SECURE_COOKIE=1`。

模型需支持 JSON 输出、输出上限和 usage 字段。当前适配器经过模拟响应检查，未以真实密钥完成供应商验收。实际环境还需确认 ClamAV 就绪与病毒库更新；扫描失败不进入可检索状态。

向使用者说明模型服务、处理地点与留存。管理员确认后，研究问题和选中文档片段可进入所配置模型。公开主题单独确认，不能含内部秘密；词表不构成完整敏感识别。

外部试用前仍需邮箱验证/找回、HTTPS、自动备份恢复、真实服务集成和研究质量评测。目前不要开放公共自助注册入口。

## 演练清单

1. 两个测试邮箱创建两个企业；邀请普通成员，在独立浏览器接受。
2. 上传标注为合成演示的 md/txt，等待可检索。普通成员不能上传/删除。
3. 创建私有研究，单独填写公开主题。关闭页面后重新打开，任务和事件仍存在。
4. 查看结论、证据和缺口，导出 MD/PDF，再主动分享至团队；撤回只停止站内访问。
5. 管理员不能读取成员私有研究，其他企业知道 ID 也不能读报告。
6. 检查额度预占、结算；同幂等键仅生成一个任务，同键异内容拒绝。
7. 取消只停止后续调用，已受理的远端调用可能继续消耗。

重新研究使用新幂等键，旧报告不覆盖。事件接口支持 `after` 序号续取，前端使用 HTTP 轮询。

## 运营者调额与对账

只通过受信任的 worker/运营环境操作，不允许企业管理员自助增额。以下 ID 为占位符：

```powershell
docker compose --env-file saas-test-data/compose.env -f docker/compose.saas.yaml exec worker python -m app.saas.manage adjust --tenant SPACE_ID --amount 200 --key allocation-20261202-01 --reason "新增模拟试用额度"
docker compose --env-file saas-test-data/compose.env -f docker/compose.saas.yaml exec worker python -m app.saas.manage pending
docker compose --env-file saas-test-data/compose.env -f docker/compose.saas.yaml exec worker python -m app.saas.manage reconcile --task TASK_ID --charge 0 --reason "核实供应商未完成，退回额度"
```

核对供应商实际调用和用量后决定 charge。未知调用不自动重试；保留预占，结算/退款一次，原平台步骤用量保留。当前无自动账单抓取或对账 SLA，运营者需日常检查 pending。

每日定时清理已结算且过期的研究、证据、事件和日志：

```powershell
docker compose --env-file saas-test-data/compose.env -f docker/compose.saas.yaml exec worker python -m app.saas.manage purge --days 90
```

资料原文保留至管理员删除，既有报告快照按研究保留期清理。数据库和文件卷都需要备份，恢复后重放删除动作；本次未配置自动备份或灾备恢复。

## 验证

```powershell
.\.saas-venv\Scripts\python.exe -m unittest discover -s tests -p "test_saas*.py" -v
Get-Content -Raw -Encoding UTF8 tests/saas_rls.sql | docker compose --env-file saas-test-data/compose.env -f docker/compose.saas.yaml exec -T db psql -U saas_owner -d research
cd frontend
pnpm exec tsc -b
pnpm exec vite build --configLoader runner
node scripts/saas-smoke.mjs http://127.0.0.1:8080
```

浏览器脚本使用本机 Edge 创建独立测试账号和合成资料，截图/PDF 保存在被忽略的 `saas-test-data/screenshots`，不代表企业客户或真实业务研究。

可选的实际容器重启演练，在项目根目录运行 `python tests/saas_deployment_smoke.py`。该脚本会短暂停止 worker 并重启本项目 API，只能对独立演示环境运行，不能用于共享生产环境。

当前为 schema v1。`init` 用于新建和同版本启动，不是任意版本迁移器；结构变化后需编写并验证迁移/回滚，不能依赖 `create_all` 升级旧表。
