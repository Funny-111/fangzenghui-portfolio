/* ================== 页面1 逻辑 ================== */

/* ---------- 初始化 ---------- */
(async function init() {
  // 同步探测后端：必须等探测完成再决定后续走哪条链路，
  // 否则 BACKEND_UP 还是 false 会把流程带进纯前端 localStorage 分支
  const res = await fetch('/api/health', { method: 'GET' });
  BACKEND_UP = res.ok;
  // F4 异常兜底显式化：LLM 未接入时页面顶部横幅提示
  try {
    const health = await res.clone().json();
    const banner = document.getElementById('engineBanner');
    if (banner) {
      if (!BACKEND_UP) {
        banner.hidden = false;
        banner.className = 'engine-warn warn-down';
        banner.textContent = '⚠ 后端服务未连接：所有操作将不可用，请先运行 python run.py 启动服务后刷新页面。';
      } else if (health.engine !== 'llm') {
        banner.hidden = false;
        banner.className = 'engine-warn warn-rule';
        banner.textContent = '⚠ AI 能力未接入（未配置 LLM 三件套）：AI 拆解与三态判定不可用，分析将全部走规则降级路径（degraded=1），结果仅供初筛，请人工复核。配置方法见 README F4 章节。';
      } else {
        banner.hidden = true;
      }
    }
  } catch (e) { /* 健康检查非 JSON，忽略 */ }
  try {
    const job = await api.get('/api/job');
    if (job && job.id !== undefined) fillForm(job);
    else fillForm(DEFAULT_JOB);
  } catch (e) {
    fillForm(DEFAULT_JOB);
  }
  renderSkills();
  await refreshCandStatus();
})();

/* 库内候选人状态条：总数 + 前 3 个名字，换人打开 page1 也能看到已导入谁 */
async function refreshCandStatus() {
  const el = document.getElementById('candStatus');
  if (!el) return;
  if (!BACKEND_UP) { el.hidden = true; return; }
  try {
    const res = await api.get('/api/candidates?page=1&page_size=3');
    const total = res.total ?? 0;
    const names = (res.candidates || []).map(c => c.name).filter(Boolean);
    el.hidden = false;
    if (!total) {
      el.innerHTML = '<span class="cand-empty">库内暂无候选人</span>';
      return;
    }
    const shown = names.join('、') + (total > names.length ? '…' : '');
    el.innerHTML = `库内共 <b>${total}</b> 位：${escHtml(shown)}` +
      ` <a href="page2.html">查看全部 →</a>`;
  } catch (e) {
    el.hidden = true;
  }
}

/* 从后端 job 数据回填表单 */
function fillForm(job) {
  document.getElementById('jobName').value = job.name || 'AI产品经理';
  const exp = parseInt(job.exp_years, 10);
  document.getElementById('expYears').value = Number.isFinite(exp) && exp >= 0 ? exp : 0;
  const EDUS = ['不限', '大专', '本科', '硕士', '博士'];
  document.getElementById('eduReq').value = EDUS.includes(job.edu_requirement) ? job.edu_requirement : '不限';
  document.getElementById('confThreshold').value = job.conf_threshold ?? 0.6;
  document.getElementById('constraints').value = job.constraints || DEFAULT_JOB.constraints;
  skills = (job.skills && job.skills.length) ? job.skills.map(s => ({...s})) : [...DEFAULT_JOB.skills];
  renderSkills();
}

/* ---------- 技能标签管理 ---------- */
let skills = [];

function addSkill() {
  const input = document.getElementById('skillInput');
  const type = document.getElementById('skillType').value;
  const name = input.value.trim();
  if (!name) return;
  skills.push({ name, type });
  input.value = '';
  renderSkills();
}

function removeSkill(index) {
  skills.splice(index, 1);
  renderSkills();
}

function toggleType(index) {
  skills[index].type = skills[index].type === 'must' ? 'bonus' : 'must';
  renderSkills();
}

function renderSkills() {
  const container = document.getElementById('skillTags');
  container.innerHTML = skills.map((s, i) =>
    `<span class="skill-tag ${s.type === 'must' ? 'must' : 'bonus'}" onclick="toggleType(${i})" title="点击切换 必须/加分">
      <span style="font-size:10px;">${s.type === 'must' ? '必须' : '加分'}</span>
      ${escHtml(s.name)}
      <span class="remove" onclick="event.stopPropagation();removeSkill(${i})" title="删除">×</span>
    </span>`
  ).join('');
}

// Enter 键添加技能
document.getElementById('skillInput').addEventListener('keydown', e => {
  if (e.key === 'Enter') { e.preventDefault(); addSkill(); }
});

/* ---------- 采集当前岗位配置 ---------- */
function collectJob() {
  const ct = parseFloat(document.getElementById('confThreshold').value);
  const exp = parseInt(document.getElementById('expYears').value, 10);
  const EDUS = ['不限', '大专', '本科', '硕士', '博士'];
  const edu = document.getElementById('eduReq').value;
  return {
    name: document.getElementById('jobName').value.trim(),
    // 年限/学历 = 最低门槛（下限策略）：范围 JD 取下限，上限不参与筛选
    exp_years: Number.isFinite(exp) && exp >= 0 ? exp : 0,
    edu_requirement: EDUS.includes(edu) ? edu : '不限',
    conf_threshold: (Number.isFinite(ct) && ct >= 0 && ct <= 1) ? ct : 0.6,
    skills: skills.map(s => s.source
      ? { name: s.name.trim(), type: s.type, source: s.source }
      : { name: s.name.trim(), type: s.type }),
    constraints: document.getElementById('constraints').value.trim(),
  };
}

/* ---------- F3：AI 拆解 JD（闸门 1 前半） ---------- */
/* jdContext：拆解得到的中间态 {jd_raw, parse, trace_id}，只存在于前端内存。
   只要它在，后续每次保存都走 /api/jd/parse-confirm（保持 JD 原文/trace 关联）；
   从未拆解过的手写岗位走原 /api/jd 普通保存。 */
let jdContext = null;

function escHtml(s) {
  return (s || '').replace(/[&<>"']/g, ch => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]
  ));
}

async function parseJD() {
  const jd_raw = document.getElementById('jdInput').value.trim();
  if (!jd_raw) { showToast('请先粘贴 JD 原文', 'error'); return; }
  if (!BACKEND_UP) { showToast('后端未启动，无法 AI 拆解，请手动填写表单', 'error'); return; }
  const btn = document.getElementById('jdParseBtn');
  const unclearBox = document.getElementById('jdUnclear');
  btn.disabled = true; btn.textContent = '拆解中…';
  try {
    const res = await api.post('/api/jd/parse', { jd_raw });
    if (!res.ok) {
      const msg = res.error || '拆解失败，请手动填写岗位要求';
      showToast(msg, 'error');
      document.getElementById('jdParseStatus').textContent = '⚠ ' + msg;
      return;
    }
    jdContext = { jd_raw, parse: res.parse, trace_id: res.trace_id };
    fillForm(res.prefill);
    const unclear = res.prefill.unclear || [];
    if (unclear.length) {
      unclearBox.innerHTML = `<b>AI 拿不准、需你确认的点（${unclear.length}）：</b><ul>` +
        unclear.map(u => `<li>${escHtml(u)}</li>`).join('') + '</ul>';
      unclearBox.style.display = 'block';
    } else {
      unclearBox.style.display = 'none';
      unclearBox.innerHTML = '';
    }
    document.getElementById('jdParseStatus').textContent = '✓ 已预填，请核对后保存';
    showToast('JD 拆解完成，表单已预填，请核对后保存', 'success');
  } catch (e) {
    console.warn(e);
    showToast(e.message || '拆解失败（后端异常），请手动填写', 'error');
    document.getElementById('jdParseStatus').textContent = '⚠ ' + (e.message || '拆解失败');
  } finally {
    btn.disabled = false; btn.textContent = 'AI 拆解并预填表单';
  }
}

/* ---------- 保存岗位 ---------- */
function saveJob() {
  const job = collectJob();
  if (!job.name) { showToast('请填写岗位名称', 'error'); return; }
  // 无论后端通不通，都写一份到 localStorage，作为页面2 关联岗位的兜底数据
  localStorage.setItem('f2_job', JSON.stringify(job));
  let save;
  if (!BACKEND_UP) {
    save = Promise.resolve({ ok: true });
  } else if (jdContext) {
    // 闸门 1 出口：带 JD 原文/拆解结果/trace_id 确认入库（status=已确认）
    save = api.post('/api/jd/parse-confirm', {
      ...job,
      jd_raw: jdContext.jd_raw,
      parse: jdContext.parse,
      trace_id: jdContext.trace_id,
    });
  } else {
    save = api.post('/api/job', job);
  }
  save.then(res => {
    if (res && (res.error || res.ok === false)) {
      showToast(res.message || res.error || '保存失败', 'error');
      return;
    }
    document.getElementById('saveStatus').textContent =
      (jdContext ? '✓ 岗位要求已生效：' : '✓ 岗位要求已保存：') + job.name;
    if (jdContext) document.getElementById('jdParseStatus').textContent = '✓ 已生效';
    showToast('岗位要求保存成功', 'success');
  }).catch(err => {
    showToast(err.message || '保存失败', 'error');
    console.warn(err);
  });
}

/* ---------- 文件导入（.txt/.md，浏览器端 FileReader 直读） ---------- */
const FILE_RE = /\.(txt|md)$/i;

function readTextFile(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ''));
    reader.onerror = () => reject(new Error('文件读取失败'));
    reader.readAsText(file, 'utf-8');
  });
}

/* ----- JD：单文件导入，内容读入 jdInput（AI 拆解从文本框取数） ----- */
let jdFileName = null;

function renderJdChips() {
  const box = document.getElementById('jdFileChips');
  if (!box) return;
  box.innerHTML = jdFileName ? (
    `<span class="file-chip"><span class="chip-name" title="${escHtml(jdFileName)}">${escHtml(jdFileName)}</span>` +
    `<button type="button" class="chip-x" data-viewer="allow" onclick="removeJDFile()" title="移除">×</button></span>`
  ) : '';
}

function removeJDFile() {
  jdFileName = null;
  renderJdChips();
}

async function setJDFile(file) {
  if (!FILE_RE.test(file.name)) { showToast('JD 仅支持 .txt / .md 文件', 'error'); return; }
  try {
    const text = (await readTextFile(file)).trim();
    if (!text) { showToast(`文件「${file.name}」内容为空`, 'error'); return; }
    document.getElementById('jdInput').value = text;
    jdFileName = file.name;
    renderJdChips();
    showToast(`已读入 JD 文件：${file.name}`, 'success');
  } catch (e) {
    showToast(e.message || '读取 JD 文件失败', 'error');
  }
}

function loadJDFile(inputEl) {
  const file = inputEl.files && inputEl.files[0];
  inputEl.value = '';  // 允许重复选同一个文件
  if (file) setJDFile(file);
}

/* ----- 简历：多文件 chip 列表，点「导入候选人」时才读取 ----- */
let resumeFiles = [];

function renderResumeChips() {
  const box = document.getElementById('resumeFileChips');
  if (!box) return;
  box.innerHTML = resumeFiles.map((f, i) => (
    `<span class="file-chip"><span class="chip-name" title="${escHtml(f.name)}">${escHtml(f.name)}</span>` +
    `<button type="button" class="chip-x" data-viewer="allow" onclick="removeResumeFile(${i})" title="移除">×</button></span>`
  )).join('');
  const msg = document.getElementById('importMsg');
  if (msg) {
    if (resumeFiles.length) {
      msg.textContent = `已选 ${resumeFiles.length} 个文件`;
    } else if (msg.textContent.includes('已选')) {
      msg.textContent = '';
    }
  }
}

function removeResumeFile(idx) {
  resumeFiles.splice(idx, 1);
  renderResumeChips();
}

function addResumeFiles(fileList) {
  const incoming = Array.from(fileList || []);
  const valid = incoming.filter(f => FILE_RE.test(f.name));
  if (valid.length < incoming.length) showToast('已跳过非 .txt/.md 文件', 'info');
  let added = 0, dup = 0;
  for (const f of valid) {
    if (resumeFiles.some(x => x.name === f.name && x.size === f.size && x.lastModified === f.lastModified)) {
      dup++; continue;
    }
    resumeFiles.push(f); added++;
  }
  renderResumeChips();
  if (added) showToast(`已添加 ${added} 个简历文件`, 'success');
  else if (dup) showToast('所选文件已在列表中', 'info');
}

function loadResumeFiles(inputEl) {
  addResumeFiles(inputEl.files);
  inputEl.value = '';
}

function clearResumeInput() {
  const ta = document.getElementById('resumeInput');
  if (ta) ta.value = '';
  resumeFiles = [];
  renderResumeChips();
  const msg = document.getElementById('importMsg');
  if (msg) msg.textContent = '';
}

/* ---------- 导入候选人（文件直读 + 粘贴内容合并） ---------- */
async function importCandidates() {
  const pasted = (document.getElementById('resumeInput').value || '').trim();
  if (!resumeFiles.length && !pasted) { showToast('请先选择简历文件或粘贴内容', 'error'); return; }

  const parts = [];
  let failed = 0;
  for (const f of resumeFiles) {
    try {
      const t = (await readTextFile(f)).trim();
      if (t) parts.push(t);
    } catch (e) { failed++; console.warn('读取失败：', f.name, e); }
  }
  if (failed) showToast(`${failed} 个文件读取失败，已跳过`, 'error');
  if (pasted) parts.push(pasted);
  if (!parts.length) { showToast('未读取到有效的简历内容', 'error'); return; }

  const resumes = splitResumes(parts.join('\n\n---\n\n'));
  if (!resumes.length) { showToast('未识别到有效的简历内容', 'error'); return; }

  const doImport = BACKEND_UP
    ? api.post('/api/candidates/batch', { resumes })
    : Promise.resolve().then(() => {
        const list = resumes.map(t => ({ name: parseName(t), resume_text: t }));
        localStorage.setItem('f2_candidates', JSON.stringify(list));
        return { imported: list.length };
      });

  doImport.then(res => {
    const n = res.imported ?? resumes.length;
    const dup = res.skipped_dup ?? 0;
    const msg = dup > 0 ? `成功导入 ${n} 位，跳过重复 ${dup} 位` : `成功导入 ${n} 位候选人`;
    document.getElementById('importMsg').textContent = `✓ ${msg}`;
    showToast(msg, 'success');
    document.getElementById('resumeInput').value = '';
    resumeFiles = [];
    renderResumeChips();
    refreshCandStatus();
  }).catch(err => {
    showToast(err.message || '导入失败', 'error');
    console.warn(err);
  });
}

/* ---------- 拖拽导入（JD 卡片 / 简历卡片） ---------- */
function setupDropZone(el, onFiles) {
  if (!el) return;
  let depth = 0;
  el.addEventListener('dragenter', e => {
    e.preventDefault(); e.stopPropagation();
    depth++; el.classList.add('drop-active');
  });
  el.addEventListener('dragover', e => {
    e.preventDefault(); e.stopPropagation();
    if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy';
  });
  el.addEventListener('dragleave', e => {
    e.preventDefault(); e.stopPropagation();
    depth = Math.max(0, depth - 1);
    if (!depth) el.classList.remove('drop-active');
  });
  el.addEventListener('drop', e => {
    e.preventDefault(); e.stopPropagation();
    depth = 0;
    el.classList.remove('drop-active');
    const files = e.dataTransfer && e.dataTransfer.files;
    if (files && files.length) onFiles(files);
  });
}

setupDropZone(document.querySelector('#jdParseBtn')?.closest('.card'), files => {
  const valid = Array.from(files).filter(f => FILE_RE.test(f.name));
  if (!valid.length) { showToast('仅支持 .txt / .md 文件', 'error'); return; }
  setJDFile(valid[0]);
  if (valid.length > 1) showToast('JD 一次只用一个文件，已读入第一个', 'info');
});

setupDropZone(document.getElementById('resumeInput')?.closest('.card'), files => {
  addResumeFiles(files);
});

// 防止文件拖到页面空白处时浏览器直接打开文件
['dragover', 'drop'].forEach(ev => window.addEventListener(ev, e => {
  if (!e.target.closest?.('.card')) e.preventDefault();
}));

/* ---------- 全部 AI 分析 ---------- */
function analyzeAll() {
  if (!BACKEND_UP) {
    showToast('后端未启动，无法分析（请先运行 python run.py）', 'error');
    return;
  }
  const btn = document.getElementById('analyzeAllBtn');
  const wrap = document.getElementById('analyzeProgress');
  const bar = document.getElementById('analyzeProgressBar');
  const text = document.getElementById('analyzeProgressText');
  if (btn) { btn.disabled = true; btn.textContent = '分析中…'; }
  if (wrap) { wrap.hidden = false; bar.style.width = '0%'; text.textContent = '准备分析…'; }

  const failReasons = [];  // F4：收集单人失败原因，结束时一并提示
  sse.run('/api/analyze-all/stream', {
    onProgress(p) {
      const pct = p.total > 0 ? Math.round((p.done / p.total) * 100) : 100;
      if (bar) bar.style.width = `${pct}%`;
      if (text) text.textContent = p.finished
        ? `完成：成功 ${p.analyzed} 人 / 失败 ${p.failed.length} 人`
        : `分析中… ${p.done} / ${p.total}`;
    },
    onError(e) {
      if (e.code === 'ANALYZE_FAILED') {
        console.warn('单人分析失败：', e.candidate_id, e.message);
        failReasons.push(e.message || `候选人 #${e.candidate_id} 失败`);
      } else {
        showToast(e.message || '批量分析出错', 'error');
      }
    },
  }).then((res) => {
    const analyzed = res.analyzed ?? 0;
    const failed = (res.failed || []).length;
    let msg = analyzed > 0
      ? `分析完成，处理 ${analyzed} 位候选人${failed ? `（${failed} 人失败）` : ''}`
      : '没有需要分析的候选人（已有结果的已跳过），已直接跳转';
    if (failed && failReasons.length) {
      msg += `；失败原因示例：${failReasons[0]}（失败者已按兜底规则转入优先队列，可单独重试）`;
    }
    showToast(msg, analyzed > 0 ? 'success' : 'info');
    setTimeout(() => location.href = 'page2.html', 800);
  }).catch(err => {
    showToast(`分析失败：${err.message || '未知错误'}`, 'error');
    console.warn(err);
    setTimeout(() => location.href = 'page2.html', 1200);
  }).finally(() => {
    if (btn) { btn.disabled = false; btn.textContent = '全部 AI 分析'; }
  });
}
