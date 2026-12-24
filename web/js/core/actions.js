// 声明式点击动作：HTML 用 data-action="xxx" 触发，替代内联 onclick 与 window 全局函数
const handlers = new Map();

export function registerAction(name, fn) {
  handlers.set(name, fn);
}

export function installActions(root = document) {
  root.addEventListener('click', e => {
    const target = e.target instanceof Element ? e.target : e.target.parentElement;
    const el = target && target.closest('[data-action]');
    if (!el) return;
    const fn = handlers.get(el.dataset.action);
    if (!fn) return;
    e.preventDefault();
    Promise.resolve()
      .then(() => fn(el.dataset, el, e))
      .catch(err => console.error('[action]', el.dataset.action, err));
  });
}
