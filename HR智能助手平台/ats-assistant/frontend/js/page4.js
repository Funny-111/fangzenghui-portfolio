/* AI 客服页逻辑（公开页面，不依赖 app.js 的登录态）：
   - session_key 用 localStorage 持久 UUID，同一求职者多轮消息串联；
   - 查询码输入框与消息一起提交（查进度凭码确认身份）；
   - 独立的 escapeHtml（不引 app.js，避免其登录跳转逻辑把求职者踢去 /login）。 */
(function () {
  'use strict';

  var logEl = document.getElementById('csLog');
  var inputEl = document.getElementById('csInput');
  var codeEl = document.getElementById('csCode');
  var sendBtn = document.getElementById('csSendBtn');

  /* 支持 /cs?code=8位查询码 链接直达：HR 从筛选结果页一键复制发给求职者，打开即预填 */
  var urlCode = new URLSearchParams(location.search).get('code');
  if (urlCode) {
    codeEl.value = String(urlCode).toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 8);
  }

  function escapeHtml(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function sessionKey() {
    var KEY = 'cs_session_key';
    var v = localStorage.getItem(KEY);
    if (!v) {
      v = (crypto && crypto.randomUUID) ? crypto.randomUUID()
        : 'cs-' + Date.now() + '-' + Math.random().toString(16).slice(2);
      localStorage.setItem(KEY, v);
    }
    return v;
  }

  function addMsg(role, text, refused) {
    var div = document.createElement('div');
    div.className = 'cs-msg ' + role + (refused ? ' refused' : '');
    div.textContent = text;   // textContent 天然防注入，等价 escapeHtml
    logEl.appendChild(div);
    logEl.scrollTop = logEl.scrollHeight;
    return div;
  }

  function setBusy(busy) {
    sendBtn.disabled = busy;
    inputEl.disabled = busy;
  }

  function sendMsg() {
    var message = (inputEl.value || '').trim();
    if (!message) return;
    inputEl.value = '';
    addMsg('user', message);
    var typing = addMsg('assistant', '正在输入…', false);
    typing.classList.add('typing');
    setBusy(true);
    fetch('/api/cs/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        message: message,
        query_code: (codeEl.value || '').trim().toUpperCase(),
        session_key: sessionKey(),
      }),
    })
      .then(function (resp) { return resp.json().then(function (data) { return { ok: resp.ok, data: data }; }); })
      .then(function (res) {
        if (res.ok && res.data.ok) {
          addMsg('assistant', res.data.reply, res.data.refused);
        } else {
          addMsg('assistant', (res.data && res.data.error) || '服务暂时不可用，请稍后再试。', true);
        }
      })
      .catch(function () {
        addMsg('assistant', '网络异常，请稍后再试。', true);
      })
      .finally(function () {
        typing.remove();
        setBusy(false);
        inputEl.focus();
      });
  }

  inputEl.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' && !e.isComposing) sendMsg();
  });
  codeEl.addEventListener('keydown', function (e) {
    if (e.key === 'Enter') sendMsg();
  });

  addMsg('assistant',
    '您好！我是招聘智能客服助手，可以帮您：\n' +
    '1. 查询在招岗位的 JD 要求（直接问我「岗位有什么要求」）；\n' +
    '2. 查询简历审核进度（请在下方输入回执上的 8 位查询码）。\n' +
    '请问有什么可以帮您？', false);
  if (urlCode) {
    addMsg('assistant',
      '已识别您的查询码 ' + codeEl.value + '，直接问我「我的简历审核到哪一步了」即可查询进度。', false);
  }
})();
