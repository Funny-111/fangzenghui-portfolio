"""No model-controlled filenames. Parse untrusted files in a bounded subprocess."""
import hashlib
import io
import json
import os
import re
import socket
import struct
import subprocess
import sys
import zipfile
from pathlib import Path
from sqlalchemy import delete, func, select
from .models import Chunk, Document
from .service import quota_lock

MAX_FILE = 20 * 1024 * 1024


def path_for(settings, tenant_id, document_id):
    if not re.fullmatch(r"[a-f0-9]{32}", tenant_id) or not re.fullmatch(r"[a-f0-9]{32}", document_id):
        raise ValueError("Invalid storage key")
    return settings.data_dir / "documents" / tenant_id / document_id


def validate_file(name, content, mode):
    suffix = Path(name).suffix.lower()
    if suffix not in {".md", ".txt", ".pdf", ".docx"} or not content or len(content) > MAX_FILE:
        raise ValueError("仅支持非空 md/txt/pdf/docx，单文件不超过 20MB")
    if mode == "demo" and suffix not in {".md", ".txt"}:
        raise ValueError("演示模式仅接收 UTF-8 文本；PDF/Word 需启用扫描服务的 live 模式")
    if suffix in {".md", ".txt"}:
        text = content.decode("utf-8-sig")
        if "\x00" in text or any(ord(c) < 9 for c in text):
            raise ValueError("文本中含二进制内容")
    elif suffix == ".pdf":
        if not content.startswith(b"%PDF-") or b"/JavaScript" in content or b"/EmbeddedFile" in content:
            raise ValueError("PDF 类型非法或包含主动内容")
    else:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            infos = archive.infolist()
            if len(infos) > 1500 or sum(i.file_size for i in infos) > 50 * 1024 * 1024:
                raise ValueError("Word 解压后超过限制")
            if "word/document.xml" not in archive.namelist() or any("vba" in i.filename.lower() for i in infos):
                raise ValueError("Word 格式非法或含宏")
    return suffix


def scan(path):
    host = os.environ["SAAS_CLAMD_HOST"]
    with socket.create_connection((host, int(os.getenv("SAAS_CLAMD_PORT", "3310"))), timeout=20) as sock:
        sock.sendall(b"zINSTREAM\0")
        with path.open("rb") as source:
            while chunk := source.read(65536):
                sock.sendall(struct.pack("!I", len(chunk)) + chunk)
        sock.sendall(struct.pack("!I", 0))
        response = sock.recv(4096)
        if b"stream: OK" not in response:
            raise ValueError("文件未通过安全扫描")


def parse(path, suffix):
    if os.name != "nt":
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (15, 15))
        resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024,) * 2)
    if suffix == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(path)
        if len(reader.pages) > 200:
            raise ValueError("PDF 超过 200 页")
        parts = [(f"第 {i + 1} 页", page.extract_text() or "") for i, page in enumerate(reader.pages)]
    elif suffix == ".docx":
        from docx import Document as Word
        doc = Word(path)
        parts = [("正文", "\n".join(p.text for p in doc.paragraphs))]
        parts += [(f"表格 {i + 1}", "\n".join(" | ".join(c.text for c in r.cells) for r in table.rows)) for i, table in enumerate(doc.tables)]
    else:
        parts = [("正文", Path(path).read_text(encoding="utf-8-sig"))]
    output = []
    for location, value in parts:
        if sum(len(s) for s in output) + len(value) > 200_000:
            raise ValueError("文档文字超过 20 万字符")
        for start in range(0, len(value), 1000):
            if value[start:start + 1000].strip():
                output.append(f"{location} · 片段 {start // 1000 + 1}\n{value[start:start + 1000]}")
    if not output:
        raise ValueError("未提取到文本；扫描件请转换为文本后重传")
    return output


def process_document(db, settings, document_id, tenant_id):
    # Serialize ingestion. A crash leaves pending work reclaimable on restart.
    with db.transaction(tenant_id) as session:
        quota_lock(session, tenant_id)
        doc = session.scalar(select(Document).where(Document.id == document_id, Document.tenant_id == tenant_id).with_for_update())
        if not doc or doc.state != "pending":
            return
        path = path_for(settings, tenant_id, document_id)
        try:
            if settings.mode == "live":
                scan(path)
            if hashlib.sha256(path.read_bytes()).hexdigest() != doc.digest:
                raise ValueError("文件完整性检查失败")
            result = subprocess.run([sys.executable, "-m", "app.saas.documents", str(path.resolve()), doc.suffix], capture_output=True, timeout=25, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            if result.returncode:
                raise ValueError("解析失败：文件可能损坏、无文本或超过资源限制")
            chunks = json.loads(result.stdout)
            total = session.scalar(select(func.count()).select_from(Chunk).where(Chunk.tenant_id == tenant_id))
            if total + len(chunks) > 2000:
                raise ValueError("空间资料分块超过 MVP 上限 2000")
            session.execute(delete(Chunk).where(Chunk.tenant_id == tenant_id, Chunk.document_id == doc.id))
            for position, content in enumerate(chunks):
                session.add(Chunk(tenant_id=tenant_id, document_id=doc.id, position=position, content=content))
            doc.state, doc.error = "ready", ""
        except Exception:
            doc.state, doc.error = "failed", "扫描或解析失败，请检查文件格式、扫描服务及资源限制后重传"


if __name__ == "__main__":
    print(json.dumps(parse(sys.argv[1], sys.argv[2]), ensure_ascii=False))
