"""一键启动脚本：cd 到项目目录，直接运行 python run.py 即可"""
from backend import create_app
from backend.config import get_debug

app = create_app()
# debug 仅在 .env 显式 DEBUG=1/true 时开启；默认关闭（见 config.get_debug）
app.run(host="127.0.0.1", port=5000, debug=get_debug())
