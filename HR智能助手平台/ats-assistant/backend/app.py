"""启动入口：python -m backend.app 或直接跑本文件"""
from backend import create_app
from backend.config import get_debug

app = create_app()

if __name__ == "__main__":
    # 固定 127.0.0.1，避免 Windows 防火墙弹窗；debug 由 .env 的 DEBUG 控制，默认关闭
    app.run(host="127.0.0.1", port=5000, debug=get_debug())
