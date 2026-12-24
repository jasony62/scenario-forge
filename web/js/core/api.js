// 后端 JSON API 薄封装：GET 自动带 project；错误统一抛 Error(message)
// 会话凭据（sf_session Cookie）自动携带；遇 401 统一弹管理员配对框，成功后重试一次
import { getProject } from './project.js';
import { modal } from './modal.js';

let pairing = null;   // 进行中的配对 Promise（并发请求只弹一次）

async function ensureSession() {
  if (pairing) return pairing;
  pairing = (async () => {
    const token = await modal('连接服务需要管理员令牌',
      `<div>本服务以 <b>--token</b> 启动。输入启动时设置的管理员令牌配对（12 小时内免再输）：</div>
       <input type="password" id="m-pair-token" placeholder="管理员令牌" autocomplete="off" style="margin-top:8px">`,
      { okText: '配对', valueGetter: f => f['m-pair-token'].trim(), noCancel: true });
    if (!token) return false;
    const r = await fetch('/api/session/pair', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token }),
      credentials: 'same-origin',
    });
    if (!r.ok) throw new Error('配对失败：令牌不正确');
    return true;
  })();
  try {
    return await pairing;
  } finally {
    pairing = null;
  }
}

export async function api(path, opts = {}) {
  let url = path;
  const method = (opts.method || 'GET').toUpperCase();
  if (method === 'GET') {
    url += (url.includes('?') ? '&' : '?') + 'project=' + encodeURIComponent(getProject());
  }
  const fetchOpts = { ...opts, credentials: 'same-origin' };
  const r = await fetch(url, fetchOpts);
  if (r.status === 401) {
    // 会话失效/未配对：弹配对框成功后重试原请求一次
    const ok = await ensureSession().catch(() => false);
    if (ok) return api(path, opts);
  }
  let j = null;
  try { j = await r.json(); } catch (_) { /* 非 JSON 响应 */ }
  if (!r.ok) {
    const e = j && j.error;
    const err = new Error((e && e.message) || (typeof e === 'string' ? e : '') || r.statusText);
    err.httpStatus = r.status;
    err.code = (e && e.code) || '';
    err.details = (e && e.details) || {};
    throw err;
  }
  return j;
}

export const apiPost = (path, payload = {}) => api(path, {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({ project: getProject(), ...payload }),
});

// 不自动带 project 的原始 GET（智能体/会话类端点用）
export const rawGet = (path, query = {}) => {
  const qs = new URLSearchParams(query).toString();
  return api(path + (qs ? '?' + qs : ''), {});
};
