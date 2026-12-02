"""Bounded history reads and an explicit, tenant-scoped retention policy."""
import base64
import json
import math
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import HTTPException

RESULT_DAYS = 30
METADATA_DAYS = 365


def access_reason(row, member, source_version, now=None):
    if row['policy_version'] != member['version']:
        return 'policy_changed'
    if source_version is None or row['source_version'] != source_version:
        return 'source_changed'
    if row['created'] < (time.time() if now is None else now) - RESULT_DAYS * 86400:
        return 'expired'
    if row['status'] == 'running':
        return 'running'
    if not row['result']:
        return 'unavailable'
    return None


def encode_cursor(row):
    return base64.urlsafe_b64encode(json.dumps([row['created'], row['id']]).encode()).decode().rstrip('=')


def decode_cursor(value):
    try:
        created, qid = json.loads(base64.b64decode(value + '=' * (-len(value) % 4), altchars=b'-_', validate=True))
        if isinstance(created, bool) or not isinstance(created, (float, int)) or not math.isfinite(created) or created < 0:
            raise ValueError()
        if not isinstance(qid, str) or len(qid) > 80 or not qid:
            raise ValueError()
        return created, qid
    except (ValueError, TypeError, UnicodeError):
        raise HTTPException(422, '分页标识无效，请刷新查询记录') from None


def history_page(c, tid, uid, member, limit, cursor=None):
    source = c.execute('SELECT version FROM sources WHERE tenant_id=?', (tid,)).fetchone()
    source_version = source['version'] if source else None
    params = [tid, uid, time.time() - METADATA_DAYS * 86400]
    clause = ''
    if cursor:
        created, qid = decode_cursor(cursor)
        clause = ' AND (created<? OR (created=? AND id<?))'
        params.extend([created, created, qid])
    params.append(limit+1)
    rows = c.execute('SELECT id,status,created,charged,elapsed,config_version,policy_version,source_version,result FROM queries WHERE tenant_id=? AND user_id=? AND created>=?' + clause + ' ORDER BY created DESC,id DESC LIMIT ?', params).fetchall()
    items = []
    for row in rows[:limit]:
        reason = access_reason(row, member, source_version)
        title = '历史查询'
        if reason is None:
            try:
                payload = json.loads(row['result'])
                title = payload.get('metric', {}).get('name') or '查询请求'
            except (ValueError, TypeError, AttributeError):
                reason = 'unavailable'
        items.append({'query_id': row['id'], 'title': title, 'status': row['status'], 'created_at': row['created'],
                      'charged': row['charged'], 'elapsed': row['elapsed'], 'config_version': row['config_version'],
                      'available': reason is None, 'unavailable_reason': reason})
    return {'items': items, 'next_cursor': encode_cursor(rows[limit-1]) if len(rows) > limit else None,
            'result_retention_days': RESULT_DAYS, 'metadata_retention_days': METADATA_DAYS}


def retention_preview(c, tid, now=None):
    now = time.time() if now is None else now
    result_cutoff, metadata_cutoff = now - RESULT_DAYS*86400, now - METADATA_DAYS*86400
    result_count = c.execute("SELECT COUNT(*) FROM queries WHERE tenant_id=? AND created<? AND result IS NOT NULL AND status!='running'", (tid, result_cutoff)).fetchone()[0]
    feedback_count = c.execute("SELECT COUNT(*) FROM feedback f JOIN queries q ON q.id=f.query_id WHERE q.tenant_id=? AND q.created<? AND f.reason!='' AND q.status!='running'", (tid, result_cutoff)).fetchone()[0]
    period = datetime.fromtimestamp(now, ZoneInfo('Asia/Shanghai')).strftime('%Y-%m')
    metadata_count = c.execute("SELECT COUNT(*) FROM queries WHERE tenant_id=? AND created<? AND period<? AND status!='running'", (tid, metadata_cutoff, period)).fetchone()[0]
    audit_count = c.execute('SELECT COUNT(*) FROM audit WHERE tenant_id=? AND created<?', (tid, metadata_cutoff)).fetchone()[0]
    return {'result_retention_days': RESULT_DAYS, 'metadata_retention_days': METADATA_DAYS,
            'expired_results': result_count, 'expired_feedback_reasons': feedback_count,
            'expired_query_records': metadata_count, 'expired_audit_records': audit_count}


def cleanup(c, tid, now=None):
    now = time.time() if now is None else now
    counts = retention_preview(c, tid, now)
    result_cutoff, metadata_cutoff = now - RESULT_DAYS*86400, now - METADATA_DAYS*86400
    c.execute("UPDATE queries SET result=NULL WHERE tenant_id=? AND created<? AND status!='running'", (tid, result_cutoff))
    c.execute("UPDATE feedback SET reason='' WHERE tenant_id=? AND query_id IN (SELECT id FROM queries WHERE tenant_id=? AND created<? AND status!='running')", (tid, tid, result_cutoff))
    period = datetime.fromtimestamp(now, ZoneInfo('Asia/Shanghai')).strftime('%Y-%m')
    c.execute("DELETE FROM feedback WHERE tenant_id=? AND query_id IN (SELECT id FROM queries WHERE tenant_id=? AND created<? AND period<? AND status!='running')", (tid, tid, metadata_cutoff, period))
    c.execute("DELETE FROM queries WHERE tenant_id=? AND created<? AND period<? AND status!='running'", (tid, metadata_cutoff, period))
    c.execute('DELETE FROM audit WHERE tenant_id=? AND created<?', (tid, metadata_cutoff))
    return counts
