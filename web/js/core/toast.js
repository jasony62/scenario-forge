// 全局轻提示
import { $ } from './dom.js';

let timer = null;

function renderToast(content, ms, html) {
  const t = $('#toast');
  if (!t) return;
  if (html) t.innerHTML = content;
  else t.textContent = content;
  t.classList.toggle('actionable', html);
  t.classList.add('show');
  clearTimeout(timer);
  timer = setTimeout(() => {
    t.classList.remove('show');
    t.classList.remove('actionable');
  }, ms);
}

export function toast(msg, ms = 2600) {
  renderToast(msg, ms, false);
}

export function toastHtml(html, ms = 2600) {
  renderToast(html, ms, true);
}
