// 通用分页器（每页 20 条）
// - 默认内存模式：items 全量在内存，按 PAGES[pageKey] 切片，onPageChange(page, limit) 仅通知；
// - 服务端模式（mode: 'server'）：items 为当前页数据，total 为后端过滤后总数，
//   页码仍由 PAGES[pageKey] 维护，onPageChange(page, limit) 驱动视图按页重新请求。
const PAGE_SIZE = 20;
export { PAGE_SIZE };
export const PAGES = {};

export function resetPages() {
  Object.keys(PAGES).forEach(k => delete PAGES[k]);
}

export function currentPage(pageKey) {
  const p = Math.floor(Number(PAGES[pageKey] || 1));
  return Number.isFinite(p) && p >= 1 ? p : 1;
}

export function totalPagesOf(total, limit = PAGE_SIZE) {
  const n = Math.max(0, Number(total) || 0);
  return Math.max(1, Math.ceil(n / limit));
}

// 总数缩小导致当前页码越界时夹紧到末页（返回夹紧后的页码与是否发生夹紧）
export function clampPage(pageKey, total, limit = PAGE_SIZE) {
  const totalPages = totalPagesOf(total, limit);
  const raw = currentPage(pageKey);
  const page = Math.min(raw, totalPages);
  PAGES[pageKey] = page;
  return { page, totalPages, clamped: page !== raw };
}

// 服务端分页取数：先按 PAGES 请求；若总数缩小使页码越界，则夹紧后自动重取当前有效页。
export async function fetchPage(pageKey, limit, getTotal, fetcher) {
  let page = currentPage(pageKey);
  let res = await fetcher(page, (page - 1) * limit);
  let total = Number(getTotal(res));
  if (!Number.isFinite(total) || total < 0) total = 0;
  let clamped = clampPage(pageKey, total, limit);
  for (let i = 0; i < 3 && clamped.clamped; i++) {
    page = clamped.page;
    res = await fetcher(page, (page - 1) * limit);
    total = Number(getTotal(res));
    if (!Number.isFinite(total) || total < 0) total = 0;
    clamped = clampPage(pageKey, total, limit);
  }
  return {
    res,
    page: clamped.page,
    limit,
    offset: (clamped.page - 1) * limit,
    totalPages: clamped.totalPages,
    total,
  };
}

// 分批遍历（仅用于确实需要完整集合做映射/下拉的辅助数据，按协议上限 500 分批，禁止伪装全量）。
export async function fetchAllPaged(fetchBatch, pickItems, limit = 500) {
  const all = [];
  let offset = 0;
  for (let guard = 0; guard < 1000; guard++) {
    const j = await fetchBatch(limit, offset);
    const items = pickItems(j) || [];
    all.push(...items);
    offset += items.length;
    if (!items.length) break;
    const total = Number(j && j.total);
    if (Number.isFinite(total)) {
      if (offset >= total) break;
    } else if (items.length < limit) {
      break;
    }
  }
  return all;
}

export function paginate({
  mode = 'memory', items = [], pageKey, render, wrap, total = null,
  limit = PAGE_SIZE, headHtml = '', footNote = '', emptyHtml = '', onPageChange = null,
}) {
  const isServer = mode === 'server';
  const effectiveLimit = isServer ? limit : PAGE_SIZE;
  const totalCount = isServer
    ? Math.max(0, Number(total) || 0)
    : items.length;
  const totalPages = Math.max(1, Math.ceil(totalCount / effectiveLimit));
  const page = Math.min(currentPage(pageKey), totalPages);
  PAGES[pageKey] = page;
  const list = isServer
    ? items
    : items.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE);
  const pageSize = isServer ? list.length : list.length;
  const hasData = isServer ? totalCount > 0 : items.length > 0;
  const nav = totalPages > 1 ? `
    <div class="toolbar" style="margin-top:6px;gap:6px">
      <button class="btn" data-pg="first" ${page === 1 ? 'disabled' : ''}>« 首页</button>
      <button class="btn" data-pg="prev" ${page === 1 ? 'disabled' : ''}>‹ 上一页</button>
      <span class="hint" style="margin:0">第 ${page} / ${totalPages} 页 · 本页 ${pageSize} 条 / 共 ${totalCount} 条${footNote}</span>
      <button class="btn" data-pg="next" ${page === totalPages ? 'disabled' : ''}>下一页 ›</button>
      <button class="btn" data-pg="last" ${page === totalPages ? 'disabled' : ''}>末页 »</button>
    </div>` : (hasData ? `<div class="hint" style="margin:4px 0">共 ${totalCount} 条${footNote}</div>` : '');
  const body = (list.length || !emptyHtml) ? render(list) : emptyHtml;
  wrap.innerHTML = headHtml + body + nav;
  wrap.querySelectorAll('[data-pg]').forEach(b => {
    b.onclick = () => {
      const op = b.dataset.pg;
      PAGES[pageKey] = op === 'first' ? 1 : op === 'last' ? totalPages :
        op === 'prev' ? Math.max(1, page - 1) : Math.min(totalPages, page + 1);
      if (onPageChange) onPageChange(PAGES[pageKey], effectiveLimit);
    };
  });
  return list;
}
