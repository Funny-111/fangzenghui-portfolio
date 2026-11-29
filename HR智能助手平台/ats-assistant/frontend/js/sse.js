/* ==================================================
 * SSE 流式批量分析客户端（fetch + ReadableStream）
 * 消费 GET /api/analyze-all/stream 的三类消息：
 *   {type:"progress", done,total,finished,analyzed,failed}
 *   {type:"result",   result:{...}}
 *   {type:"error",    code,message,candidate_id?}
 * ================================================== */
const sse = {
  /**
   * 跑一次流式批量分析
   * @param {string} url  流式端点（含 query）
   * @param {object} cb   { onProgress, onResult, onError, onDone }
   * @returns {Promise<object>} 终帧内容 {analyzed, failed, total}
   */
  async run(url, cb = {}) {
    const resp = await fetch(url, { headers: { Accept: 'text/event-stream' } });
    if (!resp.ok) {
      let msg = `请求失败（${resp.status}）`;
      try { msg = (await resp.json()).error || msg; } catch (e) { /* 非 JSON 错误体 */ }
      throw new Error(msg);
    }
    const reader = resp.body.getReader();
    const decoder = new TextDecoder('utf-8');
    let buf = '';
    let last = { analyzed: 0, failed: [], total: 0 };

    const handleLine = (line) => {
      if (!line.startsWith('data:')) return;
      let payload;
      try { payload = JSON.parse(line.slice(5).trim()); } catch (e) { return; }
      if (payload.type === 'progress') {
        last = {
          analyzed: payload.analyzed ?? last.analyzed,
          failed: payload.failed ?? last.failed,
          total: payload.total ?? last.total,
          done: payload.done ?? 0,
          finished: !!payload.finished,
        };
        if (cb.onProgress) cb.onProgress(last, payload);
      } else if (payload.type === 'result') {
        if (cb.onResult) cb.onResult(payload.result);
      } else if (payload.type === 'error') {
        if (cb.onError) cb.onError(payload);
      }
      return payload;
    };

    let finishedPayload = null;
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const lines = buf.split('\n');
      buf = lines.pop(); // 末尾可能不完整，留到下一轮
      for (const line of lines) {
        const p = handleLine(line.replace(/\r$/, ''));
        if (p && p.finished) { finishedPayload = p; break; }
      }
      if (finishedPayload) break;
    }
    if (cb.onDone) cb.onDone(last);
    return last;
  },
};
