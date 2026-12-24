// 通用分页器（每页 50 条；翻页由 onPageChange 回调驱动视图重载）
const PAGE_SIZE = 50;
export const PAGES = {};

export function resetPages() {
  Object.keys(PAGES).forEach(k => delete PAGES[k]);
}

export function paginate({ items, pageKey, render, wrap, total, headHtml = '', footNote = '', emptyHtml = '', onPageChange = null }) {
  const totalPages = Math.max(1, Math.ceil(items.length / PAGE_SIZE));
  const page = Math.min(PAGES[pageKey] || 1, totalPages);
  PAGES[pageKey] = page;
  const slice = items.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE);
  const nav = totalPages > 1 ? `
    <div class="toolbar" style="margin-top:6px;gap:6px">
      <button class="btn" data-pg="first" ${page === 1 ? 'disabled' : ''}>« 首页</button>
      <button class="btn" data-pg="prev" ${page === 1 ? 'disabled' : ''}>‹ 上一页</button>
      <span class="hint" style="margin:0">第 ${page} / ${totalPages} 页 · 本页 ${slice.length} 条 / 共 ${items.length} 条${footNote}</span>
      <button class="btn" data-pg="next" ${page === totalPages ? 'disabled' : ''}>下一页 ›</button>
      <button class="btn" data-pg="last" ${page === totalPages ? 'disabled' : ''}>末页 »</button>
    </div>` : (items.length ? `<div class="hint" style="margin:4px 0">共 ${items.length} 条</div>` : '');
  wrap.innerHTML = headHtml + (slice.length || !emptyHtml ? render(slice) : emptyHtml) + nav;
  wrap.querySelectorAll('[data-pg]').forEach(b => {
    b.onclick = () => {
      const op = b.dataset.pg;
      PAGES[pageKey] = op === 'first' ? 1 : op === 'last' ? totalPages :
        op === 'prev' ? Math.max(1, page - 1) : Math.min(totalPages, page + 1);
      if (onPageChange) onPageChange();
    };
  });
  return slice;
}
