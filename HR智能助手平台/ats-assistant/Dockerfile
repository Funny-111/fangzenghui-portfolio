# 应用镜像：python:3.12-slim + gunicorn 生产启动（README「生产部署」章节的方式）
FROM python:3.12-slim

# 让日志/输出不缓冲，容器里能实时看到；pip 关缓存减小体积
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# 先只拷依赖清单：依赖层缓存命中，改代码不重装依赖
COPY requirements.txt ./
# gunicorn 不在 requirements.txt（本机跑不到它），随镜像一起装；
# 启动参数与 README 生产章节一致：单 worker 多线程（SSE 批量分析依赖单进程内存注册表）
# pip 走清华镜像源：境内网络直连 files.pythonhosted.org 会读超时
RUN pip install --no-cache-dir -i https://pypi.tuna.tsinghua.edu.cn/simple \
    -r requirements.txt "gunicorn==23.0.0"

# 应用代码 + 前端静态页（create_app 的 FRONTEND_DIR 指向 <项目根>/frontend）
COPY backend/ ./backend/
COPY frontend/ ./frontend/

EXPOSE 5000

# 必须监听 0.0.0.0：容器内绑 127.0.0.1 端口映射无法访问；
# --timeout 120 放宽同步 worker 超时，避免 SSE 流式响应被 30s 默认值掐断
CMD ["gunicorn", "--bind", "0.0.0.0:5000", "--workers", "1", "--threads", "4", \
     "--timeout", "120", "--worker-tmp-dir", "/dev/shm", "backend:create_app()"]
