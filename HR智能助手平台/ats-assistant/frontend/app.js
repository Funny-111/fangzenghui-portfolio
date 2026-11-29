/* ==================================================
 * F2 企业招聘 AI 简历筛选工具 — 共享前端逻辑
 * 两页共用：api 封装、mock 数据、toast、业务函数
 * ================================================== */

/* ---------- API 封装（F4：401 跳登录 / 4xx-5xx 抛统一错误信息） ---------- */
async function _handleResp(res, url) {
  // 未登录（且不是登录接口本身）→ 跳登录页
  if (res.status === 401 && !String(url).includes('/api/login')) {
    location.href = '/login';
    throw new Error('未登录');
  }
  let data = {};
  try { data = await res.json(); } catch (e) { /* 非 JSON 响应 */ }
  if (!res.ok) {
    const err = new Error(data.message || data.error || `请求失败（${res.status}）`);
    err.status = res.status;
    err.code = data.code;
    throw err;
  }
  return data;
}

const api = {
  get(url) {
    return fetch(url)
      .then(r => _handleResp(r, url))
      .catch(_friendlyNetErr);
  },
  post(url, data) {
    return fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data || {}),
    })
      .then(r => _handleResp(r, url))
      .catch(_friendlyNetErr);
  },
  del(url) {
    return fetch(url, { method: 'DELETE' })
      .then(r => _handleResp(r, url))
      .catch(_friendlyNetErr);
  },
};

/* 网络层失败（后端未启动）→ 友好提示；业务错误原样抛出 */
function _friendlyNetErr(e) {
  if (e instanceof TypeError) {
    return Promise.reject(new Error('后端未启动，请先运行 python run.py'));
  }
  return Promise.reject(e);
}

/* ---------- Toast 提示 ---------- */
function showToast(msg, type = 'info') {
  let t = document.querySelector('.toast');
  if (!t) {
    t = document.createElement('div');
    t.className = 'toast';
    document.body.appendChild(t);
  }
  t.textContent = msg;
  t.className = `toast ${type}`;
  requestAnimationFrame(() => t.classList.add('show'));
  setTimeout(() => t.classList.remove('show'), 2500);
}

/* 判断后端是否已接通（页面加载时探测一次） */
let BACKEND_UP = false;
async function probeBackend() {
  try {
    const res = await fetch('/api/health', { method: 'GET' });
    if (res.ok) BACKEND_UP = true;
  } catch (e) { /* 后端未启动 */ }
  return BACKEND_UP;
}

/* ---------- F4：登录态与角色（hr 可操作 / guest 只读） ---------- */
let CURRENT_USER = null;

async function initAuth() {
  try {
    const me = await api.get('/api/me');
    CURRENT_USER = me;
    const info = document.getElementById('userInfo');
    if (info) {
      const roleLabel = me.role === 'hr' ? '管理员' : '只读';
      info.textContent = `${me.username}（${roleLabel}）`;
    }
    if (me.role !== 'hr') document.body.classList.add('role-viewer');
  } catch (e) {
    /* 401 已由 _handleResp 统一跳转 /login */
  }
}

async function logout() {
  try { await api.post('/api/logout'); } catch (e) { /* 会话可能已失效 */ }
  location.href = '/login';
}

/* viewer 只读：拦截未标记 data-viewer="allow" 的按钮（含动态渲染的按钮） */
document.addEventListener('click', (e) => {
  if (!CURRENT_USER || CURRENT_USER.role === 'hr') return;
  const btn = e.target.closest('button');
  if (!btn || btn.dataset.viewer === 'allow') return;
  e.preventDefault();
  e.stopPropagation();
  showToast('当前为只读角色（guest），无权执行此操作', 'error');
}, true);

initAuth();

/* ==================================================
 * 示例数据：5 条候选人简历（张明/李雪/王浩/陈思远/赵小琳）
 * 后续后端接上后，此数据仅用于「一键加载示例」
 * ================================================== */
const SAMPLE_RESUMES = [
  `张明 | AI产品经理
电话：138-xxxx-8888 | 邮箱：zhangming@email.com

【工作经历】
2021.06 - 至今  某科技公司  AI产品经理
- 主导智能客服RAG项目从0到1上线，基于大模型+向量检索实现企业知识库问答
- 负责Prompt Engineering优化，将回答准确率从72%提升至91%
- 搭建Agent多轮对话系统，支持意图识别、工具调用、记忆管理
- 撰写完整PRD文档，包含用户故事、流程图、验收指标、异常回退机制
- 与算法团队协作，将业务需求拆解为可执行的NLP任务（分类、实体抽取、相似度匹配）

2019.07 - 2021.05  某互联网公司  产品经理
- 负责B端SaaS产品设计，有从0到1产品上线经验
- 主导金融行业风控AI项目，理解垂直行业业务逻辑

【教育背景】
2015 - 2019  XX大学  计算机科学与技术  本科

【技能】RAG、向量数据库、Prompt Engineering、Agent、LangChain、PRD撰写、用户研究`,

  `李雪 | 产品经理
电话：139-xxxx-6666 | 邮箱：lixue@email.com

【工作经历】
2020.03 - 至今  某电商公司  高级产品经理
- 负责电商平台商品推荐系统产品设计
- 撰写PRD文档，协调研发团队完成迭代开发
- 主导用户增长策略，DAU提升30%
- 有数据分析经验，熟悉SQL和基础Python

2018.07 - 2020.02  某创业公司  产品经理
- 负责移动端产品设计和项目管理
- 有从0到1产品上线经验

【教育背景】
2014 - 2018  XX大学  工商管理  本科

【技能】产品设计、用户研究、数据分析、SQL、PRD撰写、Axure、Figma`,

  `王浩 | UI/UX设计师
电话：137-xxxx-5555 | 邮箱：wanghao@email.com

【工作经历】
2022.01 - 至今  某设计公司  UI设计师
- 负责移动端App界面设计
- 参与品牌视觉升级项目
- 熟悉Figma、Sketch设计工具

2020.06 - 2021.12  某广告公司  平面设计师
- 负责品牌宣传物料设计
- 参与线上线下活动视觉方案

【教育背景】
2016 - 2020  XX艺术学院  视觉传达设计  本科

【技能】Figma、Sketch、Photoshop、Illustrator、UI设计、品牌设计`,

  `陈思远 | AI产品经理
电话：136-xxxx-2222 | 邮箱：chensiyuan@email.com

【工作经历】
2020.03 - 至今  某AI初创公司  AI产品负责人
- 主导3个Agent产品落地，覆盖客服、办公助手、数据分析场景
- 深度参与RAG技术选型，基于知识库检索实现企业内部资料问答
- 设计Prompt评估体系，建立Prompt Engineering最佳实践SOP
- 主导从0到1的AI产品上线全流程，制定验收指标与迭代节奏

2018.06 - 2020.02  某大厂 产品经理
- 负责AI能力平台商业化，理解平台型产品业务逻辑
- 撰写PRD并推动跨团队协作落地

【教育背景】
2014 - 2018  XX大学  软件工程  硕士

【技能】RAG、Agent、Prompt Engineering、PRD撰写、需求拆解、数据分析`,

  `赵小琳 | 高级产品经理
电话：135-xxxx-9999 | 邮箱：zhaoxiaolin@email.com

【工作经历】
2019.04 - 至今  某消费互联网公司  产品总监
- 负责核心业务产品线整体规划
- 管理5人产品团队，推动多项目并行交付
- 撰写业务PRD与产品路线图

【教育背景】
2015 - 2019  XX大学  市场营销  本科

【技能】产品规划、团队管理、PRD撰写、用户研究、数据驱动决策`,
];

const SAMPLE_NAMES = ['张明', '李雪', '王浩', '陈思远', '赵小琳'];

/* 默认岗位配置（对齐 F1） */
const DEFAULT_JOB = {
  name: 'AI产品经理',
  exp_years: 3,
  edu_requirement: '本科',
  threshold: 70,
  skills: [
    { name: '理解RAG、Prompt Engineering、Agent', type: 'must' },
    { name: 'PRD撰写', type: 'must' },
    { name: '业务需求拆解为算法任务', type: 'must' },
    { name: '从0到1 AI产品上线经验', type: 'bonus' },
    { name: '理解垂直行业业务逻辑', type: 'bonus' },
  ],
  constraints: '简历信息不完整时标记为待复核\n工作经历有明显矛盾时标记异常\n核心技能无法从简历判断时转人工',
};

/* 从简历首行解析姓名：取 "名 | 职位" 的 "名" */
function parseName(resumeText) {
  const firstLine = resumeText.split('\n').map(l => l.trim()).find(l => l.length > 0) || '';
  return firstLine.split(/[|｜]/)[0].trim() || '未知候选人';
}

/* 判断一段文本开头是否像「新简历的开头」：
 * - 首行含 "|"、"｜"（如 "张明 | AI产品经理"）
 * - 或首行是 2~4 个汉字的整行姓名（如 "张明"）
 * 其余（"【工作经历】"、"工作经历："、"- xxx"、"2021-至今…"）都不算简历开头
 */
function looksLikeResumeStart(block) {
  const firstLine = (block.split('\n').map(l => l.trim()).find(l => l.length > 0) || '');
  if (!firstLine) return false;
  if (/[|｜]/.test(firstLine)) return true;
  if (/^[一-龥·]{2,4}$/.test(firstLine)) return true;
  return false;
}

/* 将多段简历按分隔切分：
 * 1) 内容里有独立的 `---` 行 → 只按 `---` 行切（最可靠，约定 --- 是简历之间的分隔符）
 * 2) 完全没有 `---` → 先按连续空行切出块，再把不像「简历开头」的块并入上一条，
 *    避免简历内部的空行把一条简历切成多段
 */
function splitResumes(text) {
  const normalized = (text || '').replace(/\r\n/g, '\n').trim();
  if (!normalized) return [];

  // 情形1：有 --- 分隔行，直接用
  if (/-{3,}/.test(normalized)) {
    return normalized
      .split(/^\s*-{3,}\s*$/gm)
      .map(b => b.trim())
      .filter(b => b.length > 0);
  }

  // 情形2：按空行切出块，逐块决定「开新简历」还是「并入上一条」
  const blocks = normalized.split(/\n\s*\n+/).map(b => b.trim()).filter(b => b.length > 0);
  const merged = [];
  for (const block of blocks) {
    if (!merged.length || looksLikeResumeStart(block)) {
      merged.push(block);           // 首块，或像新简历开头 → 开新
    } else {
      merged[merged.length - 1] += '\n\n' + block;  // 正文碎片 → 并入上一条
    }
  }
  return merged;
}

/* 加载示例简历到输入框 */
function loadExamples() {
  const el = document.getElementById('resumeInput');
  if (!el) return;
  el.value = SAMPLE_RESUMES.join('\n\n---\n\n');
  if (typeof showToast === 'function') showToast('已加载 5 条示例简历', 'success');
}
