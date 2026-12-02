import { useEffect, useRef, useState } from "react";
import { Alert, App, Button, Checkbox, ConfigProvider, Drawer, Empty, Form, Input, Modal, Select, Space, Spin, Table, Tag } from "antd";
import { ArrowRightOutlined, BookOutlined, CheckCircleOutlined, FileTextOutlined, LogoutOutlined, PlusOutlined, SearchOutlined, SettingOutlined, TeamOutlined } from "@ant-design/icons";
import { api, ApiError, downloadReport } from "./api";
import "./team.css";

type Tenant = { id: string; name: string; role: string; model_allowed: boolean };
type Profile = { user: { id: string; email: string }; mode: string; spaces: Tenant[] };
type Research = { id: string; query: string; state: string; phase: string; error: string; budget: number; consumed: number; cancel: boolean; settled: boolean; created: number };
type Doc = { id: string; name: string; state: string; error: string };
type ReportItem = { id: string; title: string; task_id: string | null; own: boolean; shared: boolean; created: number };
type Evidence = { id: string; source: string; title: string; locator: string; excerpt: string; created: number };
type ReportDetail = ReportItem & { body: { demo: boolean; claims: { text: string; refs: string[] }[]; gaps: string[] }; evidence: Evidence[] };
type Usage = { available: number; reserved: number; unit: string; ledger: { id: string; member_id: string; operation: string; amount: number; reason: string; created: number }[] };
type Member = { id: string; email: string; role: string; self: boolean };
type RunEvent = { seq: number; kind: string; message: string; created: number };
type Page = "research" | "library" | "documents" | "settings";
const stateText: Record<string, string> = { queued: "排队中", running: "研究中", partial: "初稿待复核", succeeded: "已完成", failed: "失败", cancelled: "已取消", reconciling: "等待对账", pending: "等待安全检查与解析", ready: "可检索" };
const terminal = new Set(["partial", "succeeded", "failed", "cancelled", "reconciling"]);
const date = (value: number) => new Date(value * 1000).toLocaleString("zh-CN");

export default function TeamApp() {
  const { message, modal } = App.useApp();
  const [profile, setProfile] = useState<Profile | null>(null);
  const [booting, setBooting] = useState(true);
  const [spaceId, setSpaceId] = useState("");
  const [page, setPage] = useState<Page>("research");
  const [tasks, setTasks] = useState<Research[]>([]);
  const [reports, setReports] = useState<ReportItem[]>([]);
  const [teamReports, setTeamReports] = useState<ReportItem[]>([]);
  const [docs, setDocs] = useState<Doc[]>([]);
  const [members, setMembers] = useState<Member[]>([]);
  const [usage, setUsage] = useState<Usage | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [authMode, setAuthMode] = useState<"login" | "register" | "join">("login");
  const [inviteToken, setInviteToken] = useState(() => new URLSearchParams(location.hash.slice(1)).get("invite") || "");
  const [inviteLink, setInviteLink] = useState("");
  const [newTask, setNewTask] = useState(false);
  const [selectedTask, setSelectedTask] = useState<Research | null>(null);
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [detail, setDetail] = useState<ReportDetail | null>(null);
  const [evidenceId, setEvidenceId] = useState("");
  const [preview, setPreview] = useState<{ name: string; content: string } | null>(null);
  const generation = useRef(0);
  const actionGeneration = useRef(0);
  const pendingRequest = useRef<{ body: string; key: string } | null>(null);
  const [form] = Form.useForm();
  const space = profile?.spaces.find(s => s.id === spaceId);
  const admin = space?.role === "admin";

  async function loadProfile() {
    const result = await api<Profile>("/me");
    setProfile(result);
    setSpaceId(previous => result.spaces.some(s => s.id === previous) ? previous : result.spaces[0]?.id || "");
  }

  useEffect(() => {
    loadProfile().catch(e => { if (!(e instanceof ApiError && e.status === 401)) setError(e.message); }).finally(() => setBooting(false));
  }, []);

  useEffect(() => {
    const epoch = ++generation.current;
    actionGeneration.current++;
    pendingRequest.current = null;
    setBusy(false);
    setTasks([]); setDocs([]); setReports([]); setTeamReports([]); setUsage(null); setMembers([]);
    setSelectedTask(null); setDetail(null); setPreview(null); setInviteLink(""); setEvents([]); setNewTask(false);
    if (!spaceId || !profile) return;
    let stopped = false;
    async function refresh() {
      try {
        const [nextTasks, nextDocs, nextReports, nextShared, nextUsage, nextMembers] = await Promise.all([
          api<Research[]>("/tasks", spaceId), api<Doc[]>("/documents", spaceId), api<ReportItem[]>("/reports", spaceId),
          api<ReportItem[]>("/reports?shared=true", spaceId), api<Usage>("/usage", spaceId),
          admin ? api<Member[]>("/members", spaceId) : Promise.resolve([] as Member[]),
        ]);
        if (stopped || generation.current !== epoch) return;
        setTasks(nextTasks); setDocs(nextDocs); setReports(nextReports); setTeamReports(nextShared); setUsage(nextUsage); setMembers(nextMembers);
      } catch (e) {
        if (!stopped && generation.current === epoch) setError((e as Error).message);
      }
    }
    void refresh();
    const timer = setInterval(refresh, 3000);
    return () => { stopped = true; clearInterval(timer); };
  }, [spaceId, profile?.user.id, admin]);

  useEffect(() => {
    if (!selectedTask) return;
    const id = selectedTask.id, epoch = generation.current;
    let stopped = false;
    async function refreshEvents() {
      try {
        const result = await api<{ state: string; events: RunEvent[] }>(`/tasks/${id}/events`, spaceId);
        const task = await api<Research>(`/tasks/${id}`, spaceId);
        if (!stopped && generation.current === epoch) { setEvents(result.events); setSelectedTask(task); }
      } catch (e) { if (!stopped && generation.current === epoch) setError((e as Error).message); }
    }
    void refreshEvents();
    const timer = setInterval(refreshEvents, 2000);
    return () => { stopped = true; clearInterval(timer); };
  }, [selectedTask?.id, spaceId]);

  async function act(operation: () => Promise<void>) {
    const epoch = actionGeneration.current;
    setBusy(true); setError("");
    try { await operation(); } catch (e) { if (epoch === actionGeneration.current) setError((e as Error).message); }
    finally { if (epoch === actionGeneration.current) setBusy(false); }
  }

  async function openReport(id: string) {
    const epoch = generation.current;
    const result = await api<ReportDetail>(`/reports/${id}`, spaceId);
    if (epoch === generation.current) { setSelectedTask(null); setDetail(result); setEvidenceId(result.evidence[0]?.id || ""); }
  }

  async function authenticate(values: Record<string, string>) {
    await act(async () => {
      if (authMode === "join") await api("/invitations/join", "", { method: "POST", body: JSON.stringify({ token: inviteToken, password: values.password }) });
      else await api(`/auth/${authMode}`, "", { method: "POST", body: JSON.stringify(authMode === "register" ? { email: values.email, password: values.password, space_name: values.space_name } : { email: values.email, password: values.password }) });
      await loadProfile();
      form.resetFields();
    });
  }

  async function submitResearch(values: Record<string, unknown>) {
    const body = JSON.stringify({ ...values, public_brief: values.public_brief || "", public_confirmed: !!values.public_confirmed });
    if (pendingRequest.current?.body !== body) pendingRequest.current = { body, key: crypto.randomUUID() };
    const epoch = generation.current;
    const task = await api<Research>("/tasks", spaceId, { method: "POST", headers: { "Idempotency-Key": pendingRequest.current.key }, body });
    pendingRequest.current = null;
    if (epoch !== generation.current) return;
    setTasks(previous => [task, ...previous.filter(t => t.id !== task.id)]);
    setNewTask(false); setSelectedTask(task); form.resetFields();
  }

  if (booting) return <div className="team-loading"><Spin size="large" /></div>;
  if (!profile) return <div className="team-auth">
    <section className="team-intro"><div className="team-logo">研<span>深度研搜 / TEAM</span></div><div><span className="team-eyebrow">从研究问题，到有据可查的初稿</span><h1>让团队的下一次判断，<br />从共同的证据开始。</h1><p>公开资料与团队知识，在一个研究工作台汇合。<br />保留出处，披露缺口，复核后再分享。</p></div><p className="team-footnote">公开资料与团队知识，汇成可复核的研究初稿</p></section>
    <section className="team-auth-form"><Tag color="blue">团队研究工作台</Tag><h2>{authMode === "register" ? "创建你的团队空间" : authMode === "join" ? "接受邀请，加入团队" : "欢迎回来"}</h2><p>任务默认私有，由你决定何时分享。</p>
      {error && <Alert type="error" message={error} showIcon closable onClose={() => setError("")} />}
      {inviteToken && <Alert type="info" message="你有一份团队邀请。新账号可凭邀请加入；已有账号请先登录。" />}
      <Form form={form} layout="vertical" onFinish={authenticate} key={authMode}>
        {authMode !== "join" && <Form.Item name="email" label="邮箱" rules={[{ required: true, type: "email" }]}><Input size="large" autoComplete="username" /></Form.Item>}
        <Form.Item name="password" label="密码" rules={[{ required: true, min: authMode === "login" ? 1 : 10, max: 128 }]}><Input.Password size="large" autoComplete={authMode === "login" ? "current-password" : "new-password"} /></Form.Item>
        {authMode === "register" && <Form.Item name="space_name" label="空间名称" rules={[{ required: true, whitespace: true, max: 80 }]}><Input size="large" placeholder="例如：产品探索小组" /></Form.Item>}
        <Button type="primary" htmlType="submit" size="large" block loading={busy}>{authMode === "login" ? "登录工作台" : authMode === "register" ? "创建空间" : "设置密码并加入"} <ArrowRightOutlined /></Button>
      </Form>
      <Space wrap><Button type="link" onClick={() => { setAuthMode(authMode === "login" ? "register" : "login"); setError(""); }}>{authMode === "login" ? "创建新空间" : "已有账号，去登录"}</Button>{inviteToken && <Button type="link" onClick={() => setAuthMode("join")}>凭邀请创建账号</Button>}</Space>
      <p className="team-muted">当前试用账户暂不支持邮箱验证与密码找回。研究积分仅用于用量管理，不产生扣款。</p>
    </section>
  </div>;

  const selectedEvidence = detail?.evidence.find(e => e.id === evidenceId);
  const nav = [{ key: "research", icon: <SearchOutlined />, text: "我的研究" }, { key: "library", icon: <BookOutlined />, text: "团队成果" }, { key: "documents", icon: <FileTextOutlined />, text: "团队资料" }, { key: "settings", icon: <SettingOutlined />, text: "空间与用量" }] as const;
  const titles = { research: "每一次研究，都从一个好问题开始。", library: "让复核过的研究，成为团队的积累。", documents: "让研究结合团队自己的背景。", settings: "清楚地管理成员、资料边界与用量。" };

  return <ConfigProvider theme={{ token: { colorPrimary: "#256957", borderRadius: 8, fontFamily: "Inter, 'PingFang SC', 'Microsoft YaHei', sans-serif" } }}><div className="team-shell">
    <aside className="team-sidebar"><div className="team-logo">研<span>深度研搜<small>团队研究工作台</small></span></div>
      <Select disabled={busy} aria-label="切换团队空间" value={spaceId || undefined} onChange={value => { setBusy(false); setSpaceId(value); setError(""); }} options={profile.spaces.map(t => ({ value: t.id, label: t.name }))} />
      <nav>{nav.map(item => <button key={item.key} className={page === item.key ? "active" : ""} onClick={() => setPage(item.key)}>{item.icon}{item.text}{item.key === "library" && <span>{teamReports.length}</span>}</button>)}</nav>
      <div className="team-quota"><span>空间可用积分</span><strong>{usage?.available ?? "—"}<small> / 研究积分</small></strong><p>预占 {usage?.reserved ?? 0}</p><Button block onClick={() => setPage("settings")}>查看用量</Button></div>
      <div className="team-account"><span>{profile.user.email}</span><Tag>{admin ? "管理员" : "成员"}</Tag><Button type="text" icon={<LogoutOutlined />} aria-label="退出登录" onClick={() => act(async () => { await api("/auth/logout", "", { method: "POST" }); setProfile(null); setSpaceId(""); })} /></div>
    </aside>
    <main className="team-main"><header className="team-topbar"><span>{space?.name} <span className="team-separator">/</span> {nav.find(n => n.key === page)?.text}</span><Tag color={profile.mode === "demo" ? "gold" : "green"}>{profile.mode === "demo" ? "示例资料" : "研究初稿"}</Tag></header>
      <div className="team-content">{error && <Alert type="error" message={error} showIcon closable onClose={() => setError("")} />}
        {inviteToken && <Alert type="info" message="接受当前团队邀请" action={<Button onClick={() => act(async () => { await api("/invitations/accept", "", { method: "POST", body: JSON.stringify({ token: inviteToken }) }); setInviteToken(""); history.replaceState(null, "", location.pathname); await loadProfile(); })}>接受邀请</Button>} />}
        <div className="team-page-heading"><div><span className="team-eyebrow">{page === "research" ? "PRIVATE RESEARCH" : page === "library" ? "SHARED KNOWLEDGE" : page === "documents" ? "TEAM SOURCES" : "WORKSPACE"}</span><h1>{titles[page]}</h1><p>{page === "research" ? "结合公开资料与团队文档，得到保留出处、披露缺口的研究初稿。" : page === "library" ? "只展示作者主动分享的报告版本。私有任务和执行日志保持私有。" : page === "documents" ? "管理员维护，全体有效成员可读。仅可检索状态的资料会参与研究。" : "管理员管理成员与处理策略；用量明细不展示成员的私有研究内容。"}</p></div>{page === "research" && <Button type="primary" size="large" icon={<PlusOutlined />} onClick={() => setNewTask(true)}>新建研究</Button>}</div>
        {page === "research" && <>
          <div className="team-stats"><div><span>我的研究任务</span><strong>{tasks.length}</strong></div><div><span>正在进行</span><strong>{tasks.filter(t => !terminal.has(t.state)).length}</strong></div><div><span>已生成初稿</span><strong>{reports.length}</strong></div><div><span>可用团队资料</span><strong>{docs.filter(d => d.state === "ready").length}</strong></div></div>
          {!tasks.length ? <div className="team-welcome"><span className="team-welcome-icon"><SearchOutlined /></span><h2>从一份竞品研究开始</h2><p>选定产品、比较维度与时间范围。系统整理证据，你保留最终判断。</p><div className="team-examples">{["比较两款产品的协作功能与公开定价", "结合团队产品定位，梳理 AI 功能机会", "整理公开市场变化与团队已有判断的差异"].map(text => <button key={text} onClick={() => { setNewTask(true); form.setFieldsValue({ query: text }); }}>{text}<ArrowRightOutlined /></button>)}</div></div> : <div className="team-task-list">{tasks.map(t => { const r = reports.find(r => r.task_id === t.id); return <article key={t.id}><div className="team-task-icon"><FileTextOutlined /></div><div className="team-task-summary"><button onClick={() => { setSelectedTask(t); setEvents([]); }}>{t.query}</button><p>{date(t.created)} · {t.phase} · {t.consumed}/{t.budget} 积分</p>{t.error && <span className="team-error">{t.error}</span>}</div><Tag color={t.state === "failed" ? "red" : t.state === "running" ? "processing" : "default"}>{stateText[t.state] || t.state}</Tag>{r && <Button onClick={() => act(() => openReport(r.id))}>查看初稿</Button>}</article>; })}</div>}
          <p className="team-note"><CheckCircleOutlined /> 研究默认仅自己可见。报告中的来源需要人工复核，分享由作者主动发起。</p>
        </>}
        {page === "library" && (!teamReports.length ? <div className="team-card"><Empty description="还没有分享的成果。完成研究并复核后，可将报告分享给团队。" /></div> : <div className="team-report-grid">{teamReports.map(r => <button className="team-report-card" key={r.id} onClick={() => act(() => openReport(r.id))}><BookOutlined /><Tag>团队可见</Tag><h2>{r.title}</h2><p>{date(r.created)}</p><span>查看报告与证据 <ArrowRightOutlined /></span></button>)}</div>)}
        {page === "documents" && <div className="team-card"><div className="team-card-heading"><h2>资料库 <span>{docs.length}</span></h2>{admin && <label className="team-upload">上传团队资料<input type="file" disabled={busy} accept={profile.mode === "demo" ? ".md,.txt" : ".md,.txt,.pdf,.docx"} onChange={event => { const file = event.target.files?.[0]; if (file) void act(async () => { const data = new FormData(); data.append("file", file); await api("/documents", spaceId, { method: "POST", body: data }); message.success("文件已进入处理队列"); }); event.target.value = ""; }} /></label>}</div><Alert type="info" message={profile.mode === "demo" ? "当前环境支持 UTF-8 的 md/txt，单文件最大 20MB。上传内容对空间成员可见。" : "支持 md/txt/pdf/docx，最大 20MB；扫描与解析通过后参与检索。请勿上传禁止由所配置模型处理的材料。"} />
          <Table rowKey="id" dataSource={docs} locale={{ emptyText: "还没有团队资料" }} columns={[{ title: "资料", dataIndex: "name" }, { title: "状态", render: (_, d: Doc) => <><Tag color={d.state === "ready" ? "green" : d.state === "failed" ? "red" : "default"}>{stateText[d.state]}</Tag><span>{d.error}</span></> }, { title: "操作", render: (_, d: Doc) => <Space>{d.state === "ready" && <Button type="link" onClick={() => act(async () => { const epoch = generation.current; const p = await api<{ name: string; content: string }>(`/documents/${d.id}/content`, spaceId); if (epoch === generation.current) setPreview(p); })}>查看内容</Button>}{admin && <Button type="link" danger onClick={() => modal.confirm({ title: "删除团队资料？", content: "停止检索并删除原文件；既有报告的证据快照按保留策略保存。", onOk: () => act(async () => { await api(`/documents/${d.id}`, spaceId, { method: "DELETE" }); setDocs(prev => prev.filter(row => row.id !== d.id)); }) })}>删除</Button>}</Space> }]} />
        </div>}
        {page === "settings" && <>
          {admin && <div className="team-card"><div className="team-card-heading"><h2><TeamOutlined /> 团队成员</h2><Button onClick={() => modal.confirm({ title: "邀请普通成员", content: <Input id="team-invite-email" placeholder="受邀者邮箱" type="email" />, onOk: () => act(async () => { const value = (document.getElementById("team-invite-email") as HTMLInputElement).value; const result = await api<{ token: string }>("/invitations", spaceId, { method: "POST", body: JSON.stringify({ email: value }) }); setInviteLink(`${location.origin}/#invite=${result.token}`); }) })}>邀请成员</Button></div>{inviteLink && <Alert type="success" message="邀请链接仅本次展示，有效期 3 天；请通过可信渠道发送给受邀者" description={<Input.TextArea readOnly value={inviteLink} autoSize />} closable onClose={() => setInviteLink("")} />}
            <Table rowKey="id" pagination={false} dataSource={members} columns={[{ title: "成员邮箱", dataIndex: "email" }, { title: "角色", render: (_, m: Member) => m.role === "admin" ? "管理员" : "成员" }, { title: "操作", render: (_, m: Member) => m.role !== "admin" && <Button type="link" danger onClick={() => modal.confirm({ title: "移除此成员？", content: "将立即撤销空间访问权，并请求停止其未结束任务。", onOk: () => act(async () => { await api(`/members/${m.id}`, spaceId, { method: "DELETE" }); setMembers(prev => prev.filter(row => row.id !== m.id)); }) })}>移除</Button> }]} />
          </div>}
          <div className="team-card"><h2>资料处理策略</h2><p>允许后，研究问题和选中的团队文档片段可发送至运营者配置的模型服务。公开搜索只接收单独确认的公开主题。</p><Checkbox disabled={!admin || busy} checked={space?.model_allowed} onChange={e => act(async () => { await api("/policy", spaceId, { method: "PATCH", body: JSON.stringify({ model_allowed: e.target.checked }) }); await loadProfile(); })}>允许所配置的模型处理研究材料</Checkbox><p className="team-muted">{profile.mode === "demo" ? "当前使用示例资料，不调用外部模型和搜索服务。" : "请在使用前向运营者核实模型服务、处理地点与留存条款。禁止出网的材料不能上传。"}</p></div>
          <div className="team-card"><h2>额度与用量</h2><p>可用 {usage?.available ?? "—"} · 预占 {usage?.reserved ?? "—"} · {usage?.unit}</p><p className="team-muted">模型每 1,000 tokens 向上取整计 1 分，搜索每次 5 分，团队资料检索不计分。示例环境的计划、网页资料和成稿各计 2 分。未产出报告的处理失败退回积分；消耗待核实时保留预占，核实后结算。</p><Table size="small" rowKey="id" dataSource={usage?.ledger || []} columns={[{ title: "时间", render: (_, l) => date(l.created) }, { title: "操作", render: (_, l) => ({ grant: "开通赠送", reserve: "任务预占", settle: "任务结算", adjust: "人工调整" }[l.operation as string] || l.operation) }, { title: "积分", dataIndex: "amount" }, { title: "说明", dataIndex: "reason" }]} /></div>
        </>}
        <footer className="team-footer">深度研搜 · 团队研究工作台</footer>
      </div>
    </main>
    <Modal title="新建私有研究" open={newTask} footer={null} onCancel={() => setNewTask(false)} destroyOnHidden><Form form={form} layout="vertical" initialValues={{ sources: ["web", "kb"], budget: 40 }} onFinish={values => act(() => submitResearch(values))}>
      <Form.Item name="query" label="研究问题与团队约束" rules={[{ required: true, min: 5, max: 3000 }]}><Input.TextArea rows={4} placeholder="比较哪些产品？关注哪些维度？时间范围与用途是什么？" /></Form.Item>
      <Form.Item name="sources" label="允许的来源" rules={[{ required: true, type: "array", min: 1 }]}><Checkbox.Group options={[{ label: "公开网页", value: "web" }, { label: "团队资料", value: "kb" }]} /></Form.Item>
      <Form.Item noStyle shouldUpdate={(prev, next) => prev.sources !== next.sources}>{({ getFieldValue }) => getFieldValue("sources")?.includes("web") && <><Form.Item name="public_brief" label="允许发送给搜索服务的公开主题" rules={[{ required: true, min: 2, max: 300 }]}><Input placeholder="仅公开产品名与方向，勿填写内部信息" /></Form.Item><Form.Item name="public_confirmed" valuePropName="checked" rules={[{ validator: (_, value) => value ? Promise.resolve() : Promise.reject(new Error("请确认公开主题")) }]}><Checkbox>确认公开检索主题不含团队秘密或个人信息</Checkbox></Form.Item></>}</Form.Item>
      <Form.Item name="budget" label="单任务预算上限"><Select options={[{ value: 40, label: "40 积分 · 标准研究" }, { value: 80, label: "80 积分 · 更充足的模型预算" }]} /></Form.Item><p className="team-muted">提交时预占，结束后按消耗结算。取消结算已发生消耗，平台失败无报告退回用户额度。不做真实扣款。</p><Button block type="primary" htmlType="submit" loading={busy}>开始研究</Button>
    </Form></Modal>
    <Drawer width={560} title="研究进度 · 仅自己可见" open={!!selectedTask} onClose={() => setSelectedTask(null)}><h2>{selectedTask?.query}</h2><p><Tag>{stateText[selectedTask?.state || ""]}</Tag> {selectedTask?.phase}</p>{selectedTask?.error && <Alert type="warning" message={selectedTask.error} />}<ol className="team-timeline">{events.map(event => <li key={event.seq}><span>{date(event.created)}</span><p>{event.message}</p></li>)}</ol>{selectedTask && !terminal.has(selectedTask.state) && <Button danger disabled={selectedTask.cancel} onClick={() => act(async () => { const task = await api<Research>(`/tasks/${selectedTask.id}/cancel`, spaceId, { method: "POST" }); setSelectedTask(task); })}>{selectedTask.cancel ? "正在取消…" : "取消研究"}</Button>}{reports.filter(r => r.task_id === selectedTask?.id).map(r => <Button type="primary" key={r.id} onClick={() => act(() => openReport(r.id))}>打开研究初稿</Button>)}</Drawer>
    <Drawer width="min(1120px, 95vw)" title="研究初稿与引用" open={!!detail} onClose={() => setDetail(null)}><div className="team-report-toolbar"><Space wrap><Tag color="gold">{detail?.body.demo ? "示例内容 · 请勿用于决策" : "待人工复核"}</Tag>{detail?.own && <Button onClick={() => modal.confirm({ title: detail.shared ? "撤回团队分享？" : "将当前报告版本分享给团队？", content: detail.shared ? "站内停止团队访问，已下载文件无法追回。" : "报告与引用片段将向当前空间成员开放。请先复核内容与证据。", onOk: () => act(async () => { await api(`/reports/${detail.id}/share`, spaceId, { method: "PATCH", body: JSON.stringify({ shared: !detail.shared }) }); await openReport(detail.id); }) })}>{detail.shared ? "撤回分享" : "分享给团队"}</Button>}{detail && <><Button onClick={() => act(() => downloadReport(detail.id, spaceId, "md"))}>导出 Markdown</Button><Button onClick={() => act(() => downloadReport(detail.id, spaceId, "pdf"))}>导出 PDF</Button></>}</Space></div>
      <div className="team-report-layout"><article><h1>{detail?.title}</h1>{detail?.body.claims.map((claim, i) => <div className="team-claim" key={i}><p>{claim.text}</p><Space wrap>{claim.refs.map(ref => <button className="team-citation" key={ref} onClick={() => setEvidenceId(ref)}>[{(detail.evidence.findIndex(e => e.id === ref) + 1)}] 查看证据</button>)}</Space></div>)}<h2>缺口与冲突</h2><ul>{detail?.body.gaps.map((gap, i) => <li key={i}>{gap}</li>)}</ul></article><aside className="team-evidence"><span className="team-eyebrow">EVIDENCE</span><h3>{selectedEvidence?.title || "选择引用查看证据"}</h3><Tag>{selectedEvidence?.source === "kb" ? "团队文档" : selectedEvidence?.source === "demo" ? "合成示例" : "网页片段"}</Tag><p className="team-muted">{selectedEvidence?.locator}</p><blockquote>{selectedEvidence?.excerpt}</blockquote>{selectedEvidence && /^https?:\/\//i.test(selectedEvidence.locator) && <a href={selectedEvidence.locator} target="_blank" rel="noopener noreferrer">查看网页原出处 ↗</a>}<p className="team-muted">获取于 {selectedEvidence ? date(selectedEvidence.created) : "—"}。片段仅供复核，不代表已验证该来源全部内容。</p></aside></div>
    </Drawer>
    <Drawer width={700} title={preview?.name} open={!!preview} onClose={() => setPreview(null)}><pre className="team-document-content">{preview?.content}</pre></Drawer>
  </div></ConfigProvider>;
}
