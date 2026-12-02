import { useEffect, useRef, useState } from 'react';
import { Clock3, RefreshCw, ShieldCheck } from 'lucide-react';
import type { ApiCall, QueryResult } from './saasTypes';

type Item = { query_id: string; title: string; status: string; created_at: number; charged: number; elapsed: number | null; config_version: number; available: boolean; unavailable_reason: string | null };
type Page = { items: Item[]; next_cursor: string | null; result_retention_days: number; metadata_retention_days: number };
const reasons: Record<string, string> = { policy_changed: '权限已更新', source_changed: '数据源已更新', expired: '超过保留期', running: '执行中', unavailable: '结果不可用' };
const statuses: Record<string, string> = { success: '成功', clarify: '需澄清', unsupported: '不支持', provider_error: '模型服务失败', connection_failed: '连接失败', policy_changed: '权限变化', source_changed: '数据源变化', timeout: '超时', cancelled: '已取消', interrupted: '已中断', running: '执行中' };
const dateLabel = (value: number) => new Date(value * 1000).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false });

export function SaasHistory({ tenantId, api, onOpen }: { tenantId: string; api: ApiCall; onOpen: (result: QueryResult) => void }) {
  const [data, setData] = useState<Page | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const epoch = useRef(0), pending = useRef(false);
  const controller = useRef<AbortController | null>(null);

  const load = async (append = false) => {
    if (pending.current) return;
    pending.current = true; setBusy(true); setError('');
    const current = epoch.current;
    controller.current = new AbortController();
    try {
      const cursor = append && data?.next_cursor ? '&cursor=' + encodeURIComponent(data.next_cursor) : '';
      const response = await api<Page>(`/tenants/${tenantId}/queries?limit=20${cursor}`, 'GET', undefined, controller.current.signal);
      if (current === epoch.current) setData(previous => ({ ...response, items: append ? [...(previous?.items || []), ...response.items] : response.items }));
    } catch (e) {
      if (current === epoch.current && (e as Error).name !== 'AbortError') setError((e as Error).message);
    } finally { if (current === epoch.current) { pending.current = false; setBusy(false); } }
  };
  useEffect(() => {
    epoch.current++; pending.current = false; void load();
    return () => { epoch.current++; controller.current?.abort(); pending.current = false; };
  }, [tenantId, api]);

  const open = async (id: string) => {
    if (pending.current) return;
    pending.current = true; setBusy(true); setError('');
    const current = epoch.current;
    controller.current = new AbortController();
    try {
      const result = await api<QueryResult>(`/tenants/${tenantId}/queries/${id}`, 'GET', undefined, controller.current.signal);
      if (current === epoch.current) onOpen(result);
    } catch (e) {
      if (current === epoch.current && (e as Error).name !== 'AbortError') setError((e as Error).message);
    } finally { if (current === epoch.current) { pending.current = false; setBusy(false); } }
  };
  return <>
    <div className="page-title"><div><span className="eyebrow">QUERY HISTORY</span><h1>每次查询，都能回到依据</h1><p>仅显示你在当前企业发起的请求；查看历史结果不重复扣额度。</p></div><button disabled={busy} onClick={() => void load()}><RefreshCw size={15} /> 刷新记录</button></div>
    {error && <div className="alert error" role="alert">{error}</div>}
    <section className="panel"><div className="section-title"><h2>我的查询记录</h2><span className="badge neutral"><Clock3 size={13} /> 结果保留 {data?.result_retention_days || 30} 天</span></div><div className="table-scroll history-table-wrap"><table><thead><tr><th>查询时间（北京）</th><th>指标 / 请求</th><th>状态</th><th>额度</th><th>口径</th><th>结果</th></tr></thead><tbody>{data?.items.map(item => <tr key={item.query_id}><td>{dateLabel(item.created_at)}<small className="history-id">{item.query_id.slice(0, 8)}</small></td><td>{item.title}</td><td>{statuses[item.status] || '查询未完成'}</td><td>{item.charged}</td><td>v{item.config_version}</td><td>{item.available ? <button disabled={busy} onClick={() => void open(item.query_id)}>查看结果</button> : <span className="history-reason">{reasons[item.unavailable_reason || 'unavailable'] || '结果不可用'}</span>}</td></tr>)}</tbody></table></div>
      {!data?.items.length && <p className="empty">{busy ? '正在读取查询记录…' : '还没有查询记录。完成一次问数后，可在这里核查。'}</p>}
      {data?.next_cursor && <div className="history-more"><button disabled={busy} onClick={() => void load(true)}>加载更多记录</button></div>}
    </section><div className="boundary-note"><ShieldCheck size={17} /><p>历史结果仍校验当前权限和数据源版本。不可访问的记录只保留状态，不显示原指标或结果。系统不保存原始问题；计量记录保留 {data?.metadata_retention_days || 365} 天。</p></div>
  </>;
}

type Retention = { result_retention_days: number; metadata_retention_days: number; expired_results: number; expired_feedback_reasons: number; expired_query_records: number; expired_audit_records: number };

export function RetentionPanel({ tenantId, api, onClean }: { tenantId: string; api: ApiCall; onClean: () => Promise<void> }) {
  const [data, setData] = useState<Retention | null>(null);
  const [busy, setBusy] = useState(false), [message, setMessage] = useState(''), [error, setError] = useState('');
  const generation = useRef(0);
  useEffect(() => {
    const controller = new AbortController(), current = ++generation.current;
    api<Retention>(`/tenants/${tenantId}/retention`, 'GET', undefined, controller.signal).then(value => { if (current === generation.current) setData(value); }).catch(e => { if (current === generation.current && e.name !== 'AbortError') setError(e.message); });
    return () => { generation.current++; controller.abort(); };
  }, [tenantId, api]);
  const clean = async () => {
    if (!data || busy || !window.confirm(`将清理当前企业 ${data.expired_results} 条过期结果、${data.expired_feedback_reasons} 条反馈说明，以及 ${data.expired_query_records} 条超过 ${data.metadata_retention_days} 天的历史记录。当前查询额度不受影响，操作不能撤销。确认清理？`)) return;
    const current = generation.current;
    setBusy(true); setError(''); setMessage('');
    try {
      await api(`/tenants/${tenantId}/retention/cleanup`, 'POST', { confirmation: 'expired-only' });
      const updated = await api<Retention>(`/tenants/${tenantId}/retention`);
      if (current === generation.current) { setData(updated); setMessage('已按保留策略清理过期记录，当前月额度保持不变。'); await onClean(); }
    } catch (e) { if (current === generation.current) setError((e as Error).message); }
    finally { if (current === generation.current) setBusy(false); }
  };
  return <section className="panel retention-panel"><div className="section-title"><h2>数据保留</h2><button disabled={busy || !data || !(data.expired_results + data.expired_feedback_reasons + data.expired_query_records + data.expired_audit_records)} onClick={() => void clean()}>{busy ? '正在清理…' : '清理已过期记录'}</button></div><p>结果与反馈说明保留 {data?.result_retention_days || 30} 天，查询计量和审计记录保留 {data?.metadata_retention_days || 365} 天。仅管理员能发起清理，清理范围限于当前企业。</p><p className="muted">待清理：结果 {data?.expired_results || 0} 条 · 反馈说明 {data?.expired_feedback_reasons || 0} 条 · 查询记录 {data?.expired_query_records || 0} 条 · 审计 {data?.expired_audit_records || 0} 条。</p>{message && <div role="status" className="alert success">{message}</div>}{error && <div role="alert" className="alert error">{error}</div>}</section>;
}
