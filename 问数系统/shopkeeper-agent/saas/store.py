import hashlib
import json
import secrets
import sqlite3
import time
from contextlib import contextmanager

from cryptography.fernet import Fernet

from .settings import runtime_dir


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    value = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()
    return salt + ':' + value


def password_matches(password, encoded):
    return secrets.compare_digest(password_hash(password, encoded.split(':')[0]), encoded)


@contextmanager
def db():
    connection = sqlite3.connect(runtime_dir() / 'platform.sqlite3', timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA foreign_keys=ON')
    try:
        yield connection
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


def init_store():
    with db() as c:
        c.execute('PRAGMA journal_mode=WAL')
        c.executescript('''
        CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY,email TEXT UNIQUE NOT NULL,password TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES users(id),csrf TEXT NOT NULL,expires REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS attempts(identity TEXT NOT NULL,created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS tenants(id TEXT PRIMARY KEY,name TEXT NOT NULL,slot TEXT UNIQUE NOT NULL,ready INTEGER NOT NULL DEFAULT 0,quota INTEGER NOT NULL DEFAULT 100,period TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS members(tenant_id TEXT NOT NULL REFERENCES tenants(id),user_id TEXT NOT NULL REFERENCES users(id),role TEXT NOT NULL,scope TEXT NOT NULL,editor INTEGER NOT NULL DEFAULT 0,version INTEGER NOT NULL DEFAULT 1,PRIMARY KEY(tenant_id,user_id));
        CREATE TABLE IF NOT EXISTS sources(tenant_id TEXT PRIMARY KEY REFERENCES tenants(id),secret TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'unchecked');
        CREATE TABLE IF NOT EXISTS configs(tenant_id TEXT NOT NULL REFERENCES tenants(id),version INTEGER NOT NULL,body TEXT NOT NULL,published INTEGER NOT NULL DEFAULT 0,created REAL NOT NULL,PRIMARY KEY(tenant_id,version));
        CREATE TABLE IF NOT EXISTS queries(id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL REFERENCES tenants(id),user_id TEXT NOT NULL REFERENCES users(id),idempotency TEXT NOT NULL,request_hash TEXT NOT NULL,status TEXT NOT NULL,reserved INTEGER NOT NULL DEFAULT 1,charged INTEGER NOT NULL DEFAULT 0,period TEXT NOT NULL,config_version INTEGER NOT NULL,policy_version INTEGER NOT NULL,created REAL NOT NULL,elapsed REAL,result TEXT,model TEXT,input_tokens INTEGER,output_tokens INTEGER,cost REAL,price_version TEXT,UNIQUE(tenant_id,user_id,idempotency));
        CREATE TABLE IF NOT EXISTS feedback(tenant_id TEXT NOT NULL,query_id TEXT NOT NULL REFERENCES queries(id),user_id TEXT NOT NULL,rating TEXT NOT NULL,reason TEXT NOT NULL,PRIMARY KEY(query_id,user_id));
        CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY,tenant_id TEXT NOT NULL,actor TEXT NOT NULL,event TEXT NOT NULL,detail TEXT NOT NULL,created REAL NOT NULL);
        ''')
        # Additive migrations preserve registered users, tenant setup and quota history.
        columns = {r['name'] for r in c.execute('PRAGMA table_info(sources)')}
        if 'version' not in columns:
            c.execute('ALTER TABLE sources ADD COLUMN version INTEGER NOT NULL DEFAULT 1')
        columns = {r['name'] for r in c.execute('PRAGMA table_info(queries)')}
        if 'source_version' not in columns:
            c.execute('ALTER TABLE queries ADD COLUMN source_version INTEGER NOT NULL DEFAULT 0')
        if 'usage_json' not in columns:
            c.execute('ALTER TABLE queries ADD COLUMN usage_json TEXT')
        c.execute('CREATE INDEX IF NOT EXISTS idx_queries_history ON queries(tenant_id,user_id,created DESC,id DESC)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_queries_retention ON queries(tenant_id,created)')
        # A process restart ends old in-flight work; release reservations, never fabricate success.
        c.execute("UPDATE queries SET status='interrupted',reserved=0 WHERE status='running'")


def audit(c, tenant, actor, event, detail=''):
    c.execute('INSERT INTO audit(tenant_id,actor,event,detail,created) VALUES(?,?,?,?,?)',
              (tenant, actor, event, detail, time.time()))


def cipher():
    import os
    key = os.environ.get('SAAS_ENCRYPTION_KEY')
    if key:
        return Fernet(key.encode())
    # Local teaching fallback only. For a real connection provide a separately managed key.
    path = runtime_dir() / 'local.key'
    if not path.exists():
        try:
            with path.open('xb') as f:
                f.write(Fernet.generate_key())
        except FileExistsError:
            pass
    return Fernet(path.read_bytes())


def encrypt(value):
    return cipher().encrypt(json.dumps(value).encode()).decode()


def decrypt(value):
    return json.loads(cipher().decrypt(value.encode()))
