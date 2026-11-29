"""规范交付打包脚本：python package.py

生成 ../方曾辉-F4-项目交付-YYYYMMDD.zip，自动排除：
- 虚拟环境（myenv/ venv/ .venv/）
- 密钥文件（.env，但保留可提交的 .env.example）
- 缓存与 IDE（__pycache__ / .pytest_cache / .vscode / .claude）
- 运行时数据库（data/*.db*，新环境首次启动自动重建）

内置自检：若产物中混入 .env 或虚拟环境文件，报错并删除产物，拒绝交付。
"""
from __future__ import annotations

import sys
import zipfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT.parent / f"方曾辉-F4-项目交付-{date.today():%Y%m%d}.zip"

# 排除规则：匹配的是 zip 内相对路径
EXCLUDE_DIRS = {
    "myenv", "venv", ".venv", "__pycache__", ".pytest_cache",
    ".vscode", ".claude", ".git", ".idea",
}
EXCLUDE_FILES = {".env", ".DS_Store", "Thumbs.db"}
EXCLUDE_SUFFIXES = (".pyc", ".pyo", ".db", ".db-wal", ".db-shm")


def is_excluded(rel: str) -> bool:
    parts = rel.split("/")
    if any(p in EXCLUDE_DIRS for p in parts[:-1]):
        return True
    name = parts[-1]
    if name in EXCLUDE_FILES:
        return True
    if name.endswith(EXCLUDE_SUFFIXES):
        return True
    # 运行时数据库所在目录整体保留文件结构，但 data/ 下的 db 已由后缀规则排除
    return False


def main() -> int:
    files: list[str] = []
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(ROOT).as_posix()
        if not is_excluded(rel):
            files.append(rel)

    if OUT.exists():
        OUT.unlink()
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel in files:
            zf.write(ROOT / rel, arcname=f"方曾辉-F4-项目/{rel}")

    # ---- 自检：密钥与虚拟环境绝不能进包 ----
    with zipfile.ZipFile(OUT) as zf:
        names = zf.namelist()
    leaked = [n for n in names if n.endswith("/.env") or "/myenv/" in n or "/venv/" in n]
    if leaked:
        OUT.unlink()
        print(f"自检失败：产物混入敏感/大文件，已删除产物：\n  " + "\n  ".join(leaked))
        return 1

    size_kb = OUT.stat().st_size / 1024
    print(f"打包完成：{OUT}")
    print(f"  文件数 {len(names)}，大小 {size_kb:.0f} KB")
    print("  自检通过：无 .env、无虚拟环境")
    return 0


if __name__ == "__main__":
    sys.exit(main())
