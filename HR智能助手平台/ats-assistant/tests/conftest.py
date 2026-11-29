"""pytest 全局配置：测试必须与真实 LLM 隔离。

在 backend 被 import 之前清空 LLM 环境变量——config.load_dotenv 是
override=False，先设好的空值不会被 .env 覆盖，_llm_client() 因此返回
None，所有测试走规则/降级路径，不打真实 API。
"""
import os

os.environ["OPENAI_BASE_URL"] = ""
os.environ["OPENAI_API_KEY"] = ""
os.environ["OPENAI_MODEL"] = ""
os.environ["LLM_VERBOSE"] = "0"
# 模型网关相关变量同样清空：供应商选择器指向空、限流关闭，
# 保证测试不因开发者本机 .env 里的多供应商配置而打到真实网络
os.environ["LLM_PROVIDER_CHAT"] = ""
os.environ["LLM_PROVIDER_EMBED"] = ""
os.environ["LLM_RATE_LIMIT_RPM"] = "0"

# 数据层迁移后（SQLAlchemy）：测试库固定走临时文件 SQLite
# （database.resolve_url 的回落分支），显式禁用 DATABASE_URL，
# 防止开发者本机 .env 里的 PostgreSQL/SQLite 地址被测试进程连上造成污染。
# 注意必须用非空哨兵值 "off"：Windows 上 os.environ["X"]="" 等于删除该变量，
# load_dotenv(override=False) 会趁机把 .env 里的 DATABASE_URL 填回来！
# conftest 先于所有测试模块加载，因此这里的值最终生效。
os.environ["DATABASE_URL"] = "off"
