# 采购申请与执行助手

单部门电脑采购的个人作品集项目：员工确认需求，主管批准具体版本，采购核对并授权创建模拟采购单。使用虚构数据，代码使用 AI 辅助开发；已完成本地 MVP 与开发期验证，未完成企业试点或生产验收。

支持草稿、补件、驳回、撤回、重新审批、模拟单取消，以及响应丢失后的查询和重启恢复。DeepSeek 提供需求整理、缺项提示、审批摘要与交付文字核对。项目不涉及真实付款或供应商下单。

## 界面一览

**采购工作台**：集中查看申请人、申请金额、当前进度和待处理事项；左侧区分待我处理与异常待处理，底部展示员工提交、主管审批、采购确认的流程。

![采购工作台：申请列表、处理状态与三角色流程](qa/03-workbench.png)

截图来自本地 MVP 的实际运行页面，使用虚构账号和模拟采购数据。申请详情中的版本、执行进度与处理历史可查看 [建单结果截图](qa/02-order-created.png)。

## 文档

- [PRD](docs/PRD.md)：当前产品范围、角色、版本、执行规则与验证限制。
- [评测说明](evaluation/README.md)：样本、结果、重合情况和运行方法。
- [验证汇总](verification.json)：自动化、浏览器及重启记录。
- [实现记录](IMPLEMENTATION.md)：按阶段保留的历史记录；当前范围以 PRD 为准。
- [文档审查记录](docs/DOCUMENT_REVIEW.md)：本次改写、事实核对和公开范围检查。

## 本地运行

以下命令在克隆后项目根目录执行，适用于 Windows PowerShell。需要 Python 3.12–3.14、uv，以及满足 Vite 7 要求的 Node.js 20.19+ 或 22.12+，pnpm 版本为 10.33.0。

```powershell
uv venv .venv
uv pip install --python .venv/Scripts/python.exe -r requirements.lock.txt
Set-Location frontend
pnpm install --frozen-lockfile
pnpm build
Set-Location ..
.\start.ps1
```

打开 <http://127.0.0.1:8016>。保持终端运行，Ctrl+C 停止服务。首次启动自动建立演示账号、目录和本地数据库。

| 账号 | 角色 | 演示密码 |
| --- | --- | --- |
| lin | 员工小林 | demo1234 |
| wang | 王主管 | demo1234 |
| zhou | 周采购 | demo1234 |
| chen | 员工小陈，用于对象权限验证 | demo1234 |

通过退出登录切换角色。开发前端时，保持后端运行，另开终端在 `frontend` 中执行 `pnpm dev`，访问 <http://127.0.0.1:5176>；`/api` 代理到 8016。

`start.ps1` 使用单个 Uvicorn 进程，只监听本机。本版未验证多实例，不使用 `--workers`。应用数据保存在 `data/`：`business.sqlite3` 为业务库，`supplier.sqlite3` 为模拟端记录。模拟端在同一进程内调用，有独立持久记录，可注入响应丢失和查询不可用等场景。

## AI 配置（可选）

未配置 AI 时可直接填表、看原文并完成审批与模拟采购。模型配置由服务端读取，使用项目专用环境变量：

| 变量 | 说明 |
| --- | --- |
| `PROCUREMENT_AI_SOURCE` | 设为 `none`，关闭本机配置来源复用 |
| `PROCUREMENT_AI_KEY` | 模型服务 API 密钥 |
| `PROCUREMENT_AI_URL` | OpenAI 兼容接口基础地址，不含 `/chat/completions` |
| `PROCUREMENT_AI_MODEL` | 模型名称 |
| `PROCUREMENT_AI_FORMAT` | `json_object` 或 `json_schema` |

本项目已保存的模型评测使用 DeepSeek。复用该设置时，在启动服务的同一终端配置：

```powershell
$env:PROCUREMENT_AI_SOURCE = 'none'
$env:PROCUREMENT_AI_URL = 'https://api.deepseek.com/v1'
$env:PROCUREMENT_AI_MODEL = 'deepseek-flash'
$env:PROCUREMENT_AI_FORMAT = 'json_object'
$procurementKey = Read-Host 'API Key' -AsSecureString
$env:PROCUREMENT_AI_KEY = [System.Net.NetworkCredential]::new('', $procurementKey).Password
Remove-Variable procurementKey
.\start.ps1
```

DeepSeek 请求关闭思考模式。模型调用会消耗 API 额度；密钥不进入前端。退出服务后可执行 `Remove-Item Env:PROCUREMENT_AI_KEY` 清除当前终端变量。项目不会自动加载根目录 `.env`；本机使用的 `model-source.json` 不属于公开配置，克隆后不依赖相邻项目。

格式、引用、鉴权或超时检查失败时，页面显示降级原因，仍可手动办理。AI 建议不产生批准、状态变化或执行授权。

## 验证与演示

```powershell
.venv/Scripts/python.exe -m pytest
Set-Location frontend
pnpm build
Set-Location ..
```

测试使用隔离数据库和模拟模型响应。截至 2026-12-02，已保存 65 条测试通过、前端构建通过、浏览器三角色流程和实际重启恢复记录。浏览器无页面脚本错误，窄屏无整体横向溢出；重启演练找回已创建采购单，模拟端最终只有一张单。

模型固定回归含 24 条提取、8 条摘要、8 条核对：自动规则 40/40 通过，限定字段 28/28、标注缺项 18/18，降级及 AI 状态变化、执行授权均为 0。28/28 是包含金额规则的服务端最终建议。40 条中 12 条与开发样本重复；核对标签 6/8 与参考一致，两条将“信息不足”标成“存在差异”。文本复核由本轮 AI 辅助完成，没有独立人工评审或真实角色用户对照。完整结果见 [评测说明](evaluation/README.md)，不代表泛化准确率或业务提效。

演示可依次完成员工提交、主管批准、采购确认，再选一条异常：报价变化阻止旧批准执行，或响应丢失后查询原操作。

## 交付定位

当前交付是企业采购流程的本地 MVP，重点验证角色交接、批准版本与执行恢复。页面截图展示本地运行结果，尚未提供可供企业开通和持续使用的在线服务。

后续先验证单企业受控试点：接入真实身份、确认审批政策、部署在线环境，并完成权限、安全、监控和备份恢复检查。只有出现服务多个企业的需求后，再评估企业开通、配置管理、数据隔离与租户用量；当前不引入订阅计费。具体条件见 [后续交付条件](docs/PRD.md#11-后续交付条件)。

## 公开文件范围与限制

源码、依赖锁文件、文档、虚构评测样本和验证记录用于复现。`.gitignore` 排除本机模型来源、环境文件、数据库、日志、虚拟环境、依赖及构建目录；演示账号是项目预置数据。

当前不接真实身份、ERP、财务预算、库存或供应商履约。多实例、安全扫描、监控、备份恢复和角色用户验证仍未完成，详见 [PRD 未完成项](docs/PRD.md#10-未完成项)。
