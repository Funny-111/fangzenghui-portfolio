import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { Activity, ArrowUpRight, Building2, Check, CheckCircle2, Database, FileCheck2, History, Layers3, LogOut, MessageSquareText, Plus, Settings2, ShieldCheck, Users, Wallet, X } from 'lucide-react';
import { RetentionPanel, SaasHistory } from './SaasHistory';
import type { QueryResult } from './saasTypes';
import './saas.css';

type Tenant = { id: string; name: string; slot: string; ready: number; role: string; scope: string; editor: number };
type Auth = { user: { id: string; email: string }; csrf: string; tenants: Tenant[] };
type Config = { confirmed: boolean; description: string; aliases: Record<string, string[]> };
type Metric = { name: string; formula: string; unit: string; aliases: string[] };
type Overview = { tenant: Tenant; member: { role: string; scope: string; editor: number; version: number }; source_version: number | null; source_status: string; catalog: { tables: Record<string, string[]>; metrics: Record<string, Metric>; config: Config; grain: string }; config_version: number; published: boolean; mode: string };
type Member = { email: string; role: string; scope: string; editor: number };
type Usage = { period: string; plan: string; quota: number; used: number; reserved: number; cost_note: string; requests: { id: string; status: string; charged: number; elapsed: number; model: string | null; input_tokens: number | null; output_tokens: number | null; cost: number | null }[]; audit: { event: string; detail: string; created: number }[] };
type Page = 'query' | 'history' | 'onboard' | 'config' | 'members' | 'usage' | 'create';
const names: Record<Page, string> = { query: '问数工作台', history: '查询记录', onboard: '企业开通', config: '业务配置', members: '成员与权限', usage: '用量与审计', create: '创建教学企业' };
const statusNames: Record<string, string> = { success: '查询成功', clarify: '需要澄清', unsupported: '范围不支持', connection_failed: '连接失效', timeout: '查询超时', not_connected: '未接入', unchecked: '待检查', verified: '已验证', failed: '检查失败', running: '执行中' };

export default function SaasApp() {
  const [auth, setAuth] = useState<Auth | null>(null);
  const [loading, setLoading] = useState(true);
  const [register, setRegister] = useState(false);
  const [tid, setTid] = useState('');
  const [page, setPage] = useState<Page>('query');
  const [overview, setOverview] = useState<Overview | null>(null);
  const [config, setConfig] = useState<Config | null>(null);
  const [members, setMembers] = useState<Member[]>([]);
  const [usage, setUsage] = useState<Usage | null>(null);
  const [result, setResult] = useState<QueryResult | null>(null);
  const [question, setQuestion] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [accepted, setAccepted] = useState<{ scope: string; check: string; passed: boolean }[]>([]);
  const generation = useRef(0);
  const csrf = useRef('');
  const abort = useRef<AbortController | null>(null);
  const sessionActive = useRef(false);
  const configDirty = useRef(false);
  const loadSequence = useRef(0);
  const clearLocalSession = useCallback((message = '') => {
    generation.current++; loadSequence.current++; configDirty.current = false; abort.current?.abort(); sessionActive.current = false; csrf.current = '';
    setAuth(null); setTid(''); setPage('query'); setOverview(null); setConfig(null); setMembers([]); setUsage(null);
    setResult(null); setQuestion(''); setAccepted([]); setNotice(''); setError(message); setBusy(false);
  }, []);

  const api = useCallback(async <T,>(path: string, method = 'GET', body?: unknown, signal?: AbortSignal): Promise<T> => {
    const response = await fetch('/api' + path, { method, credentials: 'same-origin', signal, headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf.current }, body: body === undefined ? undefined : JSON.stringify(body) });
    const data = await response.json();
    if (response.status === 401 && sessionActive.current && !path.startsWith('/auth/')) clearLocalSession('\u767b\u5f55\u5df2\u5931\u6548\uff0c\u8bf7\u91cd\u65b0\u767b\u5f55');
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '输入格式不正确，请检查后重试');
    return data as T;
  }, [clearLocalSession]);

  const switchTenant = (value: string) => {
    generation.current++; loadSequence.current++; configDirty.current = false; abort.current?.abort();
    setTid(value); setResult(null); setOverview(null); setConfig(null); setUsage(null); setMembers([]); setQuestion(''); setAccepted([]); setError(''); setNotice(''); setBusy(false);
  };

  const session = useCallback(async () => {
    const data = await api<Auth>('/session');
    csrf.current = data.csrf; sessionActive.current = true; setAuth(data); return data;
  }, [api]);

  useEffect(() => { session().then(data => setTid(data.tenants[0]?.id || '')).catch(() => {}).finally(() => setLoading(false)); return () => { abort.current?.abort(); }; }, [session]);

  const load = useCallback(async () => {
    if (!tid) return;
    const current = generation.current, sequence = ++loadSequence.current;
    const info = await api<Overview>(`/tenants/${tid}/overview`);
    if (current !== generation.current || sequence !== loadSequence.current) return;
    setOverview(info);
    if (!configDirty.current) setConfig(info.catalog.config);
    setResult(previous => previous?.status === 'success' && (previous.policy_version !== info.member.version || previous.source_version !== info.source_version || (previous.created_at !== undefined && previous.created_at < Date.now() / 1000 - 30 * 86400)) ? null : previous);
    if (page === 'members' && info.member.role === 'admin') {
      const data = await api<Member[]>(`/tenants/${tid}/members`);
      if (current === generation.current && sequence === loadSequence.current) setMembers(data);
    }
    if (page === 'usage' && info.member.role === 'admin') {
      const data = await api<Usage>(`/tenants/${tid}/usage`);
      if (current === generation.current && sequence === loadSequence.current) setUsage(data);
    }
  }, [api, page, tid]);
  useEffect(() => { load().catch(e => setError(e.message)); }, [load]);

  const action = async (fn: () => Promise<void>) => {
    const current = generation.current;
    setBusy(true); setError(''); setNotice('');
    try { await fn(); if (current === generation.current) await load(); }
    catch (e) { if (current === generation.current) setError((e as Error).message); }
    finally { if (current === generation.current) setBusy(false); }
  };

  const authenticate = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault(); const form = new FormData(event.currentTarget);
    void action(async () => {
      const data = await api<Auth>(`/auth/${register ? 'register' : 'login'}`, 'POST', Object.fromEntries(form));
      csrf.current = data.csrf; sessionActive.current = true; setAuth(data); switchTenant(data.tenants[0]?.id || '');
    });
  };
  const logout = () => void action(async () => {
    await api('/logout', 'POST'); clearLocalSession();
  });

  const ask = (event?: FormEvent) => {
    event?.preventDefault(); if (!question.trim() || busy) return;
    const current = generation.current;
    abort.current = new AbortController();
    void action(async () => {
      setResult(null);
      const answer = await api<QueryResult>(`/tenants/${tid}/query`, 'POST', { question, idempotency_key: crypto.randomUUID() }, abort.current!.signal);
      if (current === generation.current) { setResult(answer); if (answer.status === 'success') setNotice('已完成只读查询，消耗 1 次企业额度。'); }
    });
  };

  const tenant = auth?.tenants.find(t => t.id === tid);
  const admin = overview?.member.role === 'admin';
  const editor = admin || !!overview?.member.editor;
  const menu = [
    { id: 'query' as Page, icon: MessageSquareText, label: '问数工作台' },
    { id: 'history' as Page, icon: History, label: '查询记录' },
    ...(admin ? [{ id: 'onboard' as Page, icon: Database, label: '企业开通' }] : []),
    ...(editor ? [{ id: 'config' as Page, icon: Settings2, label: '业务配置' }] : []),
    ...(admin ? [{ id: 'members' as Page, icon: Users, label: '成员与权限' }, { id: 'usage' as Page, icon: Wallet, label: '用量与审计' }] : []),
  ];

  if (loading) return <div className="saas-auth"><p>正在连接工作空间…</p></div>;
  if (!auth) return <div className="saas-root saas-auth"><section className="auth-story"><div className="brand"><Layers3 /> 经营问数 <span>SaaS LAB</span></div><div><span className="eyebrow">从业务问题，到可核查的数据</span><h1>每一次问数，<br />都有清晰的边界。</h1><p>连接教学数据，确认指标与权限，<br />再用中文获取经营结果。</p><div className="auth-points"><span><ShieldCheck /> 企业数据隔离</span><span><FileCheck2 /> 指标口径可核查</span><span><Activity /> 用量有迹可循</span></div></div><small>个人实战 · 虚构企业与合成教学数据 · 非生产服务</small></section><section className="auth-form"><span className="eyebrow">WORKSPACE</span><h2>{register ? '创建你的账号' : '登录工作空间'}</h2><p>自行设置账号，不提供共享演示密码。</p><form onSubmit={authenticate}><label>邮箱<input name="email" type="email" autoComplete="email" required maxLength={120} placeholder="name@example.com" /></label><label>密码<input name="password" type="password" autoComplete={register ? 'new-password' : 'current-password'} minLength={10} maxLength={128} required placeholder="至少 10 位" /></label>{error && <div role="alert" className="alert error">{error}</div>}<button className="primary full" disabled={busy}>{busy ? '处理中…' : register ? '注册并登录' : '登录'}</button></form><button className="text-button" onClick={() => { setRegister(!register); setError(''); }}>{register ? '已有账号，去登录' : '首次使用，注册账号'}</button></section></div>;

  return <div className="saas-root saas-shell"><aside className="saas-sidebar"><div className="brand"><Layers3 /> 经营问数 <span>LAB</span></div><div className="workspace-label">当前工作空间</div><select aria-label="切换企业" value={tid} onChange={e => { switchTenant(e.target.value); setPage('query'); }}><option value="" disabled>选择教学企业</option>{auth.tenants.map(t => <option key={t.id} value={t.id}>{t.name}</option>)}</select><nav>{menu.map(item => <button key={item.id} className={page === item.id ? 'active' : ''} onClick={() => { setPage(item.id); setError(''); setNotice(''); }}><item.icon size={19} />{item.label}</button>)}</nav><button className="create-company" onClick={() => { setPage('create'); setError(''); }}><Plus size={17} /> 创建教学企业</button><div className="sidebar-bottom"><div className="teaching-label"><span /> 教学验证环境</div><p>仅合成数据，不代表真实企业上线。</p><div className="user-line"><span className="avatar">{auth.user.email[0].toUpperCase()}</span><span title={auth.user.email}>{auth.user.email}</span><button aria-label="退出登录" onClick={logout}><LogOut size={17} /></button></div></div></aside>
    <main className="saas-main"><header className="saas-header"><div><span>{tenant?.name || '工作空间'}</span><span className="separator">/</span><strong>{names[page]}</strong></div><span className="badge neutral">虚构企业 · 教学数据</span></header><div className="saas-content">
      {error && <div className="alert error" role="alert">{error}<button aria-label="关闭提示" onClick={() => setError('')}><X size={16} /></button></div>}{notice && <div className="alert success" role="status">{notice}</div>}
      {(!tid || page === 'create') ? <section className="panel create-panel"><span className="eyebrow">START YOUR WORKSPACE</span><h1>创建一个教学企业</h1><p>两个企业使用独立 MySQL 数据和只读账号。数据槽只能分配一次，已有企业请由管理员添加成员。</p><form onSubmit={event => { event.preventDefault(); const form = new FormData(event.currentTarget); void action(async () => { const t = await api<{ id: string }>('/tenants', 'POST', Object.fromEntries(form)); await session(); switchTenant(t.id); setPage('onboard'); }); }}><label>企业名称<input name="name" minLength={2} maxLength={50} required defaultValue="虚构企业 A" /></label><label>教学数据集<select name="slot"><option value="A">A · 成交金额 900 元</option><option value="B">B · 成交金额 9,000 元</option></select></label><button className="primary" disabled={busy}>创建并配置</button></form></section> : <>
      {page === 'query' && <><div className="page-title"><div><span className="eyebrow">BUSINESS INTELLIGENCE</span><h1>今天，想了解什么？</h1><p>在已确认的指标与授权范围内，直接用中文提问。</p></div><div className="scope-chip"><ShieldCheck size={18} /><div><b>{overview?.member.scope === 'north' ? '仅华北地区' : '全部授权地区'}</b><small>服务端身份与数据范围</small></div></div></div><div className="context-strip"><span><Database size={16} /> MySQL · {statusNames[overview?.source_status || 'not_connected']}</span><span><FileCheck2 size={16} /> 配置 v{overview?.config_version || '—'}</span><span>数据覆盖 2025 年</span><span className="mode-label">{overview?.mode === 'rules-v1' ? '标准句式模式' : '模型计划解析'}</span></div>{!overview?.tenant.ready && <div className="alert warning">企业尚未开放查询，请先完成数据源检查、指标发布和首查验收。{admin && <button onClick={() => setPage('onboard')}>前往企业开通</button>}</div>}<section className="query-card"><div className="query-card-head"><MessageSquareText size={21} /><strong>向经营数据提问</strong></div><form onSubmit={ask}><textarea aria-label="问数问题" value={question} onChange={e => setQuestion(e.target.value)} maxLength={500} placeholder="例如：2025年各地区的成交金额" rows={3} /><div className="composer-footer"><span>单轮只读 · 每次一个指标 · 结果可核查</span><button className="primary" disabled={busy || !question.trim() || !overview?.tenant.ready}>{busy ? '正在查询…' : '开始查询'}</button></div></form></section><div className="example-grid">{['2025年各地区成交金额', '2025年华北订单数', '2025年各月销售件数', '2025年平均订单金额'].map((text, i) => <button key={text} onClick={() => setQuestion(text)}><span>{['经营总览', '区域表现', '趋势观察', '指标核查'][i]}</span><b>{text}</b><ArrowUpRight size={16} /></button>)}</div>{result && <section className="panel result-panel"><div className="section-title"><h2>{statusNames[result.status] || '查询未完成'}</h2><span className="badge neutral">{result.query_id.slice(0, 8)}</span></div>{result.status === 'success' ? <><div className="result-meta"><span>{result.metric?.name} · {result.metric?.unit}</span><span>{result.scope}</span><span>口径 v{result.config_version}</span></div><div className="table-scroll"><table><thead><tr>{Object.keys(result.rows?.[0] || { value: null }).map(k => <th key={k}>{k === 'value' ? result.metric?.name : '分组'}</th>)}</tr></thead><tbody>{result.rows?.map((row, i) => <tr key={i}>{Object.values(row).map((v, j) => <td key={j}>{v === null ? '无数据' : typeof v === 'number' ? v.toLocaleString('zh-CN', { maximumFractionDigits: 2 }) : v}</td>)}</tr>)}</tbody></table></div><details><summary>核查指标、SQL 与筛选条件</summary><p>公式：{result.metric?.formula}</p><p>覆盖期：{result.coverage}；未指定时间时采用整个覆盖期。</p><pre>{result.sql}</pre><pre>{JSON.stringify(result.parameters, null, 2)}</pre><p>{result.note}</p></details><div className="feedback-row"><span>这个结果符合预期吗？</span><button onClick={() => void action(async () => { await api(`/tenants/${tid}/queries/${result.query_id}/feedback`, 'POST', { rating: 'up' }); setNotice('反馈已记录；正向反馈不等同业务采纳。'); })}>符合预期</button><button onClick={() => { const reason = window.prompt('请描述口径、结果或体验问题'); if (reason) void action(async () => { await api(`/tenants/${tid}/queries/${result.query_id}/feedback`, 'POST', { rating: 'down', reason }); setNotice('问题已记录。'); }); }}>报告问题</button></div></> : <p>{result.message || '请稍后重试。'}</p>}</section>}<div className="boundary-note"><ShieldCheck size={17} /><p>不支持手机号、退款、利润及自动经营决策。标准模式无法完整理解的条件会澄清；执行成功不代表业务结果必然正确。</p></div></>}
      {page === 'onboard' && admin && <><div className="page-title"><div><span className="eyebrow">WORKSPACE SETUP</span><h1>先确认边界，再开放查询</h1><p>按顺序完成连接、业务口径和权限验收。</p></div><span className={`badge ${overview?.tenant.ready ? 'good' : 'neutral'}`}>{overview?.tenant.ready ? '已开放查询' : '配置中'}</span></div><div className="setup-grid">{[{ title: '接入教学 MySQL', desc: '绑定本企业专属数据集，凭据仅保存在服务端。', done: overview?.source_status !== 'not_connected', button: '接入数据源', run: async () => { await api(`/tenants/${tid}/source`, 'POST'); setNotice('数据源已绑定，请继续测试连接。'); } }, { title: '检查连接与只读授权', desc: '验证全部地区、华北两个受限账号；连通不代表验收通过。', done: overview?.source_status === 'verified', button: '测试连接', run: async () => { await api(`/tenants/${tid}/source/check`, 'POST'); setNotice('连接和账号权限检查通过。'); } }, { title: '确认并发布业务口径', desc: '检查一行一单、公式、别名、日期范围与不支持事项。', done: overview?.published, button: '查看业务配置', run: async () => setPage('config') }, { title: '完成双范围首查验收', desc: '核对参考金额，并验证华北账号不能返回华东订单。', done: !!overview?.tenant.ready, button: '运行验收', run: async () => { const data = await api<{ passed: boolean; checks: typeof accepted }>(`/tenants/${tid}/acceptance`, 'POST'); setAccepted(data.checks); setNotice(data.passed ? '教学接入验收通过，已开放查询。' : '验收未通过，保持关闭。'); await session(); } }].map((step, i) => <section className="panel setup-card" key={step.title}><div className={`step-number ${step.done ? 'done' : ''}`}>{step.done ? <Check size={20} /> : i + 1}</div><h2>{step.title}</h2><p>{step.desc}</p><button disabled={busy} onClick={() => void action(step.run)}>{step.button}</button></section>)}</div>{accepted.length > 0 && <section className="panel">{accepted.map(c => <p key={c.scope + c.check}><span className={`badge ${c.passed ? 'good' : 'neutral'}`}>{c.passed ? '通过' : '未通过'}</span> {c.scope} · {c.check}</p>)}</section>}<section className="panel"><h2>接入范围</h2><p>每企业一个教学 MySQL 数据源，五张受限视图。真实企业数据库接入仍处于方案阶段，当前不接收任意地址或真实凭据。</p><button onClick={() => setPage('members')}>配置成员与地区范围</button></section></>}
      {page === 'config' && editor && config && <><div className="page-title"><div><span className="eyebrow">BUSINESS CONTRACT</span><h1>让指标有统一的含义</h1><p>公式固定以保证可验证；别名和说明可编辑，发布产生版本。</p></div><span className="badge neutral">v{overview?.config_version} · {overview?.published ? '已发布' : '草稿'}</span></div><section className="panel"><h2>指标与别名</h2><p className="muted">平均订单金额与平均商品单价分开；当前不支持净销售额。</p>{Object.entries(overview?.catalog.metrics || {}).map(([key, metric]) => <div className="metric-row" key={key}><div><b>{metric.name}</b><code>{metric.formula}</code><small>{metric.unit}</small></div><label>业务别名（中文逗号分隔）<input value={config.aliases[key].join('，')} onChange={e => { configDirty.current = true; setConfig({ ...config, confirmed: false, aliases: { ...config.aliases, [key]: e.target.value.split(/[,，]/) } }); }} /></label></div>)}<label>口径说明<textarea rows={3} value={config.description} maxLength={500} onChange={e => { configDirty.current = true; setConfig({ ...config, description: e.target.value, confirmed: false }); }} /></label><label className="checkbox"><input type="checkbox" checked={config.confirmed} onChange={e => { configDirty.current = true; setConfig({ ...config, confirmed: e.target.checked }); }} />我已核查一行一单、四个指标公式、2025 年覆盖期和数据范围。</label><div className="button-row"><button disabled={busy} onClick={() => void action(async () => { await api(`/tenants/${tid}/config`, 'PUT', config); configDirty.current = false; setNotice('已保存新草稿。'); })}>保存草稿</button>{admin && <button className="primary" disabled={busy || configDirty.current} onClick={() => void action(async () => { await api(`/tenants/${tid}/config/publish`, 'POST'); setNotice('已发布。请重新运行首查验收，再开放查询。'); })}>发布已保存版本</button>}</div></section><section className="panel"><h2>授权元数据</h2><p>{overview?.catalog.grain}</p>{Object.entries(overview?.catalog.tables || {}).map(([table, columns]) => <div className="schema-row" key={table}><b>{table}</b><span>{columns.join(' · ')}</span></div>)}</section></>}
      {page === 'members' && admin && <><div className="page-title"><div><span className="eyebrow">IDENTITY & ACCESS</span><h1>操作角色与数据范围，分别配置</h1><p>成员需先注册；配置编辑能力不自动扩大数据范围。</p></div><ShieldCheck size={32} className="green" /></div><section className="panel"><h2>成员列表</h2><div className="table-scroll"><table><thead><tr><th>成员</th><th>角色</th><th>数据范围</th><th>配置编辑</th></tr></thead><tbody>{members.map(m => <tr key={m.email}><td>{m.email}</td><td>{m.role === 'admin' ? '管理员' : '查询成员'}</td><td>{m.scope === 'north' ? '仅华北' : '全部地区'}</td><td>{m.editor ? '允许' : '关闭'}</td></tr>)}</tbody></table></div></section><section className="panel"><h2>添加或更新成员</h2><form className="member-form" onSubmit={event => { event.preventDefault(); const form = new FormData(event.currentTarget); void action(async () => { await api(`/tenants/${tid}/members`, 'PUT', { email: form.get('email'), role: form.get('role'), scope: form.get('scope'), editor: form.get('editor') === 'on' }); setNotice('成员权限已更新，旧权限版本的结果不可继续读取。'); }); }}><label>已注册邮箱<input name="email" type="email" required /></label><label>操作角色<select name="role"><option value="member">查询成员</option><option value="admin">管理员</option></select></label><label>数据范围<select name="scope"><option value="north">仅华北地区</option><option value="all">全部授权地区</option></select></label><label className="checkbox"><input name="editor" type="checkbox" />允许配置编辑</label><button className="primary" disabled={busy}>保存成员权限</button></form></section></>}
      {page === 'usage' && admin && usage && <><div className="page-title"><div><span className="eyebrow">USAGE & GOVERNANCE</span><h1>额度与成本，分别看清楚</h1><p>{usage.period} · 教学套餐人工配置，未接入支付。</p></div><button onClick={() => void action(load)}>刷新用量</button></div><div className="stats-grid"><section className="panel"><span>本月已用查询额度</span><strong>{usage.used}<small> / {usage.quota}</small></strong><progress value={usage.used} max={usage.quota} /></section><section className="panel"><span>请求数（含澄清与失败）</span><strong>{usage.requests.length}</strong><small>成功含空结果扣一次；其余释放</small></section><section className="panel"><span>正在预占额度</span><strong>{usage.reserved}</strong><small>每企业同时执行一个请求</small></section></div><section className="panel"><div className="section-title"><h2>查询计量</h2><button onClick={() => { const value = window.prompt('教学环境月额度（1–10000）', String(usage.quota)); if (value) void action(async () => { await api(`/tenants/${tid}/quota`, 'PUT', { quota: Number(value) }); setNotice('教学月额度已更新。'); }); }}>调整教学额度</button></div><p className="muted">{usage.cost_note}</p><div className="table-scroll"><table><thead><tr><th>查询 ID</th><th>状态</th><th>额度</th><th>耗时</th><th>模型 / 路径</th><th>输入 / 输出 token</th><th>模型成本</th></tr></thead><tbody>{usage.requests.map(r => <tr key={r.id}><td>{r.id.slice(0, 8)}</td><td>{statusNames[r.status] || r.status}</td><td>{r.charged}</td><td>{r.elapsed ?? '—'}s</td><td>{r.model || '未知'}</td><td>{r.input_tokens ?? '未知'} / {r.output_tokens ?? '未知'}</td><td>{r.cost === null ? '未知' : `¥${r.cost}`}</td></tr>)}</tbody></table></div>{!usage.requests.length && <p className="empty">完成首次问数后，这里会记录实际请求。</p>}</section><section className="panel"><h2>配置审计</h2>{usage.audit.map((item, i) => <div className="audit-row" key={i}><CheckCircle2 size={16} /><b>{item.event}</b><span>{new Date(item.created * 1000).toLocaleString('zh-CN')}</span></div>)}</section></>}
      {page === 'history' && <SaasHistory key={tid} tenantId={tid} api={api} onOpen={value => { setResult(value); setPage('query'); setQuestion(''); setNotice('已恢复历史结果，不重复扣查询额度。'); }} />}
      {page === 'usage' && admin && usage && <RetentionPanel key={tid} tenantId={tid} api={api} onClean={load} />}
      </>}
      <footer className="saas-footer"><Building2 size={15} /> 个人实战 SaaS MVP · 双虚构企业验证 · 尚不具备生产交付条件</footer>
    </div></main></div>;
}
