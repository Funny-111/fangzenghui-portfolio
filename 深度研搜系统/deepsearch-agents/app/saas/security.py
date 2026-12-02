import hashlib
import hmac
import re
import secrets
from urllib.parse import urlparse
from fastapi import HTTPException


def fail(status, code, message):
    raise HTTPException(status, detail={"code": code, "message": message})


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def email(value):
    value = value.strip().lower()
    if len(value) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
        fail(422, "INVALID_EMAIL", "请填写有效邮箱")
    return value


def password_hash(value):
    if not 10 <= len(value) <= 128:
        fail(422, "PASSWORD_LENGTH", "密码长度为 10–128 个字符")
    salt = secrets.token_hex(16)
    result = hashlib.scrypt(value.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()
    return f"scrypt:{salt}:{result}"


def password_valid(value, stored):
    if len(value) > 128:
        return False
    _, salt, expected = stored.split(":")
    actual = hashlib.scrypt(value.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()
    return hmac.compare_digest(expected, actual)


def public_query(value):
    value = value.strip()
    if not 2 <= len(value) <= 300:
        fail(422, "PUBLIC_QUERY", "公开检索主题需要 2–300 字")
    if re.search(r"(?i)(sk-[\w-]+|api[_ -]?key|password|密码|机密|保密|项目代号|内部|\b\d{11,18}\b|[^\s@]+@[^\s@]+\.[^\s@]+)", value):
        fail(422, "SENSITIVE_QUERY", "公开检索主题含潜在敏感内容，请仅填写公开产品名与研究方向")
    return value


def safe_url(value):
    try:
        parsed = urlparse(value)
        return parsed.scheme in {"http", "https"} and bool(parsed.hostname) and not parsed.username and not parsed.password
    except ValueError:
        return False
