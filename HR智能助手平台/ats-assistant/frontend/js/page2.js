/* ================== 页面2 逻辑 ================== */

let candidates = [];   // 全部候选人（含 result）
let selectedId = null; // 当前详情选中
let currentJob = null; // 当前关联岗位（后端优先，localStorage 兜底）
/* 多选筛选（2026-10-24）：组内 OR、组间 AND——队列组 × 状态组 */
const QUEUE_FILTERS = new Set(['priority', 'batch']);
const STATUS_FILTERS = new Set(['通过', '待复核', '淘汰', 'none']);
let currentFilters = new Set();
/* P1-6：筛选变化时保持「全选当前筛选」勾选状态（决策/删除等其他重渲染不保持） */
let keepSelAllOnRender = false;

/* F4：降级原因分类 → 人话（对应 result.error_category） */
const DEGRADE_LABEL = {
  no_llm: '未配置 AI（LLM 三件套未接入）',
  short_resume: '简历过短（<30 字）系统兜底',
  ai_timeout: 'AI 调用超时',
  ai_refusal: 'AI 拒答',
  ai_invalid_json: 'AI 返回格式非法',
  ai_budget_exhausted: '当日 AI 调用预算已耗尽',
  degraded: 'AI 链路异常',
};

function renderDetailJobAssoc() {
  const el = document.getElementById('detailJobAssoc');
  if (!el) return;
  const job = currentJob;
  if (!job) {
    el.innerHTML = `<div class="detail-job-assoc-inner detail-job-assoc-empty">⚠ 未关联岗位（请先在页面1 配置并保存岗位要求）</div>`;
    return;
  }
  el.innerHTML = `
    <div class="detail-job-assoc-inner">
      <span class="detail-job-assoc-label">关联岗位</span>
      <span class="detail-job-assoc-job">${escapeHtml(job.name)}</span>
    </div>`;
}

/* ---------- 初始化：加载列表 ---------- */
(async function init() {
  const res = await fetch('/api/health', { method: 'GET' });
  BACKEND_UP = res.ok;
  if (BACKEND_UP) {
    try {
      // 先并行拉岗位 + 候选人（真实来源），localStorage 只兜底
      const [jobData, listData] = await Promise.all([
        api.get('/api/job').catch(() => null),
        api.get('/api/candidates?include_result=1'),
      ]);
      currentJob = (jobData && jobData.id !== undefined) ? jobData : null;
      candidates = listData.candidates || [];
      renderList();
      return;
    } catch (e) { console.warn('后端读取失败，改用本地演示', e); }
  }
  loadLocal();
})();

/* 本地演示模式：从 localStorage 读候选人+结果 */
function loadLocal() {
  currentJob = JSON.parse(localStorage.getItem('f2_job') || 'null');
  const list = JSON.parse(localStorage.getItem('f2_candidates') || '[]');
  const results = JSON.parse(localStorage.getItem('f2_results') || '[]');
  // 结果按候选人 name 匹配回填
  candidates = list.map((c, idx) => {
    const r = results.find(x => x.name === c.name);
    return {
      id: idx + 1, name: c.name, resume_text: c.resume_text,
      result: r || null,
    };
  });
  renderList();
}

/* ---------- 筛选逻辑 ---------- */
/* ---------- 多选筛选：组内 OR、组间 AND ---------- */
function toggleFilter(f) {
  currentFilters.has(f) ? currentFilters.delete(f) : currentFilters.add(f);
  syncFilterButtons();
  keepSelAllOnRender = true;
  renderList();
}

function clearFilters() {
  currentFilters.clear();
  syncFilterButtons();
  keepSelAllOnRender = true;
  renderList();
}

function syncFilterButtons() {
  document.querySelectorAll('.filter-btn').forEach(btn => {
    const f = btn.dataset.filter;
    btn.classList.toggle('active',
      f === 'all' ? currentFilters.size === 0 : currentFilters.has(f));
  });
}

function getFilteredCandidates() {
  const queueSel = [...currentFilters].filter(f => QUEUE_FILTERS.has(f));
  const statusSel = [...currentFilters].filter(f => STATUS_FILTERS.has(f));
  if (!queueSel.length && !statusSel.length) return [...candidates];
  return candidates.filter(c => {
    // 队列组内 OR
    const qOk = !queueSel.length || queueSel.some(f =>
      f === 'priority'
        ? (c.result && c.result.queue === 'priority')
        : (c.result && c.result.queue !== 'priority'));
    // 状态组内 OR
    const sOk = !statusSel.length || statusSel.some(f => {
      if (f === 'none') return !c.result;
      const conclusion = c.result ? (c.result.human_decision || c.result.conclusion) : null;
      return conclusion === f;
    });
    // 跨组 AND
    return qOk && sOk;
  });
}

/* ---------- 渲染列表 ---------- */
function renderList() {
  const filtered = getFilteredCandidates();
  // 排序：优先处理队列置顶 → 队内按分数降序
  const qp = c => (c.result && c.result.queue === 'priority') ? 1 : 0;
  const sorted = filtered.sort((a, b) => {
    const q = qp(b) - qp(a);
    if (q !== 0) return q;
    const sa = a.result ? a.result.score : -1;
    const sb = b.result ? b.result.score : -1;
    return sb - sa;
  });
  const total = candidates.length;
  const shown = sorted.length;
  document.getElementById('candCount').textContent =
    total === shown ? `（共 ${total} 人）` : `（共 ${total} 人，显示 ${shown} 人）`;

  const el = document.getElementById('candidateList');
  if (!total) {
    el.innerHTML = `<div class="detail-empty"><p style="color:#94a3b8;">暂无候选人<br><br>
      <a href="page1.html" style="color:#3b82f6;">→ 去页面1 导入候选人</a></p></div>`;
    return;
  }
  if (!shown) {
    const hint = currentFilters.size ? '当前筛选组合下没有候选人' : '没有符合条件的候选人';
    el.innerHTML = `<div class="detail-empty"><p style="color:#94a3b8;">${hint}<br><br>
      <a href="javascript:void(0)" onclick="clearFilters()" style="color:#3b82f6;">← 清空筛选</a></p></div>`;
    return;
  }
  el.innerHTML = sorted.map(c => cardHTML(c)).join('');

  // 选中详情
  if (selectedId && document.querySelector(`[data-id="${selectedId}"]`)) {
    showDetail(selectedId);
  } else if (sorted.length) {
    showDetail(sorted[0].id);
  }
  // P1-6：筛选联动——全选勾着时，新筛选结果自动补勾
  if (keepSelAllOnRender) {
    const selAll = document.getElementById('selAll');
    if (selAll && selAll.checked) {
      document.querySelectorAll('input[data-check]').forEach(b => { b.checked = true; });
    }
    keepSelAllOnRender = false;
  }
  updateSelCount();
}

/* 经验/学历事实摘要（简历侧，提不到就不显示；不做达标判断） */
function expEduSummary(r) {
  if (!r) return '';
  const parts = [];
  if (typeof r.exp_found === 'number' && r.exp_found > 0) parts.push(`经验 ${r.exp_found} 年`);
  if (r.edu_found && r.edu_found !== '不限') parts.push(`学历 ${r.edu_found}`);
  return parts.join(' · ');
}

/* 硬性建议冲突：模型建议通过/淘汰且与分数结论不同。「建议待复核」不算——
   HR 页面本身就是复核入口，无需模型提醒（2026-11-22 反馈） */
function isHardMismatch(r) {
  if (!r) return false;
  const s = (r.suggested_result || '').replace('建议', '');
  return !!(s && s !== '待复核' && s !== r.conclusion);
}

/* 复核原因素材（结构化来源，一行话拼装） */
function reviewParts(r) {
  if (!r) return [];
  const parts = [];
  const viol = (r.risks || []).filter(x => x.verdict === '违规').map(x => x.item);
  if (viol.length) parts.push('违规：' + viol.join('、'));
  const gaps = (r.verdicts || [])
    .filter(v => v.type === 'must' && v.verdict !== 'matched').map(v => v.item);
  if (gaps.length) {
    parts.push(`必备条件缺 ${gaps.length} 项（${gaps.slice(0, 2).join('、')}${gaps.length > 2 ? ' 等' : ''}）`);
  }
  if (isHardMismatch(r)) {
    const s = (r.suggested_result || '').replace('建议', '');
    parts.push(`模型建议「${s}」与分数结论「${r.conclusion}」不一致`);
  }
  if (r.confidence === '低') parts.push('AI 置信度低');
  return parts;
}

/* 详情页「复核原因」行：结论是通过/淘汰且有硬疑点时显示 */
function needHumanReason(r) {
  if (!r || !r.need_human || r.conclusion === '待复核') return '';
  return reviewParts(r).join('；');
}

/* 卡片解释行：出现红字标签（复核标 / 建议冲突标）就带一行原因 */
function cardWhyText(r) {
  if (!r) return '';
  const flagged = (r.need_human && r.conclusion !== '待复核') || isHardMismatch(r);
  return flagged ? reviewParts(r).join('；') : '';
}

/* 生成候选人卡片 HTML */
function cardHTML(c) {
  const r = c.result;
  const badge = r ? conclusionBadge(c) : null;
  const scoreVal = r ? r.score : '—';
  const scoreCls = r ? (r.score >= 70 ? 'high' : r.score >= 50 ? 'mid' : 'low') : '';
  const meta = expEduSummary(r);
  const reviewWhy = cardWhyText(r);

  // 标签只保留异常类（优先/需人工/降级/建议不一致），常规信息由分数与结论徽章承载
  let tags = '';
  if (r) {
    if (r.queue === 'priority') tags += `<span class="tag queue-priority">优先处理</span>`;
    // 显示去重：结论已是"待复核"的不再挂标（徽章本身就是复核队列），只提醒"通过/淘汰但有硬疑点"
    if (r.need_human && r.conclusion !== '待复核') tags += `<span class="tag need-human">需人工复核</span>`;
    if (r.degraded) tags += `<span class="tag degraded-tag" title="error_category: ${escapeHtml(r.error_category || '')}">⚠ 规则降级·非AI</span>`;
    const sugg = r.suggested_result || '';
    const suggShort = sugg.replace('建议', '');
    if (isHardMismatch(r)) {
      tags += `<span class="tag suggest-mismatch" title="${escapeHtml((r.suggestion_reasons || []).join('；'))}">建议${escapeHtml(suggShort)} · 与分数结论不一致</span>`;
    }
  }

  const humanBadge = c.result && c.result.human_decision ? c.result.human_decision : null;

  return `
  <div class="candidate-card ${selectedId === c.id ? 'selected' : ''}" data-id="${c.id}" onclick="showDetail(${c.id})">
    ${badge}
    <button class="card-delete-btn" onclick="event.stopPropagation();deleteCandidate(${c.id})" title="删除该候选人">✕</button>
    <div class="card-top">
      <input type="checkbox" data-check="${c.id}" onclick="event.stopPropagation();updateSelCount()">
      <span class="name">${escapeHtml(c.name)}</span>
      <span class="score ${scoreCls}">${scoreVal}</span>
    </div>
    ${meta ? `<div class="card-meta">${escapeHtml(meta)}</div>` : ''}
    ${tags ? `<div class="card-tags">${tags}</div>` : ''}
    ${reviewWhy ? `<div class="card-reason">复核原因：${escapeHtml(reviewWhy)}</div>` : ''}
    ${humanBadge ? `<div style="margin-top:6px;font-size:12px;color:#475569;">人工处理：<span style="font-weight:600;">${escapeHtml(humanBadge === '待复核' ? '转复核' : humanBadge)}</span></div>` : ''}
  </div>`;
}

/* 结论徽章：人工决策优先于 AI 结论 */
function conclusionBadge(c) {
  const r = c.result;
  const human = r.human_decision;
  const decided = human || r.conclusion;
  const cls = decided === '通过' ? 'pass' : decided === '淘汰' ? 'reject' : 'review';
  const text = decided === '待复核' ? '待复核' : decided;
  return `<span class="card-badge badge-${cls}">${escapeHtml(text)}</span>`;
}

/* ---------- 详情展示 ---------- */
/* 列表默认不带简历全文：首次看详情/完整简历时按需拉取单条详情 */
async function ensureResume(c) {
  if (!c || (c.resume_text !== undefined && c.resume_text !== null)) return c;
  if (!BACKEND_UP) return c;
  try {
    const data = await api.get(`/api/candidates/${c.id}`);
    if (data && data.candidate) {
      c.resume_text = data.candidate.resume_text;
      c.name = c.name || data.candidate.name;
    }
  } catch (e) { /* 拉不到保持 undefined，渲染占位 */ }
  if (c.resume_text == null) c.resume_text = '';
  return c;
}

async function showDetail(id) {
  selectedId = id;
  document.querySelectorAll('.candidate-card').forEach(el =>
    el.classList.toggle('selected', parseInt(el.dataset.id) === id));
  const c = candidates.find(x => x.id === id);
  if (!c) return;
  await ensureResume(c);
  document.getElementById('detailEmpty').style.display = 'none';
  const panel = document.getElementById('detailContent');
  panel.style.display = 'block';
  panel.innerHTML = detailHTML(c);
  renderDetailJobAssoc();
}

function detailHTML(c) {
  const r = c.result;
  if (!r) {
    return `
    <div class="detail-header">
      <h2>${escapeHtml(c.name)}</h2>
      <span class="badge" style="background:#f1f5f9;color:#64748b;">未分析</span>
      <span class="badge" style="background:#eff6ff;color:#2563eb;" title="求职者在 AI 客服页凭此码查询审核进度">查询码 ${escapeHtml(c.query_code || '—')}</span>
    </div>
    <div class="detail-section">
      <h4>原始简历</h4>
      <div class="ai-reason-box" style="white-space:pre-wrap;font-size:13px;line-height:1.7;">${escapeHtml(c.resume_text)}</div>
    </div>
    <div class="detail-actions">
      <button class="detail-btn secondary" data-viewer="allow" onclick="viewResume(${c.id})">查看完整简历</button>
      <button class="detail-btn secondary" data-viewer="allow" onclick="copyQueryLink('${escapeHtml(c.query_code || '')}')">复制查询链接</button>
      <button class="detail-btn pass" onclick="reanalyze(${c.id})">立即 AI 分析</button>
    </div>`;
  }

  const badgeCls = r.conclusion === '通过' ? 'pass' : r.conclusion === '淘汰' ? 'reject' : 'review';
  const scoreCls = r.score >= 70 ? 'high' : r.score >= 50 ? 'mid' : 'low';

  // 模型建议（与分数档位并列的第二视角）
  const sugg = r.suggested_result || '';
  const suggShort = sugg.replace('建议', '');
  const suggMismatch = isHardMismatch(r);
  // P0-1：主结论条 = 详情页唯一醒目推荐；原红底"双视角不一致"降级为条下小字
  const mcCls = r.conclusion === '通过' ? 'mc-pass' : r.conclusion === '淘汰' ? 'mc-reject' : 'mc-review';
  const meta = expEduSummary(r);
  const reviewWhy = needHumanReason(r);

  // 明细列表：全部收进折叠（标题带缺项计数），problemItems 只用于计数
  const VERDICT_META = {
    matched: { icon: '✓', label: '匹配' },
    unmatched: { icon: '✗', label: '不匹配' },
    insufficientEvidence: { icon: '·', label: '证据不足' },
  };
  const TYPE_LABEL = { must: '必备条件', bonus: '加分项', exp: '经验', edu: '学历' };
  let problemItems = [], allItems = [];
  if (r.verdicts && r.verdicts.length) {
    allItems = r.verdicts.map(v => {
      const m = VERDICT_META[v.verdict] || VERDICT_META.insufficientEvidence;
      const ev = v.evidence
        ? `「${escapeHtml(v.evidence)}」`
        : '<span style="color:#94a3b8;">（简历中无相关信息）</span>';
      return `<div class="skill-match-item verdict-${v.verdict}">
        <span class="icon">${m.icon}</span>
        <span class="text"><b>${TYPE_LABEL[v.type] || escapeHtml(v.type)}</b> · ${escapeHtml(v.item)}<span class="verdict-state">${m.label}</span></span>
        <span class="evidence">${ev}</span>
      </div>`;
    });
    problemItems = allItems.filter((_, i) => r.verdicts[i].verdict !== 'matched');
  } else {
    allItems = (r.skill_matches || []).map(s =>
      `<div class="skill-match-item ${s.hit ? 'hit' : 'miss'}">
        <span class="icon">${s.hit ? '✓' : '✗'}</span>
        <span class="text"><b>${s.type === 'must' ? '必备条件' : '加分项'}</b> · ${escapeHtml(s.name)}</span>
        <span class="evidence">${escapeHtml(s.evidence || '')}</span>
      </div>`);
    problemItems = allItems.filter((_, i) => !(r.skill_matches[i] || {}).hit);
  }
  // 匹配总览常显；逐项清单收纳进折叠（验收反馈：问题列表太长占屏）
  let matchStats = '';
  if (r.verdicts && r.verdicts.length) {
    const cnt = t => [
      r.verdicts.filter(v => v.type === t).length,
      r.verdicts.filter(v => v.type === t && v.verdict === 'matched').length,
    ];
    const [mt, mo] = cnt('must');
    const [bt, bo] = cnt('bonus');
    matchStats = `<div class="match-stats">✓ 必备条件 ${mo}/${mt} · 加分项 ${bo}/${bt} 匹配</div>`;
  } else if ((r.skill_matches || []).length) {
    const must = r.skill_matches.filter(s => s.type === 'must');
    const bonus = r.skill_matches.filter(s => s.type === 'bonus');
    matchStats = `<div class="match-stats">✓ 必备条件 ${must.filter(s => s.hit).length}/${must.length}` +
      ` · 加分项 ${bonus.filter(s => s.hit).length}/${bonus.length} 匹配</div>`;
  }
  const skillHTML = `
    ${matchStats}
    <details class="detail-output-schema" style="margin-top:6px;padding-top:6px;border-top:none;">
      <summary>${(r.verdicts && r.verdicts.length) ? '岗位要求逐项核对' : '技能命中明细'}（共 ${allItems.length} 项${problemItems.length ? ` · 缺 ${problemItems.length} 项` : ' · 全部匹配'}）</summary>
      <div class="output-schema-content"><div class="skill-match-list">${allItems.join('')}</div></div>
    </details>`;

  return `
  <div class="detail-header">
    <h2>${escapeHtml(c.name)}</h2>
    <span class="badge badge-${badgeCls}">${r.conclusion}</span>
    <span class="badge" style="background:#eff6ff;color:#2563eb;" title="求职者在 AI 客服页凭此码查询审核进度">查询码 ${escapeHtml(c.query_code || '—')}</span>
    <span style="margin-left:auto;font-size:13px;color:#64748b;">简历编号：CV-${String(c.id).padStart(5, '0')}</span>
  </div>
  <div class="main-conclusion ${mcCls}">
    <span class="mc-label">系统推荐：</span><b>${escapeHtml(r.conclusion)}</b>
    ${suggMismatch ? `<span class="mc-chip">模型建议 ${escapeHtml(suggShort)}</span>` : ''}
    ${r.need_human && r.conclusion !== '待复核' ? `<span class="mc-chip">需人工复核</span>` : ''}
  </div>
  ${suggMismatch ? `<div class="main-conclusion-note">分数档位结论「${escapeHtml(r.conclusion)}」与模型建议「${escapeHtml(sugg)}」不一致${(r.suggestion_reasons || []).length ? '——' + escapeHtml(r.suggestion_reasons.join('；')) : ''}，请结合「AI 分析理由」重点复核</div>` : ''}
  ${reviewWhy ? `<div class="main-conclusion-note">复核原因：${escapeHtml(reviewWhy)}</div>` : ''}
  <div class="detail-summary">
    <span class="ds-score ${scoreCls}">${r.score} 分</span>
    <span>置信度 <b style="color:${r.confidence === '高' ? '#10b981' : r.confidence === '中' ? '#f59e0b' : '#ef4444'};">${r.confidence}</b></span>
    ${meta ? `<span>${escapeHtml(meta)}</span>` : ''}
    ${sugg && suggShort !== '待复核' ? `<span>AI 建议：${escapeHtml(sugg)}</span>` : ''}
    ${r.human_decision ? `<span>当前判定：<b>${r.human_decision === '待复核' ? '转复核' : escapeHtml(r.human_decision)}</b></span>` : ''}
  </div>
  <div class="detail-job-assoc" id="detailJobAssoc"></div>

  ${r.confidence === '低' ? `<div class="confidence-warning">⚠️ 置信度低：简历信息可能不完整，建议人工仔细核实后再做判断</div>` : ''}
  ${r.degraded ? `<div class="confidence-warning degraded-warning"><b>⚠️ 规则降级结果（非 AI 分析）</b>：${escapeHtml(DEGRADE_LABEL[r.error_category] || 'AI 链路异常')}，已按规则打分并转入优先处理队列。AI 服务恢复后可点「重新分析」重跑；此结果仅供初筛，请人工重点复核。</div>` : ''}

  ${allItems.length ? `
  <div class="detail-section">${skillHTML}
  </div>` : ''}

  ${(r.risks && r.risks.length) ? `
  <div class="detail-section">
    <h4>风险项（约束审查）</h4>
    <div class="risk-list">${r.risks.map(rk =>
      `<div class="risk-item ${rk.verdict === '违规' ? 'hard' : 'soft'}"><b>${escapeHtml(rk.item)}</b>（${escapeHtml(rk.verdict)}）${rk.evidence ? '：「' + escapeHtml(rk.evidence) + '」' : ''}${rk.verdict === '违规' ? '' : '——建议向候选人确认'}</div>`
    ).join('')}</div>
  </div>` : ''}

  <div class="detail-section">
    <h4>AI 分析理由</h4>
    <div class="ai-reason-box">${escapeHtml(r.reason || '')}</div>
    ${r.reason_detail ? `
    <details class="detail-output-schema" style="margin-top:8px;padding-top:8px;border-top:none;">
      <summary>查看依据明细</summary>
      <div class="output-schema-content"><div class="ai-reason-box">${escapeHtml(r.reason_detail)}</div></div>
    </details>` : ''}
  </div>

  <div class="detail-actions">
    ${r.human_decision ? `
      <span style="font-size:13px;color:#475569;display:flex;align-items:center;gap:6px;">当前判定：<b style="color:${r.human_decision === '通过' ? '#10b981' : r.human_decision === '淘汰' ? '#ef4444' : '#b45309'};">${r.human_decision === '待复核' ? '转复核' : r.human_decision}</b></span>
      <button class="detail-btn secondary" onclick="clearDecision(${c.id})">撤销判定</button>
    ` : `
      <button class="detail-btn pass" onclick="setDecision(${c.id}, '通过')">通过</button>
      <button class="detail-btn reject" onclick="setDecision(${c.id}, '淘汰')">淘汰</button>
      <button class="detail-btn review" onclick="setDecision(${c.id}, '待复核')">转人工复核</button>
    `}
    <button class="detail-btn secondary" data-viewer="allow" onclick="viewResume(${c.id})">查看完整简历</button>
    <button class="detail-btn secondary" data-viewer="allow" onclick="copyQueryLink('${escapeHtml(c.query_code || '')}')">复制查询链接</button>
    <button class="detail-btn secondary" style="margin-left:auto;" onclick="reanalyze(${c.id})">重新分析</button>
  </div>`;
}

/* 转义 HTML 防注入 */
function escapeHtml(s) {
  return (s || '').replace(/[&<>"']/g, ch => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]
  ));
}

/* 复制求职者查询链接（/cs?code=查询码）：HR 一键复制发给求职者，打开即预填查询码 */
function copyQueryLink(code) {
  code = (code || '').trim();
  if (!code || code === '—') { showToast('该候选人暂无查询码', 'error'); return; }
  const url = `${location.origin}/cs?code=${encodeURIComponent(code)}`;
  const done = () => showToast(`查询链接已复制，可直接发给求职者（${url}）`, 'success');
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(url).then(done).catch(() => fallbackCopy(url, done));
  } else {
    fallbackCopy(url, done);
  }
}

function fallbackCopy(text, done) {
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.style.position = 'fixed';
  ta.style.opacity = '0';
  document.body.appendChild(ta);
  ta.select();
  try { document.execCommand('copy'); done(); }
  catch (e) { showToast('复制失败，请手动复制：' + text, 'error'); }
  document.body.removeChild(ta);
}

/* ---------- 查看完整简历（模态框） ---------- */
async function viewResume(cid) {
  const c = candidates.find(x => x.id === cid);
  if (!c) return;
  await ensureResume(c);
  document.getElementById('resumeModalName').textContent = `${c.name} · 完整简历`;
  document.getElementById('resumeModalBody').textContent = c.resume_text || '（暂无简历内容）';
  document.getElementById('resumeModal').classList.add('show');
}

function closeResumeModal() {
  document.getElementById('resumeModal').classList.remove('show');
}

// Esc 键关闭弹层
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') { closeResumeModal(); closeAudit(); }
});

/* ---------- 操作记录（P1-5，GET /api/audit） ---------- */
const AUDIT_ACTION_LABEL = {
  decision: '人工判定',
  clear_decision: '撤销判定',
  import_candidate: '导入候选人',
  import_candidates_batch: '批量导入候选人',
  delete_candidate: '删除候选人',
  clear_candidates: '清空候选人',
  jd_parse: 'JD 拆解',
  analyze: '发起分析',
};

async function openAudit() {
  const modal = document.getElementById('auditModal');
  const body = document.getElementById('auditModalBody');
  modal.classList.add('show');
  body.textContent = '加载中…';
  if (!BACKEND_UP) { body.textContent = '后端未启动，无法查询操作记录'; return; }
  try {
    const res = await api.get('/api/audit?limit=100');
    const recs = res.records || [];
    if (!recs.length) { body.textContent = '暂无操作记录'; return; }
    // 对象编号 → 候选人姓名（页面内存已有映射；已删除的回退显示编号）
    const nameByResult = new Map(candidates.filter(c => c.result).map(c => [c.result.id, c.name]));
    const nameByCand = new Map(candidates.map(c => [c.id, c.name]));
    body.innerHTML = '<div class="audit-list">' + recs.map(a => {
      const label = AUDIT_ACTION_LABEL[a.action] || a.action;
      let target = '';
      if (a.object_type === 'result') {
        const nm = nameByResult.get(Number(a.object_id));
        target = nm || `结果 #${a.object_id}`;
      } else if (a.object_type === 'candidate') {
        const nm = nameByCand.get(Number(a.object_id));
        target = nm || `候选人 #${a.object_id}`;
      } else if (a.object_type) {
        target = a.object_type + (a.object_id ? ` #${a.object_id}` : '');
      }
      const after = a.detail && a.detail.after !== undefined
        ? ` → ${a.detail.after == null ? '（已清除）' : escapeHtml(String(a.detail.after))}` : '';
      const fail = a.ok ? '' :
        `<span class="audit-fail">失败${a.reason ? '：' + escapeHtml(a.reason) : ''}</span>`;
      return `<div class="audit-row${a.ok ? '' : ' audit-row-fail'}">
        <span class="audit-time">${escapeHtml(a.created_at || '')}</span>
        <span class="audit-who">${escapeHtml(a.username || 'system')}</span>
        <span class="audit-act">${escapeHtml(label)}${after}</span>
        <span class="audit-obj">${escapeHtml(target)}</span>
        ${fail}
      </div>`;
    }).join('') + '</div>';
  } catch (e) {
    body.textContent = '加载失败：' + (e.message || '未知错误');
  }
}

function closeAudit() {
  const el = document.getElementById('auditModal');
  if (el) el.classList.remove('show');
}

/* ---------- 人工决策（单条 / 批量 / 撤销） ---------- */
function setDecision(cid, decision) {
  const c = candidates.find(x => x.id === cid);
  if (!c || !c.result) { showToast('该候选人尚未分析，无法人工判定', 'error'); return; }
  const payload = { decision };
  const doPost = BACKEND_UP
    ? api.post(`/api/results/${c.result.id}/decision`, payload)
    : Promise.resolve().then(() => {
        if (c.result) { c.result.human_decision = decision; persistLocal(); }
      });
  doPost.then(() => {
    c.result.human_decision = decision;
    showToast(`已将 ${c.name} 标记为「${decision === '待复核' ? '待复核' : decision}」`, 'success');
    renderList();
  }).catch(err => showToast(err.message || '操作失败', 'error'));
}

function clearDecision(cid) {
  const c = candidates.find(x => x.id === cid);
  if (!c || !c.result) return;
  const doPost = BACKEND_UP
    ? api.post(`/api/results/${c.result.id}/clear`)
    : Promise.resolve().then(() => {
        c.result.human_decision = null; persistLocal();
      });
  doPost.then(() => {
    c.result.human_decision = null;
    showToast(`已撤销 ${c.name} 的人工判定，恢复为 AI 原结论`, 'success');
    renderList();
  }).catch(err => showToast(err.message || '撤销失败', 'error'));
}

function batchDecision(decision) {
  const checks = document.querySelectorAll('input[data-check]:checked');
  if (!checks.length) { showToast('请先勾选候选人', 'error'); return; }
  const ids = [...checks].map(i => parseInt(i.dataset.check));
  // 逐条执行（本地演示直接用已有 result 判定）
  const targets = candidates.filter(c => ids.includes(c.id) && c.result);
  if (!targets.length) { showToast('勾选候选人尚无分析结果', 'error'); return; }

  const finish = () => {
    targets.forEach(c => { c.result.human_decision = decision; });
    showToast(`已对 ${targets.length} 位候选人执行「${decision === '待复核' ? '转复核' : decision}」`, 'success');
    renderList();
  };

  if (BACKEND_UP) {
    Promise.all(targets.map(c => api.post(`/api/results/${c.result.id}/decision`, { decision })))
      .then(finish).catch(err => showToast(err.message || '部分操作失败', 'error'));
  } else {
    finish();
  }
}

/* ---------- 删除单个候选人 ---------- */
function deleteCandidate(cid) {
  const c = candidates.find(x => x.id === cid);
  if (!c) return;
  if (!confirm(`确定删除「${c.name}」？\n该操作不可撤销，候选人及其分析结果将永久移除。`)) return;
  const doDelete = BACKEND_UP
    ? api.del(`/api/candidates/${cid}`)
    : Promise.resolve().then(() => {
        const key = c.result ? 'f2_results' : null;
        if (key) {
          const results = JSON.parse(localStorage.getItem(key) || '[]');
          localStorage.setItem(key, JSON.stringify(results.filter(x => x.name !== c.name)));
        }
      });
  doDelete.then(() => {
    candidates = candidates.filter(x => x.id !== cid);
    if (selectedId === cid) selectedId = candidates.length ? candidates[0].id : null;
    showToast(`已删除「${c.name}」`, 'success');
    renderList();
  }).catch(err => showToast(err.message || '删除失败', 'error'));
}

/* ---------- 清空所有候选人 ---------- */
function clearAllCandidates() {
  if (!candidates.length) { showToast('没有候选人可清空', 'info'); return; }
  if (!confirm(`确定清空全部 ${candidates.length} 位候选人及其分析结果？\n岗位配置会保留，此操作不可撤销。`)) return;
  const doClear = BACKEND_UP
    ? api.del('/api/candidates')
    : Promise.resolve().then(() => {
        localStorage.removeItem('f2_candidates');
        localStorage.removeItem('f2_results');
      });
  doClear.then(() => {
    candidates = [];
    selectedId = null;
    showToast('已清空所有候选人（岗位配置保留）', 'success');
    renderList();
  }).catch(err => showToast(err.message || '清空失败', 'error'));
}

/* ---------- 批量重新分析（岗位要求变更后重跑，覆盖现有结果，逐条执行） ---------- */
function batchReanalyze() {
  if (!BACKEND_UP) { showToast('后端未启动，无法分析（请先运行 python run.py）', 'error'); return; }
  const checks = document.querySelectorAll('input[data-check]:checked');
  if (!checks.length) { showToast('请先勾选候选人', 'error'); return; }
  const ids = [...checks].map(i => parseInt(i.dataset.check));
  if (!confirm(`确定对选中的 ${ids.length} 位候选人重新跑 AI 分析？\n现有分析结果将被覆盖，完成后列表自动刷新。`)) return;
  showToast(`开始重新分析 ${ids.length} 位候选人（逐条执行，请稍候）…`, 'info');
  let done = 0, failed = 0;
  const next = () => {
    if (done + failed >= ids.length) {
      showToast(`重新分析完成：成功 ${done} 人${failed ? `，失败 ${failed} 人` : ''}`, failed ? 'error' : 'success');
      setTimeout(() => location.reload(), 900);
      return;
    }
    api.post(`/api/candidates/${ids[done + failed]}/analyze`, {})
      .then(() => { done++; })
      .catch(err => { failed++; console.warn('重新分析失败：', err.message); })
      .finally(next);
  };
  next();
}

/* ---------- 重新分析单条 ---------- */
function reanalyze(cid) {
  const c = candidates.find(x => x.id === cid);
  if (!BACKEND_UP) {
    showToast('后端未启动，无法分析（请先运行 python run.py）', 'error');
    return;
  }
  const doPost = api.post(`/api/candidates/${cid}/analyze`, {});
  showToast('AI 分析中，请稍候…', 'info');
  doPost.then(() => {
    showToast('分析完成', 'success');
    renderList();
  }).catch(err => showToast(err.message || '分析失败（请先配置岗位要求）', 'error'));
}

/* 本地演示模式：结果写回 localStorage */
function persistLocal() {
  const results = candidates.filter(c => c.result).map(c => ({
    name: c.name,
    ...c.result,
    candidate_id: c.id,
    skill_matches: c.result.skill_matches,
  }));
  localStorage.setItem('f2_results', JSON.stringify(results));
}

/* 已选计数 + 全选框状态同步 */
function updateSelCount() {
  const all = [...document.querySelectorAll('input[data-check]')];
  const n = all.filter(b => b.checked).length;
  document.getElementById('selCount').textContent = `已选 ${n} 人`;
  const selAll = document.getElementById('selAll');
  if (selAll) {
    selAll.checked = all.length > 0 && n === all.length;
    selAll.indeterminate = n > 0 && n < all.length;
  }
}

/* P1-6：全选/取消当前筛选结果 */
function toggleSelectAll(cb) {
  document.querySelectorAll('input[data-check]').forEach(b => { b.checked = cb.checked; });
  updateSelCount();
}
